"""Authenticated Dashboard API for the personal sticker album."""

from __future__ import annotations

import hashlib
import time

from astrbot.api import web as plugin_web

try:
    from .album_store import AlbumError, AlbumStore
except ImportError:
    from album_store import AlbumError, AlbumStore


PLUGIN_NAME = "astrbot_plugin_sticker_convert"


class AlbumWebMixin:
    album: AlbumStore

    def _register_album_web_api(self) -> None:
        register = getattr(getattr(self, "context", None), "register_web_api", None)
        if register is None:
            return
        routes = (
            ("album/session", self._web_album_session, ["GET"], "读取网页相册绑定状态"),
            ("album/bind/start", self._web_album_bind_start, ["POST"], "创建一次性相册绑定码"),
            ("album/unbind", self._web_album_unbind, ["POST"], "解除当前浏览器相册绑定"),
            ("album/items", self._web_album_items, ["GET"], "读取个人网页相册"),
            (
                "album/items/<item_id>/thumbnail",
                self._web_album_thumbnail,
                ["GET"],
                "读取个人相册缩略图",
            ),
            (
                "album/items/<item_id>/preview",
                self._web_album_preview,
                ["GET"],
                "读取个人相册预览",
            ),
            (
                "album/items/<item_id>/download",
                self._web_album_download,
                ["GET"],
                "下载个人相册原文件",
            ),
            (
                "album/items/<item_id>/delete",
                self._web_album_delete,
                ["POST"],
                "删除个人相册单项",
            ),
        )
        for endpoint, handler, methods, description in routes:
            register(f"/{PLUGIN_NAME}/{endpoint}", handler, methods, description)

    @staticmethod
    def _album_platform_label(platform: str) -> str:
        return {
            "aiocqhttp": "QQ",
            "qq_official": "QQ 官方",
            "qq_official_webhook": "QQ 官方",
            "telegram": "Telegram",
        }.get(platform, "已绑定平台")

    @staticmethod
    def _mask_account(value: str) -> str:
        value = str(value or "")
        if len(value) <= 4:
            return "*" * max(3, len(value))
        return f"{value[:2]}{'*' * min(8, len(value) - 4)}{value[-2:]}"

    def _album_request_identity(self) -> tuple[str, str]:
        username = str(getattr(plugin_web.request, "username", "") or "").strip()
        token = str(plugin_web.request.cookies.get("astrbot_dashboard_jwt", "") or "")
        if not token:
            authorization = str(
                plugin_web.request.headers.get("authorization", "") or ""
            ).strip()
            if authorization.lower().startswith("bearer "):
                token = authorization[7:].strip()
        if not username or not token:
            raise AlbumError("请先在 AstrBot Dashboard 登录并从扩展页面打开相册", 401)
        digest = hashlib.sha256(
            b"sticker-album-session\0"
            + username.encode("utf-8")
            + b"\0"
            + token.encode("utf-8")
        ).hexdigest()
        return username, digest

    def _album_require_binding(self) -> tuple[str, str, dict]:
        username, session_hash = self._album_request_identity()
        binding = self.album.binding_for_session(username, session_hash)
        if binding is None:
            raise AlbumError("当前浏览器尚未绑定聊天账号", 403)
        return username, session_hash, binding

    @staticmethod
    def _album_item_id(item_id: str) -> int:
        try:
            value = int(str(item_id))
        except (TypeError, ValueError) as exc:
            raise AlbumError("记录编号无效", 400) from exc
        if value <= 0:
            raise AlbumError("记录编号无效", 400)
        return value

    @staticmethod
    def _album_page_value(name: str, default: int, maximum: int) -> int:
        try:
            value = int(plugin_web.request.query.get(name, default))
        except (TypeError, ValueError):
            value = default
        return max(1, min(value, maximum))

    @staticmethod
    def _album_json_response(payload: dict):
        return plugin_web.json_response({"data": payload})

    @staticmethod
    def _album_error(exc: AlbumError):
        return plugin_web.error_response(exc.message, status_code=exc.status_code)

    async def _web_album_session(self):
        try:
            username, session_hash = self._album_request_identity()
            binding = self.album.binding_for_session(username, session_hash)
            if binding is None:
                return self._album_json_response({"bound": False})
            return self._album_json_response(
                {
                    "bound": True,
                    "platform": binding["platform"],
                    "platform_label": self._album_platform_label(binding["platform"]),
                    "account": self._mask_account(binding["uploader_id"]),
                    "bound_at": binding["bound_at"],
                }
            )
        except AlbumError as exc:
            return self._album_error(exc)

    async def _web_album_bind_start(self):
        try:
            username, session_hash = self._album_request_identity()
            challenge = self.album.create_challenge(username, session_hash)
            return self._album_json_response(
                {
                    **challenge,
                    "ttl": AlbumStore.BIND_CODE_TTL,
                    "command": f"/表情相册绑定 {challenge['code']}",
                }
            )
        except AlbumError as exc:
            return self._album_error(exc)

    async def _web_album_unbind(self):
        try:
            username, session_hash = self._album_request_identity()
            removed = self.album.unbind_session(username, session_hash)
            return self._album_json_response({"bound": False, "removed": removed})
        except AlbumError as exc:
            return self._album_error(exc)

    async def _web_album_items(self):
        try:
            _, _, binding = self._album_require_binding()
            kind = str(plugin_web.request.query.get("kind", "all") or "all")
            if kind not in {"all", "static", "animated"}:
                raise AlbumError("筛选类型无效", 400)
            query = str(plugin_web.request.query.get("q", "") or "")
            data = self.album.list_items(
                binding["platform"],
                binding["uploader_id"],
                page=self._album_page_value("page", 1, 1_000_000),
                page_size=self._album_page_value("page_size", 12, 24),
                query=query,
                kind=kind,
            )
            return self._album_json_response(data)
        except AlbumError as exc:
            return self._album_error(exc)

    async def _web_album_thumbnail(self, item_id: str):
        try:
            _, _, binding = self._album_require_binding()
            row = self.album.record_for_identity(
                self._album_item_id(item_id),
                binding["platform"],
                binding["uploader_id"],
            )
            return self._album_json_response(
                self.album.image_response(row, thumbnail=True)
            )
        except AlbumError as exc:
            return self._album_error(exc)

    async def _web_album_preview(self, item_id: str):
        try:
            _, _, binding = self._album_require_binding()
            row = self.album.record_for_identity(
                self._album_item_id(item_id),
                binding["platform"],
                binding["uploader_id"],
            )
            play = str(plugin_web.request.query.get("play", "0")).lower() in {
                "1",
                "true",
                "yes",
            }
            return self._album_json_response(
                self.album.image_response(row, play=play)
            )
        except AlbumError as exc:
            return self._album_error(exc)

    async def _web_album_download(self, item_id: str):
        try:
            _, _, binding = self._album_require_binding()
            row = self.album.record_for_identity(
                self._album_item_id(item_id),
                binding["platform"],
                binding["uploader_id"],
            )
            path, name, mime = self.album.download_info(row)
            return plugin_web.file_response(
                path, filename=name, content_type=mime
            )
        except AlbumError as exc:
            return self._album_error(exc)

    async def _web_album_delete(self, item_id: str):
        try:
            _, _, binding = self._album_require_binding()
            body = await plugin_web.request.json(default={})
            if not isinstance(body, dict) or body.get("confirmed") is not True:
                raise AlbumError("删除操作需要经过页面确认", 400)
            deleted = self.album.delete_item(
                self._album_item_id(item_id),
                binding["platform"],
                binding["uploader_id"],
            )
            return self._album_json_response(
                {**deleted, "deleted_at": time.time()}
            )
        except AlbumError as exc:
            return self._album_error(exc)
