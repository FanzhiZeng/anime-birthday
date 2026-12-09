"""Account creation, password verification and revocable cookie sessions."""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import os
import secrets
import sqlite3
from datetime import datetime, timedelta
from http.cookies import SimpleCookie
from pathlib import Path

from anime_bday.config import WebSettings, load_config, now_tz


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("Password cannot be empty")
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64*1024**2)
    return "$".join(("scrypt", "32768", "8", "1", base64.b64encode(salt).decode(),
                     base64.b64encode(key).decode()))


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt, stored = encoded.split("$")
        if (scheme, n, r, p) != ("scrypt", "32768", "8", "1"):
            return False
        expected = base64.b64decode(stored, validate=True)
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt, validate=True),
                                n=int(n), r=int(r), p=int(p), maxmem=64*1024**2)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def create_user(conn: sqlite3.Connection, username: str, password: str, role: str, stamp: str) -> int:
    username = username.strip()
    if not username or role not in {"admin", "member"}:
        raise ValueError("Valid username and role required")
    return conn.execute(
        "INSERT INTO users(username,password_hash,role,created_at,updated_at) VALUES(?,?,?,?,?)",
        (username, hash_password(password), role, stamp, stamp),
    ).lastrowid


def bootstrap_admin(conn: sqlite3.Connection, stamp: str) -> None:
    if conn.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone():
        return
    username = os.environ.get("ADMIN_USER", "").strip()
    password = os.environ.get("ADMIN_PASS", "")
    if bool(username) != bool(password):
        raise ValueError("Configure both ADMIN_USER and ADMIN_PASS")
    if username:
        create_user(conn, username, password, "admin", stamp)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(conn: sqlite3.Connection, username: str, password: str, now: datetime, days: int) -> str | None:
    user = conn.execute("SELECT * FROM users WHERE username=? AND is_active=1", (username.strip(),)).fetchone()
    if not user or not verify_password(password, user["password_hash"]):
        return None
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO sessions(token,user_id,expires_at,created_at,last_seen_at) VALUES(?,?,?,?,?)",
        (_digest(token), user["id"], (now + timedelta(days=days)).isoformat(), now.isoformat(), now.isoformat()),
    )
    return token


def session_user(conn: sqlite3.Connection, token: str, now: datetime, *, touch: bool = True) -> sqlite3.Row | None:
    key = _digest(token)
    user = conn.execute(
        """SELECT u.id,u.username,u.role FROM sessions s JOIN users u ON u.id=s.user_id
           WHERE s.token=? AND u.is_active=1 AND julianday(s.expires_at)>julianday(?)""",
        (key, now.isoformat()),
    ).fetchone()
    if not touch:
        return user
    seen = conn.execute("SELECT last_seen_at FROM sessions WHERE token=?", (key,)).fetchone()
    if seen is not None:
        if user is None:
            conn.execute("DELETE FROM sessions WHERE token=?", (key,))
        elif now - datetime.fromisoformat(seen[0]) >= timedelta(minutes=5):
            conn.execute("UPDATE sessions SET last_seen_at=? WHERE token=? AND last_seen_at=?",
                         (now.isoformat(), key, seen[0]))
    return user


def logout(conn: sqlite3.Connection, token: str) -> None:
    conn.execute("DELETE FROM sessions WHERE token=?", (_digest(token),))


def has_role(role: str, required: str) -> bool:
    levels = {"guest": 0, "member": 1, "admin": 2}
    return role in levels and required in levels and levels[role] >= levels[required]


def session_cookie(settings: WebSettings, token: str = "") -> str:
    cookie = SimpleCookie()
    name = settings.cookie_name
    cookie[name] = token
    morsel = cookie[name]
    morsel["path"] = "/"
    morsel["httponly"] = True
    morsel["secure"] = settings.cookie_secure
    morsel["samesite"] = "Lax"
    morsel["max-age"] = settings.session_days * 86400 if token else 0
    return morsel.OutputString()


def main(argv: list[str] | None = None) -> int:
    from anime_bday.db import Database

    parser = argparse.ArgumentParser(description="Anime Birthday 账号管理")
    parser.add_argument("--config", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-user")
    create.add_argument("username")
    create.add_argument("--role", choices=["admin", "member"], default="member")
    args = parser.parse_args(argv)
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Confirm password: "):
        parser.error("Passwords do not match")
    cfg = load_config(args.config)
    db = Database(cfg)
    try:
        db.initialize()
        with db.connection() as conn:
            create_user(conn, args.username, password, args.role, now_tz(cfg.scheduler.timezone).isoformat())
    except (sqlite3.IntegrityError, ValueError) as exc:
        parser.exit(1, f"Account creation failed: {exc}\n")
    finally:
        db.close()
    print(f"Created {args.role} account {args.username}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
