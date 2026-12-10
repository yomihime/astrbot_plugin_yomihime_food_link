"""Transactional food recommendations and personal preferences."""

import json
import random
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .catalog import NO_RECIPE, init_catalog, list_foods, normalize, recipe_for


CONTEXT_SECONDS = 30 * 60
EVENT_SECONDS = 24 * 60 * 60
FILTERS = ("required_tags", "preferred_tags", "excluded_tags", "excluded_names")
PARAMETERS = {
    "pick": {"candidates", *FILTERS},
    "reroll": set(FILTERS),
    "feedback": {"rating", "food", "tag"},
    "prefs": set(),
    "recipe": {"food"},
    "image": {"food"},
}


def _error(message):
    return {"status": "error", "message": message}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _validate(action, params):
    if not isinstance(action, str) or action not in PARAMETERS:
        return "未知操作，请选择 pick、reroll、recipe、image、feedback 或 prefs。"
    if params.keys() - PARAMETERS[action]:
        return "参数错误，此操作不接受部分传入的参数。"
    for key in ("candidates", *FILTERS):
        if key in params and (
            not isinstance(params[key], list)
            or any(not isinstance(v, str) for v in params[key])
        ):
            return f"参数错误，{key} 需要名称数组。"
    if action == "feedback":
        if params.get("rating") not in ("like", "dislike", "never", "reset"):
            return "请指定有效的反馈类型 like、dislike、never 或 reset。"
        if "tag" in params:
            if "food" in params:
                return "请在菜名和标签中选择一个反馈目标。"
            if not isinstance(params["tag"], str) or not normalize(params["tag"]):
                return "请告诉我标签名称。"
    if "food" in params and (
        not isinstance(params["food"], str) or not normalize(params["food"])
    ):
        return "请告诉我菜名。"
    return None


class _Menu:
    def __init__(self, foods):
        self.by_ref = {"id:" + food["id"]: food for food in foods}
        self.by_name = {
            normalize(name): ref
            for ref, food in self.by_ref.items()
            for name in [food["name"], *food["aliases"]]
        }

    def reference(self, name):
        key = normalize(name)
        return self.by_name.get(key, "name:" + key)

    def canonical(self, ref):
        return self.reference(ref[5:]) if ref.startswith("name:") else ref

    def item(self, ref, labels):
        if ref in self.by_ref:
            return self.by_ref[ref]
        return {
            "id": None,
            "name": labels.get(ref, ref[5:]),
            "tags": [],
            "enabled": True,
        }


def _selection_keys(menu, action, params):
    # Keep the normalized request as well as catalog references. The original
    # wording remains replayable even after a temporary dish joins the catalog.
    names = {}
    refs = {}
    for key, values in params.items():
        normalized = sorted({normalize(value) for value in values} - {""})
        if not normalized and key != "candidates":
            continue
        names[key] = normalized
        refs[key] = (
            sorted({menu.reference(name) for name in normalized})
            if key in ("candidates", "excluded_names")
            else normalized
        )
    return [_json([action, "names", names]), _json([action, "refs", refs])]


def _resolve_tag(menu, prefs, value):
    known = {ref: label for ref, (_, label) in prefs.items() if ref.startswith("tag:")}
    for food in menu.by_ref.values():
        for label in food["tags"]:
            known["tag:" + normalize(label)] = label
    query = normalize(value)
    matches = [
        ref
        for ref in known
        if ref[4:] == query or (":" not in query and ref[4:].partition(":")[2] == query)
    ]
    if len(matches) == 1:
        ref = matches[0]
        return ref, known[ref], None
    if matches:
        choices = "、".join(sorted(known[ref] for ref in matches))
        return None, None, f"「{value}」对应多个标签，请指定一个完整标签：{choices}。"
    return None, None, f"找不到标签「{value}」，请提供菜单上的标签或你已设置的标签。"


