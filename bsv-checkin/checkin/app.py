"""BSV Check-in: QR login, print pack and helper page for OpenSlides 4.

Runs next to OpenSlides behind the same nginx host, under /__checkin/.
"""

from __future__ import annotations

import io
import logging
import os
import secrets
import time
from pathlib import Path
from dataclasses import dataclass
from functools import wraps

from flask import (
    Flask,
    Response,
    abort,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from . import einrichtung, pdf, sso, verwaltung
from .active import DEFAULT_PATH as DEFAULT_ACTIVE_PATH, ActiveMeeting, read_active
from .openslides import OpenSlidesClient, OpenSlidesError, Participant
from .tokens import check_token, login_path

log = logging.getLogger("bsv-checkin")


@dataclass
class Config:
    os_url: str
    os_verify_tls: bool
    os_admin_user: str
    os_admin_pass: str
    meeting_id: int
    group_delegates: int
    group_guests: int
    public_url: str
    checkin_secret: str
    helper_password: str
    flask_secret: str
    admin_password: str = ""  # optional: Bereich „Veranstaltung einrichten“
    # aktuelle BDK (gemeinsam mit dem Webhook); leer = nur config.env
    active_file: str = ""

    @classmethod
    def from_env(cls) -> "Config":
        def need(name: str) -> str:
            v = os.environ.get(name, "").strip()
            if not v:
                raise RuntimeError(f"Konfiguration fehlt: {name}")
            return v

        return cls(
            os_url=need("OS_URL"),
            os_verify_tls=os.environ.get("OS_VERIFY_TLS", "1") not in ("0", "false", "no"),
            os_admin_user=os.environ.get("OS_ADMIN_USER", "superadmin"),
            os_admin_pass=need("OS_ADMIN_PASS"),
            meeting_id=int(need("MEETING_ID")),
            group_delegates=int(need("GROUP_DELEGATES")),
            group_guests=int(need("GROUP_GUESTS")),
            public_url=need("PUBLIC_URL").rstrip("/"),
            checkin_secret=need("CHECKIN_SECRET"),
            helper_password=need("HELPER_PASSWORD"),
            flask_secret=need("FLASK_SECRET_KEY"),
            admin_password=os.environ.get("ADMIN_PASSWORD", "").strip(),
            active_file=os.environ.get("ACTIVE_MEETING_FILE", str(DEFAULT_ACTIVE_PATH)).strip(),
        )


def create_app(config: Config | None = None, client: OpenSlidesClient | None = None) -> Flask:
    cfg = config or Config.from_env()
    os_client = client or OpenSlidesClient(
        cfg.os_url, cfg.os_admin_user, cfg.os_admin_pass, verify_tls=cfg.os_verify_tls
    )

    app = Flask(__name__)
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # behind nginx
    app.secret_key = cfg.flask_secret
    app.config.update(
        SESSION_COOKIE_NAME="bsv_checkin",
        SESSION_COOKIE_PATH="/__checkin",
        SESSION_COOKIE_SECURE=cfg.public_url.startswith("https"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=12 * 3600,
    )
    fallback = ActiveMeeting(cfg.meeting_id, cfg.group_delegates, cfg.group_guests)
    active_path = Path(cfg.active_file) if cfg.active_file else None

    def cur() -> ActiveMeeting:
        """Current BDK, re-read on every request (switchable on the setup page)."""
        return read_active(active_path, fallback)

    # ----------------------------------------------------------- helpers
    def role(p: Participant) -> str:
        if cur().group_delegates in p.group_ids:
            return "Delegierte*r"
        if cur().group_guests in p.group_ids:
            return "Gast"
        return "Teilnehmer*in"

    def login_url(user_id: int) -> str:
        return cfg.public_url + login_path(cfg.checkin_secret, cur().meeting_id, user_id)

    def may_qr_login(p: Participant | None) -> bool:
        # Never allow QR login for admins or people outside delegates/guests.
        a = cur()
        return bool(p and not p.is_admin and {a.group_delegates, a.group_guests}.intersection(p.group_ids))

    def helper_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("helper"):
                return redirect(url_for("helper_login", next=request.path))
            if request.method == "POST" and request.form.get("csrf") != session.get("csrf"):
                abort(400)
            return view(*args, **kwargs)

        return wrapped

    # Anmeldung über die OpenSlides-Sitzung (Account-Admins und höher)
    sso.register(app, os_client)

    @app.context_processor
    def inject():
        return {
            "csrf": session.get("csrf", ""),
            "meeting_id": cur().meeting_id,
            "is_admin": bool(session.get("admin")),
            "sso_name": session.get("sso_name", "") if session.get("sso_user") else "",
            "sso": bool(session.get("sso_user")),
            "os_url": cfg.public_url,
        }

    @app.errorhandler(OpenSlidesError)
    def os_error(e: OpenSlidesError):
        log.warning("OpenSlides-Fehler: %s", e)
        return render_template("message.html", title="Fehler", text=f"OpenSlides meldet: {e}"), 502

    # ----------------------------------------------------- QR login (public)
    @app.get("/__checkin/q/<int:user_id>/<token>")
    def qr_login(user_id: int, token: str):
        if not check_token(cfg.checkin_secret, cur().meeting_id, user_id, token):
            log.info("QR-Login: ungültiger Code für user %s", user_id)
            return _fail()
        p = os_client.participant(cur().meeting_id, user_id)
        if not may_qr_login(p):
            log.info("QR-Login: user %s nicht erlaubt", user_id)
            return _fail()
        assert p is not None
        try:
            cookie = os_client.login_as(p.user_id, p.username)
        except OpenSlidesError as e:
            log.warning("QR-Login user %s fehlgeschlagen: %s", user_id, e)
            return _fail()
        try:
            os_client.set_present(cur().meeting_id, p.user_id, True)
        except OpenSlidesError as e:  # login still works, presence is a bonus
            log.warning("Anwesenheit für user %s nicht gesetzt: %s", user_id, e)
        log.info("QR-Login ok: user %s", user_id)
        resp = redirect(f"{cfg.public_url}/{cur().meeting_id}")
        resp.headers.add(
            "Set-Cookie", f"refreshId={cookie}; Path=/; Secure; HttpOnly; SameSite=Lax"
        )
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    def _fail():
        return (
            render_template(
                "message.html",
                title="Anmeldung nicht möglich",
                text="Dieser QR-Code funktioniert nicht. Bitte melde dich kurz beim Einlass.",
            ),
            403,
        )

    # -------------------------------------------------------- helper area
    @app.route("/__checkin/helfer/login", methods=["GET", "POST"])
    def helper_login():
        error = None
        nxt = request.args.get("next", "")
        if session.get("helper"):  # z. B. schon über OpenSlides angemeldet
            return redirect(nxt if nxt.startswith("/__checkin/") else url_for("helper_index"))
        if request.method == "POST":
            if secrets.compare_digest(request.form.get("password", ""), cfg.helper_password):
                session.clear()
                session.permanent = True
                session["helper"] = True
                session["csrf"] = secrets.token_urlsafe(16)
                return redirect(nxt if nxt.startswith("/__checkin/") else url_for("helper_index"))
            time.sleep(1.5)  # slow down guessing
            error = "Falsches Passwort"
            log.info("Helfer-Login fehlgeschlagen von %s", request.remote_addr)
        return render_template("login.html", error=error)

    @app.post("/__checkin/helfer/logout")
    @helper_required
    def helper_logout():
        was_sso = bool(session.get("sso_user"))
        session.clear()
        # Über OpenSlides angemeldet: zurück dorthin (Abmelden geht in OpenSlides)
        return redirect(cfg.public_url + "/" if was_sso else url_for("helper_login"))

    @app.get("/__checkin/helfer")
    @helper_required
    def helper_index():
        people = os_client.participants(cur().meeting_id)
        people = [p for p in people if not p.is_admin]
        return render_template(
            "helper.html",
            people=people,
            role=role,
            meeting_name=os_client.meeting_name(cur().meeting_id),
            present_count=sum(p.present for p in people),
        )

    @app.get("/__checkin/helfer/qr/<int:user_id>")
    @helper_required
    def helper_qr(user_id: int):
        p = os_client.participant(cur().meeting_id, user_id)
        if not may_qr_login(p):
            abort(404)
        return render_template("qr.html", p=p, role=role(p), new=request.args.get("neu"))

    @app.get("/__checkin/helfer/qr/<int:user_id>.png")
    @helper_required
    def helper_qr_png(user_id: int):
        p = os_client.participant(cur().meeting_id, user_id)
        if not may_qr_login(p):
            abort(404)
        r = Response(pdf.qr_png(login_url(user_id), box_size=12), mimetype="image/png")
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.post("/__checkin/helfer/anwesend/<int:user_id>")
    @helper_required
    def helper_present(user_id: int):
        os_client.set_present(cur().meeting_id, user_id, request.form.get("present") == "1")
        return redirect(url_for("helper_index") + f"#u{user_id}")

    @app.route("/__checkin/helfer/neu", methods=["GET", "POST"])
    @helper_required
    def helper_new():
        error = None
        form = request.form
        if request.method == "POST":
            first, last = form.get("first_name", "").strip(), form.get("last_name", "").strip()
            school = form.get("school", "").strip()
            group = cur().group_guests if form.get("group") == "gast" else cur().group_delegates
            if not first or not last:
                error = "Bitte Vor- und Nachnamen eintragen."
            else:
                uid = os_client.create_participant(cur().meeting_id, first, last, group, school)
                log.info("Nachmeldung angelegt: user %s", uid)
                return redirect(url_for("helper_qr", user_id=uid, neu=1))
        try:
            schools = os_client.structure_level_names(cur().meeting_id)
        except OpenSlidesError as e:  # suggestions are a convenience only
            log.warning("Schulliste nicht geladen: %s", e)
            schools = []
        return render_template("new.html", error=error, form=form, schools=schools)

    @app.get("/__checkin/helfer/druck.pdf")
    @helper_required
    def helper_print_all():
        ids = {int(i) for i in request.args.get("ids", "").split(",") if i.isdigit()}
        people = [
            p
            for p in os_client.participants(cur().meeting_id)
            if may_qr_login(p) and (not ids or p.user_id in ids)
        ]
        data = pdf.render(
            ((p, role(p), login_url(p.user_id)) for p in people),
            os_client.meeting_name(cur().meeting_id),
        )
        name = "mandate.pdf" if len(people) != 1 else f"mandat-{people[0].user_id}.pdf"
        r = send_file(io.BytesIO(data), mimetype="application/pdf", download_name=name)
        r.headers["Cache-Control"] = "no-store"
        return r

    einrichtung.register(app, os_client, cfg.admin_password, active_path=active_path, current=cur)

    verwaltung.register(
        app, os_client, cfg.checkin_secret, cfg.public_url, cfg.admin_password, current=cur
    )

    @app.get("/__checkin/health")
    def health():
        return {"ok": True}

    return app
