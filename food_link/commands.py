"""Parse the /yfl command family and enforce menu administration permissions."""

import asyncio
import re
import shlex
import sqlite3

from astrbot.api import logger

from .catalog import manage_menu
from .service import error_result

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


async def _menu(db_path, event, argument):
    if not event.is_admin():
        return error_result("只有 AstrBot 管理员可以维护公共菜单。")
    try:
        parts = shlex.split(argument)
    except ValueError:
        return error_result("请检查菜名或标签两端的引号。")
    if len(parts) < 2:
        return error_result(
            "请输入菜单操作和菜名，例如 /yfl menu add 麻婆豆腐 菜系:川菜。"
        )
    try:
        return await asyncio.to_thread(
            manage_menu, db_path, parts[0], parts[1], parts[2:]
        )
    except (sqlite3.Error, OSError):
        logger.exception("无法更新美食连结菜单")
        return error_result("暂时无法更新菜单，请稍后重试。")


async def execute_command(event, db_path, run):
    parts = event.get_message_str().strip().split(maxsplit=2)
    action = parts[1] if len(parts) >= 2 else "pick"
    argument = parts[2] if len(parts) >= 3 else ""
    if action == "help" and not argument:
        return action, {"message": HELP}
    if action == "menu":
        result = await _menu(db_path, event, argument)
    elif action in ("recipe", "image"):
        result = await run(event, action, {"food": argument} if argument else {})
    elif action == "feedback":
        parts = argument.split(maxsplit=1)
        params = dict(zip(("rating", "food"), parts))
        target = params.get("food", "").split(maxsplit=1)
        if target and target[0] == "tag":
            params.pop("food")
            params["tag"] = target[1] if len(target) > 1 else ""
        result = await run(event, action, params)
    elif action == "pick":
        params = {"candidates": re.split("[、,，]", argument)} if argument else {}
        result = await run(event, action, params)
    elif action in ("prefs", "reroll") and not argument:
        result = await run(event, action, {})
    else:
        result = error_result("命令或参数有误，请用 /yfl help 查看用法。")
    return action, result
