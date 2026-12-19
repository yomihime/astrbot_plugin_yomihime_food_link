"""Transactional food recommendations and personal preferences."""

import json
import random
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .catalog import NO_RECIPE, init_catalog, list_foods, normalize, recipe_for
from .selection import FILTERS, Menu, add_filters, best_candidates, new_round

CONTEXT_SECONDS = 30 * 60
EVENT_SECONDS = 24 * 60 * 60
PARAMETERS = {
    "pick": {"candidates", *FILTERS},
    "reroll": set(FILTERS),
    "feedback": {"rating", "food", "tag"},
    "prefs": set(),
    "recipe": {"food"},
    "image": {"food"},
}


def error_result(message):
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


@dataclass(frozen=True)
class _FeedbackTarget:
    keys: list[str]
    ref: str | None
    tag_label: str | None = None
    error: str | None = None


def _feedback_target(
    menu: Menu, prefs: dict, state: dict | None, params: dict
) -> _FeedbackTarget:
    rating = params["rating"]
    if "tag" in params:
        value = params["tag"]
        normalized = normalize(value)
        ref, label, error = _resolve_tag(menu, prefs, value)
        # The original input still replays after a reset removes a retired tag.
        keys = [_json(["feedback", rating, "tag_input", normalized])]
        if ref or ":" in normalized:
            keys.append(_json(["feedback", rating, ref or "tag:" + normalized]))
        return _FeedbackTarget(keys, ref, label, error)

    name = params.get("food")
    ref = menu.reference(name) if name else None
    if not name and state:
        ref = menu.canonical(state["seen"][-1])
    # An implicit request must still replay after another dish has been picked.
    targets = [ref] if name else [None, ref]
    if ref in menu.by_ref:
        item = menu.by_ref[ref]
        # A temporary name may have become a catalog alias since delivery.
        targets.extend("name:" + normalize(n) for n in [item["name"], *item["aliases"]])
    keys = [_json(["feedback", rating, target]) for target in dict.fromkeys(targets)]
    return _FeedbackTarget(keys, ref)


@dataclass(frozen=True)
class _Event:
    """Replay and persist under the same write lock as the action itself."""

    user: str
    session: str
    event_id: str

    def replay(self, conn: sqlite3.Connection, keys: list[str]) -> dict | None:
        if not self.event_id:
            return None
        for key in keys:
            cached = conn.execute(
                "SELECT result,expires FROM food_events WHERE user=? AND session=? AND event=? AND target=?",
                (self.user, self.session, self.event_id, key),
            ).fetchone()
            if cached:
                if key != keys[0]:
                    conn.execute(
                        "INSERT INTO food_events VALUES (?,?,?,?,?,?)",
                        (self.user, self.session, self.event_id, keys[0], *cached),
                    )
                return json.loads(cached[0])
        return None

    def save(
        self, conn: sqlite3.Connection, keys: list[str], result: dict, now: float
    ) -> None:
        if not self.event_id:
            return
        payload = _json(result)
        conn.executemany(
            "INSERT INTO food_events VALUES (?,?,?,?,?,?)",
            (
                (
                    self.user,
                    self.session,
                    self.event_id,
                    key,
                    payload,
                    now + EVENT_SECONDS,
                )
                for key in keys
            ),
        )


