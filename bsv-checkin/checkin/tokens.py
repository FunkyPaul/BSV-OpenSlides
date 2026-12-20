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


# ------------------------------------------------------- account links (Verwaltung)
# Bound to the account's initial password: a new initial password makes old
# links invalid, while "auf initiales zurücksetzen" keeps them working.
# Also bound to the organization role: a link made before someone became an
# admin (or stopped being one) no longer works.
def _account_mac(secret: str, user_id: int, default_password: str, role: str = "") -> str:
    pw = hashlib.sha256(default_password.encode()).hexdigest()
    msg = (f"konto:{user_id}:{pw}" + (f":{role}" if role else "")).encode()
    return base64.b32encode(hmac.new(secret.encode(), msg, hashlib.sha256).digest()[:15]).decode().lower()


def check_account_token(
    secret: str, user_id: int, default_password: str, token: str, role: str = ""
) -> bool:
    if not default_password:
        return False
    return hmac.compare_digest(_account_mac(secret, user_id, default_password, role), token.lower())


def account_login_path(secret: str, user_id: int, default_password: str, role: str = "") -> str:
    return f"/__checkin/k/{user_id}/{_account_mac(secret, user_id, default_password, role)}"
