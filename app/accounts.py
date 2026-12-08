"""Multi-account authentication, session management, and per-user cleanup authorization."""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .jobs import utc_now

USERNAME_PATTERN = re.compile(r"^[\w\-.\u0080-\uffff]{2,40}$", re.UNICODE)
SESSION_COOKIE_NAME = "h3_user_session"


def _hash_password(password: str, salt: bytes | None = None) -> str:
    raw_salt = salt or secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=raw_salt,
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    return f"scrypt${raw_salt.hex()}${derived.hex()}"


def _verify_password(password: str, encoded: str) -> bool:
    parts = encoded.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=len(expected),
    )
    return secrets.compare_digest(derived, expected)


class AccountStore:
    """SQLite-backed local user accounts and sessions."""

    def __init__(self, database_path: Path):
        self.database_path = database_path
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        except Exception:
            connection.rollback()
            raise
        else:
            connection.commit()
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS user_accounts (
                    id TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    username_key TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    is_admin INTEGER NOT NULL DEFAULT 0 CHECK (is_admin IN (0, 1)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_login_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS user_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    client_kind TEXT NOT NULL DEFAULT 'web',
                    device_name TEXT NOT NULL DEFAULT '',
                    remember INTEGER NOT NULL DEFAULT 1 CHECK (remember IN (0, 1)),
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS user_sessions_user_idx
                    ON user_sessions (user_id);
                """
            )

    @staticmethod
    def _public_user(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        return {
            "id": str(data["id"]),
            "username": str(data["username"]),
            "is_admin": bool(data.get("is_admin")),
            "created_at": str(data.get("created_at") or ""),
            "last_login_at": str(data.get("last_login_at") or ""),
        }

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _validate_credentials(username: str, password: str) -> tuple[str, str]:
        clean = username.strip()
        if not USERNAME_PATTERN.fullmatch(clean):
            raise ValueError("用户名需为 2 至 40 个字符（支持中英文、数字、下划线、点与连字符）")
        if not 4 <= len(password) <= 128:
            raise ValueError("密码长度必须为 4 至 128 个字符")
        return clean, clean.casefold()

    def register(
        self,
        username: str,
        password: str,
        *,
        remember: bool = True,
        client_kind: str = "web",
        device_name: str = "",
    ) -> tuple[dict[str, Any], str]:
        clean_name, name_key = self._validate_credentials(username, password)
        now = utc_now()
        user_id = f"user-{secrets.token_hex(8)}"
        pw_hash = _hash_password(password)
        with self._lock, self._connect() as connection:
            existing_count = int(
                connection.execute("SELECT COUNT(*) FROM user_accounts").fetchone()[0]
            )
            is_admin = 1 if existing_count == 0 else 0
            try:
                connection.execute(
                    "INSERT INTO user_accounts "
                    "(id, username, username_key, password_hash, is_admin, created_at, updated_at, last_login_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (user_id, clean_name, name_key, pw_hash, is_admin, now, now, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("该用户名已被注册") from exc
            row = connection.execute(
                "SELECT * FROM user_accounts WHERE id = ?", (user_id,)
            ).fetchone()
        user = self._public_user(row)
        token = self.create_session(
            user_id,
            remember=remember,
            client_kind=client_kind,
            device_name=device_name,
        )
        return user, token

    def login(
        self,
        username: str,
        password: str,
        *,
        remember: bool = True,
        client_kind: str = "web",
        device_name: str = "",
    ) -> tuple[dict[str, Any], str]:
        clean_name = username.strip()
        if not clean_name or not password:
            raise ValueError("请输入用户名和密码")
        name_key = clean_name.casefold()
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM user_accounts WHERE username_key = ?", (name_key,)
            ).fetchone()
            if not row or not _verify_password(password, str(row["password_hash"])):
                raise ValueError("用户名或密码错误")
            now = utc_now()
            connection.execute(
                "UPDATE user_accounts SET last_login_at = ?, updated_at = ? WHERE id = ?",
                (now, now, row["id"]),
            )
            updated = connection.execute(
                "SELECT * FROM user_accounts WHERE id = ?", (row["id"],)
            ).fetchone()
        user = self._public_user(updated or row)
        token = self.create_session(
            user["id"],
            remember=remember,
            client_kind=client_kind,
            device_name=device_name,
        )
        return user, token

    def create_session(
        self,
        user_id: str,
        *,
        remember: bool = True,
        client_kind: str = "web",
        device_name: str = "",
    ) -> str:
        raw_token = secrets.token_urlsafe(32)
        now_dt = datetime.now(UTC)
        ttl = timedelta(days=30) if remember else timedelta(hours=24)
        now_iso = now_dt.isoformat()
        exp_iso = (now_dt + ttl).isoformat()
        with self._lock, self._connect() as connection:
            connection.execute(
                "DELETE FROM user_sessions WHERE expires_at <= ?", (now_iso,)
            )
            connection.execute(
                "INSERT INTO user_sessions "
                "(token_hash, user_id, client_kind, device_name, remember, created_at, expires_at, last_seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self._token_hash(raw_token),
                    user_id,
                    client_kind[:32],
                    device_name[:80],
                    1 if remember else 0,
                    now_iso,
                    exp_iso,
                    now_iso,
                ),
            )
        return raw_token

    def authenticate_session(self, token: str | None) -> dict[str, Any] | None:
        raw = (token or "").strip()
        if not raw:
            return None
        th = self._token_hash(raw)
        now_iso = utc_now()
        with self._lock, self._connect() as connection:
            sess = connection.execute(
                "SELECT user_id, expires_at FROM user_sessions WHERE token_hash = ?",
                (th,),
            ).fetchone()
            if not sess:
                return None
            if str(sess["expires_at"]) <= now_iso:
                connection.execute("DELETE FROM user_sessions WHERE token_hash = ?", (th,))
                return None
            user_row = connection.execute(
                "SELECT * FROM user_accounts WHERE id = ?", (sess["user_id"],)
            ).fetchone()
            if not user_row:
                connection.execute("DELETE FROM user_sessions WHERE token_hash = ?", (th,))
                return None
            connection.execute(
                "UPDATE user_sessions SET last_seen_at = ? WHERE token_hash = ?",
                (now_iso, th),
            )
        return self._public_user(user_row)

    def logout(self, token: str | None) -> None:
        raw = (token or "").strip()
        if not raw:
            return
        with self._lock, self._connect() as connection:
            connection.execute(
                "DELETE FROM user_sessions WHERE token_hash = ?",
                (self._token_hash(raw),),
            )

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        if not user_id:
            return None
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM user_accounts WHERE id = ?", (user_id,)
            ).fetchone()
        return self._public_user(row) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM user_accounts ORDER BY created_at, username COLLATE NOCASE"
            ).fetchall()
        return [self._public_user(row) for row in rows]

    def verify_purge_authorization(
        self,
        *,
        target_user_id: str,
        actor_user: dict[str, Any] | None,
        password: str = "",
    ) -> bool:
        # Unassigned files ("") do not belong to any account and can be cleaned directly.
        if not target_user_id:
            return True
        if actor_user and (
            actor_user.get("id") == target_user_id or actor_user.get("is_admin")
        ):
            return True
        pw = (password or "").strip()
        if not pw:
            return False
        with self._lock, self._connect() as connection:
            target_row = connection.execute(
                "SELECT password_hash FROM user_accounts WHERE id = ?",
                (target_user_id,),
            ).fetchone()
            if target_row and _verify_password(pw, str(target_row["password_hash"])):
                return True
            admin_rows = connection.execute(
                "SELECT password_hash FROM user_accounts WHERE is_admin = 1"
            ).fetchall()
            for admin_row in admin_rows:
                if _verify_password(pw, str(admin_row["password_hash"])):
                    return True
        return False
