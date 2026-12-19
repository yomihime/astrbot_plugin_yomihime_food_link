import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from food_link.catalog import food_image_path, send_images_enabled
from food_link.dashboard import PLUGIN_NAME, FoodDashboard, _dispatch
from food_link.service import FoodService


class DashboardTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(directory) / "food.db"
        self.service = FoodService(self.db)

    def save(self, **fields):
        return _dispatch(self.db, "save-food", fields)["food"]

    def test_editor_preserves_references_and_supports_reactivation(self):
        food = self.save(name="新菜", tags=["  食材：黄瓜 "], enabled=False)
        self.assertEqual(food["tags"], ["食材:黄瓜"])
        self.assertIsNone(food["image"])
        params = dict(candidates=["新菜"])
        self.assertEqual(
            self.service.run("u", "s", "1", "pick", **params)["status"], "error"
        )
        renamed = self.save(id=food["id"], name="黄瓜沙拉", tags=[], enabled=True)
        self.assertEqual(renamed["aliases"], ["新菜"])
        self.assertEqual(
            self.service.run("u", "s", "2", "pick", **params)["food"], "黄瓜沙拉"
        )
        with self.assertRaises(ValueError):
            self.save(id=food["id"], name="黄焖鸡", tags=["新标签"], enabled=False)
        saved = next(
            f for f in _dispatch(self.db, "read", {})["foods"] if f["id"] == food["id"]
        )
        self.assertEqual(saved, renamed)

    def test_setting_persists_across_restart_and_upgrades(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("DROP TABLE food_settings")  # pre-page plugin database
        FoodService(self.db)
        self.assertTrue(send_images_enabled(self.db))
        result = _dispatch(self.db, "settings", {"send_images": False})
        self.assertFalse(result["send_images"])
        FoodService(self.db)
        self.assertFalse(send_images_enabled(self.db))
        self.assertFalse(_dispatch(self.db, "read", {})["send_images"])
        _dispatch(self.db, "settings", {"send_images": True})
        self.assertTrue(send_images_enabled(self.db))

    def test_invalid_and_duplicate_writes(self):
        body = dict(name="夏季冷面", tags=["时令:夏季"], enabled=True)
        for fields in (
            {"id": None},
            {"id": 1},
            {"id": "not-found"},
            {"enabled": 1},
            {"tags": "菜系:韩式"},
            {"tags": [" "]},
            {"name": "  "},
            {"extra": "1"},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.save(**{**body, **fields})

        def create(_):
            try:
                self.save(**body)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(create, [1, 2])), 1)
        with self.assertRaises(ValueError):
            _dispatch(self.db, "settings", {"send_images": "false"})
        self.assertIsNone(food_image_path("../index"))

    def test_trigger_groups_persist_and_reject_ambiguous_or_invalid_changes(self):
        groups = dict(pick=["Dinner", "ＤＩＮＮＥＲ！"], reroll=[], image=[], recipe=[])
        saved = _dispatch(self.db, "settings", {"triggers": groups})["triggers"]
        self.assertEqual(saved["pick"], ["Dinner"])
        FoodService(self.db)
        for invalid in (["dinner?"], [None], [" /test"], ["?!"], "word"):
            with self.assertRaises(ValueError):
                _dispatch(
                    self.db, "settings", {"triggers": {**groups, "image": invalid}}
                )
        self.assertEqual(_dispatch(self.db, "read", {})["triggers"], saved)
        empty = {key: [] for key in groups}
        _dispatch(self.db, "settings", {"triggers": empty})
        FoodService(self.db)
        self.assertEqual(_dispatch(self.db, "read", {})["triggers"], empty)

    def test_trigger_upgrade_preserves_menu_preferences_and_image_setting(self):
        self.save(name="原有菜品", tags=["家常"], enabled=True)
        self.service.run("u", "s", "1", "feedback", food="原有菜品", rating="never")
        _dispatch(self.db, "settings", {"send_images": False})
        before = _dispatch(self.db, "read", {})
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("DROP TABLE food_triggers")
        service = FoodService(self.db)
        self.assertEqual(_dispatch(self.db, "read", {}), before)
        self.assertIn("今天吃什么", before["triggers"]["pick"])
        result = service.run("u", "s", "2", "pick", candidates=["原有菜品"])
        self.assertEqual(result["status"], "error")

    def test_recipe_updates_are_live_and_older_clients_preserve_content(self):
        fields = dict(name="测试菜", tags=[], enabled=True)
        dish = self.save(**fields)
        fields["id"] = dish["id"]
        self.assertEqual(dish["recipe"], "【暂无菜谱】")
        recipe = "第一步：洗菜。\n第二步：炒熟。"
        self.save(**fields, recipe=recipe)
        self.save(**{**fields, "name": "新菜名"})
        self.service = FoodService(self.db)
        result = self.service.run("u", "s", "same", "recipe", food="测试菜")
        self.assertEqual((result["food"], result["recipe"]), ("新菜名", recipe))
        self.save(**fields, recipe="  ")
        result = self.service.run("u", "s", "same", "recipe", food="测试菜")
        self.assertEqual(
            (result["has_recipe"], result["recipe"]), (False, "【暂无菜谱】")
        )

    def test_recipe_migration_for_existing_install_and_expired_context(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("DROP TABLE food_recipes")
        self.service = FoodService(self.db)
        menu = _dispatch(self.db, "read", {})["foods"]
        self.assertTrue(all(food["recipe"] != "【暂无菜谱】" for food in menu))
        self.service.run("u", "s", "1", "pick", candidates=["黄焖鸡"])
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE food_context SET expires=0")
        self.assertEqual(self.service.run("u", "s", "2", "recipe")["status"], "error")
        result = self.service.run("u", "s", "2", "recipe", food="黄焖鸡")
        self.assertTrue(result["has_recipe"])


class DashboardBridgeTests(unittest.IsolatedAsyncioTestCase):
    def test_host_without_plugin_pages_needs_no_web_routes(self):
        dashboard = FoodDashboard(SimpleNamespace(), None)
        with patch("food_link.dashboard.find_spec", return_value=None):
            dashboard.register()
        self.assertFalse(dashboard.routes)
        dashboard.close()

    async def test_only_authenticated_legacy_request_reads_or_changes_data(self):
        db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "food.db"
        FoodService(db)
        path = f"/{PLUGIN_NAME}/admin/settings"
        request = SimpleNamespace(
            method="POST",
            path="/api/v1/plugins/extensions" + path,
            headers={},
            username="host-user",
            content_type="application/json",
            json=AsyncMock(return_value={"send_images": False}),
        )
        context = SimpleNamespace(registered_web_apis=[])
        dashboard = FoodDashboard(context, db)

        def respond(data, status_code=200, headers=None):
            return status_code, data, headers

        handler = dashboard._handler(path, "settings", request, respond)
        dashboard.routes[path] = handler
        context.registered_web_apis.append((path, handler, ["POST"], ""))
        code, _, headers = await handler()
        self.assertEqual((code, headers["Location"]), (307, "/api/plug" + path))
        request.path = headers["Location"]
        self.assertEqual((await handler())[0], 403)
        request._request = SimpleNamespace(
            url=SimpleNamespace(scheme="https", netloc="host.local")
        )
        request.headers = {"origin": "https://another.local"}
        self.assertEqual((await handler())[0], 403)
        self.assertTrue(send_images_enabled(db))
        request.headers = {"origin": "https://host.local"}
        self.assertEqual((await handler())[0], 200)
        self.assertFalse(send_images_enabled(db))
        request.json.return_value = {"send_images": True}
        request.headers = {"authorization": "Bearer host-verified"}
        self.assertEqual((await handler())[0], 200)
        self.assertTrue(send_images_enabled(db))
        dashboard.close()
        self.assertEqual(context.registered_web_apis, [])
        self.assertEqual((await handler())[0], 403)
