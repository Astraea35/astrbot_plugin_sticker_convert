import os
import tempfile
import unittest
from pathlib import Path

from main import StickerConvert


class FakeContext:
    def __init__(self):
        self.routes = []

    def register_web_api(self, route, handler, methods, description):
        self.routes.append((route, handler, methods, description))


class FakeEvent:
    def __init__(self, platform="aiocqhttp", sender="444"):
        self.platform = platform
        self.sender = sender

    def get_platform_name(self):
        return self.platform

    def get_sender_id(self):
        return self.sender

    def plain_result(self, text):
        return text


class PluginIntegrationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.old_cwd = os.getcwd()
        os.chdir(self.temp.name)
        self.context = FakeContext()
        self.plugin = StickerConvert(self.context, {})

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.temp.cleanup()

    async def test_plugin_registers_page_routes_and_chat_binding(self):
        routes = {route.rsplit("/", 1)[-1] for route, *_ in self.context.routes}
        self.assertIn("session", routes)
        self.assertIn("items", routes)
        self.assertIn("download", routes)
        challenge = self.plugin.album.create_challenge(
            "dashboard-user", "browser-session"
        )
        event = FakeEvent("telegram", "444")
        results = [
            result
            async for result in self.plugin.bind_album_page(event, challenge["code"])
        ]
        self.assertIn("绑定成功", results[-1])
        self.assertIsNone(
            self.plugin.album.bind_challenge(challenge["code"], "telegram", "444")
        )

    async def test_qq_and_telegram_same_id_use_separate_chat_sequences(self):
        qq_item = self.plugin.album.save_item(
            "aiocqhttp", "444", b"\x89PNG\r\n\x1a\nqq", "image/png", "png", False
        )
        telegram_item = self.plugin.album.save_item(
            "telegram", "444", b"\x89PNG\r\n\x1a\ntg", "image/png", "png", False
        )
        qq_record = self.plugin.album.record_at_sequence("aiocqhttp", "444", 1)
        telegram_record = self.plugin.album.record_at_sequence("telegram", "444", 1)
        self.assertEqual(qq_record["id"], qq_item["item"]["id"])
        self.assertEqual(telegram_record["id"], telegram_item["item"]["id"])


if __name__ == "__main__":
    unittest.main()
