import re

import pytest

from checkin.app import Config, create_app
from checkin.openslides import OpenSlidesError, Participant
from checkin.tokens import check_token, make_token

CFG = Config(
    os_url="https://os.local", os_verify_tls=False, os_admin_user="admin", os_admin_pass="x",
    meeting_id=3, group_delegates=17, group_guests=19, public_url="https://os.example",
    checkin_secret="s3cret", helper_password="hilfe", flask_secret="k",
)


class FakeOS:
    def __init__(self):
        self.people = {
            1: Participant(1, 11, "Ada", "Admin", "admin", "", [17], False, is_admin=True),
            5: Participant(5, 15, "Lena", "Muster", "l.muster", "Gymnasium A", [17], False),
            6: Participant(6, 16, "Tom", "Gast", "t.gast", "", [19], False),
            7: Participant(7, 17, "Ole", "Orga", "o.orga", "", [99], False),
        }
        self.present = []
        self.logins = []
        self.created = []
        self.fail_login = False

    def participants(self, meeting_id):
        return list(self.people.values())

    def participant(self, meeting_id, user_id):
        return self.people.get(user_id)

    def meeting_name(self, meeting_id):
        return "23. BDK"

    def login_as(self, user_id, username):
        if self.fail_login:
            raise OpenSlidesError("nope")
        self.logins.append(user_id)
        return "bearer%20abc"

    def set_present(self, meeting_id, user_id, present=True):
        self.present.append((user_id, present))

    def structure_level_names(self, meeting_id):
        return ["Gymnasium A", "Realschule B"]

    def create_participant(self, meeting_id, first, last, group, school=""):
        uid = 100 + len(self.created)
        self.created.append((first, last, group, school))
        self.people[uid] = Participant(uid, uid, first, last, f"{first[0].lower()}.{last.lower()}", school, [group], False)
        return uid


@pytest.fixture
def env():
    fake = FakeOS()
    app = create_app(CFG, fake)
    c = app.test_client()
    c.environ_base["wsgi.url_scheme"] = "https"
    return c, fake


def helper_login(c):
    c.post("/__checkin/helfer/login", data={"password": "hilfe"})
    with c.session_transaction("/__checkin/helfer") as s:
        return s["csrf"]


def test_token_roundtrip():
    t = make_token("s3cret", 3, 5)
    assert len(t) == 24 and check_token("s3cret", 3, 5, t)
    assert not check_token("s3cret", 3, 6, t)
    assert not check_token("other", 3, 5, t)
    assert not check_token("s3cret", 4, 5, t)


def test_qr_login_sets_cookie_and_presence(env):
    c, fake = env
    r = c.get(f"/__checkin/q/5/{make_token('s3cret', 3, 5)}")
    assert r.status_code == 302
    assert r.headers["Location"] == "https://os.example/3"
    cookie = r.headers["Set-Cookie"]
    assert cookie.startswith("refreshId=bearer%20abc;") and "HttpOnly" in cookie and "Path=/" in cookie
    assert fake.logins == [5] and fake.present == [(5, True)]


@pytest.mark.parametrize("uid", [1, 7, 999])
def test_qr_login_refuses_admin_and_other_groups(env, uid):
    c, fake = env
    r = c.get(f"/__checkin/q/{uid}/{make_token('s3cret', 3, uid)}")
    assert r.status_code == 403 and fake.logins == []


def test_qr_login_bad_token(env):
    c, fake = env
    assert c.get("/__checkin/q/5/aaaaaaaaaaaaaaaaaaaaaaaa").status_code == 403
    assert fake.logins == []


def test_qr_login_backend_failure_is_friendly(env):
    c, fake = env
    fake.fail_login = True
    r = c.get(f"/__checkin/q/5/{make_token('s3cret', 3, 5)}")
    assert r.status_code == 403 and "Einlass" in r.get_data(as_text=True)


def test_helper_pages_need_login(env):
    c, _ = env
    for path in ["/__checkin/helfer", "/__checkin/helfer/neu", "/__checkin/helfer/druck.pdf", "/__checkin/helfer/qr/5"]:
        r = c.get(path)
        assert r.status_code == 302 and "/__checkin/helfer/login" in r.headers["Location"]
    r = c.post("/__checkin/helfer/login", data={"password": "falsch"})
    assert "Falsches Passwort" in r.get_data(as_text=True)


def test_helper_list_hides_admin(env):
    c, _ = env
    helper_login(c)
    html = c.get("/__checkin/helfer").get_data(as_text=True)
    assert "Lena Muster" in html and "Gymnasium A" in html and "Ada Admin" not in html


