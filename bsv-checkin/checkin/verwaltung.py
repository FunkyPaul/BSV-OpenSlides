"""Verwaltung: Login-Link und QR-Code für jeden OpenSlides-Account.

Nur für Organisations-Admins und Superadmins (über OpenSlides angemeldet) oder
mit dem ``ADMIN_PASSWORD`` der Einrichtung.

Der Link meldet mit Benutzername + Initialpasswort an. Er funktioniert also,
solange das Passwort noch das initiale ist. Hat jemand sein Passwort geändert,
stellt „Auf initiales zurücksetzen“ das wieder her
(``user.reset_password_to_default``). Wird ein neues Initialpasswort erzeugt,
werden alte Links ungültig (der Link enthält einen Fingerabdruck davon).

Accounts mit Organisationsrolle (Account-Admin und höher) bekommen nur von
Superadmins (über OpenSlides angemeldet) einen Link. Inaktive und SSO-Accounts
bekommen nie einen.
"""

from __future__ import annotations

import logging
from functools import wraps

from flask import Response, abort, redirect, render_template, request, session, url_for

from . import pdf
from .tokens import account_login_path, check_account_token

log = logging.getLogger("bsv-checkin")


def register(app, os_client, secret: str, public_url: str, admin_password: str, current) -> None:
    def admin_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("admin"):  # Organisations-Admin in OpenSlides oder Passwort
                if not admin_password:
                    abort(404)
                return redirect(url_for("setup_login", next=request.path))
            if request.method == "POST" and request.form.get("csrf") != session.get("csrf"):
                abort(400)
            return view(*args, **kwargs)

        return wrapped

    def is_superadmin() -> bool:
        return session.get("sso_level") == "superadmin" and bool(session.get("sso_user"))

    def problem(a) -> str:
        """Why the current viewer gets no link for this account ('' = gets one)."""
        if a.org_level and not is_superadmin():
            return "Link nur für Superadmins"
        return a.link_problem

    def may_reset(a) -> bool:
        return a.is_active and not a.saml and (not a.org_level or is_superadmin())

    def link(a) -> str:
        return public_url + account_login_path(secret, a.user_id, a.default_password, a.org_level)

    def linkable(user_id: int):
        a = os_client.account(user_id)
        if not a or problem(a):
            abort(404)
        return a

    # ------------------------------------------------------ login (public)
    @app.get("/__checkin/k/<int:user_id>/<token>")
    def account_login(user_id: int, token: str):
        a = os_client.account(user_id)
        # Admin-Links gibt nur die Verwaltung eines Superadmins aus; der Token
        # enthält die Rolle, ein alter Link passt nach einem Rollenwechsel nicht.
        if not a or a.link_problem or not check_account_token(
            secret, user_id, a.default_password, token, a.org_level
        ):
            log.info("Account-Link: ungültig für user %s", user_id)
            return _fail("Dieser Link funktioniert nicht (mehr).")
        cookie = os_client.password_login(a.username, a.default_password)
        if not cookie:
            log.info("Account-Link: Passwort von user %s nicht mehr initial", user_id)
            return _fail(
                "Das Passwort dieses Accounts wurde geändert. Bitte die Orga bitten, "
                "es auf das initiale zurückzusetzen – dann funktioniert der Link wieder."
            )
        log.info("Account-Link ok: user %s", user_id)
        mid = current().meeting_id
        resp = redirect(f"{public_url}/{mid}" if mid in a.meeting_ids else f"{public_url}/")
        resp.headers.add("Set-Cookie", f"refreshId={cookie}; Path=/; Secure; HttpOnly; SameSite=Lax")
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    def _fail(text: str):
        return render_template("message.html", title="Anmeldung nicht möglich", text=text), 403

    # ------------------------------------------------------------- pages
    @app.get("/__checkin/verwaltung")
    @admin_required
    def admin_accounts():
        accounts = os_client.accounts()
        return render_template(
            "verwaltung.html",
            accounts=accounts,
            link=link,
            problem=problem,
            may_reset=may_reset,
            done=request.args.get("ok", "").split(":")[0],
            linked=sum(not problem(a) for a in accounts),
        )

    @app.get("/__checkin/verwaltung/qr/<int:user_id>")
    @admin_required
    def admin_account_qr(user_id: int):
        a = linkable(user_id)
        return render_template("verwaltung_qr.html", a=a, url=link(a))

    @app.get("/__checkin/verwaltung/qr/<int:user_id>.png")
    @admin_required
    def admin_account_qr_png(user_id: int):
        a = linkable(user_id)
        r = Response(pdf.qr_png(link(a), box_size=12), mimetype="image/png")
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.post("/__checkin/verwaltung/zuruecksetzen/<int:user_id>")
    @admin_required
    def admin_account_reset(user_id: int):
        a = os_client.account(user_id)
        if not a or not may_reset(a):
            abort(404)
        if a.default_password:
            os_client.reset_password_to_default(user_id)
            msg = "zurueckgesetzt"
        else:  # ohne Initialpasswort gibt es nichts zum Zurücksetzen: eins erzeugen
            os_client.generate_new_password(user_id)
            msg = "erzeugt"
        log.info("Verwaltung: Passwort von user %s %s", user_id, msg)
        back = request.form.get("back", "")
        if back == "qr":
            return redirect(url_for("admin_account_qr", user_id=user_id, ok=msg))
        return redirect(url_for("admin_accounts", ok=f"{msg}:{user_id}") + f"#k{user_id}")

