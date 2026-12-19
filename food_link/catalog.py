"""Packaged menu and instance-wide SQLite catalog."""

import hashlib
import json
import re
import sqlite3
import unicodedata
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from .triggers import read_triggers

_IMAGE_DIR = Path(__file__).resolve().parents[1] / "pages/00-food-link/images"
NO_RECIPE = "【暂无菜谱】"


@lru_cache(maxsize=1)
def _preset_recipes():
    return json.loads(
        Path(__file__).with_name("recipes.json").read_text(encoding="utf-8")
    )


def recipe_for(conn, food_id):
    saved = conn.execute(
        "SELECT content FROM food_recipes WHERE food_id=?", (food_id,)
    ).fetchone()
    return saved[0] if saved else _preset_recipes().get(food_id, NO_RECIPE)


# Match the original factory tags before upgrading an existing preset.
_ORIGINAL_TAGS = {
    "mapo-tofu": ["菜系:川菜", "食材:豆腐", "餐次:午餐", "餐次:晚餐"],
    "gongbao-chicken": ["菜系:川菜", "食材:鸡肉", "餐次:午餐", "餐次:晚餐"],
    "three-delicacies": [
        "菜系:东北菜",
        "食材:土豆",
        "食材:茄子",
        "食材:青椒",
        "饮食:素食",
        "餐次:晚餐",
    ],
    "steamed-fish": ["菜系:粤菜", "食材:鲈鱼", "餐次:晚餐"],
    "shiitake-bok-choy": [
        "食材:香菇",
        "食材:油菜",
        "饮食:素食",
        "餐次:午餐",
        "餐次:晚餐",
    ],
    "dry-fried-green-beans": [
        "菜系:川菜",
        "食材:四季豆",
        "食材:猪肉",
        "餐次:午餐",
        "餐次:晚餐",
    ],
    "sweet-sour-ribs": ["食材:排骨", "食材:猪肉", "餐次:午餐", "餐次:晚餐"],
}


def _display(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


def normalize(value: str) -> str:
    """Name/alias comparison key shared by public and temporary dishes."""
    return _display(value).casefold()


@lru_cache(maxsize=1)
def _seed_menu() -> tuple[str, list[dict]]:
    packaged = Path(__file__).with_name("menu.json").read_bytes()
    return hashlib.sha256(packaged).hexdigest(), json.loads(packaged)


def _insert_food(conn, food_id, name, aliases, tags):
    conn.execute(
        "INSERT INTO foods (id, name, tags) VALUES (?, ?, ?)",
        (food_id, name, json.dumps(tags, ensure_ascii=False)),
    )
    conn.executemany(
        "INSERT INTO food_names (normalized, name, food_id) VALUES (?, ?, ?)",
        [(normalize(label), label, food_id) for label in [name, *aliases]],
    )


def init_catalog(conn: sqlite3.Connection) -> None:
    """Import new packaged IDs within the caller's transaction."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS foods (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, tags TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS food_names (
            normalized TEXT PRIMARY KEY, name TEXT NOT NULL,
            food_id TEXT NOT NULL REFERENCES foods(id)
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS food_names_id ON food_names(food_id)")
    conn.execute("""CREATE TABLE IF NOT EXISTS food_recipes (
        food_id TEXT PRIMARY KEY REFERENCES foods(id), content TEXT NOT NULL
    )""")
    conn.execute("CREATE TABLE IF NOT EXISTS food_seed (digest TEXT PRIMARY KEY)")
    conn.execute("""CREATE TABLE IF NOT EXISTS food_triggers (
        id INTEGER PRIMARY KEY CHECK(id = 1), content TEXT NOT NULL
    )""")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS food_settings (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            send_images INTEGER NOT NULL CHECK(send_images IN (0, 1))
        )"""
    )
    digest, items = _seed_menu()
    if conn.execute("SELECT 1 FROM food_seed WHERE digest=?", (digest,)).fetchone():
        return
    if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
        for item in items:
            if item["id"] not in _ORIGINAL_TAGS:
                continue
            previous_tags = _ORIGINAL_TAGS[item["id"]]
            conn.execute(
                "UPDATE foods SET tags=? WHERE id=? AND tags=?",
                (
                    json.dumps(item["tags"], ensure_ascii=False),
                    item["id"],
                    json.dumps(previous_tags, ensure_ascii=False),
                ),
            )
        conn.execute("PRAGMA user_version=1")
    for item in items:
        labels = [item["name"], *item["aliases"]]
        if conn.execute("SELECT 1 FROM foods WHERE id=?", (item["id"],)).fetchone():
            # New aliases can be shipped for established IDs. Local display
            # names, tags and disabled flags belong to the administrator.
            for label in labels:
                if _lookup(conn, label) is None:
                    conn.execute(
                        "INSERT INTO food_names VALUES (?, ?, ?)",
                        (normalize(label), label, item["id"]),
                    )
            continue
        # Custom dishes can predate new packaged dishes. Keep the local owner
        # of any conflicting name instead of reassigning personal preferences.
        if any(_lookup(conn, label) for label in labels):
            continue
        _insert_food(conn, item["id"], item["name"], item["aliases"], item["tags"])
    conn.execute("DELETE FROM food_seed")
    conn.execute("INSERT INTO food_seed VALUES (?)", (digest,))


