import importlib.util
import json
import re
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from album_store import AlbumStore  # noqa: E402


def load_web_module():
    spec = importlib.util.spec_from_file_location(
        "sticker_album_web_under_test", ROOT / "album_web.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def png_bytes(color):
    output = BytesIO()
    Image.new("RGBA", (24, 18), (*color, 255)).save(output, format="PNG")
    return output.getvalue()


class FakeRequest:
    def __init__(self, username="dashboard-user", token="session-a", query=None, body=None):
        self.username = username
        self.cookies = {"astrbot_dashboard_jwt": token} if token else {}
        self.headers = {}
        self.query = self._multi(query or {})
        self.body = body if body is not None else {}

    @staticmethod
    def _multi(values):
        from astrbot.api.web import PluginMultiDict

        return PluginMultiDict([(key, str(value)) for key, value in values.items()])

    async def json(self, default=None):
        return self.body if self.body is not None else default


class WebRouteTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.web_module = load_web_module()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.temp.name)
        self.store = AlbumStore(self.root, self.root / "stickers.db")
        host_class = type(
            "AlbumHost",
            (self.web_module.AlbumWebMixin,),
            {"__init__": lambda self: None},
        )
        self.host = host_class()
        self.host.album = self.store

    def tearDown(self):
        self.temp.cleanup()

    def use_session(self, username="dashboard-user", token="session-a", query=None, body=None):
        self.web_module.plugin_web.request = FakeRequest(
            username=username, token=token, query=query, body=body
        )

    @staticmethod
    def payload(response):
        return json.loads(response.body)

    async def bind(self, token="session-a", platform="aiocqhttp", uploader="777"):
        self.use_session(token=token)
        response = await self.host._web_album_bind_start()
        challenge = self.payload(response)["data"]
        self.store.bind_challenge(challenge["code"], platform, uploader)

    async def test_every_media_route_requires_current_dashboard_session_binding(self):
        item = self.store.save_item(
            "aiocqhttp", "777", png_bytes((1, 2, 3)), "image/png", "png", False
        )["item"]
        self.use_session(token="unbound")
        for call in (
            self.host._web_album_items,
            lambda: self.host._web_album_thumbnail(str(item["id"])),
            lambda: self.host._web_album_preview(str(item["id"])),
            lambda: self.host._web_album_download(str(item["id"])),
            lambda: self.host._web_album_delete(str(item["id"])),
        ):
            response = await call()
            self.assertEqual(response.status_code, 403)

        await self.bind()
        self.use_session(token="different-browser")
        response = await self.host._web_album_items()
        self.assertEqual(response.status_code, 403)

    async def test_routes_enforce_record_owner_and_return_only_bound_album(self):
        qq = self.store.save_item(
            "aiocqhttp", "777", png_bytes((3, 4, 5)), "image/png", "png", False
        )["item"]
        telegram = self.store.save_item(
            "telegram", "777", png_bytes((6, 7, 8)), "image/png", "png", False
        )["item"]
        await self.bind(platform="aiocqhttp")
        self.use_session()

        listed = await self.host._web_album_items()
        data = self.payload(listed)["data"]
        self.assertEqual([row["id"] for row in data["items"]], [qq["id"]])
        self.assertEqual(listed.status_code, 200)

        thumb = await self.host._web_album_thumbnail(str(qq["id"]))
        preview = await self.host._web_album_preview(str(qq["id"]))
        download = await self.host._web_album_download(str(qq["id"]))
        self.assertEqual(thumb.status_code, 200)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(download.status_code, 200)

        for call in (
            lambda: self.host._web_album_thumbnail(str(telegram["id"])),
            lambda: self.host._web_album_preview(str(telegram["id"])),
            lambda: self.host._web_album_download(str(telegram["id"])),
        ):
            wrong = await call()
            self.assertEqual(wrong.status_code, 404)
        self.use_session(body={"confirmed": True})
        wrong_delete = await self.host._web_album_delete(str(telegram["id"]))
        self.assertEqual(wrong_delete.status_code, 404)

    async def test_bind_flow_replay_expiry_unbind_and_delete_confirmation(self):
        self.use_session()
        started = await self.host._web_album_bind_start()
        challenge = self.payload(started)["data"]
        self.assertIn("/表情相册绑定 ", challenge["command"])
        self.assertIsNotNone(
            self.store.bind_challenge(challenge["code"], "telegram", "888")
        )
        self.assertIsNone(
            self.store.bind_challenge(challenge["code"], "telegram", "888")
        )
        session = await self.host._web_album_session()
        session_data = self.payload(session)["data"]
        self.assertTrue(session_data["bound"])
        self.assertNotIn("888", json.dumps(session_data))

        item = self.store.save_item(
            "telegram", "888", png_bytes((9, 10, 11)), "image/png", "png", False
        )["item"]
        self.use_session(body={})
        rejected = await self.host._web_album_delete(str(item["id"]))
        self.assertEqual(rejected.status_code, 400)
        self.use_session(body={"confirmed": True})
        deleted = await self.host._web_album_delete(str(item["id"]))
        self.assertEqual(deleted.status_code, 200)

        self.use_session()
        unbound = await self.host._web_album_unbind()
        self.assertEqual(unbound.status_code, 200)
        self.assertFalse(self.payload(unbound)["data"]["bound"])
        denied = await self.host._web_album_items()
        self.assertEqual(denied.status_code, 403)

    async def test_frontend_contract_has_no_external_assets(self):
        html = (ROOT / "views" / "personal-album" / "index.html").read_text(encoding="utf-8")
        script = (ROOT / "views" / "personal-album" / "app.js").read_text(encoding="utf-8")
        css = (ROOT / "views" / "personal-album" / "style.css").read_text(encoding="utf-8")
        self.assertIn("/api/plugin/page/bridge-sdk.js", html)
        self.assertNotIn("https://", html)
        self.assertNotIn("http://", html)
        self.assertIn("bridge.download", script)
        self.assertIn("album/bind/start", script)
        self.assertIn("confirmed: true", script)
        self.assertIn("@media (max-width: 34rem)", css)
        ids = re.findall(r'\bid="([^"]+)"', html)
        self.assertEqual(len(ids), len(set(ids)), "HTML ids must be unique")


if __name__ == "__main__":
    unittest.main()
