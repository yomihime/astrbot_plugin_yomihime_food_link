"""AstrBot Plugin Pages bridge for the shared food catalog."""

import asyncio
import logging
import sqlite3
from importlib.util import find_spec
from types import SimpleNamespace

from .catalog import dashboard_state, save_food, update_settings
from .triggers import load_index, save_triggers

PLUGIN_NAME = "astrbot_plugin_yomihime_food_link"
_OPERATIONS = ("read", "save-food", "settings")
_LOG = logging.getLogger(__name__)


def _quart_web_api():
    from quart import g, request
    from werkzeug.local import LocalProxy

    def current_request():
        return SimpleNamespace(
            method=request.method,
            path=request.path,
            headers=request.headers,
            username=getattr(g, "username", None),
            content_type=request.content_type,
            json=request.get_json,
            origin=request.host_url.rstrip("/"),
        )

    def respond(data, status_code=200, headers=None):
        return data, status_code, headers or {}

    return LocalProxy(current_request), respond


def _dashboard_session(request):
    if not request.username:
        return False
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer ") and auth[7:].strip():
        return True
    # The host also authenticates its HTTP-only dashboard cookie. Require the
    # browser's same-origin POST proof before accepting ambient credentials.
    origin = request.headers.get("origin", "")
    if not origin:
        return False
    expected = getattr(request, "origin", None)
    if expected is None:
        url = request._request.url
        expected = f"{url.scheme}://{url.netloc}"
    return origin.lower() == expected.lower()


def _dispatch(db_path, operation, body):
    if not isinstance(body, dict):
        raise ValueError("请求内容应为 JSON 对象。")
    if operation == "read" and not body:
        return dashboard_state(db_path)
    if operation == "settings" and body.keys() == {"send_images"}:
        return update_settings(db_path, body["send_images"])
    if operation == "settings" and body.keys() == {"triggers"}:
        return save_triggers(db_path, body["triggers"])
    if operation == "save-food":
        fields = {"name", "tags", "enabled"}
        if (
            fields <= body.keys() <= fields | {"id", "recipe"}
            and ("id" not in body or isinstance(body["id"], str))
            and ("recipe" not in body or isinstance(body["recipe"], str))
        ):
            return save_food(
                db_path,
                body["name"],
                body["tags"],
                body["enabled"],
                body.get("id"),
                body.get("recipe"),
            )
    raise ValueError("请求参数有误。")


class FoodDashboard:
    def __init__(self, context, db_path):
        self.context = context
        self.db_path = db_path
        self.routes = {}
        self.trigger_index = {}
        self._settings_lock = asyncio.Lock()

    async def reload_triggers(self):
        self.trigger_index = await asyncio.to_thread(load_index, self.db_path)

    async def dispatch(self, operation, body):
        if operation != "settings":
            return await asyncio.to_thread(_dispatch, self.db_path, operation, body)
        async with self._settings_lock:
            result = await asyncio.to_thread(_dispatch, self.db_path, operation, body)
            if "triggers" in result:
                await self.reload_triggers()
            return result

    def register(self):
        if self.routes:
            return
        if find_spec("astrbot.api.web") is not None:
            from astrbot.api.web import json_response, request
        elif find_spec("astrbot.dashboard.plugin_page_auth") is not None:
            request, json_response = _quart_web_api()
        else:
            # Hosts predating Plugin Pages still support the command and LLM tool.
            return
        try:
            for operation in _OPERATIONS:
                path = f"/{PLUGIN_NAME}/admin/{operation}"
                handler = self._handler(path, operation, request, json_response)
                self.routes[path] = handler
                self.context.register_web_api(path, handler, ["POST"], "美食连结管理")
        except Exception:
            self.close()
            raise

    def close(self):
        if not self.routes:
            return
        registered = self.context.registered_web_apis
        registered[:] = [
            entry for entry in registered if self.routes.get(entry[0]) is not entry[1]
        ]
        self.routes.clear()

    def _handler(self, path, operation, request, respond):
        legacy_path = "/api/plug" + path

        async def handler():
            def error(message, code):
                return respond(
                    {"status": "error", "message": message},
                    status_code=code,
                    headers={"Cache-Control": "no-store"},
                )

            if self.routes.get(path) is not handler or request.method != "POST":
                return error("管理接口已关闭。", 403)
            # The SDK uses v1, which accepts scoped API keys as well as dashboard
            # sessions. The legacy plug route verifies the dashboard JWT and rejects
            # plugin page asset tokens. Preserve the POST body across that boundary.
            if request.path == "/api/v1/plugins/extensions" + path:
                return respond(
                    {},
                    status_code=307,
                    headers={
                        "Location": legacy_path,
                        "Cache-Control": "no-store",
                    },
                )
            if request.path != legacy_path or not _dashboard_session(request):
                return error("请在 AstrBot 管理面板中打开页面。", 403)
            media_type = (request.content_type or "").partition(";")[0].strip().lower()
            if media_type != "application/json":
                return error("请发送 JSON 格式的请求。", 415)
            try:
                body = await request.json()
                if self.routes.get(path) is not handler:
                    return error("管理接口已关闭。", 403)
                data = await self.dispatch(operation, body)
            except ValueError as exc:
                return error(str(exc), 400)
            except (sqlite3.Error, OSError):
                _LOG.exception("无法读写美食连结菜单")
                return error("暂时无法访问公共菜单，请稍后重试。", 503)
            return respond(
                {"status": "ok", "data": data}, headers={"Cache-Control": "no-store"}
            )

        return handler
