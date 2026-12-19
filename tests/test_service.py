import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from food_link.service import CONTEXT_SECONDS, FoodService


class ServiceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "food.sqlite3"
        self.service = FoodService(self.path)
        self.menu = [
            dict(
                id="a", name="甲饭", aliases=["甲"], tags=["午餐", "川菜"], enabled=True
            ),
            dict(id="b", name="乙饭", aliases=[], tags=["午餐"], enabled=True),
            dict(id="d", name="停用饭", aliases=[], tags=["午餐"], enabled=False),
        ]
        menu = patch("food_link.service.list_foods", return_value=self.menu)
        menu.start()
        self.addCleanup(menu.stop)

    def act(self, action, *, user="小怜", session="群", event="", **params):
        return self.service.run(user, session, event, action, **params)

    def test_weight_boundaries_aliases_and_single(self):
        self.act("feedback", rating="like", food="甲")
        for draw, expected in [(0, "甲饭"), (3, "甲饭"), (4, "乙饭"), (6, "乙饭")]:
            with patch("food_link.service.random.randrange", return_value=draw) as rand:
                result = self.act("pick", candidates=["甲", "乙饭", "甲饭", "停用饭"])
                self.assertEqual(result["food"], expected)
                rand.assert_called_once_with(7)
        with patch("food_link.service.random.randrange") as rand:
            result = self.act("pick", candidates=[" Ａ饼 ", "a饼"])
            self.assertEqual(result["ref"], "name:a饼")
            rand.assert_not_called()

    def test_filtering(self):
        self.assertEqual(self.act("pick", candidates=[])["status"], "error")
        self.assertEqual(self.act("pick", required_tags=["晚餐"])["status"], "error")
        self.assertEqual(
            self.act("pick", preferred_tags=["午餐", "川菜"])["food"], "甲饭"
        )
        self.assertEqual(
            self.act(
                "pick",
                required_tags=["午餐"],
                excluded_tags=["川菜"],
                preferred_tags=["未知"],
            )["food"],
            "乙饭",
        )
        self.assertEqual(
            self.act("pick", candidates=["未知"], required_tags=["午餐"])["status"],
            "error",
        )
        self.assertEqual(
            self.act("pick", candidates=["甲饭"], excluded_names=["甲"])["status"],
            "error",
        )

    def test_recent_lookup_scope_expiry_and_recipe_image_identity(self):
        with patch("food_link.service.time.time", return_value=10):
            self.assertFalse(self.service.has_recent("小怜", "群"))
            self.act("pick", candidates=["甲"])
            self.assertTrue(self.service.has_recent("小怜", "群"))
            self.assertFalse(self.service.has_recent("小怜", "私聊"))
            self.assertFalse(self.service.has_recent("旁人", "群"))
        with patch("food_link.service.time.time", return_value=9 + CONTEXT_SECONDS):
            self.assertTrue(self.service.has_recent("小怜", "群"))
            self.assertEqual(self.act("recipe")["food_id"], "a")
            self.assertEqual(self.act("recipe", food="乙饭")["food_id"], "b")
            self.assertEqual(self.act("image")["food_id"], "a")
        with patch("food_link.service.time.time", return_value=10 + CONTEXT_SECONDS):
            self.assertFalse(self.service.has_recent("小怜", "群"))
            self.assertEqual(self.act("recipe")["status"], "error")
        self.act("pick", candidates=["菜单外"])
        self.assertIsNone(self.act("recipe")["food_id"])

    def test_reroll_scope_and_expiration(self):
        with patch("food_link.service.time.time", return_value=10):
            self.act("pick", candidates=["甲", "乙饭", "丙"], preferred_tags=["川菜"])
            self.assertEqual(self.act("reroll", excluded_names=["乙饭"])["food"], "丙")
            self.assertEqual(self.act("reroll")["status"], "error")
            self.act("pick", user="同学", candidates=["乙饭"])
            self.assertEqual(self.act("feedback", rating="never")["food"], "丙")
            self.assertEqual(
                self.act("feedback", user="同学", rating="never")["food"], "乙饭"
            )
            self.assertEqual(
                self.act("feedback", session="私聊", rating="like")["status"], "error"
            )
        with patch("food_link.service.time.time", return_value=10 + CONTEXT_SECONDS):
            self.assertEqual(self.act("reroll")["status"], "error")
            self.assertEqual(self.act("feedback", rating="like")["status"], "error")
        self.service = FoodService(self.path)
        self.assertIn(
            "不吃", self.act("pick", candidates=["丙"], session="私聊")["message"]
        )

    def test_feedback_caps_reset_and_name_merge(self):
        for _ in range(8):
            high = self.act("feedback", rating="like", food="新饭")
            low = self.act("feedback", rating="dislike", food="甲")
        self.assertEqual((high["weight"], low["weight"]), (6, 1))
        self.act("feedback", rating="never", food="别称")
        self.menu.append(
            dict(id="new", name="新饭", aliases=["别称"], tags=[], enabled=True)
        )
        items = self.act("prefs")["preferences"]
        self.assertIn({"food": "新饭", "weight": 0}, items)
        self.assertEqual(len(items), 2)
        self.assertEqual(
            self.act("feedback", rating="like", food="新饭")["status"], "error"
        )
        self.act("feedback", rating="reset", food="别称")
        self.assertEqual(self.act("pick", candidates=["别称"])["ref"], "id:new")

    def test_concurrent_retries_replay_original_result(self):
        def feedback(_):
            return self.act("feedback", event="same", rating="like", food="甲")

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(feedback, range(12)))
        self.assertTrue(all(r["weight"] == 4 for r in results))
        selected = self.act("pick", candidates=["甲"], event="first")
        self.act("feedback", rating="like", event="implicit")
        self.act("pick", candidates=["乙饭"])
        self.assertEqual(self.act("pick", event="first", candidates=["甲"]), selected)
        self.assertEqual(
            self.act("feedback", rating="like", event="implicit")["food"], "甲饭"
        )
        self.assertEqual(
            self.act("feedback", rating="like", food="乙饭", event="same")["food"],
            "乙饭",
        )

    def test_selection_targets_in_one_event(self):
        self.assertEqual(self.act("pick", event="e", candidates=[])["status"], "error")
        self.assertEqual(self.act("pick", event="e")["source"], "menu")
        self.assertEqual(self.act("pick", event="e", candidates=["甲"])["food"], "甲饭")
        self.assertEqual(
            self.act("pick", event="e", candidates=["乙饭"])["food"], "乙饭"
        )
        with patch("food_link.service.random.randrange", return_value=0):
            first = self.act("pick", event="e", candidates=["甲", "乙饭"])
        with patch("food_link.service.random.randrange", side_effect=AssertionError):
            replay = self.act("pick", event="e", candidates=["乙饭", " 甲饭 ", "甲"])
            self.assertEqual(first, replay)
        self.assertEqual(
            self.act("reroll", event="e", excluded_tags=["午餐"])["status"], "error"
        )
        rerolled = self.act("reroll", event="e", required_tags=["午餐"])
        self.assertEqual(rerolled["food"], "乙饭")
        self.assertEqual(
            self.act("reroll", event="e", required_tags=[" 午餐 ", "午餐"]), rerolled
        )

    def test_feedback_failure_does_not_prevent_corrected_retry(self):
        self.assertEqual(
            self.act("feedback", event="e", rating="like")["status"], "error"
        )
        self.act("pick", candidates=["甲"])
        self.assertEqual(self.act("feedback", event="e", rating="like")["weight"], 4)
        self.act("feedback", rating="never", food="乙饭")
        self.assertEqual(
            self.act("feedback", event="e", rating="like", food="乙饭")["status"],
            "error",
        )
        self.act("feedback", rating="reset", food="乙饭")
        self.assertEqual(
            self.act("feedback", event="e", rating="like", food="乙饭")["weight"], 4
        )

    def test_event_replay_after_catalog_promotion(self):
        initial = self.act("feedback", event="before", rating="like", food="自带菜")
        self.menu.append(
            dict(id="new", name="正式菜", aliases=["自带菜"], tags=[], enabled=True)
        )
        replay = self.act("feedback", event="before", rating="like", food="正式菜")
        self.assertEqual(initial, replay)
        self.assertEqual(
            self.act("prefs")["preferences"], [{"food": "正式菜", "weight": 4}]
        )

    def test_tag_identity_and_event_replay(self):
        self.menu[0]["tags"] = ["菜系:川菜"]
        likes = [
            self.act("feedback", tag=v, rating="like", event="one")
            for v in ("川菜", "菜系：川菜")
        ]
        self.assertEqual(likes[0], likes[1])
        self.assertEqual(likes[0]["tag"], "菜系:川菜")
        food = self.act("feedback", food="川菜", rating="like", event="one")
        self.assertEqual(food["food"], "川菜")
        prefs = self.act("prefs", session="私聊")
        self.assertEqual(prefs["tag_preferences"], [{"tag": "菜系:川菜", "weight": 4}])
        self.assertEqual(prefs["preferences"], [{"food": "川菜", "weight": 4}])
        self.assertEqual(self.act("prefs", user="旁人")["tag_preferences"], [])
        self.menu[1]["tags"] = ["口味:川菜"]
        ambiguity = self.act("feedback", tag="川菜", rating="dislike")
        self.assertEqual(ambiguity["status"], "error")
        for choice in ("口味:川菜", "菜系:川菜"):
            self.assertIn(choice, ambiguity["message"])
        for args in ({"tag": "没这个"}, {"tag": "川菜", "food": "甲"}, {"tag": []}):
            self.assertEqual(
                self.act("feedback", rating="never", **args)["status"], "error"
            )
        self.menu[0]["tags"] = []
        self.menu[1]["tags"] = []
        self.service = FoodService(self.path)
        reset = self.act("feedback", tag="川菜", rating="reset", event="retire")
        self.assertEqual(reset["weight"], 3)
        self.assertEqual(
            self.act("feedback", tag="菜系:川菜", rating="reset", event="retire"), reset
        )
        self.assertEqual(self.act("prefs")["tag_preferences"], [])

    def test_tag_veto_on_menu_explicit_and_reroll(self):
        self.act("pick", preferred_tags=["川菜"])
        self.act("feedback", tag="午餐", rating="never")
        for args in ({}, {"candidates": ["乙饭"]}):
            self.assertEqual(self.act("pick", **args)["status"], "error")
        self.assertEqual(self.act("reroll")["status"], "error")
        self.assertEqual(
            self.act("pick", candidates=["乙饭", "自带饭"])["food"], "自带饭"
        )
        self.assertEqual(
            self.act("feedback", tag="午餐", rating="like")["status"], "error"
        )
        self.act("feedback", tag="午餐", rating="reset")
        self.act("feedback", food="乙饭", rating="never")
        self.act("feedback", tag="午餐", rating="like")
        self.assertEqual(self.act("pick", candidates=["乙饭"])["status"], "error")

    def test_tag_offsets_sum_and_clamp_after_food_weight(self):
        self.menu[0]["tags"] = ["甲类", "午餐", "甲类"]
        self.menu[1]["tags"] = []

        def check_weights(first_weight):
            with patch(
                "food_link.service.random.randrange", return_value=first_weight
            ) as rand:
                self.assertEqual(self.act("pick")["food"], "乙饭")
                rand.assert_called_once_with(first_weight + 3)

        self.act("feedback", food="甲饭", rating="dislike")
        self.act("feedback", tag="甲类", rating="like")
        self.act("feedback", tag="午餐", rating="like")
        check_weights(4)
        for _ in range(3):
            self.act("feedback", tag="甲类", rating="like")
            self.act("feedback", tag="午餐", rating="like")
        check_weights(6)
        for _ in range(6):
            self.act("feedback", tag="甲类", rating="dislike")
            self.act("feedback", tag="午餐", rating="dislike")
        check_weights(1)

    def test_invalid_arguments_preserve_state(self):
        for action, params in [
            ("feedback", {"rating": []}),
            ("pick", {"candidates": "甲"}),
            ("prefs", {"food": "甲"}),
            ("reroll", {"candidates": []}),
            ("feedback", {}),
            ("bogus", {}),
        ]:
            self.assertEqual(
                self.act(action, event="test", **params)["status"], "error"
            )
        self.assertEqual(self.act("prefs", event="test")["preferences"], [])