def _lookup(conn, name):
    row = conn.execute(
        "SELECT food_id FROM food_names WHERE normalized=?", (normalize(name),)
    ).fetchone()
    return row[0] if row else None


def _read_foods(conn, food_id=None):
    query = """SELECT f.id, f.name, f.tags, f.enabled, n.name
               FROM foods f JOIN food_names n ON f.id=n.food_id"""
    params = ()
    if food_id is not None:
        query += " WHERE f.id=?"
        params = (food_id,)
    foods = {}
    for key, name, tags, enabled, label in conn.execute(
        query + " ORDER BY f.rowid, n.rowid", params
    ):
        if key not in foods:
            foods[key] = dict(
                id=key,
                name=name,
                aliases=[],
                tags=json.loads(tags),
                enabled=bool(enabled),
            )
        if label != name:
            foods[key]["aliases"].append(label)
    return list(foods.values())


def list_foods(conn: sqlite3.Connection) -> list[dict]:
    return _read_foods(conn)


def food_image_path(food_id: str | None) -> Path | None:
    if not isinstance(food_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", food_id):
        return None
    path = _IMAGE_DIR / f"{food_id}.webp"
    return path if path.is_file() else None


def _send_images(conn):
    row = conn.execute("SELECT send_images FROM food_settings WHERE id=1").fetchone()
    return bool(row[0]) if row else True


def send_images_enabled(db_path: Path) -> bool:
    """Read the live global preference from the initialized plugin database."""
    with closing(sqlite3.connect(db_path, timeout=15)) as conn:
        return _send_images(conn)


def _page_food(food, recipe):
    image = food_image_path(food["id"])
    return {
        **food,
        "recipe": recipe,
        "image": f"images/{image.name}" if image else None,
    }


def dashboard_state(db_path):
    with closing(sqlite3.connect(db_path, timeout=15)) as conn, conn:
        conn.execute("BEGIN")
        recipes = {
            **_preset_recipes(),
            **dict(conn.execute("SELECT food_id, content FROM food_recipes")),
        }
        return {
            "foods": [
                _page_food(food, recipes.get(food["id"], NO_RECIPE))
                for food in list_foods(conn)
            ],
            "send_images": _send_images(conn),
            "triggers": read_triggers(conn),
        }


def update_settings(db_path, send_images):
    if type(send_images) is not bool:
        raise ValueError("请指定是否发送菜品图片。")
    with _catalog_transaction(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO food_settings VALUES (1, ?)", (send_images,)
        )
    return {"send_images": send_images}


def save_food(db_path, name, tags, enabled, food_id=None, recipe=None):
    if not isinstance(name, str) or not (name := _display(name)):
        raise ValueError("请填写菜名。")
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise ValueError("请使用非空文本填写标签。")
    tags = list(dict.fromkeys(_display(tag) for tag in tags))
    if "" in tags:
        raise ValueError("请使用非空文本填写标签。")
    if type(enabled) is not bool:
        raise ValueError("请指定菜品是否参与推荐。")
    if recipe is not None and not isinstance(recipe, str):
        raise ValueError("菜谱需要使用文本。")
    with _catalog_transaction(db_path) as conn:
        if food_id is None:
            if _lookup(conn, name):
                raise ValueError(f"「{name}」已被菜单中的菜品使用。")
            food_id = uuid4().hex
            _insert_food(conn, food_id, name, [], [])
        else:
            if not isinstance(food_id, str) or not (
                foods := _read_foods(conn, food_id)
            ):
                raise ValueError("找不到要编辑的菜品。")
            if foods[0]["name"] != name:
                renamed = _change(conn, "rename", foods[0]["name"], [name])
                if renamed["status"] != "ok":
                    raise ValueError(renamed["message"])
        conn.execute(
            "UPDATE foods SET tags=?, enabled=? WHERE id=?",
            (json.dumps(tags, ensure_ascii=False), enabled, food_id),
        )
        if recipe is not None:
            conn.execute(
                "INSERT OR REPLACE INTO food_recipes VALUES (?,?)",
                (food_id, recipe.strip() or NO_RECIPE),
            )
        return {
            "food": _page_food(_read_foods(conn, food_id)[0], recipe_for(conn, food_id))
        }


def _change(conn, operation, name, values):
    food_id = _lookup(conn, name)
    if operation != "add" and not food_id:
        return dict(status="error", message=f"菜单里找不到「{name}」。")

    created = False
    if operation in ("add", "tags"):
        tags = list(dict.fromkeys(_display(tag) for tag in values))
        if "" in tags:
            return dict(status="error", message="请填写有效的标签。")
        if operation == "tags":
            conn.execute(
                "UPDATE foods SET tags=? WHERE id=?",
                (json.dumps(tags, ensure_ascii=False), food_id),
            )
            message = "已更新标签"
        elif food_id:
            message = "菜单已有"
        else:
            food_id = uuid4().hex
            _insert_food(conn, food_id, name, [], tags)
            message = "已添加"
            created = True
    elif operation == "rename":
        if len(values) != 1 or not (new_name := _display(values[0])):
            return dict(status="error", message="请提供一个新菜名。")
        owner = _lookup(conn, new_name)
        if owner and owner != food_id:
            return dict(
                status="error",
                message=f"「{new_name}」已被其他菜品使用，请换一个名称。",
            )
        if owner:
            conn.execute(
                "UPDATE food_names SET name=? WHERE normalized=?",
                (new_name, normalize(new_name)),
            )
        else:
            conn.execute(
                "INSERT INTO food_names VALUES (?, ?, ?)",
                (normalize(new_name), new_name, food_id),
            )
        conn.execute("UPDATE foods SET name=? WHERE id=?", (new_name, food_id))
        message = "已改名为"
    else:
        if values:
            return dict(status="error", message="停用菜品只需提供菜名。")
        conn.execute("UPDATE foods SET enabled=0 WHERE id=?", (food_id,))
        message = "已停用"
    food = _read_foods(conn, food_id)[0]
    return dict(
        status="ok",
        message=f"{message}「{food['name']}」。",
        food=food,
        created=created,
    )


@contextmanager
def _catalog_transaction(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path, timeout=15)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        init_catalog(conn)
        yield conn


def manage_menu(db_path: Path, operation: str, name: str, values: list[str]) -> dict:
    if operation not in ("add", "tags", "rename", "disable"):
        return dict(status="error", message="未知菜单操作。")
    if not isinstance(name, str) or not (name := _display(name)):
        return dict(status="error", message="请提供菜名。")
    if not isinstance(values, list) or any(
        not isinstance(value, str) for value in values
    ):
        return dict(status="error", message="菜单参数需要使用文本。")
    with _catalog_transaction(db_path) as conn:
        return _change(conn, operation, name, values)
