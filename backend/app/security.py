import hashlib
import json
import os
import secrets
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from cryptography.fernet import Fernet
from fastapi import HTTPException, Request
from sqlalchemy import select

from .config import settings
from .db import session
from .models import Session

hasher = PasswordHasher()


def cipher():
    path = settings().config_dir / "secret.key"
    if not path.exists():
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(Fernet.generate_key())
        except FileExistsError:
            pass
    return Fernet(path.read_bytes())


def encrypt(data: dict) -> str:
    return cipher().encrypt(json.dumps(data).encode()).decode()


def decrypt(data: str) -> dict:
    return json.loads(cipher().decrypt(data.encode())) if data else {}


def new_session(db) -> str:
    token = secrets.token_urlsafe(48)
    db.add(Session(token_hash=hashlib.sha256(token.encode()).hexdigest(),
                   expires_at=(datetime.now(timezone.utc) + timedelta(days=14)).isoformat()))
    return token


def require_admin(request: Request):
    if getattr(request.state, "desktop_authenticated", False):
        return
    token = request.cookies.get("anitrick_session", "")
    with session() as db:
        row = db.scalar(select(Session).where(Session.token_hash == hashlib.sha256(token.encode()).hexdigest()))
        if not row or datetime.fromisoformat(row.expires_at) < datetime.now(timezone.utc):
            raise HTTPException(401, "请先登录")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("X-Anitrick-Request") != "1":
        raise HTTPException(403, "请求校验失败，请刷新页面后重试")

