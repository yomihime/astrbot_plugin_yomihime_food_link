"""AstrBot command and tool entry points for 如月怜的美食连结."""

import asyncio
import json
import re
import shlex
import sqlite3
from uuid import uuid4

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, ResultContentType, filter
from astrbot.api.message_components import Image
from astrbot.api.star import Star, StarTools

from .food_link.catalog import food_image_path, manage_menu, send_images_enabled
from .food_link.dashboard import FoodDashboard
from .food_link.service import FoodService


PENDING_IMAGE = "yfl_recommendation_image"


HELP = """如月怜的美食连结
/yfl　从菜单选一道
/yfl pick 咖喱饭、白菜水饺　在备选中挑一道
/yfl reroll　沿用本轮条件换一道
/yfl recipe 麻婆豆腐　查菜谱；省略菜名可查刚推荐的菜
/yfl image [菜名]　查看配图；省略菜名可看刚推荐的菜
/yfl feedback like 黄焖鸡　记录口味，可省略刚推荐的菜名
/yfl feedback dislike tag 菜系:川菜　降低带此标签的菜品权重
/yfl feedback never tag 食材:花生　跳过菜单中标有该食材的菜
反馈可用 like（喜欢）、dislike（不喜欢）、never（不吃）、reset（恢复）
/yfl prefs　查看我的口味
/yfl menu add 麻婆豆腐 菜系:川菜 食材:豆腐　管理员添加菜品
/yfl menu tags 麻婆豆腐 菜系:川菜　替换全部标签
/yfl menu rename 旧名 新名　改名
/yfl menu disable 菜名　停用"""


def _error(message):
    return {"status": "error", "message": message}


def _key(*parts):
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def _event_id(event):
    message_id = getattr(event.message_obj, "message_id", None)
    if message_id is not None and str(message_id).strip():
        return _key("platform", str(message_id))
    # 同一事件上的工具重试共用一个 ID，不合并内容相同的两条消息。
    key = "yfl_fallback_event_id"
    value = event.get_extra(key)
    if value is None:
        value = _key("event", uuid4().hex)
        event.set_extra(key, value)
    return value


