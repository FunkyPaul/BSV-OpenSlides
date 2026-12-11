"""Stateless QR login tokens.

token = HMAC(secret, "<meeting_id>:<user_id>"), so nothing has to be stored.
Changing CHECKIN_SECRET invalidates every printed QR code at once.
"""

from __future__ import annotations

import base64
import hashlib
import hmac


def make_token(secret: str, meeting_id: int, user_id: int) -> str:
    mac = hmac.new(secret.encode(), f"{meeting_id}:{user_id}".encode(), hashlib.sha256).digest()
    return base64.b32encode(mac[:15]).decode().lower()  # 24 chars, URL- and QR-friendly


def check_token(secret: str, meeting_id: int, user_id: int, token: str) -> bool:
    return hmac.compare_digest(make_token(secret, meeting_id, user_id), token.lower())


def login_path(secret: str, meeting_id: int, user_id: int) -> str:
    return f"/__checkin/q/{user_id}/{make_token(secret, meeting_id, user_id)}"
