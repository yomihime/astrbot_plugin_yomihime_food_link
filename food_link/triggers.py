"""Editable whole-message shortcuts, separate from natural-language tool selection."""

import json
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path

ACTIONS = ("pick", "reroll", "recipe", "image")


def phrase_key(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(text.split()).strip("?!.,。")


def validate_triggers(groups: dict) -> dict[str, list[str]]:
    if not isinstance(groups, dict) or set(groups) != set(ACTIONS):
        raise ValueError("请提交选菜、换菜、菜谱和配图四组触发词。")
    result = {action: [] for action in ACTIONS}
    owners = {}
    for action, phrases in groups.items():
        if not isinstance(phrases, list):
            raise ValueError("每组触发词需要使用文本列表。")
        for phrase in phrases:
            if (
                not isinstance(phrase, str)
                or len(phrase) > 128
                or len(phrase.splitlines()) != 1
            ):
                raise ValueError("每行填写一个触发词，最长 128 个字符。")
            key = phrase_key(phrase)
            if not key or key.startswith("/"):
                raise ValueError("触发词不能为空、只有标点或以 / 开头。")
            if key in owners:
                if owners[key] != action:
                    raise ValueError(f"「{phrase}」同时属于多个操作，请只保留一处。")
                continue
            owners[key] = action
            result[action].append(phrase.strip())
    return result


def read_triggers(conn: sqlite3.Connection) -> dict[str, list[str]]:
    row = conn.execute("SELECT content FROM food_triggers WHERE id=1").fetchone()
    raw = (
        row[0]
        if row
        else Path(__file__).with_name("default_triggers.json").read_text("utf-8")
    )
    return validate_triggers(json.loads(raw))


def load_index(db_path: Path) -> dict[str, str]:
    with closing(sqlite3.connect(db_path)) as conn:
        groups = read_triggers(conn)
    return {
        phrase_key(phrase): action
        for action, phrases in groups.items()
        for phrase in phrases
    }


def save_triggers(db_path: Path, groups: dict) -> dict:
    groups = validate_triggers(groups)
    with closing(sqlite3.connect(db_path, timeout=15)) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO food_triggers(id, content) VALUES (1, ?)",
            (json.dumps(groups, ensure_ascii=False),),
        )
    return {"triggers": groups}
