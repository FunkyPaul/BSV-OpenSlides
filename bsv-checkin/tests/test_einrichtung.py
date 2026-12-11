from datetime import date

import pytest

from checkin import einrichtung as e

V = e.load_vorlage()


def state(**over):
    s = {
        "meeting": {
            "id": 4, "name": "23. BDK", "group_ids": [21, 22, 23, 24], "structure_level_ids": [1, 2],
            "admin_group_id": 22, "default_group_id": 21, "anonymous_group_id": None,
            **{k: None for k in V["einstellungen"]},
            "motions_preamble": "Die Versammlung möge beschließen:",
        },
        "groups": [
            {"id": 21, "name": "Standard", "permissions": sorted(V["gruppen"][0]["permissions"]), "members": 0},
            {"id": 22, "name": "Admin", "permissions": [], "members": 1},
            {"id": 23, "name": "Delegierte", "permissions": ["agenda_item.can_see"], "members": 5},
            {"id": 24, "name": "Mitarbeitende", "permissions": [], "members": 0},
        ],
        "levels": [
            {"id": 1, "name": "Olof Palme Gesamtschule", "color": "#29ffbf"},
            {"id": 2, "name": "Pestalozzischule", "color": "#7f7f7f"},
        ],
        "users": [
            {"id": 7, "username": "a.b", "first_name": "A", "last_name": "B", "title": "BeVoMi",
             "is_active": True, "meeting_group_ids": None},
            {"id": 8, "username": "c.d", "first_name": "C", "last_name": "D", "title": "LaDel",
             "is_active": True, "meeting_group_ids": None},
            {"id": 9, "username": "e.f", "first_name": "E", "last_name": "F", "title": "stsp",
             "is_active": False, "meeting_group_ids": None},
            {"id": 16, "username": "anmeldung", "first_name": "Anmeldung", "last_name": "", "title": "",
             "is_active": True, "meeting_group_ids": [22]},
            {"id": 21, "username": "Vorstand", "first_name": "BSV-Vorstand", "last_name": "", "title": "",
             "is_active": True, "meeting_group_ids": [23]},
        ],
    }
    s.update(over)
    return s


def keys(steps):
    return {s.key: s for s in steps}


def test_bdk_number():
    assert e.bdk_number("23. BDK") == 23
    assert e.bdk_number("21.BDK") == 21
    assert e.bdk_number("BeVoSi") is None


def test_plan_settings_groups_levels_members():
    k = keys(e.build_plan(state(), V))
    assert k["set:motions_preamble"].data["value"] == "Die 23. BDK möge beschließen:"
    assert k["set:welcome_title"].data["value"] == "23. BDK"
    # Gruppen: Delegierte Rechte angleichen, Vorstand + Gäste anlegen, Mitarbeitende optional löschen
    assert "group:perms:23" in k
    assert "group:create:Vorstand" in k and "group:create:Gäste" in k
    assert "group:perms:21" not in k and "group:perms:22" not in k  # Standard passt, Admin nie
    assert k["group:delete:24"].default is False
    # Schulen: Olof Palme per Normalisierung gefunden -> umbenennen + Farbe, Pestalozzi optional löschen
    up = k["sl:update:1"].data
    assert up["name"] == "Olof-Palme Gesamtschule" and up["color"] == "#f2aa84"
    assert k["sl:delete:2"].default is False
    creates = [s for s in k.values() if s.kind == "sl_create"]
    assert len(creates) == len(V["gliederungsebenen"]) - 1
    assert any(s.data["name"] == "Bezirkssekretariat" for s in creates)
    # Vorstand per Titel, inaktiv und fremder Titel nicht; feste Accounts
    assert "member:7:Vorstand" in k and "member:8:Vorstand" in k  # BeVoMi, LaDel
    assert not any(x.startswith("member:9:") for x in k)  # inaktiv
    assert "member:16:Admin" not in k  # schon Admin
    assert "member:21:Vorstand" in k


def test_alias_matching():
    s = state(levels=[{"id": 5, "name": "Bertold Brecht Gesamtschule", "color": "#e97132"},
                      {"id": 6, "name": "Widukind Gymnasium Enger", "color": "#00b0f0"}])
    k = keys(e.build_plan(s, V))
    assert k["sl:update:5"].data == {"id": 5, "name": "Bertolt Brecht Gesamtschule"}
    assert k["sl:update:6"].data == {"id": 6, "name": "Widukind Gymnasium"}
    assert "sl:delete:5" not in k and "sl:delete:6" not in k


