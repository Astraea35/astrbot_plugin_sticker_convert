from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from io import BytesIO
from pathlib import Path

try:
    from PIL import Image as PILImage
except ImportError:
    PILImage = None


class AlbumError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class AlbumStore:
    BIND_CODE_TTL = 600
    MAX_PREVIEW_BYTES = 20 * 1024 * 1024
    _EVIDENCE_RE = re.compile(
        r"^(aiocqhttp|qq_official|qq_official_webhook|telegram):(.+)$",
        re.IGNORECASE,
    )

    def __init__(self, data_dir: str | Path, db_path: str | Path):
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = Path(db_path).resolve()
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def _backup_database(self) -> Path:
        backup_dir = self.data_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        destination = backup_dir / (
            f"stickers-before-album-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
        )
        with closing(sqlite3.connect(self.db_path)) as source:
            with closing(sqlite3.connect(destination)) as target:
                source.backup(target)
        return destination

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sticker_archive (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel_id TEXT,
                    md5 TEXT,
                    ext TEXT,
                    mime TEXT,
                    size INTEGER,
                    is_gif BOOLEAN,
                    file_name TEXT,
                    file_path TEXT,
                    uploader_id TEXT,
                    created_at TIMESTAMP
                )
                """
            )
            existing = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(sticker_archive)")
            }
            upgrades = {
                "platform": "TEXT",
                "is_animated": "INTEGER NOT NULL DEFAULT 0",
            }
            missing = [name for name in upgrades if name not in existing]
            if missing:
                self._backup_database()
                with conn:
                    for name in missing:
                        conn.execute(
                            f"ALTER TABLE sticker_archive ADD COLUMN {name} {upgrades[name]}"
                        )
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sticker_web_challenges (
                        code_hash TEXT PRIMARY KEY,
                        dashboard_username TEXT NOT NULL,
                        browser_session_hash TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        expires_at REAL NOT NULL,
                        consumed_at REAL,
                        platform TEXT,
                        uploader_id TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sticker_web_bindings (
                        browser_session_hash TEXT PRIMARY KEY,
                        dashboard_username TEXT NOT NULL,
                        platform TEXT NOT NULL,
                        uploader_id TEXT NOT NULL,
                        created_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_sticker_album_owner
                    ON sticker_archive(platform, uploader_id, created_at DESC, id DESC)
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_sticker_binding_owner
                    ON sticker_web_bindings(platform, uploader_id)
                    """
                )
                conn.execute(
                    "DELETE FROM sticker_web_challenges WHERE expires_at < ?",
                    (time.time() - 86400,),
                )

    def migrate_legacy_evidence(self) -> int:
        """Only promote legacy rows with an explicit, matching platform marker."""
        migrated = 0
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT id, channel_id, uploader_id
                FROM sticker_archive
                WHERE platform IS NULL OR TRIM(platform) = ''
                """
            ).fetchall()
            with conn:
                for row in rows:
                    match = self._EVIDENCE_RE.fullmatch(str(row["channel_id"] or "").strip())
                    if not match:
                        continue
                    platform, uploader_id = match.groups()
                    if str(row["uploader_id"] or "") != uploader_id:
                        continue
                    conn.execute(
                        "UPDATE sticker_archive SET platform=? WHERE id=?",
                        (platform.lower(), row["id"]),
                    )
                    migrated += 1
        return migrated

    @staticmethod
    def _owner_digest(platform: str, uploader_id: str) -> str:
        raw = f"{platform}\0{uploader_id}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:10]

    @staticmethod
    def _safe_page(page: int, page_size: int) -> tuple[int, int]:
        page_size = max(1, min(int(page_size), 24))
        page = max(1, int(page))
        return page, page_size

    @staticmethod
    def _escape_like(value: str) -> str:
        return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    @staticmethod
    def _public_item(row: sqlite3.Row | dict) -> dict:
        return {
            "id": int(row["id"]),
            "file_name": str(row["file_name"] or ""),
            "mime": str(row["mime"] or "application/octet-stream"),
            "size": int(row["size"] or 0),
            "is_animated": bool(row["is_animated"]),
            "created_at": str(row["created_at"] or ""),
        }

    def save_item(
        self,
        platform: str,
        uploader_id: str,
        buffer: bytes,
        mime: str,
        ext: str,
        is_animated: bool,
    ) -> dict:
        platform = str(platform or "").strip()
        uploader_id = str(uploader_id or "").strip()
        if not platform or not uploader_id:
            raise AlbumError("无法确认平台或用户身份", 400)
        if not buffer:
            raise AlbumError("图片内容为空", 400)

        md5 = hashlib.md5(buffer).hexdigest()
        ext = re.sub(r"[^a-z0-9]", "", str(ext or "bin").lower()) or "bin"
        with self._lock, closing(self._connect()) as conn:
            existing = conn.execute(
                """
                SELECT *
                FROM sticker_archive
                WHERE platform=? AND uploader_id=? AND md5=?
                ORDER BY id DESC LIMIT 1
                """,
                (platform, uploader_id, md5),
            ).fetchone()
            if existing:
                return {"status": "duplicate", "item": self._public_item(existing)}

            file_name = (
                f"{datetime.now():%Y-%m-%d}-{md5}-"
                f"{self._owner_digest(platform, uploader_id)}.{ext}"
            )
            file_path = self.data_dir / file_name
            temporary = self.data_dir / f".{file_name}.{secrets.token_hex(4)}.tmp"
            temporary.write_bytes(buffer)
            os.replace(temporary, file_path)
            try:
                with conn:
                    cursor = conn.execute(
                        """
                        INSERT INTO sticker_archive
                        (channel_id, md5, ext, mime, size, is_gif, file_name,
                         file_path, uploader_id, created_at, platform, is_animated)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            uploader_id,
                            md5,
                            ext,
                            mime,
                            len(buffer),
                            int(ext == "gif"),
                            file_name,
                            str(file_path),
                            uploader_id,
                            datetime.now().isoformat(sep=" ", timespec="seconds"),
                            platform,
                            int(bool(is_animated)),
                        ),
                    )
                    item_id = int(cursor.lastrowid)
            except Exception:
                file_path.unlink(missing_ok=True)
                raise
            row = conn.execute(
                "SELECT * FROM sticker_archive WHERE id=?", (item_id,)
            ).fetchone()
            return {"status": "created", "item": self._public_item(row)}

    def list_items(
        self,
        platform: str,
        uploader_id: str,
        page: int = 1,
        page_size: int = 12,
        query: str = "",
        kind: str = "all",
    ) -> dict:
        page, page_size = self._safe_page(page, page_size)
        where = ["platform=?", "uploader_id=?", "platform IS NOT NULL"]
        params: list[object] = [platform, uploader_id]
        query = str(query or "").strip()[:100]
        if query:
            where.append("file_name LIKE ? ESCAPE '\\' COLLATE NOCASE")
            params.append(f"%{self._escape_like(query)}%")
        if kind == "animated":
            where.append("is_animated=1")
        elif kind == "static":
            where.append("is_animated=0")
        clause = " AND ".join(where)

        with closing(self._connect()) as conn:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM sticker_archive WHERE {clause}",
                    params,
                ).fetchone()[0]
            )
            pages = (total + page_size - 1) // page_size if total else 0
            if pages:
                page = min(page, pages)
            rows = conn.execute(
                f"""
                SELECT *
                FROM sticker_archive
                WHERE {clause}
                ORDER BY COALESCE(datetime(created_at), '1970-01-01') DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, page_size, (page - 1) * page_size],
            ).fetchall()
        return {
            "items": [self._public_item(row) for row in rows],
            "page": page,
            "page_size": page_size,
            "pages": pages,
            "total": total,
        }

    def list_chat_page(
        self, platform: str, uploader_id: str, page: int, page_size: int = 5
    ) -> dict:
        page = max(1, int(page))
        with closing(self._connect()) as conn:
            total = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM sticker_archive
                    WHERE uploader_id=? AND (platform=? OR platform IS NULL)
                    """,
                    (uploader_id, platform),
                ).fetchone()[0]
            )
            rows = conn.execute(
                """
                SELECT *
                FROM sticker_archive
                WHERE uploader_id=? AND (platform=? OR platform IS NULL)
                ORDER BY id ASC
                LIMIT ? OFFSET ?
                """,
                (uploader_id, platform, page_size, (page - 1) * page_size),
            ).fetchall()
        return {
            "items": rows,
            "total": total,
            "pages": (total + page_size - 1) // page_size if total else 0,
        }

    def record_for_identity(
        self, item_id: int, platform: str, uploader_id: str
    ) -> sqlite3.Row:
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT * FROM sticker_archive
                WHERE id=? AND platform=? AND uploader_id=? AND platform IS NOT NULL
                """,
                (int(item_id), platform, uploader_id),
            ).fetchone()
        if row is None:
            raise AlbumError("记录不存在或不属于当前绑定账号", 404)
        return row

    def record_at_sequence(
        self, platform: str, uploader_id: str, emoji_id: int
    ) -> sqlite3.Row | None:
        offset = max(0, int(emoji_id) - 1)
        with closing(self._connect()) as conn:
            return conn.execute(
                """
                SELECT * FROM sticker_archive
                WHERE uploader_id=? AND (platform=? OR platform IS NULL)
                ORDER BY id ASC
                LIMIT 1 OFFSET ?
                """,
                (uploader_id, platform, offset),
            ).fetchone()

    def resolve_media_path(self, row: sqlite3.Row) -> Path:
        raw = str(row["file_path"] or row["file_name"] or "").strip()
        if not raw:
            raise AlbumError("记录缺少文件路径", 404)
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = self.data_dir / candidate
        resolved = candidate.resolve(strict=False)
        root = self.data_dir.resolve()
        if resolved != root and root not in resolved.parents:
            raise AlbumError("文件路径不在插件媒体目录内", 403)
        if not resolved.is_file():
            raise AlbumError("原文件已缺失", 404)
        return resolved

    def _first_frame(self, path: Path, thumbnail: bool) -> tuple[str, bytes]:
        if PILImage is None:
            raise AlbumError("缩略图组件不可用", 500)
        try:
            with PILImage.open(path) as image:
                image.seek(0)
                frame = image.convert("RGBA")
                if thumbnail:
                    frame.thumbnail((320, 240), PILImage.Resampling.LANCZOS)
                    output = BytesIO()
                    frame.save(output, format="WEBP", quality=82, method=4)
                    return "image/webp", output.getvalue()
                output = BytesIO()
                frame.save(output, format="PNG", optimize=True)
                return "image/png", output.getvalue()
        except AlbumError:
            raise
        except Exception as exc:
            raise AlbumError(
                "图片预览失败，文件可能已损坏或格式不受支持",
                422,
            ) from exc

    def image_response(
        self, row: sqlite3.Row, *, thumbnail: bool = False, play: bool = False
    ) -> dict:
        path = self.resolve_media_path(row)
        if play and bool(row["is_animated"]):
            if path.stat().st_size > self.MAX_PREVIEW_BYTES:
                raise AlbumError("动图过大，请下载原文件查看", 413)
            mime = str(row["mime"] or "application/octet-stream")
            content = path.read_bytes()
        elif thumbnail or bool(row["is_animated"]):
            mime, content = self._first_frame(path, thumbnail)
        else:
            if path.stat().st_size > self.MAX_PREVIEW_BYTES:
                raise AlbumError("原图过大，请下载原文件查看", 413)
            mime = str(row["mime"] or "application/octet-stream")
            content = path.read_bytes()
        return {
            "mime": mime,
            "data_url": f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}",
        }

    def download_info(self, row: sqlite3.Row) -> tuple[Path, str, str]:
        path = self.resolve_media_path(row)
        name = Path(str(row["file_name"] or path.name)).name or path.name
        mime = str(row["mime"] or "application/octet-stream")
        return path, name, mime

    def _delete_row_locked(self, row: sqlite3.Row) -> dict:
        item_id = int(row["id"])
        path: Path | None = None
        try:
            path = self.resolve_media_path(row)
        except AlbumError as exc:
            if exc.status_code != 404:
                raise

        with closing(self._connect()) as conn:
            other = conn.execute(
                """
                SELECT id FROM sticker_archive
                WHERE id<>? AND (file_path=? OR file_name=?)
                LIMIT 1
                """,
                (item_id, row["file_path"], row["file_name"]),
            ).fetchone()
            trash_path: Path | None = None
            if path is not None and other is None:
                trash_dir = self.data_dir / ".album-trash"
                trash_dir.mkdir(parents=True, exist_ok=True)
                trash_path = trash_dir / f"{item_id}-{secrets.token_hex(6)}"
                os.replace(path, trash_path)
            try:
                with conn:
                    cursor = conn.execute(
                        "DELETE FROM sticker_archive WHERE id=?", (item_id,)
                    )
                    if cursor.rowcount != 1:
                        raise AlbumError("记录已被删除", 404)
            except Exception:
                if path is not None and trash_path is not None and trash_path.exists():
                    os.replace(trash_path, path)
                raise
            if trash_path is not None:
                trash_path.unlink(missing_ok=True)
        return {
            "id": item_id,
            "file_name": str(row["file_name"] or ""),
            "file_deleted": bool(path is not None and other is None),
        }

    def delete_item(
        self, item_id: int, platform: str, uploader_id: str
    ) -> dict:
        with self._lock:
            with closing(self._connect()) as conn:
                row = conn.execute(
                    """
                    SELECT * FROM sticker_archive
                    WHERE id=? AND platform=? AND uploader_id=? AND platform IS NOT NULL
                    """,
                    (int(item_id), platform, uploader_id),
                ).fetchone()
            if row is None:
                raise AlbumError("记录不存在或不属于当前绑定账号", 404)
            return self._delete_row_locked(row)

    def delete_at_sequence(
        self, platform: str, uploader_id: str, emoji_id: int
    ) -> dict | None:
        with self._lock:
            row = self.record_at_sequence(platform, uploader_id, emoji_id)
            if row is None:
                return None
            return self._delete_row_locked(row)

    def create_challenge(
        self, dashboard_username: str, browser_session_hash: str
    ) -> dict:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        code = "".join(secrets.choice(alphabet) for _ in range(8))
        code_hash = hashlib.sha256(code.encode("ascii")).hexdigest()
        now = time.time()
        expires_at = now + self.BIND_CODE_TTL
        with self._lock, closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    DELETE FROM sticker_web_challenges
                    WHERE browser_session_hash=? AND consumed_at IS NULL
                    """,
                    (browser_session_hash,),
                )
                conn.execute(
                    """
                    INSERT INTO sticker_web_challenges
                    (code_hash, dashboard_username, browser_session_hash,
                     created_at, expires_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        code_hash,
                        dashboard_username,
                        browser_session_hash,
                        now,
                        expires_at,
                    ),
                )
        return {"code": code, "expires_at": expires_at}

    def bind_challenge(
        self, code: str, platform: str, uploader_id: str
    ) -> dict | None:
        normalized = re.sub(r"[^A-Z2-9]", "", str(code or "").upper())
        if not normalized:
            return None
        code_hash = hashlib.sha256(normalized.encode("ascii")).hexdigest()
        now = time.time()
        with self._lock, closing(self._connect()) as conn:
            with conn:
                row = conn.execute(
                    """
                    SELECT * FROM sticker_web_challenges
                    WHERE code_hash=? AND consumed_at IS NULL AND expires_at>=?
                    """,
                    (code_hash, now),
                ).fetchone()
                if row is None:
                    return None
                conn.execute(
                    """
                    UPDATE sticker_web_challenges
                    SET consumed_at=?, platform=?, uploader_id=?
                    WHERE code_hash=? AND consumed_at IS NULL
                    """,
                    (now, platform, uploader_id, code_hash),
                )
                conn.execute(
                    """
                    INSERT INTO sticker_web_bindings
                    (browser_session_hash, dashboard_username, platform,
                     uploader_id, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(browser_session_hash) DO UPDATE SET
                        dashboard_username=excluded.dashboard_username,
                        platform=excluded.platform,
                        uploader_id=excluded.uploader_id,
                        created_at=excluded.created_at
                    """,
                    (
                        row["browser_session_hash"],
                        row["dashboard_username"],
                        platform,
                        uploader_id,
                        now,
                    ),
                )
        return {
            "platform": platform,
            "uploader_id": uploader_id,
            "bound_at": now,
        }

    def binding_for_session(
        self, dashboard_username: str, browser_session_hash: str
    ) -> dict | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT * FROM sticker_web_bindings
                WHERE browser_session_hash=? AND dashboard_username=?
                """,
                (browser_session_hash, dashboard_username),
            ).fetchone()
        if row is None:
            return None
        return {
            "platform": str(row["platform"]),
            "uploader_id": str(row["uploader_id"]),
            "bound_at": float(row["created_at"]),
        }

    def unbind_session(
        self, dashboard_username: str, browser_session_hash: str
    ) -> bool:
        with self._lock, closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    DELETE FROM sticker_web_bindings
                    WHERE browser_session_hash=? AND dashboard_username=?
                    """,
                    (browser_session_hash, dashboard_username),
                )
                conn.execute(
                    """
                    DELETE FROM sticker_web_challenges
                    WHERE browser_session_hash=? AND dashboard_username=?
                    """,
                    (browser_session_hash, dashboard_username),
                )
        return cursor.rowcount > 0