def _preference_summary(menu, prefs):
    foods = []
    tags = []
    for ref, (weight, label) in prefs.items():
        if ref.startswith("tag:"):
            tags.append({"tag": label, "weight": weight})
        else:
            foods.append(
                {"food": menu.item(ref, {ref: label})["name"], "weight": weight}
            )
    sections = []
    for title, field, items in (("菜品", "food", foods), ("标签", "tag", tags)):
        items.sort(key=lambda item: (item["weight"], item[field]))
        if items:
            detail = "、".join(
                f"{i[field]}（{'不吃' if i['weight'] == 0 else i['weight']}）"
                for i in items
            )
            sections.append(f"{title}：{detail}")
    return {
        "status": "ok",
        "preferences": foods,
        "tag_preferences": tags,
        "message": "；".join(sections) if sections else "你还没有设置口味偏好。",
    }


class FoodService:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            init_catalog(conn)
            conn.execute("""CREATE TABLE IF NOT EXISTS food_preferences (
                user TEXT NOT NULL, ref TEXT NOT NULL, weight INTEGER NOT NULL,
                label TEXT NOT NULL, PRIMARY KEY(user,ref))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS food_context (
                user TEXT NOT NULL, session TEXT NOT NULL, state TEXT NOT NULL,
                expires REAL NOT NULL, PRIMARY KEY(user,session))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS food_events (
                user TEXT NOT NULL, session TEXT NOT NULL, event TEXT NOT NULL,
                target TEXT NOT NULL, result TEXT NOT NULL, expires REAL NOT NULL,
                PRIMARY KEY(user,session,event,target))""")
            for table in ("food_context", "food_events"):
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS {table}_expiry ON {table}(expires)"
                )

    def _connect(self):
        return sqlite3.connect(self.db_path, timeout=15)

    def run(
        self, user: str, session: str, event_id: str, action: str, **params
    ) -> dict:
        invalid = _validate(action, params)
        if invalid:
            return _error(invalid)
        if not user or not session:
            return _error("无法识别用户或会话。")
        with closing(self._connect()) as conn, conn:
            now = time.time()
            if action in ("recipe", "image"):
                conn.execute("BEGIN")
            else:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM food_context WHERE expires<=?", (now,))
                conn.execute("DELETE FROM food_events WHERE expires<=?", (now,))
            menu = _Menu(list_foods(conn))
            row = conn.execute(
                "SELECT state FROM food_context WHERE user=? AND session=? AND expires>?",
                (user, session, now),
            ).fetchone()
            state = json.loads(row[0]) if row else None
            if action in ("recipe", "image"):
                return self._lookup_food(conn, menu, params.get("food"), state, action)
            prefs = self._preferences(conn, menu, user)
            keys = [_json([action])]
            ref = None
            tag_label = None
            tag_error = None
            if action in ("pick", "reroll"):
                keys = _selection_keys(menu, action, params)
            elif action == "feedback" and "tag" in params:
                value = params["tag"]
                ref, tag_label, tag_error = _resolve_tag(menu, prefs, value)
                # Replaying the original spelling also works after a reset removes
                # the user's last reference to a retired catalog tag.
                keys = [
                    _json([action, params["rating"], "tag_input", normalize(value)])
                ]
                if ref or ":" in normalize(value):
                    keys.append(
                        _json(
                            [action, params["rating"], ref or "tag:" + normalize(value)]
                        )
                    )
            elif action == "feedback":
                name = params.get("food")
                if name:
                    ref = menu.reference(name)
                elif state:
                    ref = menu.canonical(state["seen"][-1])
                targets = [ref] if name else [None, ref]
                # A temporary name may have become a catalog alias since delivery.
                if ref in menu.by_ref:
                    item = menu.by_ref[ref]
                    targets.extend(
                        "name:" + normalize(n) for n in [item["name"], *item["aliases"]]
                    )
                keys = [
                    _json([action, params["rating"], t]) for t in dict.fromkeys(targets)
                ]
            if event_id:
                for key in keys:
                    cached = conn.execute(
                        "SELECT result,expires FROM food_events WHERE user=? AND session=? AND event=? AND target=?",
                        (user, session, event_id, key),
                    ).fetchone()
                    if cached:
                        if key != keys[0]:
                            conn.execute(
                                "INSERT INTO food_events VALUES (?,?,?,?,?,?)",
                                (user, session, event_id, keys[0], *cached),
                            )
                        return json.loads(cached[0])
            if tag_error:
                return _error(tag_error)
            if action == "feedback":
                result = self._feedback(
                    conn, menu, user, prefs, ref, params, state, tag_label
                )
            elif action == "prefs":
                result = _preference_summary(menu, prefs)
            else:
                result = self._pick(
                    conn, menu, user, session, prefs, action, params, state, now
                )
            # Feedback errors have no weight change to deduplicate. A corrected
            # target or a newly established context can now satisfy the request.
            if event_id and (action != "feedback" or result["status"] == "ok"):
                conn.executemany(
                    "INSERT INTO food_events VALUES (?,?,?,?,?,?)",
                    [
                        (
                            user,
                            session,
                            event_id,
                            key,
                            _json(result),
                            now + EVENT_SECONDS,
                        )
                        for key in keys
                    ],
                )
            return result

    def _lookup_food(self, conn, menu, name, state, action):
        if name:
            ref = menu.reference(name)
        elif state:
            ref = menu.canonical(state["seen"][-1])
        else:
            return _error("最近 30 分钟没有你的推荐记录，请告诉我想查哪道菜。")
        item = menu.by_ref.get(ref)
        if not item and name:
            return _error(f"菜单里找不到「{name}」，请核对菜名或别名。")
        label = item["name"] if item else menu.item(ref, state["labels"])["name"]
        if action == "image":
            return {"status": "ok", "food": label, "food_id": item["id"] if item else None,
                    "message": label}
        content = recipe_for(conn, item["id"]) if item else NO_RECIPE
        return {
            "status": "ok", "food": label, "recipe": content,
            "has_recipe": content != NO_RECIPE, "message": f"{label}\n{content}",
        }

    def _preferences(self, conn, menu, user):
        rows = conn.execute(
            "SELECT ref,weight,label FROM food_preferences WHERE user=?", (user,)
        ).fetchall()
        grouped = {}
        for ref, weight, label in rows:
            grouped.setdefault(menu.canonical(ref), []).append((ref, weight, label))
        prefs = {}
        for ref, entries in grouped.items():
            _, weight, label = entries[0]
            if len(entries) > 1 or entries[0][0] != ref:
                values = [entry[1] for entry in entries]
                weight = (
                    0 if 0 in values else max(1, min(6, 3 + sum(v - 3 for v in values)))
                )
                conn.executemany(
                    "DELETE FROM food_preferences WHERE user=? AND ref=?",
                    [(user, entry[0]) for entry in entries],
                )
                if weight != 3:
                    conn.execute(
                        "INSERT INTO food_preferences VALUES (?,?,?,?)",
                        (user, ref, weight, label),
                    )
            if weight != 3:
                prefs[ref] = (weight, label)
        return prefs

    def _feedback(self, conn, menu, user, prefs, ref, params, state, tag_label):
        if not ref:
            return _error("没有找到你在当前会话最近 30 分钟的推荐，请告诉我菜名。")
        labels = dict(state["labels"]) if state else {}
        if "food" in params:
            labels[ref] = params["food"].strip()
        name = tag_label or menu.item(ref, labels)["name"]
        subject = f"标签「{name}」" if tag_label else name
        old = prefs.get(ref, (3, name))[0]
        rating = params["rating"]
        if not old and rating in ("like", "dislike"):
            argument = f"tag {name}" if tag_label else name
            return _error(
                f"你已把{subject}设为不吃。要恢复推荐，请使用 /yfl feedback reset {argument}。"
            )
        weight = {
            "like": min(6, old + 1),
            "dislike": max(1, old - 1),
            "never": 0,
            "reset": 3,
        }[rating]
        if weight == 3:
            conn.execute(
                "DELETE FROM food_preferences WHERE user=? AND ref=?", (user, ref)
            )
        else:
            conn.execute(
                "INSERT OR REPLACE INTO food_preferences VALUES (?,?,?,?)",
                (user, ref, weight, name),
            )
        return {
            "status": "ok",
            ("tag" if tag_label else "food"): name,
            "ref": ref,
            "weight": weight,
            "message": f"已将{subject}设为不吃。"
            if not weight
            else f"{subject}的推荐权重已设为 {weight}。",
        }

    def _pick(self, conn, menu, user, session, prefs, action, params, state, now):
        if action == "reroll" and not state:
            return _error("当前会话没有可继续的推荐，请先选一道菜。")
        if action == "pick":
            state = {
                "candidates": None,
                "labels": {},
                "seen": [],
                **{k: [] for k in FILTERS},
            }
            if "candidates" in params:
                for name in params["candidates"]:
                    if normalize(name):
                        state["labels"].setdefault(menu.reference(name), name.strip())
                state["candidates"] = list(state["labels"])
                if not state["candidates"]:
                    return _error("请给我至少一个选项。")
        for key in FILTERS:
            values = (
                menu.reference(v) if key == "excluded_names" else normalize(v)
                for v in params.get(key, [])
                if normalize(v)
            )
            state[key] = list(dict.fromkeys([*state[key], *values]))
        candidates = state["candidates"]
        source = "menu" if candidates is None else "candidates"
        pool = (
            menu.by_ref
            if candidates is None
            else dict.fromkeys(map(menu.canonical, candidates))
        )
        excluded = set(map(menu.canonical, state["excluded_names"] + state["seen"]))
        required, preferred, forbidden = (set(state[k]) for k in FILTERS[:3])
        options = []
        blocked = 0
        blocked_by_tag = False
        for ref in pool:
            food = menu.item(ref, state["labels"])
            tags = {normalize(t) for t in food["tags"]}
            if (
                not food["enabled"]
                or ref in excluded
                or not required <= tags
                or forbidden & tags
            ):
                continue
            weight = prefs.get(ref, (3, ""))[0]
            tag_weights = [
                prefs["tag:" + tag][0] for tag in tags if "tag:" + tag in prefs
            ]
            if not weight or 0 in tag_weights:
                blocked += 1
                blocked_by_tag |= 0 in tag_weights
                continue
            weight = max(1, min(6, weight + sum(w - 3 for w in tag_weights)))
            options.append((len(preferred & tags), ref, weight))
        if not options:
            if blocked and blocked == len(pool):
                if blocked_by_tag:
                    return _error(
                        "这些候选都被你的菜品或标签禁选排除了，要换几个选项吗？"
                    )
                return _error("这几样你都设成了不吃，要换几个选项吗？")
            if action == "reroll":
                return _error("这一轮没有其他符合条件的菜了，可以重新选菜或放宽条件。")
            return _error("没有符合条件的菜，请补充候选或放宽条件。")
        best = max(score for score, _, _ in options)
        group = [(ref, weight) for score, ref, weight in options if score == best]
        selected = group[0][0]
        if len(group) > 1:
            draw = random.randrange(sum(weight for _, weight in group))
            for ref, weight in group:
                if draw < weight:
                    selected = ref
                    break
                draw -= weight
        state["seen"].append(selected)
        conn.execute(
            "INSERT OR REPLACE INTO food_context VALUES (?,?,?,?)",
            (user, session, _json(state), now + CONTEXT_SECONDS),
        )
        food = menu.item(selected, state["labels"])
        return {
            "status": "ok",
            "food": food["name"],
            "ref": selected,
            "food_id": food["id"],
            "source": source,
            "tags": food["tags"],
            "matched_tags": [
                t for t in food["tags"] if normalize(t) in required | preferred
            ],
            "message": f"今天吃{food['name']}吧！",
        }
