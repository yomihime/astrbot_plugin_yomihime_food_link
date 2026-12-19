import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from food_link import catalog


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "food.db"

    def change(self, op, name, *values):
        return catalog.manage_menu(self.db, op, name, list(values))

    def test_packaged_names_and_ids_are_unique(self):
        path = Path(catalog.__file__).with_name("menu.json")
        foods = json.loads(path.read_text(encoding="utf-8"))
        ids = [f["id"] for f in foods]
        names = [
            catalog.normalize(n) for f in foods for n in [f["name"], *f["aliases"]]
        ]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertEqual(len(set(names)), len(names))
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("BEGIN")
            catalog.init_catalog(conn)
            catalog.init_catalog(conn)
            self.assertEqual(set(ids), {f["id"] for f in catalog.list_foods(conn)})
            conn.rollback()
            self.assertFalse(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='foods'"
                ).fetchone()
            )

    def test_alias_rename_and_disable(self):
        original = self.change("add", "黄焖鸡")
        self.assertFalse(original["created"])
        self.assertEqual(original["food"]["name"], "黄焖鸡米饭")
        self.assertEqual(self.change("rename", "黄焖鸡", "番茄蛋面")["status"], "error")
        renamed = self.change("rename", "黄焖鸡", "黄焖鸡套餐")["food"]
        self.assertEqual(original["food"]["id"], renamed["id"])
        self.assertIn("黄焖鸡米饭", renamed["aliases"])
        disabled = self.change("disable", "黄焖鸡米饭")["food"]
        self.assertFalse(disabled["enabled"])
        self.assertFalse(self.change("add", "黄焖鸡套餐")["food"]["enabled"])

    def test_concurrent_add_and_tag_replacement(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda _: self.change("add", " Ａ  套餐 ", "餐次：午餐"), range(4)
                )
            )
        self.assertEqual(sum(r["created"] for r in results), 1)
        self.assertEqual(len({r["food"]["id"] for r in results}), 1)
        self.assertEqual(results[0]["food"]["tags"], ["餐次:午餐"])
        self.assertEqual(
            self.change("tags", "a 套餐", "饮食:素食")["food"]["tags"], ["饮食:素食"]
        )
        self.assertEqual(self.change("tags", "a 套餐")["food"]["tags"], [])

    def test_seed_upgrade_preserves_local_state(self):
        custom = self.change("add", "小厨房特餐")["food"]
        original = self.change("rename", "黄焖鸡", "鸡肉套餐")["food"]
        self.change("tags", "鸡肉套餐", "本店:招牌")
        self.change("disable", "鸡肉套餐")
        _, packaged = catalog._seed_menu()
        additions = [
            dict(id="new1", name="小厨房特餐", aliases=[], tags=[]),
            dict(id="new2", name="新粥", aliases=[], tags=["品类:粥"]),
        ]
        upgraded = [
            dict(f, aliases=[*f["aliases"], "焖鸡饭"])
            if f["id"] == original["id"]
            else f
            for f in packaged
        ]
        with patch.object(
            catalog, "_seed_menu", return_value=("next", upgraded + additions)
        ):
            self.assertEqual(
                self.change("add", "小厨房特餐")["food"]["id"], custom["id"]
            )
            self.assertEqual(self.change("add", "新粥")["food"]["id"], "new2")
            restored = self.change("add", "焖鸡饭")["food"]
        self.assertEqual(restored["name"], "鸡肉套餐")
        self.assertEqual(restored["tags"], ["本店:招牌"])
        self.assertFalse(restored["enabled"])

    def test_existing_categories_upgrade_only_untouched_tags_once(self):
        _, seeds = catalog._seed_menu()
        legacy = [
            dict(item, tags=catalog._ORIGINAL_TAGS[item["id"]])
            for item in seeds
            if item["id"] in catalog._ORIGINAL_TAGS
        ]
        with closing(sqlite3.connect(self.db)) as conn, conn:
            with patch.object(catalog, "_seed_menu", return_value=("old", legacy)):
                catalog.init_catalog(conn)
            conn.execute("PRAGMA user_version=0")
            conn.execute("UPDATE foods SET tags='[]' WHERE id='mapo-tofu'")
            catalog.init_catalog(conn)
            dishes = {f["id"]: f for f in catalog.list_foods(conn)}
            self.assertIn("品类:炒菜", dishes["gongbao-chicken"]["tags"])
            self.assertEqual(dishes["mapo-tofu"]["tags"], [])
            conn.execute(
                "UPDATE foods SET tags=? WHERE id='gongbao-chicken'",
                (
                    json.dumps(
                        next(f["tags"] for f in legacy if f["id"] == "gongbao-chicken"),
                        ensure_ascii=False,
                    ),
                ),
            )
            with patch.object(catalog, "_seed_menu", return_value=("later", seeds)):
                catalog.init_catalog(conn)
            restored = next(
                f for f in catalog.list_foods(conn) if f["id"] == "gongbao-chicken"
            )
            self.assertNotIn("品类:炒菜", restored["tags"])
