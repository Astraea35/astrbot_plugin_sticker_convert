import sqlite3
import tempfile
import threading
import time
import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image

from album_store import AlbumError, AlbumStore


def png_bytes(color=(70, 120, 180)):
    output = BytesIO()
    Image.new("RGBA", (16, 12), (*color, 255)).save(output, format="PNG")
    return output.getvalue()


def gif_bytes():
    output = BytesIO()
    frames = [
        Image.new("RGBA", (16, 12), (230, 80, 60, 255)),
        Image.new("RGBA", (16, 12), (70, 130, 220, 255)),
    ]
    frames[0].save(
        output,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=100,
        loop=0,
    )
    return output.getvalue()


class AlbumStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.temp.name)
        self.db_path = self.root / "stickers.db"
        self.store = AlbumStore(self.root, self.db_path)

    def tearDown(self):
        self.temp.cleanup()

    def test_old_schema_is_backed_up_and_unknown_rows_stay_chat_only(self):
        self.temp.cleanup()
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.temp.name)
        self.db_path = self.root / "stickers.db"
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE sticker_archive (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel_id TEXT, md5 TEXT, ext TEXT, mime TEXT, size INTEGER,
                    is_gif BOOLEAN, file_name TEXT, file_path TEXT,
                    uploader_id TEXT, created_at TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                INSERT INTO sticker_archive
                (channel_id, md5, ext, mime, size, is_gif, file_name,
                 file_path, uploader_id, created_at)
                VALUES
                ('424242', 'a', 'png', 'image/png', 1, 0, 'legacy.png',
                 'legacy.png', '424242', '2026-01-01 00:00:00'),
                ('telegram:424242', 'b', 'gif', 'image/gif', 1, 1, 'known.gif',
                 'known.gif', '424242', '2026-01-02 00:00:00'),
                ('telegram:999999', 'c', 'png', 'image/png', 1, 0, 'bad.png',
                 'bad.png', '424242', '2026-01-03 00:00:00')
                """
            )
        store = AlbumStore(self.root, self.db_path)
        self.assertTrue(list((self.root / "backups").glob("*.db")))
        self.assertEqual(store.migrate_legacy_evidence(), 1)
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT channel_id, uploader_id, platform FROM sticker_archive ORDER BY id"
            ).fetchall()
        self.assertEqual(rows[0][2], None)
        self.assertEqual(rows[1][2], "telegram")
        self.assertEqual(rows[1][1], "424242")
        self.assertEqual(rows[2][2], None)
        self.assertEqual(rows[1][0], "telegram:424242")
        self.assertEqual(store.list_items("telegram", "424242")["total"], 1)
        self.assertEqual(store.list_items("aiocqhttp", "424242")["total"], 0)

    def test_qq_and_telegram_with_same_numeric_id_are_isolated(self):
        qq_one = self.store.save_item(
            "aiocqhttp", "777", png_bytes((10, 20, 30)), "image/png", "png", False
        )["item"]
        self.store.save_item(
            "telegram", "777", gif_bytes(), "image/gif", "gif", True
        )
        qq_two = self.store.save_item(
            "aiocqhttp", "777", png_bytes((40, 50, 60)), "image/png", "png", False
        )["item"]
        self.store.save_item(
            "aiocqhttp", "778", png_bytes((60, 70, 80)), "image/png", "png", False
        )

        qq = self.store.list_items("aiocqhttp", "777")
        telegram = self.store.list_items("telegram", "777")
        self.assertEqual(qq["total"], 2)
        self.assertEqual(telegram["total"], 1)
        self.assertEqual([row["id"] for row in qq["items"]], [qq_two["id"], qq_one["id"]])
        with self.assertRaises(AlbumError) as denied:
            self.store.record_for_identity(telegram["items"][0]["id"], "aiocqhttp", "777")
        self.assertEqual(denied.exception.status_code, 404)

    def test_filters_pagination_thumbnail_and_preview(self):
        created = []
        for index in range(15):
            item = self.store.save_item(
                "aiocqhttp",
                "900",
                png_bytes((index, index + 1, index + 2)),
                "image/png",
                "png",
                False,
            )["item"]
            created.append(item)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE sticker_archive SET file_name='CAT-sticker-00.png' WHERE id=?",
                (created[-1]["id"],),
            )

        first = self.store.list_items("aiocqhttp", "900", page=1, page_size=12)
        second = self.store.list_items("aiocqhttp", "900", page=2, page_size=12)
        self.assertEqual(first["total"], 15)
        self.assertEqual(len(first["items"]), 12)
        self.assertEqual(len(second["items"]), 3)
        self.assertGreater(first["items"][0]["id"], first["items"][-1]["id"])

        found = self.store.list_items("aiocqhttp", "900", query="cat", kind="static")
        self.assertEqual(found["total"], 1)
        row = self.store.record_for_identity(
            found["items"][0]["id"], "aiocqhttp", "900"
        )
        thumb = self.store.image_response(row, thumbnail=True)
        preview = self.store.image_response(row)
        self.assertTrue(thumb["data_url"].startswith("data:image/webp;base64,"))
        self.assertTrue(preview["data_url"].startswith("data:image/png;base64,"))

    def test_binding_is_one_time_expires_and_can_be_revoked(self):
        challenge = self.store.create_challenge("dashboard-user", "session-a")
        bound = self.store.bind_challenge(challenge["code"], "telegram", "555")
        self.assertEqual(bound["uploader_id"], "555")
        self.assertIsNotNone(self.store.binding_for_session("dashboard-user", "session-a"))
        self.assertIsNone(
            self.store.bind_challenge(challenge["code"], "telegram", "555")
        )
        self.assertIsNone(self.store.binding_for_session("dashboard-user", "session-b"))
        self.assertTrue(self.store.unbind_session("dashboard-user", "session-a"))
        self.assertIsNone(self.store.binding_for_session("dashboard-user", "session-a"))

        expired = self.store.create_challenge("dashboard-user", "session-c")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE sticker_web_challenges SET expires_at=? WHERE browser_session_hash=?",
                (time.time() - 1, "session-c"),
            )
        self.assertIsNone(
            self.store.bind_challenge(expired["code"], "aiocqhttp", "555")
        )

    def test_media_path_traversal_and_missing_file(self):
        outside = self.root.parent / f"{self.root.name}-outside.png"
        outside.write_bytes(png_bytes())
        self.addCleanup(outside.unlink, missing_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                """
                INSERT INTO sticker_archive
                (channel_id, md5, ext, mime, size, is_gif, file_name,
                 file_path, uploader_id, created_at, platform, is_animated)
                VALUES ('1', 'x', 'png', 'image/png', 1, 0, 'escape.png',
                        ?, '1', '2026-01-01 00:00:00', 'aiocqhttp', 0)
                """,
                (str(outside),),
            )
            item_id = cursor.lastrowid
        row = self.store.record_for_identity(item_id, "aiocqhttp", "1")
        with self.assertRaises(AlbumError) as denied:
            self.store.resolve_media_path(row)
        self.assertEqual(denied.exception.status_code, 403)
        with self.assertRaises(AlbumError):
            self.store.delete_item(item_id, "aiocqhttp", "1")
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM sticker_archive WHERE id=?", (item_id,)
                ).fetchone()[0],
                1,
            )

        item = self.store.save_item(
            "aiocqhttp", "2", png_bytes((1, 2, 3)), "image/png", "png", False
        )["item"]
        row = self.store.record_for_identity(item["id"], "aiocqhttp", "2")
        self.store.resolve_media_path(row).unlink()
        with self.assertRaises(AlbumError) as missing:
            self.store.image_response(row)
        self.assertEqual(missing.exception.status_code, 404)
        deleted = self.store.delete_item(item["id"], "aiocqhttp", "2")
        self.assertFalse(deleted["file_deleted"])

    def test_shared_file_survives_until_last_record_is_deleted(self):
        first = self.store.save_item(
            "aiocqhttp", "10", png_bytes((1, 3, 5)), "image/png", "png", False
        )["item"]
        row = self.store.record_for_identity(first["id"], "aiocqhttp", "10")
        path = self.store.resolve_media_path(row)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                """
                INSERT INTO sticker_archive
                (channel_id, md5, ext, mime, size, is_gif, file_name,
                 file_path, uploader_id, created_at, platform, is_animated)
                VALUES ('20', 'copy', 'png', 'image/png', 1, 0, ?,
                        ?, '20', '2026-01-02 00:00:00', 'telegram', 0)
                """,
                (row["file_name"], row["file_path"]),
            )
            second_id = cursor.lastrowid
        self.store.delete_item(first["id"], "aiocqhttp", "10")
        self.assertTrue(path.exists())
        self.store.delete_item(second_id, "telegram", "20")
        self.assertFalse(path.exists())

    def test_concurrent_duplicate_and_chat_sequence_after_web_delete(self):
        payload = png_bytes((100, 110, 120))
        statuses = []

        def save():
            statuses.append(
                self.store.save_item(
                    "aiocqhttp", "300", payload, "image/png", "png", False
                )["status"]
            )

        threads = [threading.Thread(target=save) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(statuses.count("created"), 1)
        self.assertEqual(statuses.count("duplicate"), 5)

        second = self.store.save_item(
            "aiocqhttp", "300", png_bytes((130, 140, 150)), "image/png", "png", False
        )["item"]
        before = self.store.record_at_sequence("aiocqhttp", "300", 1)
        self.store.delete_item(before["id"], "aiocqhttp", "300")
        after = self.store.record_at_sequence("aiocqhttp", "300", 1)
        self.assertEqual(after["id"], second["id"])


if __name__ == "__main__":
    unittest.main()
