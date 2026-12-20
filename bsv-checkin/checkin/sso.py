"""Automatische Anmeldung über die OpenSlides-Sitzung + Knöpfe in OpenSlides.

Wer in OpenSlides angemeldet ist, hat das Cookie ``refreshId`` (Pfad ``/``), das
der Browser auch an ``/__checkin/`` schickt. Wir fragen damit beim
Auth-Dienst nach (``who-am-i``, wie der OpenSlides-Client selbst) und lesen die
Organisationsrolle des Accounts:

- Account-Admin (``can_manage_users``) und höher  -> Einlass
- Organisations-Admin (``can_manage_organization``) und Superadmin -> Einrichtung

Die Passwörter bleiben als Ersatzweg für alle anderen bestehen.

Die Knöpfe in OpenSlides kommen aus ``/__checkin/os-knoepfe.js``. nginx hängt
das Skript per ``sub_filter`` an die OpenSlides-Seite (siehe
``deploy/nginx-location.conf``). Damit der Service Worker des Clients die
geänderte ``index.html`` akzeptiert, liefert ``/__checkin/ngsw.json`` dessen
Manifest mit passendem Hash aus.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
from pathlib import Path

from flask import Response, jsonify, request, session

log = logging.getLogger("bsv-checkin")

COOKIE = "refreshId"
HELPER_LEVELS = {"can_manage_users", "can_manage_organization", "superadmin"}
ADMIN_LEVELS = {"can_manage_organization", "superadmin"}
RECHECK = 60  # Sekunden, bis die OpenSlides-Sitzung erneut geprüft wird
SCRIPT_TAG = b'<script src="/__checkin/os-knoepfe.js" defer></script>'
JS_PATH = Path(__file__).parent / "static" / "os-knoepfe.js"


def inject(html: bytes) -> bytes:
    """Exactly what nginx' sub_filter does to index.html (first </head> only)."""
    return html.replace(b"</head>", SCRIPT_TAG + b"</head>", 1)


def _fingerprint(cookie: str) -> str:
    return hashlib.sha256(cookie.encode()).hexdigest()[:16] if cookie else ""


def register(app, os_client) -> None:
    def resolve(cookie: str) -> tuple[int | None, str]:
        try:
            uid = os_client.who_am_i(cookie)
            return (uid, os_client.org_level(uid)) if uid else (None, "")
        except Exception as e:  # OpenSlides down: fall back to password login
            log.warning("SSO-Prüfung fehlgeschlagen: %s", e)
            return None, ""

    def grant(uid: int, level: str) -> None:
        csrf = session.get("csrf") or secrets.token_urlsafe(16)
        pw_admin = session.get("admin") and not session.get("sso_user")
        session.clear()
        session.permanent = True
        session.update(
            sso_user=uid,
            sso_level=level,
            sso_name=os_client.name_of(uid),
            helper=True,
            admin=bool(pw_admin or level in ADMIN_LEVELS),
            csrf=csrf,
        )

    @app.before_request
    def sso_check():
        path = request.path
        if not path.startswith(("/__checkin/helfer", "/__checkin/einrichtung", "/__checkin/verwaltung", "/__checkin/api/")):
            return
        cookie = request.cookies.get(COOKIE, "")
        fp, now = _fingerprint(cookie), time.time()
        fresh = session.get("sso_fp") == fp and now - session.get("sso_t", 0) < RECHECK
        if session.get("sso_user"):
            if fresh:
                return
            uid, level = resolve(cookie) if cookie else (None, "")
            if uid == session["sso_user"] and level in HELPER_LEVELS:
                grant(uid, level)
            else:  # in OpenSlides abgemeldet, Account gewechselt oder Rolle entzogen
                session.clear()
                if uid and level in HELPER_LEVELS:
                    grant(uid, level)
        else:
            if not cookie or fresh or (session.get("admin") and path != "/__checkin/api/rechte"):
                return
            uid, level = resolve(cookie)
            if uid and level in HELPER_LEVELS:
                grant(uid, level)
                log.info("SSO: user %s (%s) angemeldet", uid, level)
        session["sso_fp"], session["sso_t"] = fp, now

    @app.get("/__checkin/api/rechte")
    def sso_rights():
        sso = bool(session.get("sso_user"))
        r = jsonify(
            einlass=sso and bool(session.get("helper")),
            einrichtung=sso and bool(session.get("admin")),
            verwaltung=sso and bool(session.get("admin")),
        )
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.get("/__checkin/os-knoepfe.js")
    def sso_script():
        r = Response(JS_PATH.read_bytes(), mimetype="application/javascript")
        r.headers["Cache-Control"] = "no-cache"
        return r

    @app.get("/__checkin/ngsw.json")
    def sso_ngsw():
        """OpenSlides' service-worker manifest with the hash of the patched index.html."""
        try:
            manifest = json.loads(os_client.raw("/ngsw.json"))
            index = inject(os_client.raw("/index.html"))
        except Exception as e:
            log.warning("ngsw.json nicht erzeugt: %s", e)
            return Response("upstream error", status=502)
        manifest.setdefault("hashTable", {})["/index.html"] = hashlib.sha1(index).hexdigest()
        r = Response(json.dumps(manifest), mimetype="application/json")
        r.headers["Cache-Control"] = "no-cache"
        return r