class YomihimeFoodLink(Star):
    """根据个人口味从菜单或用户给出的候选中抽一道菜。"""

    async def initialize(self):
        directory = await asyncio.to_thread(
            StarTools.get_data_dir, "astrbot_plugin_yomihime_food_link"
        )
        self.db_path = directory / "food.sqlite3"
        self.service = await asyncio.to_thread(FoodService, self.db_path)

        # AstrBot 的 docstring 解析器生成 properties，但不标记必填参数。
        tool = self.context.get_llm_tool_manager().get_func("yfl_food")
        tool.parameters["required"] = ["action"]
        self.dashboard = FoodDashboard(self.context, self.db_path)
        self.dashboard.register()

    async def terminate(self):
        dashboard = getattr(self, "dashboard", None)
        if dashboard:
            dashboard.close()

    async def _run(self, event, action, params):
        sender = event.get_sender_id()
        platform = event.get_platform_id()
        session_id = event.get_session_id()
        if not sender or not platform or not session_id:
            return _error("无法识别发送者、平台或会话，请重新发送请求。")
        bot = event.get_self_id() or ""
        user = _key(platform, bot, sender)
        session = _key(platform, bot, event.get_message_type().value, session_id)
        # 禁止工具参数覆盖仅从宿主读取的身份。
        if params.keys() & {"self", "user", "session", "event_id"}:
            return _error("参数错误，请检查此操作允许的参数。")
        try:
            return await asyncio.to_thread(
                self.service.run, user, session, _event_id(event), action, **params
            )
        except (sqlite3.Error, OSError):
            logger.exception("无法访问美食连结数据库")
            return _error("暂时无法访问菜单和口味数据，请稍后重试。")

    async def _menu(self, event, argument):
        if not event.is_admin():
            return _error("只有 AstrBot 管理员可以维护公共菜单。")
        try:
            parts = shlex.split(argument)
        except ValueError:
            return _error("请检查菜名或标签两端的引号。")
        if len(parts) < 2:
            return _error(
                "请输入菜单操作和菜名，例如 /yfl menu add 麻婆豆腐 菜系:川菜。"
            )
        try:
            return await asyncio.to_thread(
                manage_menu, self.db_path, parts[0], parts[1], parts[2:]
            )
        except (sqlite3.Error, OSError):
            logger.exception("无法更新美食连结菜单")
            return _error("暂时无法更新菜单，请稍后重试。")

    @filter.command("yfl")
    async def food_command(self, event: AstrMessageEvent):
        """选菜、记录口味或维护菜单。输入 /yfl help 查看用法。"""
        parts = event.get_message_str().strip().split(maxsplit=2)
        action = parts[1] if len(parts) >= 2 else "pick"
        argument = parts[2] if len(parts) >= 3 else ""
        if action == "help" and not argument:
            yield event.plain_result(HELP)
            return
        if action == "menu":
            result = await self._menu(event, argument)
        elif action in ("recipe", "image"):
            result = await self._run(event, action, {"food": argument} if argument else {})
        elif action == "feedback":
            parts = argument.split(maxsplit=1)
            params = dict(zip(("rating", "food"), parts))
            target = params.get("food", "").split(maxsplit=1)
            if target and target[0] == "tag":
                params.pop("food")
                params["tag"] = target[1] if len(target) > 1 else ""
            result = await self._run(event, action, params)
        elif action == "pick":
            params = {"candidates": re.split("[、,，]", argument)} if argument else {}
            result = await self._run(event, action, params)
        elif action in ("prefs", "reroll") and not argument:
            result = await self._run(event, action, {})
        else:
            result = _error("命令或参数有误，请用 /yfl help 查看用法。")
        path = await self._reply_image(action, result)
        reply = event.plain_result(result["message"])
        if path:
            reply.chain.append(Image.fromFileSystem(path))
        yield reply

    async def _reply_image(self, action, result):
        if action not in ("pick", "reroll", "image") or result["status"] != "ok":
            return None
        path = food_image_path(result.get("food_id"))
        reason = "暂无配图"
        try:
            if path:
                if await asyncio.to_thread(send_images_enabled, self.db_path):
                    return path
                reason = "配图发送已关闭"
        except (sqlite3.Error, OSError):
            logger.warning("读取推荐配图设置失败，本次使用文字回复。", exc_info=True)
            reason = "暂时无法读取配图设置"
        if action == "image":
            result.update(_error(f"{result['food']}：{reason}。"))
        return None

    @filter.on_decorating_result()
    async def attach_food_image(self, event: AstrMessageEvent):
        path = event.get_extra(PENDING_IMAGE)
        result = event.get_result()
        if not path or result is None:
            return
        if result.is_llm_result() and result.chain:
            result.chain.append(Image.fromFileSystem(path))
        elif result.result_content_type == ResultContentType.STREAMING_FINISH:
            # The host has already delivered the text at this point.
            event.set_extra(PENDING_IMAGE, None)
            await event.send(event.image_result(str(path)))
            return
        else:
            return
        event.set_extra(PENDING_IMAGE, None)

    @filter.llm_tool(name="yfl_food")
    async def food_tool(self, event: AstrMessageEvent, /, action=None, **params) -> str:
        """美食推荐与查询：替用户选一道菜、换一道菜、查看做法或配图，以及记录和查看个人口味。可结合当前消息、引用和上文识别用户想做什么、指的是哪道菜。

        pick 按个人口味和本轮条件，从公共菜单或用户给出的候选中选一道，返回选中的菜名。
        reroll 为当前用户在本会话里换一道，沿用上一轮的候选和筛选条件，跳过本轮已推荐的菜。
        recipe 返回菜单保存的做法，供你用当前人格组织回复。has_recipe 为 false 表示暂无菜谱。
        image 查找已有菜品配图，由插件随回复发送。查询菜谱或图片时，可传入提到或引用的菜名、别名，也可省略以查询最近推荐。
        feedback 记录或重置用户对菜品、菜系、品类等标签的长期偏好；仅限本餐的要求通过选菜参数表达。
        prefs 返回用户已记录的菜品和标签偏好。

        Args:
            action(string): 必填。pick 选一道，reroll 沿用条件换一道，image 查看菜品配图，recipe 查询菜谱，feedback 记录口味，prefs 查看我的口味。
            candidates(array[string]): 仅 pick。用户给出的原始菜名数组；未指定候选时省略。
            required_tags(array[string]): pick 或 reroll。菜品必须满足的全部菜单标签。
            preferred_tags(array[string]): pick 或 reroll。希望优先命中的标签。
            excluded_tags(array[string]): pick 或 reroll。本轮排除任一匹配标签的菜。
            excluded_names(array[string]): pick 或 reroll。本轮排除的菜名。
            rating(string): feedback 必填。like 喜欢，dislike 不喜欢，never 完全不吃，reset 恢复默认。
            food(string): image、recipe 或 feedback 使用，接受菜名或别名。与 tag 互斥，指刚推荐的菜时两者都省略。
            tag(string): 仅 feedback。目标菜单标签，可指定菜系、品类、食材、餐次或自定义标签。临时排除用 excluded_tags。
        """
        result = await self._run(event, action, params)
        if action in ("pick", "reroll", "image"):
            path = await self._reply_image(action, result)
            event.set_extra(PENDING_IMAGE, path)
            if action == "image" and path:
                result["message"] = f"已准备{result['food']}的配图，将随本轮回复发送。"
        return json.dumps(result, ensure_ascii=False)
