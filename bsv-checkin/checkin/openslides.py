"""Small client for the OpenSlides 4 HTTP API (auth, action, autoupdate).

Only uses the official, public endpoints, so OpenSlides itself stays
unmodified and can be updated as usual.
"""

from __future__ import annotations

import re
import secrets
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any

import requests

AUTH_HEADER = "authentication"
REFRESH_COOKIE = "refreshId"
TOKEN_MAX_AGE = 240  # access tokens live 10 min; re-login well before that


class OpenSlidesError(Exception):
    pass


_TRANSLIT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "ı": "i", "ø": "o", "æ": "ae", "ł": "l"})


def _ascii(text: str) -> str:
    text = text.lower().translate(_TRANSLIT)
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def base_username(first_name: str, last_name: str) -> str:
    """BSV scheme like the website form: v.nachname (lower case).

    Umlauts are transliterated (ä->ae ...), spaces in the last name become
    dots, everything except a-z 0-9 . _ - is dropped.
    """
    first = _ascii(first_name.strip())
    last = _ascii(last_name.strip())
    initial = next((ch for ch in first if ch.isalnum()), "")
    name = f"{initial}.{last}" if initial else last
    name = re.sub(r"\s+", ".", name)
    return re.sub(r"[^a-z0-9._-]", "", name) or "teilnehmer"


@dataclass
class Participant:
    user_id: int
    meeting_user_id: int
    first_name: str
    last_name: str
    username: str
    school: str
    group_ids: list[int]
    present: bool
    is_admin: bool = False

    @property
    def name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip() or self.username


ACCOUNT_FIELDS = (
    "username",
    "first_name",
    "last_name",
    "default_password",
    "organization_management_level",
    "is_active",
    "saml_id",
    "meeting_ids",
)


@dataclass
class Account:
    user_id: int
    username: str
    first_name: str
    last_name: str
    default_password: str
    org_level: str
    is_active: bool
    saml: bool
    meeting_ids: list[int]

    @property
    def name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip() or self.username

    @property
    def link_problem(self) -> str:
        """Why this account gets no login link ('' = it gets one).

        Accounts with an organization role are checked by the Verwaltung
        itself (only superadmins get links for them).
        """
        if not self.is_active:
            return "inaktiv"
        if self.saml:
            return "SSO-Account – kein Passwort"
        if not self.default_password:
            return "kein Initialpasswort"
        return ""


