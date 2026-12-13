# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
import base64
import hashlib
import threading
import time
import bcrypt
import jwt
from datetime import datetime, timedelta, timezone
from cryptography.fernet import Fernet
from .config import SECRET_KEY


def _derive(purpose: str) -> bytes:
    return hashlib.sha256(f"{purpose}:{SECRET_KEY}".encode()).digest()


# Saved database passwords keep the original key derivation so existing installs can still
# decrypt them. Session tokens use a separate derived key.
def _fernet():
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(SECRET_KEY.encode()).digest()))


_JWT_KEY = _derive("jwt")


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(value: str) -> str:
    return _fernet().decrypt(value.encode()).decode()


def _pw(password: str) -> bytes:
    # bcrypt uses only the first 72 bytes; bcrypt 5 raises instead of truncating, so truncate
    # here exactly as earlier versions did (keeps existing hashes valid).
    return password.encode()[:72]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_pw(password), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(_pw(password), hashed.encode())
    except Exception:
        return False


def create_token(subject: str) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": subject, "iat": now, "exp": now + timedelta(hours=12)}, _JWT_KEY, algorithm="HS256")


def read_token(token: str) -> str:
    return str(jwt.decode(token, _JWT_KEY, algorithms=["HS256"])["sub"])


class LoginLimiter:
    """At most `limit` failed sign-ins per client address in `window` seconds."""

    def __init__(self, limit=8, window=300):
        self.limit, self.window = limit, window
        self.failures: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def _recent(self, key):
        cutoff = time.time() - self.window
        items = [t for t in self.failures.get(key, []) if t > cutoff]
        self.failures[key] = items
        return items

    def blocked(self, key) -> bool:
        with self.lock:
            return len(self._recent(key)) >= self.limit

    def fail(self, key):
        with self.lock:
            self._recent(key).append(time.time())

    def reset(self, key):
        with self.lock:
            self.failures.pop(key, None)


login_limiter = LoginLimiter()
