"""Local account and session storage for opt-in multi-user servers."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

SESSION_SECONDS = 7 * 24 * 60 * 60
_EMAIL = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,63}$")


class AccountStore:
    def __init__(self, base_dir: Path):
        self.root = base_dir / ".filespan"
        if self.root.is_symlink():
            raise ValueError("Account storage must not be a symlink")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        self.users_dir = self.root / "users"
        if self.users_dir.is_symlink():
            raise ValueError("Account workspace storage must not be a symlink")
        self.users_dir.mkdir(mode=0o700, exist_ok=True)
        os.chmod(self.users_dir, 0o700)
        self.database = self.root / "accounts.sqlite3"
        if self.database.is_symlink():
            raise ValueError("Account database must not be a symlink")
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
                    salt BLOB NOT NULL, password_hash BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                    expires INTEGER NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                );
                CREATE TABLE IF NOT EXISTS rate_limits (
                    key TEXT PRIMARY KEY, started INTEGER NOT NULL, count INTEGER NOT NULL
                );
            """)
        os.chmod(self.database, 0o600)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database, timeout=10)
        try:
            db.execute("PRAGMA foreign_keys = ON")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def normalize_email(email: str) -> str:
        email = email.strip().lower()
        if len(email) > 254 or ".." in email or not _EMAIL.fullmatch(email):
            raise ValueError("Enter a valid email address")
        return email

    @staticmethod
    def _password_hash(password: str, salt: bytes) -> bytes:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)

    def limit(self, action: str, client: str, maximum: int, period: int) -> bool:
        key = hashlib.sha256(f"{action}:{client}".encode()).hexdigest()
        now = int(time.time())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM rate_limits WHERE started < ?", (now - 86400,))
            row = db.execute("SELECT started, count FROM rate_limits WHERE key = ?", (key,)).fetchone()
            if not row or now - row[0] >= period:
                db.execute("INSERT OR REPLACE INTO rate_limits VALUES (?, ?, 1)", (key, now))
                return True
            if row[1] >= maximum:
                return False
            db.execute("UPDATE rate_limits SET count = count + 1 WHERE key = ?", (key,))
            return True

    def register(self, email: str, password: str) -> tuple[str, str]:
        email = self.normalize_email(email)
        if len(password) < 12 or len(password.encode("utf-8")) > 1024:
            raise ValueError("Password must be at least 12 characters and at most 1024 bytes")
        user_id = uuid.uuid4().hex
        salt = secrets.token_bytes(16)
        password_hash = self._password_hash(password, salt)
        with self._connect() as db:
            db.execute("INSERT INTO users VALUES (?, ?, ?, ?)", (user_id, email, salt, password_hash))
            self.workspace(user_id).mkdir(mode=0o700)
        return user_id, email

    def verify(self, email: str, password: str) -> tuple[str, str] | None:
        try:
            email = self.normalize_email(email)
        except ValueError:
            email = ""
        if len(password.encode("utf-8")) > 1024:
            return None
        with self._connect() as db:
            row = db.execute("SELECT id, email, salt, password_hash FROM users WHERE email = ?", (email,)).fetchone()
        salt = row[2] if row else b"\0" * 16
        actual = self._password_hash(password, salt)
        if row and hmac.compare_digest(actual, row[3]):
            return row[0], row[1]
        return None

    def create_session(self, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        now = int(time.time())
        with self._connect() as db:
            db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (token_hash, user_id, now + SESSION_SECONDS))
        return token

    def session_user(self, token: str) -> tuple[str, str] | None:
        if not token or len(token) > 128:
            return None
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self._connect() as db:
            row = db.execute(
                "SELECT users.id, users.email FROM sessions JOIN users ON sessions.user_id = users.id "
                "WHERE sessions.token_hash = ? AND sessions.expires > ?",
                (token_hash, int(time.time())),
            ).fetchone()
        return (row[0], row[1]) if row else None

    def revoke(self, token: str) -> None:
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self._connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def workspace(self, user_id: str) -> Path:
        return self.users_dir / user_id
