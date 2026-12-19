"""Adapter checks using the installed AstrBot SDK and an isolated data directory."""

import importlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "requires the AstrBot SDK")
class AdapterTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = cls.enterClassContext(tempfile.TemporaryDirectory())
        cls.enterClassContext(patch.dict(os.environ, {"ASTRBOT_ROOT": cls.root}))
        repo = Path(__file__).resolve().parents[1]
        cls.enterClassContext(patch.object(sys, "path", [str(repo.parent), *sys.path]))
        cls.adapter = importlib.import_module(f"{repo.name}.main")

    async def asyncSetUp(self):
        from astrbot.core.provider.register import llm_tools
        from astrbot.core.star.context import Context

        ctx = Context.__new__(Context)
        ctx.registered_web_apis = []
        ctx.provider_manager = SimpleNamespace(llm_tools=llm_tools)
        self.plugin = self.adapter.YomihimeFoodLink(ctx)
        self.addAsyncCleanup(self.plugin.terminate)
        directory = self.enterContext(tempfile.TemporaryDirectory())
        with patch.object(
            self.adapter.StarTools, "get_data_dir", return_value=Path(directory)
        ):
            await self.plugin.initialize()

    def event(self, message="yfl", session="room", message_id=None):
        from astrbot.core.platform.astr_message_event import AstrMessageEvent
        from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
        from astrbot.core.platform.message_type import MessageType
        from astrbot.core.platform.platform_metadata import PlatformMetadata

        body = AstrBotMessage()
        body.type = MessageType.GROUP_MESSAGE
        body.sender = MessageMember("one")
        body.self_id = "bot"
        if message_id is not None:
            body.message_id = message_id
        return AstrMessageEvent(
            message, body, PlatformMetadata("test", "", "test-1"), session
        )

    async def tool(self, event, **params):
        return json.loads(await self.plugin.food_tool(event, **params))

    async def command(self, event):
        return [
            result.get_plain_text() async for result in self.plugin.food_command(event)
        ]

    async def test_tool_schema_and_parameter_contract(self):
        from astrbot.core.agent.tool import ToolSet
        from astrbot.core.provider.register import llm_tools

        from food_link.service import PARAMETERS

        tools = ToolSet()
        tools.add_tool(llm_tools.get_func("yfl_food"))
        (declaration,) = tools.openai_schema()
        function = declaration["function"]
        self.assertEqual(function["name"], "yfl_food")
        for action in PARAMETERS:
            self.assertIn(action, function["description"].split())
        schema = function["parameters"]
        self.assertEqual(schema["required"], ["action"])
        for key in (
            "candidates",
            "preferred_tags",
            "required_tags",
            "excluded_tags",
            "excluded_names",
        ):
            self.assertEqual(schema["properties"][key]["type"], "array")
            self.assertEqual(schema["properties"][key]["items"], {"type": "string"})
        for params in (
            {},
            {"action": "prefs", "user": "other"},
            {"action": "pick", "candidates": []},
        ):
            self.assertEqual(
                (await self.tool(self.event(), **params))["status"], "error"
            )

    async def test_missing_message_id_retries_only_same_event(self):
        event = self.event()
        params = dict(action="feedback", rating="like", food="测试菜")
        self.assertEqual((await self.tool(event, **params))["weight"], 4)
        self.assertEqual((await self.tool(event, **params))["weight"], 4)
        self.assertEqual((await self.tool(self.event(), **params))["weight"], 5)

    async def test_configured_phrases_preserve_persona_and_avoid_double_selection(self):
        from astrbot.api.message_components import Plain, Reply
        from astrbot.core.agent.tool import ToolSet
        from astrbot.core.provider.register import llm_tools

        groups = dict(
            pick=["帮我定餐"], reroll=["换一道"], recipe=["做法"], image=["照片"]
        )
        await self.plugin.dashboard.dispatch("settings", {"triggers": groups})
        tools = ToolSet()
        tools.add_tool(llm_tools.get_func("yfl_food"))
        event = self.event("quoted text")
        event.message_obj.message = [
            Reply(id="1", message_str="换一道"),
            Plain("帮我定餐？"),
        ]
        req = SimpleNamespace(
            prompt="帮我定餐？", system_prompt="原人格", func_tool=tools
        )
        await self.plugin.prepare_food_reply(event, req)
        initial = event.get_extra(self.adapter.FORCED_RESULT)
        self.assertIn(initial["food"], req.prompt)
        self.assertTrue(req.system_prompt.startswith("原人格"))
        self.assertIsNone(req.func_tool.get_tool("yfl_food"))
        self.assertIsNotNone(tools.get_tool("yfl_food"))
        self.assertEqual((await self.tool(event, action="pick")), initial)
        await self.plugin.prepare_food_reply(event, req)
        self.assertEqual(req.prompt.count("[美食连结]"), 1)
        self.assertEqual(
            Path(event.get_extra(self.adapter.PENDING_IMAGE)).stem, initial["food_id"]
        )
        for text in ["换一道", "做法", "照片"]:
            event = self.event(text)
            req = SimpleNamespace(prompt=text, system_prompt="", func_tool=None)
            await self.plugin.prepare_food_reply(event, req)
            result = event.get_extra(self.adapter.FORCED_RESULT)
            if text == "换一道":
                self.assertNotEqual(result["food"], initial["food"])
                selected = result["food_id"]
            if text == "做法":
                self.assertTrue(result["has_recipe"])
            self.assertEqual(
                Path(event.get_extra(self.adapter.PENDING_IMAGE)).stem, selected
            )

    async def test_nonmatching_context_and_disabled_triggers_leave_request_alone(self):
        groups = dict(pick=["点单"], reroll=["再来"], recipe=[], image=[])
        await self.plugin.dashboard.dispatch("settings", {"triggers": groups})
        await self.tool(self.event(), action="pick")
        for text in ("再来", "他问怎么点单", "/点单", "今天吃什么"):
            event = self.event(text, session="another")
            req = SimpleNamespace(prompt=text, system_prompt="persona", func_tool=None)
            await self.plugin.prepare_food_reply(event, req)
            self.assertEqual((req.prompt, req.system_prompt), (text, "persona"))
            self.assertIsNone(event.get_extra(self.adapter.PENDING_IMAGE))

    async def test_recipe_tool_attaches_its_own_image(self):
        event = self.event()
        result = await self.tool(event, action="recipe", food="麻婆豆腐")
        self.assertTrue(result["image_attached"])
        self.assertEqual(
            event.get_extra(self.adapter.PENDING_IMAGE).name, "mapo-tofu.webp"
        )

    async def test_forced_reply_without_tool_support_or_available_image(self):
        await self.command(self.event("yfl pick 自带小炒"))
        for text in ("这道菜怎么做", "看看配图"):
            event = self.event(text)
            req = SimpleNamespace(prompt=text, system_prompt="", func_tool=None)
            await self.plugin.prepare_food_reply(event, req)
            data = json.loads(req.prompt.split("[美食连结]\n")[1])["result"]
            self.assertFalse(data["image_attached"])
            self.assertIsNone(event.get_extra(self.adapter.PENDING_IMAGE))
            if text == "这道菜怎么做":
                self.assertFalse(data["has_recipe"])
            else:
                self.assertEqual(data["status"], "error")
                self.assertIn("暂无配图", data["message"])

    async def test_forced_image_switch_and_single_delivery(self):
        from astrbot.api.event import ResultContentType
        from astrbot.api.message_components import Image

        for enabled in (False, True):
            await self.plugin.dashboard.dispatch("settings", {"send_images": enabled})
            event = self.event("今天吃什么")
            req = SimpleNamespace(prompt="今天吃什么", system_prompt="", func_tool=None)
            await self.plugin.prepare_food_reply(event, req)
            selected = event.get_extra(self.adapter.FORCED_RESULT)
            reply = event.plain_result(selected["food"])
            event.set_result(
                reply.set_result_content_type(ResultContentType.LLM_RESULT)
            )
            await self.plugin.attach_food_image(event)
            await self.plugin.attach_food_image(event)
            images = [Path(c.path).stem for c in reply.chain if isinstance(c, Image)]
            self.assertEqual(images, [selected["food_id"]] if enabled else [])

    async def test_image_lookup_uses_current_menu_after_rename(self):
        event = self.event("yfl menu rename 麻婆豆腐 今日特餐")
        event.role = "admin"
        await self.command(event)
        for label in ("今日特餐", "麻婆豆腐"):
            event = self.event()
            result = await self.tool(event, action="image", food=label)
            self.assertEqual(result["food"], "今日特餐")
            self.assertEqual(
                Path(event.get_extra(self.adapter.PENDING_IMAGE)).name, "mapo-tofu.webp"
            )

    async def test_asked_for_named_picture_after_model_only_suggestion(self):
        event = self.event()
        image = await self.tool(event, action="image", food="咖哩饭")
        self.assertEqual(image["food"], "咖喱饭")
        self.assertEqual(
            Path(event.get_extra(self.adapter.PENDING_IMAGE)).name, "curry-rice.webp"
        )
        # Looking up an image must not invent a previous selection.
        self.assertEqual(
            (await self.tool(self.event(), action="reroll"))["status"], "error"
        )
        await self.tool(self.event(), action="pick", candidates=["番茄鸡蛋面"])
        await self.tool(self.event(), action="image", food="咖喱饭")
        self.assertEqual(
            (await self.tool(self.event(), action="image"))["food"], "番茄鸡蛋面"
        )
        with patch.object(self.adapter, "send_images_enabled", return_value=False):
            self.assertIn(
                "已关闭",
                (await self.tool(event, action="image", food="咖喱饭"))["message"],
            )
            self.assertIsNone(event.get_extra(self.adapter.PENDING_IMAGE))

    async def test_recipe_lookup_uses_last_pick_and_accepts_alias(self):
        await self.command(self.event("yfl pick 番茄蛋面"))
        current = await self.tool(self.event(), action="recipe")
        self.assertTrue(current["has_recipe"])
        self.assertEqual(current["food"], "番茄鸡蛋面")
        self.assertIn("番茄", current["recipe"])
        self.assertEqual(
            await self.command(self.event("yfl recipe 西红柿鸡蛋面")),
            [current["message"]],
        )
        self.assertEqual(
            (await self.tool(self.event(session="other"), action="recipe"))["status"],
            "error",
        )
        await self.command(self.event("yfl pick 自带小炒"))
        self.assertEqual(
            await self.command(self.event("yfl recipe")), ["自带小炒\n【暂无菜谱】"]
        )

    async def test_tag_feedback_shared_by_command_and_tool(self):
        from astrbot.core.provider.register import llm_tools

        self.assertEqual(
            llm_tools.get_func("yfl_food").parameters["properties"]["tag"]["type"],
            "string",
        )
        await self.command(self.event("yfl feedback never tag 菜系:川菜"))
        pick = dict(action="pick", candidates=["麻婆豆腐"])
        self.assertEqual((await self.tool(self.event(), **pick))["status"], "error")
        self.assertIn("菜系:川菜", (await self.command(self.event("yfl prefs")))[0])
        await self.tool(
            self.event(), action="feedback", rating="reset", tag="菜系:川菜"
        )
        self.assertEqual((await self.tool(self.event(), **pick))["status"], "ok")

    async def test_recommendation_images_follow_selected_dish_and_switch(self):
        from astrbot.api.event import ResultContentType
        from astrbot.api.message_components import Image

        event = self.event("yfl pick 麻婆豆腐")
        (reply,) = [r async for r in self.plugin.food_command(event)]
        self.assertIsInstance(reply.chain[-1], Image)
        self.assertEqual(Path(reply.chain[-1].path).name, "mapo-tofu.webp")
        self.assertTrue(Path(reply.chain[-1].path).is_file())

        event = self.event()
        await self.tool(event, action="pick", candidates=["麻婆豆腐"])
        reply = event.plain_result("今天吃麻婆豆腐。")
        event.set_result(reply.set_result_content_type(ResultContentType.LLM_RESULT))
        await self.plugin.attach_food_image(event)
        await self.plugin.attach_food_image(event)
        self.assertEqual(sum(isinstance(c, Image) for c in reply.chain), 1)

        event = self.event()
        await self.tool(event, action="pick", candidates=["麻婆豆腐"])
        event.set_result(
            event.chain_result([]).set_result_content_type(
                ResultContentType.STREAMING_FINISH
            )
        )
        with patch.object(event, "send", new_callable=AsyncMock) as send:
            await self.plugin.attach_food_image(event)
            await self.plugin.attach_food_image(event)
            send.assert_awaited_once()

        with patch.object(self.adapter, "send_images_enabled", return_value=False):
            (reply,) = [
                r
                async for r in self.plugin.food_command(self.event("yfl pick 麻婆豆腐"))
            ]
            self.assertEqual(len(reply.chain), 1)
        (reply,) = [
            r async for r in self.plugin.food_command(self.event("yfl pick 临时菜"))
        ]
        self.assertEqual(len(reply.chain), 1)

    async def test_platform_redelivery_and_session_scope(self):
        params = dict(action="feedback", rating="like", food="测试菜")
        for _ in range(2):
            self.assertEqual(
                (await self.tool(self.event(message_id="a"), **params))["weight"], 4
            )
        self.assertEqual(
            (await self.tool(self.event(session="other"), **params))["weight"], 5
        )
        other = self.event()
        other.platform_meta.id = "second-adapter"
        self.assertEqual((await self.tool(other, **params))["weight"], 4)

    async def test_menu_uses_host_admin_and_text_commands_work(self):
        event = self.event("yfl menu add 测试菜 菜系:测试")
        self.assertIn("管理员", (await self.command(event))[0])
        match = dict(action="pick", required_tags=["菜系:测试"])
        self.assertEqual((await self.tool(self.event(), **match))["status"], "error")
        event.role = "admin"
        self.assertIn("测试菜", (await self.command(event))[0])
        self.assertEqual((await self.tool(self.event(), **match))["status"], "ok")
        self.assertIn("测试菜", (await self.command(self.event("yfl pick 测试菜")))[0])
        self.assertIn("/yfl feedback", (await self.command(self.event("yfl help")))[0])