def test_helper_new_participant_flow(env):
    c, fake = env
    csrf = helper_login(c)
    assert c.post("/__checkin/helfer/neu", data={"first_name": "A", "last_name": "B"}).status_code == 400
    r = c.post("/__checkin/helfer/neu", data={"csrf": csrf, "first_name": "Mia", "last_name": "Neu", "school": "GS B", "group": "gast"})
    assert r.status_code == 302 and "/__checkin/helfer/qr/100" in r.headers["Location"]
    assert fake.created == [("Mia", "Neu", 19, "GS B")]
    page = c.get(r.headers["Location"]).get_data(as_text=True)
    assert "Mia Neu" in page and "Account angelegt" in page
    png = c.get("/__checkin/helfer/qr/100.png")
    assert png.mimetype == "image/png" and png.data[:4] == b"\x89PNG"


def test_helper_new_requires_names(env):
    c, fake = env
    csrf = helper_login(c)
    r = c.post("/__checkin/helfer/neu", data={"csrf": csrf, "first_name": "", "last_name": "X"})
    assert "Bitte Vor- und Nachnamen" in r.get_data(as_text=True) and fake.created == []


def test_toggle_presence(env):
    c, fake = env
    csrf = helper_login(c)
    c.post("/__checkin/helfer/anwesend/6", data={"csrf": csrf, "present": "1"})
    assert fake.present == [(6, True)]


def test_print_pdf_only_allowed_people(env):
    c, _ = env
    helper_login(c)
    r = c.get("/__checkin/helfer/druck.pdf")
    assert r.mimetype == "application/pdf" and r.data.startswith(b"%PDF")
    # 2 allowed participants (Lena, Tom) -> 2 pages
    assert len(re.findall(rb"/Type /Page\b", r.data)) == 2
    single = c.get("/__checkin/helfer/druck.pdf?ids=5")
    assert len(re.findall(rb"/Type /Page\b", single.data)) == 1


def test_participants_marks_meeting_admins():
    from checkin.openslides import OpenSlidesClient

    data = {
        "meeting/3/meeting_user_ids": [11, 12], "meeting/3/admin_group_id": 2,
        "meeting_user/11/user_id": 1, "meeting_user/11/group_ids": [2, 17],
        "meeting_user/12/user_id": 5, "meeting_user/12/group_ids": [17],
        "meeting_user/12/structure_level_ids": [8], "structure_level/8/name": "GS A",
        "user/5/first_name": "Lena", "user/5/last_name": "M", "user/5/username": "l.m",
        "user/5/is_present_in_meeting_ids": [3],
    }

    class C(OpenSlidesClient):
        def get(self, keys):
            return {k: data[k] for k in keys if k in data}

    people = {p.user_id: p for p in C("https://x", "a", "b").participants(3)}
    assert people[1].is_admin and not people[5].is_admin
    assert people[5].school == "GS A" and people[5].present


def test_new_form_suggests_existing_schools(env):
    c, _ = env
    helper_login(c)
    html = c.get("/__checkin/helfer/neu").get_data(as_text=True)
    assert 'list="schulen"' in html
    assert '<option value="Gymnasium A">' in html and '<option value="Realschule B">' in html


def test_structure_level_names_sorted_unique():
    from checkin.openslides import OpenSlidesClient

    data = {
        "meeting/3/structure_level_ids": [1, 2, 3],
        "structure_level/1/name": "realschule B", "structure_level/2/name": "Gymnasium A",
        "structure_level/3/name": "Gymnasium A",
    }

    class C(OpenSlidesClient):
        def get(self, keys):
            return {k: data[k] for k in keys if k in data}

    assert C("https://x", "a", "b").structure_level_names(3) == ["Gymnasium A", "realschule B"]


def test_print_links_open_new_tab(env):
    c, _ = env
    helper_login(c)
    for path in ["/__checkin/helfer", "/__checkin/helfer/qr/5"]:
        html = c.get(path).get_data(as_text=True)
        links = re.findall(r'<a [^>]*druck\.pdf[^>]*>', html)
        assert links and all('target="_blank"' in a for a in links)


@pytest.mark.parametrize(
    "first,last,expected",
    [
        ("Lena", "Muster", "l.muster"),
        ("Jörg Peter", "Müller", "j.mueller"),
        ("Ömer", "Yılmaz", "o.yilmaz"),
        ("Kai", "Meyer-Lüdenscheid", "k.meyer-luedenscheid"),
        ("Anna", "von der Pfalz", "a.von.der.pfalz"),
        ("Zoë", "Straße", "z.strasse"),
    ],
)
def test_base_username(first, last, expected):
    from checkin.openslides import base_username

    assert base_username(first, last) == expected


def test_create_participant_username_collisions():
    from checkin.openslides import OpenSlidesClient

    taken = {"l.muster", "l.muster2"}
    sent = []

    class C(OpenSlidesClient):
        def action(self, name, data):
            sent.append(data[0]["username"])
            if data[0]["username"] in taken:
                raise OpenSlidesError(f"user/1: User with username {data[0]['username']} already exists.")
            return [{"id": 42}]

    assert C("https://x", "a", "b").create_participant(3, "Lena", "Muster", 17) == 42
    assert sent == ["l.muster", "l.muster2", "l.muster3"]
