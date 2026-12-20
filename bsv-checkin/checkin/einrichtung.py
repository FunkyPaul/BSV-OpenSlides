"""Veranstaltung einrichten: BDK-Vorlage anwenden, neue BDK anlegen, Tagesordnung.

Alles läuft über die offizielle OpenSlides-Action-API. Die Vorlage liegt in
``data/vorlage.json`` (Gruppen + Rechte, Schulen als Gliederungsebenen mit
Regionsfarben, Einstellungen, Vorstandstitel, feste Accounts).

Ablauf immer: Zustand lesen -> Plan (Liste von Schritten) anzeigen -> nur die
angehakten Schritte ausführen. Der Plan wird beim Ausführen neu berechnet, die
Schritt-Schlüssel sind stabil. Dadurch ist alles idempotent: ein zweiter Lauf
findet nichts mehr zu tun. Gelöscht wird nur, was ausdrücklich angehakt wird.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

VORLAGE_PATH = Path(__file__).parent / "data" / "vorlage.json"
NEXT_OK = ("/__checkin/einrichtung", "/__checkin/verwaltung")  # nach dem Login dorthin zurück
TZ = ZoneInfo("Europe/Berlin")


def load_vorlage(path: Path = VORLAGE_PATH) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def norm(name: str) -> str:
    """Schulnamen vergleichbar machen: klein, ohne Leer-/Bindestriche/Punkte."""
    return re.sub(r"[^0-9a-zäöüß]", "", (name or "").lower())


def bdk_number(meeting_name: str) -> int | None:
    m = re.search(r"(\d+)\s*\.\s*BDK", meeting_name or "", re.IGNORECASE)
    return int(m.group(1)) if m else None


# --------------------------------------------------------------------- state
def _chunked_get(client, keys: list[str]) -> dict[str, Any]:
    return client.get(keys) if keys else {}


def list_meetings(client) -> list[dict[str, Any]]:
    org = client.get(["organization/1/active_meeting_ids", "organization/1/committee_ids"])
    mids = org.get("organization/1/active_meeting_ids") or []
    cids = org.get("organization/1/committee_ids") or []
    d = _chunked_get(
        client,
        [f"meeting/{m}/{f}" for m in mids for f in ("name", "committee_id", "start_time")]
        + [f"committee/{c}/name" for c in cids],
    )
    out = [
        {
            "id": m,
            "name": d.get(f"meeting/{m}/name") or f"Veranstaltung {m}",
            "committee": d.get(f"committee/{d.get(f'meeting/{m}/committee_id')}/name") or "",
            "start_time": d.get(f"meeting/{m}/start_time"),
        }
        for m in mids
    ]
    out.sort(key=lambda x: x["start_time"] or 0, reverse=True)
    return out


def list_committees(client) -> list[dict[str, Any]]:
    cids = client.get(["organization/1/committee_ids"]).get("organization/1/committee_ids") or []
    d = _chunked_get(client, [f"committee/{c}/name" for c in cids])
    return [{"id": c, "name": d.get(f"committee/{c}/name") or str(c)} for c in cids]


def read_state(client, meeting_id: int, vorlage: dict[str, Any]) -> dict[str, Any]:
    settings = list(vorlage["einstellungen"]) + list(vorlage["einstellungen_mit_nummer"])
    mf = ["name", "group_ids", "structure_level_ids", "admin_group_id", "default_group_id",
          "anonymous_group_id"] + settings
    md = client.get([f"meeting/{meeting_id}/{f}" for f in mf])
    if not md.get(f"meeting/{meeting_id}/name") and not md.get(f"meeting/{meeting_id}/group_ids"):
        raise LookupError(f"Veranstaltung {meeting_id} nicht gefunden")
    meeting = {f: md.get(f"meeting/{meeting_id}/{f}") for f in mf}
    meeting["id"] = meeting_id

    gids = meeting["group_ids"] or []
    gd = _chunked_get(
        client, [f"group/{g}/{f}" for g in gids for f in ("name", "permissions", "meeting_user_ids")]
    )
    groups = [
        {
            "id": g,
            "name": gd.get(f"group/{g}/name") or "",
            "permissions": sorted(gd.get(f"group/{g}/permissions") or []),
            "members": len(gd.get(f"group/{g}/meeting_user_ids") or []),
        }
        for g in gids
    ]

    sids = meeting["structure_level_ids"] or []
    sd = _chunked_get(client, [f"structure_level/{s}/{f}" for s in sids for f in ("name", "color")])
    levels = [
        {"id": s, "name": sd.get(f"structure_level/{s}/name") or "",
         "color": (sd.get(f"structure_level/{s}/color") or "").lower()}
        for s in sids
    ]

    uids = client.get(["organization/1/user_ids"]).get("organization/1/user_ids") or []
    uf = ("username", "first_name", "last_name", "title", "is_active", "meeting_user_ids")
    ud = _chunked_get(client, [f"user/{u}/{f}" for u in uids for f in uf])
    users = [{"id": u, **{f: ud.get(f"user/{u}/{f}") for f in uf}} for u in uids]

    # Gruppen in diesem Meeting nur für Kandidaten (Titel/feste Accounts) lesen
    cand = [u for u in users if _target_group(u, vorlage)]
    mu_ids = [m for u in cand for m in (u["meeting_user_ids"] or [])]
    mud = _chunked_get(client, [f"meeting_user/{m}/{f}" for m in mu_ids for f in ("meeting_id", "group_ids")])
    for u in users:
        u["meeting_group_ids"] = None
        for m in u.get("meeting_user_ids") or []:
            if mud.get(f"meeting_user/{m}/meeting_id") == meeting_id:
                u["meeting_group_ids"] = mud.get(f"meeting_user/{m}/group_ids") or []
    return {"meeting": meeting, "groups": groups, "levels": levels, "users": users}


def display_name(u: dict[str, Any]) -> str:
    n = f"{u.get('first_name') or ''} {u.get('last_name') or ''}".strip()
    return n or u.get("username") or f"User {u.get('id')}"


def _target_group(u: dict[str, Any], vorlage: dict[str, Any]) -> str | None:
    if u.get("is_active") is False:
        return None
    names = {(u.get("username") or "").lower(), (u.get("first_name") or "").lower(),
             display_name(u).lower()}
    for acc in vorlage["feste_accounts"]:
        if names & {n.lower() for n in acc["namen"]}:
            return acc["gruppe"]
    title = (u.get("title") or "").strip().lower()
    if title and title in {t.lower() for t in vorlage["vorstand_titel"]}:
        return vorlage["vorstand_gruppe"]
    return None


# ---------------------------------------------------------------------- plan
@dataclass
class Step:
    key: str
    section: str
    text: str
    kind: str
    data: dict[str, Any] = field(default_factory=dict)
    default: bool = True  # in der Vorschau vorausgewählt?


LABELS = {
    "assignment_poll_ballot_paper_selection": "Wahlen: Stimmzettel-Anzahl",
    "enable_anonymous": "Öffentlicher Zugang (ohne Login)",
    "list_of_speakers_enable_pro_contra_speech": "Redeliste: Pro/Contra-Rede",
    "list_of_speakers_initially_closed": "Redeliste: anfangs geschlossen",
    "motions_enable_reason_on_projector": "Anträge: Begründung auf Beamer",
    "motions_show_sequential_number": "Anträge: laufende Nummer zeigen",
    "users_allow_self_set_present": "Teilnehmende dürfen sich selbst anwesend melden",
    "users_pdf_welcometitle": "Zugangsdaten-PDF: Titel",
    "users_pdf_welcometext": "Zugangsdaten-PDF: Text",
    "motions_preamble": "Antragseinleitung",
    "welcome_title": "Startseite: Titel",
    "welcome_text": "Startseite: Text",
}


def _label(field_name: str) -> str:
    return LABELS.get(field_name, field_name)


SECTION_ORDER = ["Einstellungen", "Gruppen", "Schulen / Gliederungsebenen", "Vorstand & feste Accounts",
                 "Aufräumen (optional)"]


def build_plan(state: dict[str, Any], vorlage: dict[str, Any]) -> list[Step]:
    m = state["meeting"]
    steps: list[Step] = []

    # Einstellungen
    n = bdk_number(m.get("name") or "")
    wanted = dict(vorlage["einstellungen"])
    if n is not None:
        wanted.update({k: v.format(n=n) for k, v in vorlage["einstellungen_mit_nummer"].items()})
    for k, v in wanted.items():
        if m.get(k) != v:
            steps.append(Step(f"set:{k}", "Einstellungen", f"{_label(k)}: {_short(m.get(k))} → {_short(v)}",
                              "setting", {"field": k, "value": v}))

    # Gruppen
    by_name = {g["name"].strip().lower(): g for g in state["groups"]}
    by_id = {g["id"]: g for g in state["groups"]}
    used: set[int] = set()
    for tg in vorlage["gruppen"]:
        if tg.get("rolle") == "admin":
            g = by_id.get(m.get("admin_group_id")) or by_name.get(tg["name"].lower())
        elif tg.get("rolle") == "default":
            g = by_id.get(m.get("default_group_id")) or by_name.get(tg["name"].lower())
        else:
            g = by_name.get(tg["name"].lower())
        if g is None:
            steps.append(Step(f"group:create:{tg['name']}", "Gruppen", f"Gruppe „{tg['name']}“ anlegen",
                              "group_create", {"name": tg["name"], "permissions": tg["permissions"]}))
            continue
        used.add(g["id"])
        if g["name"] != tg["name"]:
            steps.append(Step(f"group:rename:{g['id']}", "Gruppen",
                              f"Gruppe „{g['name']}“ in „{tg['name']}“ umbenennen",
                              "group_update", {"id": g["id"], "name": tg["name"]}))
        if tg.get("rolle") != "admin" and sorted(tg["permissions"]) != g["permissions"]:
            add = sorted(set(tg["permissions"]) - set(g["permissions"]))
            rem = sorted(set(g["permissions"]) - set(tg["permissions"]))
            txt = f"Rechte der Gruppe „{tg['name']}“ angleichen"
            if add:
                txt += f" (+{len(add)}: {', '.join(add)})"
            if rem:
                txt += f" (−{len(rem)}: {', '.join(rem)})"
            steps.append(Step(f"group:perms:{g['id']}", "Gruppen", txt, "group_update",
                              {"id": g["id"], "permissions": tg["permissions"]}))
    for g in state["groups"]:
        if g["id"] in used or g["id"] == m.get("anonymous_group_id"):
            continue
        if g["members"] == 0:
            steps.append(Step(f"group:delete:{g['id']}", "Aufräumen (optional)",
                              f"Leere Gruppe „{g['name']}“ löschen (nicht in der Vorlage)",
                              "group_delete", {"id": g["id"]}, default=False))

    # Gliederungsebenen
    levels = list(state["levels"])
    matched: set[int] = set()
    for tl in vorlage["gliederungsebenen"]:
        keys = {norm(tl["name"])} | {norm(a) for a in tl.get("aliases", [])}
        lv = next((l for l in levels if l["id"] not in matched and norm(l["name"]) in keys), None)
        color = tl["color"].lower()
        if lv is None:
            steps.append(Step(f"sl:create:{norm(tl['name'])}", "Schulen / Gliederungsebenen",
                              f"„{tl['name']}“ anlegen ({tl['region']}, {color})", "sl_create",
                              {"name": tl["name"], "color": color}))
            continue
        matched.add(lv["id"])
        upd: dict[str, Any] = {}
        parts = []
        if lv["name"] != tl["name"]:
            upd["name"] = tl["name"]
            parts.append(f"umbenennen in „{tl['name']}“")
        if lv["color"] != color:
            upd["color"] = color
            parts.append(f"Farbe {lv['color'] or '–'} → {color} ({tl['region']})")
        if upd:
            steps.append(Step(f"sl:update:{lv['id']}", "Schulen / Gliederungsebenen",
                              f"„{lv['name']}“: " + ", ".join(parts), "sl_update", {"id": lv["id"], **upd}))
    for lv in levels:
        if lv["id"] not in matched:
            steps.append(Step(f"sl:delete:{lv['id']}", "Aufräumen (optional)",
                              f"Gliederungsebene „{lv['name']}“ löschen (nicht in der Vorlage)",
                              "sl_delete", {"id": lv["id"]}, default=False))

    # Vorstand + feste Accounts
    gname = {g["id"]: g["name"].lower() for g in state["groups"]}
    for u in state["users"]:
        tgt = _target_group(u, vorlage)
        if not tgt:
            continue
        current = {gname.get(i, "") for i in (u.get("meeting_group_ids") or [])}
        if tgt.lower() in current:
            continue
        why = f"Titel {u['title']}" if (u.get("title") or "").strip() and tgt == vorlage["vorstand_gruppe"] else "fester Account"
        steps.append(Step(f"member:{u['id']}:{tgt}", "Vorstand & feste Accounts",
                          f"{display_name(u)} ({why}) → Gruppe „{tgt}“", "member_add",
                          {"user_id": u["id"], "group": tgt}))

    steps.sort(key=lambda s: SECTION_ORDER.index(s.section))
    return steps


def _short(v: Any) -> str:
    s = re.sub(r"<[^>]+>", "", str(v)) if v is not None else "–"
    return s if len(s) <= 50 else s[:47] + "…"


# --------------------------------------------------------------------- apply
def apply_plan(client, meeting_id: int, steps: list[Step]) -> list[tuple[Step, str | None]]:
    """Schritte ausführen. Gibt [(Schritt, Fehlertext oder None)] zurück."""
    results: list[tuple[Step, str | None]] = []
    order = ["setting", "group_create", "group_update", "sl_create", "sl_update", "member_add",
             "sl_delete", "group_delete"]
    settings = {s.data["field"]: s.data["value"] for s in steps if s.kind == "setting"}
    if settings:
        err = _try(client.action, "meeting.update", [{"id": meeting_id, **settings}])
        if err and "enable_anonymous" in settings:  # z. B. in der Organisation nicht erlaubt
            rest = {k: v for k, v in settings.items() if k != "enable_anonymous"}
            err2 = _try(client.action, "meeting.update", [{"id": meeting_id, **rest}]) if rest else None
            for s in steps:
                if s.kind == "setting":
                    results.append((s, err if s.data["field"] == "enable_anonymous" else err2))
        else:
            results += [(s, err) for s in steps if s.kind == "setting"]

    group_ids: dict[str, int] | None = None
    for kind in order[1:]:
        for s in (x for x in steps if x.kind == kind):
            if kind == "group_create":
                err = _try(client.action, "group.create",
                           [{"meeting_id": meeting_id, "name": s.data["name"],
                             "permissions": s.data["permissions"]}])
                group_ids = None
            elif kind == "group_update":
                err = _try(client.action, "group.update", [s.data])
                group_ids = None
            elif kind == "sl_create":
                err = _try(client.action, "structure_level.create", [{"meeting_id": meeting_id, **s.data}])
            elif kind == "sl_update":
                err = _try(client.action, "structure_level.update", [s.data])
            elif kind == "sl_delete":
                err = _try(client.action, "structure_level.delete", [{"id": s.data["id"]}])
            elif kind == "group_delete":
                err = _try(client.action, "group.delete", [{"id": s.data["id"]}])
            elif kind == "member_add":
                if group_ids is None:
                    group_ids = _group_ids(client, meeting_id)
                gid = group_ids.get(s.data["group"].lower())
                err = (f"Gruppe „{s.data['group']}“ fehlt" if gid is None
                       else _try(add_to_group, client, meeting_id, s.data["user_id"], gid))
            else:  # pragma: no cover
                err = f"unbekannter Schritt {kind}"
            results.append((s, err))
    return results


def _try(fn: Callable, *args) -> str | None:
    try:
        fn(*args)
        return None
    except Exception as e:  # noqa: BLE001 – Fehler pro Schritt anzeigen, weitermachen
        return str(e) or e.__class__.__name__


def _group_ids(client, meeting_id: int) -> dict[str, int]:
    gids = client.get([f"meeting/{meeting_id}/group_ids"]).get(f"meeting/{meeting_id}/group_ids") or []
    d = client.get([f"group/{g}/name" for g in gids]) if gids else {}
    return {(d.get(f"group/{g}/name") or "").lower(): g for g in gids}


def add_to_group(client, meeting_id: int, user_id: int, group_id: int) -> None:
    """Gruppe hinzufügen, bestehende Gruppen in diesem Meeting behalten."""
    mus = client.get([f"user/{user_id}/meeting_user_ids"]).get(f"user/{user_id}/meeting_user_ids") or []
    d = client.get([f"meeting_user/{m}/{f}" for m in mus for f in ("meeting_id", "group_ids")]) if mus else {}
    current: list[int] = []
    for m in mus:
        if d.get(f"meeting_user/{m}/meeting_id") == meeting_id:
            current = d.get(f"meeting_user/{m}/group_ids") or []
    if group_id in current:
        return
    client.action("user.update", [{"id": user_id, "meeting_id": meeting_id,
                                   "group_ids": sorted(set(current) | {group_id})}])


def ids_for_config(client, meeting_id: int) -> dict[str, Any]:
    g = _group_ids(client, meeting_id)
    name = client.get([f"meeting/{meeting_id}/name"]).get(f"meeting/{meeting_id}/name")
    return {"name": name, "meeting_id": meeting_id, "delegierte": g.get("delegierte"),
            "gaeste": g.get("gäste"), "vorstand": g.get("vorstand"), "admin": g.get("admin")}


# ------------------------------------------------------------- neue BDK
def day_timestamp(d: date) -> int:
    """Mitternacht Europe/Berlin – so speichert der OpenSlides-Client Tagesdaten."""
    return int(datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp())


def admin_user_ids(client, vorlage: dict[str, Any]) -> list[int]:
    """OpenSlides verlangt beim Anlegen mindestens einen Admin: feste Admin-Accounts
    aus der Vorlage (z. B. „Anmeldung“), sonst der Account, mit dem dieser Dienst arbeitet."""
    uids = client.get(["organization/1/user_ids"]).get("organization/1/user_ids") or []
    uf = ("username", "first_name", "last_name", "is_active")
    d = _chunked_get(client, [f"user/{u}/{f}" for u in uids for f in uf])
    users = [{"id": u, **{f: d.get(f"user/{u}/{f}") for f in uf}} for u in uids]
    admin_group = next((g["name"] for g in vorlage["gruppen"] if g.get("rolle") == "admin"), "Admin")
    ids = [u["id"] for u in users if _target_group(u, vorlage) == admin_group]
    if not ids:
        own = getattr(client, "admin_user", None)
        ids = [u["id"] for u in users if own and u["username"] == own]
    return ids


def create_meeting(client, committee_id: int, name: str, day: date, location: str = "",
                   admin_ids: list[int] | None = None) -> int:
    ts = day_timestamp(day)
    data: dict[str, Any] = {"committee_id": committee_id, "name": name.strip(), "language": "de",
                            "start_time": ts, "end_time": ts}
    if admin_ids:
        data["admin_ids"] = admin_ids
    if location.strip():
        data["location"] = location.strip()
    res = client.action("meeting.create", [data])
    return res[0]["id"]


# --------------------------------------------------------------- Tagesordnung
@dataclass
class AgendaLine:
    title: str
    level: int  # 0 = Hauptpunkt, 1 = Unterpunkt
    minutes: int | None = None


_BULLET = re.compile(r"^(\s*)([-*•–]\s+)?(.*)$")
_DUR = re.compile(r"\s*(?:\|\s*(\d+)\s*(?:min\.?|minuten)?|\((\d+)\s*(?:min\.?|minuten)\))\s*$", re.I)


def parse_agenda(text: str) -> list[AgendaLine]:
    """Eine Zeile pro Punkt. Eingerückt (Leerzeichen/Tab) oder mit '-' = Unterpunkt.
    Optionale Dauer am Ende: '| 15' oder '(15 min)'."""
    out: list[AgendaLine] = []
    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        m = _BULLET.match(raw.rstrip())
        indent, bullet, rest = m.group(1), m.group(2), m.group(3).strip()
        level = 1 if (indent or bullet) else 0
        minutes = None
        dm = _DUR.search(rest)
        if dm:
            minutes = int(dm.group(1) or dm.group(2))
            rest = rest[: dm.start()].strip()
        if not rest:
            continue
        if level == 1 and not out:
            level = 0  # erster Punkt kann kein Unterpunkt sein
        out.append(AgendaLine(rest[:256], level, minutes))
    return out


def read_agenda(client, meeting_id: int) -> list[dict[str, Any]]:
    ids = client.get([f"meeting/{meeting_id}/agenda_item_ids"]).get(f"meeting/{meeting_id}/agenda_item_ids") or []
    d = _chunked_get(client, [f"agenda_item/{i}/{f}" for i in ids
                              for f in ("content_object_id", "parent_id", "weight", "item_number", "duration", "type")])
    objs = [d.get(f"agenda_item/{i}/content_object_id") for i in ids]
    t = _chunked_get(client, [f"{o}/title" for o in objs if o])
    items = [{
        "id": i,
        "parent_id": d.get(f"agenda_item/{i}/parent_id"),
        "weight": d.get(f"agenda_item/{i}/weight") or 0,
        "number": d.get(f"agenda_item/{i}/item_number") or "",
        "minutes": (d.get(f"agenda_item/{i}/duration") or 0) // 60 or None,
        "type": d.get(f"agenda_item/{i}/type"),
        "kind": (d.get(f"agenda_item/{i}/content_object_id") or "").split("/")[0],
        "title": t.get(f"{d.get(f'agenda_item/{i}/content_object_id')}/title") or "",
    } for i in ids]
    # Baum-Reihenfolge: Hauptpunkte nach Gewicht, Kinder direkt darunter
    kids: dict[Any, list] = {}
    for it in items:
        kids.setdefault(it["parent_id"], []).append(it)
    for v in kids.values():
        v.sort(key=lambda x: (x["weight"], x["id"]))
    ordered: list[dict[str, Any]] = []

    def walk(pid, level):
        for it in kids.get(pid, []):
            ordered.append({**it, "level": level})
            walk(it["id"], level + 1)

    walk(None, 0)
    return ordered


def agenda_as_text(items: list[dict[str, Any]], topics_only: bool = True) -> str:
    lines = []
    for it in items:
        if topics_only and it["kind"] != "topic":
            continue
        line = ("  " * min(it["level"], 1)) + it["title"]
        if it.get("minutes"):
            line += f" | {it['minutes']}"
        lines.append(line)
    return "\n".join(lines)


def create_agenda(client, meeting_id: int, lines: list[AgendaLine], numbering: bool = True) -> int:
    existing = read_agenda(client, meeting_id)
    weight = max((it["weight"] for it in existing if it["parent_id"] is None), default=0)
    parent_item: int | None = None
    sub_weight = 0
    created = 0
    for ln in lines:
        data: dict[str, Any] = {"meeting_id": meeting_id, "title": ln.title, "agenda_type": "common"}
        if ln.minutes:
            data["agenda_duration"] = ln.minutes * 60
        if ln.level == 0 or parent_item is None:
            weight += 1
            data["agenda_weight"] = weight
        else:
            sub_weight += 1
            data["agenda_parent_id"] = parent_item
            data["agenda_weight"] = sub_weight
        res = client.action("topic.create", [data])
        created += 1
        if ln.level == 0 or parent_item is None:
            tid = res[0]["id"]
            parent_item = client.get([f"topic/{tid}/agenda_item_id"]).get(f"topic/{tid}/agenda_item_id")
            sub_weight = 0
    if numbering and created:
        client.action("agenda_item.numbering", [{"meeting_id": meeting_id}])
    return created


# ------------------------------------------------------------- Flask-Teil
def register(app, os_client, admin_password: str, vorlage_path: Path = VORLAGE_PATH,
             active_path: Path | None = None, current=None) -> None:
    from flask import abort, redirect, render_template, request, session, url_for

    from .active import write_active
    from functools import wraps

    def admin_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("admin"):  # Passwort oder Organisations-Admin in OpenSlides
                if not admin_password:
                    abort(404)
                return redirect(url_for("setup_login", next=request.path))
            if request.method == "POST" and request.form.get("csrf") != session.get("csrf"):
                abort(400)
            return view(*args, **kwargs)
        return wrapped

    def vorlage():
        return load_vorlage(vorlage_path)

    @app.route("/__checkin/einrichtung/login", methods=["GET", "POST"])
    def setup_login():
        if session.get("admin"):  # z. B. schon über OpenSlides angemeldet
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith(NEXT_OK) else url_for("setup_index"))
        if not admin_password:
            abort(404)
        error = None
        if request.method == "POST":
            if secrets.compare_digest(request.form.get("password", ""), admin_password):
                session.clear()
                session.permanent = True
                session["admin"] = True
                session["helper"] = True  # Admins dürfen auch den Einlass bedienen
                session["csrf"] = secrets.token_urlsafe(16)
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith(NEXT_OK) else url_for("setup_index"))
            time.sleep(1.5)
            error = "Falsches Passwort"
            app.logger.info("Einrichtungs-Login fehlgeschlagen von %s", request.remote_addr)
        return render_template("login.html", error=error, admin=True)

    @app.post("/__checkin/einrichtung/logout")
    @admin_required
    def setup_logout():
        was_sso = bool(session.get("sso_user"))
        session.clear()
        return redirect("/" if was_sso else url_for("setup_login"))

    @app.get("/__checkin/einrichtung")
    @admin_required
    def setup_index():
        return render_template(
            "setup_index.html",
            meetings=list_meetings(os_client),
            can_activate=active_path is not None,
            active=current() if current else None,
            message=request.args.get("msg"),
            error=request.args.get("err"),
        )

    @app.post("/__checkin/einrichtung/aktiv/<int:meeting_id>")
    @admin_required
    def setup_activate(meeting_id: int):
        if active_path is None:
            abort(404)
        ids = ids_for_config(os_client, meeting_id)
        if not ids.get("delegierte") or not ids.get("gaeste"):
            return redirect(url_for("setup_index", err=(
                f"{ids.get('name') or meeting_id}: Gruppen „Delegierte“ und „Gäste“ fehlen noch. "
                "Bitte zuerst „Vorlage prüfen“ ausführen.")))
        try:
            write_active(active_path, meeting_id, ids["delegierte"], ids["gaeste"], ids.get("name") or "")
        except OSError as e:
            app.logger.warning("Aktuelle BDK nicht gespeichert: %s", e)
            return redirect(url_for("setup_index", err="Konnte die aktuelle BDK nicht speichern (Dateirechte?)."))
        app.logger.info("Aktuelle BDK gesetzt: meeting %s", meeting_id)
        return redirect(url_for("setup_index", msg=(
            f"{ids.get('name')} ist jetzt die aktuelle BDK für Einlass und Website-Anmeldung.")))

    @app.route("/__checkin/einrichtung/vorlage/<int:meeting_id>", methods=["GET", "POST"])
    @admin_required
    def setup_plan(meeting_id: int):
        v = vorlage()
        try:
            state = read_state(os_client, meeting_id, v)
        except LookupError:
            abort(404)
        steps = build_plan(state, v)
        if request.method == "POST":
            chosen = set(request.form.getlist("step"))
            todo = [s for s in steps if s.key in chosen]
            results = apply_plan(os_client, meeting_id, todo)
            app.logger.info("Vorlage auf Meeting %s angewendet: %s Schritte, %s Fehler", meeting_id,
                            len(results), sum(1 for _, e in results if e))
            return render_template("setup_result.html", meeting=state["meeting"], results=results,
                                   ids=ids_for_config(os_client, meeting_id),
                                   rest=build_plan(read_state(os_client, meeting_id, v), v))
        sections = [(sec, [s for s in steps if s.section == sec]) for sec in SECTION_ORDER]
        return render_template("setup_plan.html", meeting=state["meeting"], sections=sections,
                               steps=steps, new=request.args.get("neu"),
                               number=bdk_number(state["meeting"].get("name") or ""),
                               ids=ids_for_config(os_client, meeting_id))

    @app.route("/__checkin/einrichtung/neu", methods=["GET", "POST"])
    @admin_required
    def setup_new():
        committees = list_committees(os_client)
        meetings = list_meetings(os_client)
        nums = [bdk_number(m["name"]) for m in meetings]
        next_n = max([n for n in nums if n] or [0]) + 1
        form = request.form
        error = None
        if request.method == "POST":
            try:
                n = int(form.get("nummer", ""))
                day = date.fromisoformat(form.get("datum", ""))
                cid = int(form.get("gremium", ""))
            except ValueError:
                error = "Bitte Nummer, Datum und Gremium angeben."
            else:
                name = f"{n}. BDK"
                if any((m["name"] or "").strip().lower() == name.lower() for m in meetings):
                    error = f"„{name}“ gibt es schon – dann lieber dort die Vorlage anwenden."
                else:
                    mid = create_meeting(os_client, cid, name, day, form.get("ort", ""),
                                         admin_user_ids(os_client, vorlage()))
                    app.logger.info("Neue Veranstaltung angelegt: %s (id %s)", name, mid)
                    return redirect(url_for("setup_plan", meeting_id=mid, neu=1))
        default_c = next((c["id"] for c in committees if c["name"].strip().upper() == "BDK"),
                         committees[0]["id"] if committees else None)
        return render_template("setup_new.html", committees=committees, default_c=default_c,
                               next_n=next_n, form=form, error=error)

    @app.route("/__checkin/einrichtung/tagesordnung/<int:meeting_id>", methods=["GET", "POST"])
    @admin_required
    def setup_agenda(meeting_id: int):
        meetings = list_meetings(os_client)
        meeting = next((m for m in meetings if m["id"] == meeting_id), None)
        if meeting is None:
            abort(404)
        current = read_agenda(os_client, meeting_id)
        text = request.form.get("text", "")
        src = request.args.get("von", type=int)
        if request.method == "GET" and src:
            text = agenda_as_text(read_agenda(os_client, src))
        lines = parse_agenda(text)
        created = None
        if request.method == "POST" and request.form.get("go") == "anlegen" and lines:
            created = create_agenda(os_client, meeting_id, lines, request.form.get("nummern") == "1")
            app.logger.info("Tagesordnung Meeting %s: %s Punkte angelegt", meeting_id, created)
            current = read_agenda(os_client, meeting_id)
            text, lines = "", []
        return render_template("setup_agenda.html", meeting=meeting, meetings=meetings,
                               current=current, text=text, lines=lines, created=created,
                               preview=request.method == "POST" and request.form.get("go") == "vorschau")