def test_public_access_is_switched_off():
    s = state()
    s["meeting"]["enable_anonymous"] = True
    k = keys(e.build_plan(s, V))
    assert k["set:enable_anonymous"].data["value"] is False


def test_plan_is_empty_when_everything_matches():
    s = state()
    s["meeting"].update({k: v for k, v in V["einstellungen"].items()})
    s["meeting"].update({k: v.format(n=23) for k, v in V["einstellungen_mit_nummer"].items()})
    s["groups"] = [{"id": 20 + i, "name": g["name"], "permissions": sorted(g["permissions"]), "members": 1}
                   for i, g in enumerate(V["gruppen"])]
    s["meeting"].update(admin_group_id=21, default_group_id=20)
    s["levels"] = [{"id": i, "name": l["name"], "color": l["color"].lower()}
                   for i, l in enumerate(V["gliederungsebenen"])]
    for u in s["users"]:
        u["meeting_group_ids"] = [21, 23]  # Admin + Vorstand
    assert e.build_plan(s, V) == []


class FakeClient:
    def __init__(self, data):
        self.data = data
        self.actions = []

    def get(self, ks):
        return {k: self.data[k] for k in ks if k in self.data}

    def action(self, name, data):
        self.actions.append((name, data))
        if name == "group.create":
            self.data["meeting/4/group_ids"].append(99)
            self.data["group/99/name"] = data[0]["name"]
            return [{"id": 99}]
        if name == "topic.create":
            tid = 500 + len(self.actions)
            self.data[f"topic/{tid}/agenda_item_id"] = tid + 1000
            return [{"id": tid}]
        return [{"id": 1}]


def test_apply_creates_group_before_adding_members_and_keeps_groups():
    c = FakeClient({
        "meeting/4/group_ids": [22, 23],
        "group/22/name": "Admin", "group/23/name": "Delegierte",
        "user/7/meeting_user_ids": [70], "meeting_user/70/meeting_id": 4, "meeting_user/70/group_ids": [23],
    })
    steps = [
        e.Step("member:7:Vorstand", "Vorstand & feste Accounts", "", "member_add", {"user_id": 7, "group": "Vorstand"}),
        e.Step("group:create:Vorstand", "Gruppen", "", "group_create", {"name": "Vorstand", "permissions": []}),
        e.Step("set:motions_preamble", "Einstellungen", "", "setting", {"field": "motions_preamble", "value": "x"}),
    ]
    res = e.apply_plan(c, 4, steps)
    assert all(err is None for _, err in res)
    names = [a for a, _ in c.actions]
    assert names == ["meeting.update", "group.create", "user.update"]
    assert c.actions[-1][1] == [{"id": 7, "meeting_id": 4, "group_ids": [23, 99]}]


def test_parse_agenda():
    lines = e.parse_agenda("Begrüßung | 10\n  Formalia\n- Grußwort (5 min)\n\nWahlen\n\tWahl BSSP\n")
    assert [(l.title, l.level, l.minutes) for l in lines] == [
        ("Begrüßung", 0, 10), ("Formalia", 1, None), ("Grußwort", 1, 5), ("Wahlen", 0, None), ("Wahl BSSP", 1, None)]
    assert e.parse_agenda("  nur Unterpunkt")[0].level == 0


def test_create_agenda_nests_and_numbers():
    c = FakeClient({"meeting/4/agenda_item_ids": []})
    n = e.create_agenda(c, 4, e.parse_agenda("A\n  A1\n  A2\nB"))
    assert n == 4
    tc = [d[0] for a, d in c.actions if a == "topic.create"]
    assert tc[0]["agenda_weight"] == 1 and "agenda_parent_id" not in tc[0]
    assert tc[1]["agenda_parent_id"] == tc[2]["agenda_parent_id"] != None
    assert tc[3]["agenda_weight"] == 2
    assert c.actions[-1][0] == "agenda_item.numbering"


def test_day_timestamp_is_berlin_midnight():
    # 13.10.2026 00:00 Berlin = Wert der 22. BDK in der Live-Instanz
    assert e.day_timestamp(date(2026, 10, 13)) == 1791842400