@dataclass
class OpenSlidesClient:
    base_url: str
    admin_user: str
    admin_password: str
    verify_tls: bool = True
    timeout: float = 15
    _session: requests.Session | None = field(default=None, repr=False)
    _token: str | None = field(default=None, repr=False)
    _token_time: float = field(default=0.0, repr=False)

    # ------------------------------------------------------------------ auth
    def __post_init__(self) -> None:
        if not self.verify_tls:
            # internal OpenSlides proxy uses a self-signed cert; don't spam the journal
            import urllib3

            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def _new_session(self) -> requests.Session:
        s = requests.Session()
        s.verify = self.verify_tls
        return s

    def _url(self, path: str) -> str:
        return self.base_url.rstrip("/") + path

    def _login(self) -> None:
        self._session = self._new_session()
        r = self._session.post(
            self._url("/system/auth/login"),
            json={"username": self.admin_user, "password": self.admin_password},
            timeout=self.timeout,
        )
        if r.status_code != 200 or AUTH_HEADER not in r.headers:
            raise OpenSlidesError(f"Admin-Login fehlgeschlagen (HTTP {r.status_code})")
        self._token = r.headers[AUTH_HEADER]
        self._token_time = time.monotonic()

    def _admin(self) -> requests.Session:
        if self._session is None or time.monotonic() - self._token_time > TOKEN_MAX_AGE:
            self._login()
        assert self._session is not None
        return self._session

    def _headers(self) -> dict[str, str]:
        return {AUTH_HEADER: self._token or ""}

    # --------------------------------------------------------------- actions
    def action(self, name: str, data: list[dict[str, Any]]) -> list[Any]:
        s = self._admin()
        r = s.post(
            self._url("/system/action/handle_request"),
            json=[{"action": name, "data": data}],
            headers=self._headers(),
            timeout=self.timeout,
        )
        try:
            body = r.json()
        except ValueError:
            raise OpenSlidesError(f"{name}: HTTP {r.status_code}")
        if r.status_code != 200 or not body.get("success"):
            raise OpenSlidesError(f"{name}: {body.get('message', r.status_code)}")
        return body.get("results", [[]])[0] or []

    # ------------------------------------------------------------ autoupdate
    def get(self, keys: list[str]) -> dict[str, Any]:
        if not keys:
            return {}
        s = self._admin()
        out: dict[str, Any] = {}
        # keep URLs short: chunk the keys
        for i in range(0, len(keys), 150):
            r = s.get(
                self._url("/system/autoupdate"),
                params={"single": "1", "k": ",".join(keys[i : i + 150])},
                headers=self._headers(),
                timeout=self.timeout,
            )
            if r.status_code != 200:
                raise OpenSlidesError(f"autoupdate: HTTP {r.status_code}")
            out.update(r.json())
        return out

    # ---------------------------------------------------------- domain logic
    def meeting_name(self, meeting_id: int) -> str:
        return self.get([f"meeting/{meeting_id}/name"]).get(f"meeting/{meeting_id}/name", "")

    def participants(self, meeting_id: int) -> list[Participant]:
        meeting = self.get(
            [f"meeting/{meeting_id}/meeting_user_ids", f"meeting/{meeting_id}/admin_group_id"]
        )
        mu_ids = meeting.get(f"meeting/{meeting_id}/meeting_user_ids") or []
        admin_group = meeting.get(f"meeting/{meeting_id}/admin_group_id")
        mu_fields = ["user_id", "group_ids", "structure_level_ids"]
        mu = self.get([f"meeting_user/{i}/{f}" for i in mu_ids for f in mu_fields])
        user_ids = [mu.get(f"meeting_user/{i}/user_id") for i in mu_ids]
        u_fields = [
            "first_name",
            "last_name",
            "username",
            "is_present_in_meeting_ids",
            "organization_management_level",
        ]
        users = self.get([f"user/{u}/{f}" for u in user_ids if u for f in u_fields])
        sl_ids = {
            sid for i in mu_ids for sid in (mu.get(f"meeting_user/{i}/structure_level_ids") or [])
        }
        sl = self.get([f"structure_level/{s}/name" for s in sl_ids])

        result = []
        for i, uid in zip(mu_ids, user_ids):
            if not uid:
                continue
            sls = mu.get(f"meeting_user/{i}/structure_level_ids") or []
            school = ", ".join(sl.get(f"structure_level/{s}/name", "") for s in sls)
            result.append(
                Participant(
                    user_id=uid,
                    meeting_user_id=i,
                    first_name=users.get(f"user/{uid}/first_name") or "",
                    last_name=users.get(f"user/{uid}/last_name") or "",
                    username=users.get(f"user/{uid}/username") or "",
                    school=school,
                    group_ids=mu.get(f"meeting_user/{i}/group_ids") or [],
                    present=meeting_id
                    in (users.get(f"user/{uid}/is_present_in_meeting_ids") or []),
                    is_admin=bool(users.get(f"user/{uid}/organization_management_level"))
                    or admin_group in (mu.get(f"meeting_user/{i}/group_ids") or []),
                )
            )
        result.sort(key=lambda p: (p.school.lower() or "~", p.last_name.lower(), p.first_name.lower()))
        return result

    def participant(self, meeting_id: int, user_id: int) -> Participant | None:
        for p in self.participants(meeting_id):
            if p.user_id == user_id:
                return p
        return None

    def structure_level_names(self, meeting_id: int) -> list[str]:
        """Names of all structure levels ('Schulen') of the meeting, sorted."""
        ids = self.get([f"meeting/{meeting_id}/structure_level_ids"]).get(
            f"meeting/{meeting_id}/structure_level_ids"
        ) or []
        names = self.get([f"structure_level/{i}/name" for i in ids])
        return sorted(
            {n.strip() for n in names.values() if isinstance(n, str) and n.strip()},
            key=str.lower,
        )

    def structure_level_id(self, meeting_id: int, name: str) -> int:
        """Find the structure level (used as 'Schule') by name, create if missing."""
        ids = self.get([f"meeting/{meeting_id}/structure_level_ids"]).get(
            f"meeting/{meeting_id}/structure_level_ids"
        ) or []
        names = self.get([f"structure_level/{i}/name" for i in ids])
        for i in ids:
            if (names.get(f"structure_level/{i}/name") or "").strip().lower() == name.strip().lower():
                return i
        res = self.action("structure_level.create", [{"meeting_id": meeting_id, "name": name.strip()}])
        return res[0]["id"]

    def create_participant(
        self, meeting_id: int, first_name: str, last_name: str, group_id: int, school: str = ""
    ) -> int:
        data: dict[str, Any] = {
            "first_name": first_name.strip(),
            "last_name": last_name.strip(),
            "meeting_id": meeting_id,
            "group_ids": [group_id],
        }
        if school.strip():
            data["structure_level_ids"] = [self.structure_level_id(meeting_id, school)]
        base = base_username(first_name, last_name)
        # collisions get a number appended, like the website form: v.name2, v.name3 ...
        for n in [""] + [str(i) for i in range(2, 100)]:
            data["username"] = f"{base}{n}"
            try:
                res = self.action("user.create", [data])
            except OpenSlidesError as e:
                if "already exists" in str(e):
                    continue
                raise
            return res[0]["id"]
        raise OpenSlidesError(f"Kein freier Benutzername für {base}")

    def set_present(self, meeting_id: int, user_id: int, present: bool = True) -> None:
        self.action(
            "user.set_present", [{"id": user_id, "meeting_id": meeting_id, "present": present}]
        )

    def password_login(self, username: str, password: str) -> str | None:
        """Log in as a user; raw refreshId cookie value, None if the password is wrong."""
        r = self._new_session().post(
            self._url("/system/auth/login"),
            json={"username": username, "password": password},
            timeout=self.timeout,
        )
        cookie = r.cookies.get(REFRESH_COOKIE)
        return cookie if r.status_code == 200 and cookie else None

    def login_as(self, user_id: int, username: str) -> str:
        """Log a participant in without a known password.

        Tries the initial password first, so the account link of the
        Verwaltung keeps working. If it no longer matches, the password is
        reset to the initial one; accounts without an initial password get a
        fresh random password (nobody ever sees it). Returns the raw refreshId
        cookie value that the browser needs.
        """
        default = self.default_password(user_id)
        if default:
            cookie = self.password_login(username, default)
            if cookie:
                return cookie
            self.reset_password_to_default(user_id)
            password = default
        else:
            password = secrets.token_urlsafe(24)
            self.action("user.set_password", [{"id": user_id, "password": password}])
        cookie = self.password_login(username, password)
        if not cookie:
            raise OpenSlidesError("Login für Teilnehmer fehlgeschlagen")
        return cookie

    # ------------------------------------------------------------- accounts
    def default_password(self, user_id: int) -> str:
        return self.get([f"user/{user_id}/default_password"]).get(
            f"user/{user_id}/default_password"
        ) or ""

    def accounts(self, user_ids: list[int] | None = None) -> list[Account]:
        """All accounts of the organization (or the given ones), sorted by name."""
        if user_ids is None:
            user_ids = self.get(["organization/1/user_ids"]).get("organization/1/user_ids") or []
        d = self.get([f"user/{u}/{f}" for u in user_ids for f in ACCOUNT_FIELDS])
        out = []
        for u in user_ids:
            if f"user/{u}/username" not in d:
                continue  # deleted or not visible
            g = lambda f: d.get(f"user/{u}/{f}")  # noqa: E731
            out.append(
                Account(
                    user_id=u,
                    username=g("username") or "",
                    first_name=g("first_name") or "",
                    last_name=g("last_name") or "",
                    default_password=g("default_password") or "",
                    org_level=g("organization_management_level") or "",
                    is_active=g("is_active") is not False,
                    saml=bool(g("saml_id")),
                    meeting_ids=g("meeting_ids") or [],
                )
            )
        out.sort(key=lambda a: (a.last_name.lower() or a.username.lower(), a.first_name.lower()))
        return out

    def account(self, user_id: int) -> Account | None:
        found = self.accounts([user_id])
        return found[0] if found else None

    def reset_password_to_default(self, user_id: int) -> None:
        self.action("user.reset_password_to_default", [{"id": user_id}])

    def generate_new_password(self, user_id: int) -> None:
        """New random initial password, also set as current password."""
        self.action("user.generate_new_password", [{"id": user_id}])

    # ------------------------------------------------------------------ SSO
    def who_am_i(self, refresh_cookie: str) -> int | None:
        """User id behind a browser's OpenSlides refreshId cookie, None if not logged in.

        Asks the auth service exactly like the OpenSlides client does on page
        load. The cookie is only forwarded, never stored.
        """
        if not refresh_cookie:
            return None
        r = self._new_session().post(
            self._url("/system/auth/who-am-i"),
            headers={"Cookie": f"{REFRESH_COOKIE}={refresh_cookie}"},
            timeout=self.timeout,
        )
        token = r.headers.get(AUTH_HEADER, "")
        if r.status_code != 200 or not token:
            return None  # anonymous / expired / logged out
        return _user_id_from_token(token)

    def org_level(self, user_id: int) -> str:
        """organization_management_level of an active user ('' if none/inactive)."""
        d = self.get(
            [f"user/{user_id}/organization_management_level", f"user/{user_id}/is_active"]
        )
        if d.get(f"user/{user_id}/is_active") is False:
            return ""
        return d.get(f"user/{user_id}/organization_management_level") or ""

    def name_of(self, user_id: int) -> str:
        keys = [f"user/{user_id}/{f}" for f in ("first_name", "last_name", "username")]
        d = self.get(keys)
        full = f"{d.get(keys[0]) or ''} {d.get(keys[1]) or ''}".strip()
        return full or d.get(keys[2]) or ""

    def raw(self, path: str) -> bytes:
        """Unauthenticated GET of a static OpenSlides file (e.g. /ngsw.json)."""
        r = self._new_session().get(self._url(path), timeout=self.timeout)
        if r.status_code != 200:
            raise OpenSlidesError(f"{path}: HTTP {r.status_code}")
        return r.content


def _user_id_from_token(token: str) -> int | None:
    """Read userId from an access token the auth service just handed us.

    The token comes straight from the auth service over our own connection,
    so the payload is trusted without verifying the signature.
    """
    import base64
    import json

    try:
        payload = token.split(" ", 1)[-1].split(".")[1]
        payload += "=" * (-len(payload) % 4)
        uid = json.loads(base64.urlsafe_b64decode(payload)).get("userId")
    except (IndexError, ValueError):
        return None
    return uid if isinstance(uid, int) and uid > 0 else None