def _draw(options: list[tuple[str, int]]) -> str:
    if len(options) == 1:
        return options[0][0]
    draw = random.randrange(sum(weight for _, weight in options))
    for ref, weight in options:
        if draw < weight:
            return ref
        draw -= weight
    raise AssertionError("Weighted draw fell outside the options")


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

    def has_recent(self, user: str, session: str) -> bool:
        """Check for a live recommendation without pruning or extending its lifetime."""
        with closing(self._connect()) as conn:
            return (
                conn.execute(
                    "SELECT 1 FROM food_context WHERE user=? AND session=? AND expires>?",
                    (user, session, time.time()),
                ).fetchone()
                is not None
            )

    def run(
        self, user: str, session: str, event_id: str, action: str, **params
    ) -> dict:
        invalid = _validate(action, params)
        if invalid:
            return error_result(invalid)
        if not user or not session:
            return error_result("无法识别用户或会话。")

        lookup = action in ("recipe", "image")
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN" if lookup else "BEGIN IMMEDIATE")
            now = time.time()
            menu = Menu(list_foods(conn))
            row = conn.execute(
                "SELECT state FROM food_context WHERE user=? AND session=? AND expires>?",
                (user, session, now),
            ).fetchone()
            state = json.loads(row[0]) if row else None
            if lookup:
                return self._lookup_food(conn, menu, params.get("food"), state, action)

            conn.execute("DELETE FROM food_context WHERE expires<=?", (now,))
            conn.execute("DELETE FROM food_events WHERE expires<=?", (now,))
            event = _Event(user, session, event_id)
            prefs = self._preferences(conn, menu, user)
            target = None
            if action == "feedback":
                target = _feedback_target(menu, prefs, state, params)
                keys = target.keys
            elif action == "prefs":
                keys = [_json([action])]
            else:
                keys = _selection_keys(menu, action, params)

            cached = event.replay(conn, keys)
            if cached is not None:
                return cached
            if target is not None:
                result = self._feedback(conn, menu, user, prefs, target, params, state)
                # Allow corrected feedback after a failed attempt.
                if result["status"] != "ok":
                    return result
            elif action == "prefs":
                result = _preference_summary(menu, prefs)
            else:
                result = self._pick(
                    conn, menu, event, prefs, action, params, state, now
                )
            event.save(conn, keys, result, now)
            return result

    def _lookup_food(self, conn, menu, name, state, action):
        if name:
            ref = menu.reference(name)
        elif state:
            ref = menu.canonical(state["seen"][-1])
        else:
            return error_result("最近 30 分钟没有你的推荐记录，请告诉我想查哪道菜。")
        item = menu.by_ref.get(ref)
        if not item and name:
            return error_result(f"菜单里找不到「{name}」，请核对菜名或别名。")
        label = item["name"] if item else menu.item(ref, state["labels"])["name"]
        food_id = item["id"] if item else None
        result = {"status": "ok", "food": label, "food_id": food_id, "message": label}
        if action == "recipe":
            content = recipe_for(conn, food_id) if food_id else NO_RECIPE
            result.update(
                recipe=content,
                has_recipe=content != NO_RECIPE,
                message=f"{label}\n{content}",
            )
        return result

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

    def _feedback(self, conn, menu, user, prefs, target, params, state):
        if target.error:
            return error_result(target.error)
        ref = target.ref
        tag_label = target.tag_label
        if not ref:
            return error_result(
                "没有找到你在当前会话最近 30 分钟的推荐，请告诉我菜名。"
            )
        labels = dict(state["labels"]) if state else {}
        if "food" in params:
            labels[ref] = params["food"].strip()
        name = tag_label or menu.item(ref, labels)["name"]
        subject = f"标签「{name}」" if tag_label else name
        old = prefs.get(ref, (3, name))[0]
        rating = params["rating"]
        if not old and rating in ("like", "dislike"):
            argument = f"tag {name}" if tag_label else name
            return error_result(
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

    def _pick(self, conn, menu, event, prefs, action, params, state, now):
        if action == "pick":
            state = new_round(menu, params.get("candidates"))
            if state["candidates"] == []:
                return error_result("请给我至少一个选项。")
        elif not state:
            return error_result("当前会话没有可继续的推荐，请先选一道菜。")
        add_filters(menu, state, params)
        options, error = best_candidates(menu, prefs, state, action)
        if error:
            return error_result(error)
        selected = _draw(options)
        state["seen"].append(selected)
        conn.execute(
            "INSERT OR REPLACE INTO food_context VALUES (?,?,?,?)",
            (event.user, event.session, _json(state), now + CONTEXT_SECONDS),
        )
        food = menu.item(selected, state["labels"])
        matched = set(state["required_tags"]) | set(state["preferred_tags"])
        return {
            "status": "ok",
            "food": food["name"],
            "ref": selected,
            "food_id": food["id"],
            "source": "menu" if state["candidates"] is None else "candidates",
            "tags": food["tags"],
            "matched_tags": [tag for tag in food["tags"] if normalize(tag) in matched],
            "message": f"今天吃{food['name']}吧！",
        }
