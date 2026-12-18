import re

from app.db import connect
from conftest import headers


def test_create_room_page_is_admin_only(api):
    path = "/admin/rooms"
    link = 'href="/admin/rooms">新增教室</a>'
    for role in (None, "student1", "teacher1"):
        auth = headers(api, role) if role else {}
        assert link not in api.get("/spaces", headers=auth).text
        assert api.get(path, headers=auth).status_code == (403 if role else 401)
        assert api.post(path, headers=auth, data={"csrf": api.cookies["csrf_token"]}).status_code == (403 if role else 401)

    admin = headers(api, "admin1")
    listing = api.get("/spaces", headers=admin).text
    assert link in listing and 'name="room_code"' not in listing and "map-picker.js" not in listing
    form = api.get(path, headers=admin)
    assert form.status_code == 200 and 'action="/admin/rooms"' in form.text
    assert form.text.count("template data-level=") == 6 and "map-picker.js" in form.text
    data = dict(room_code="管116", name="研討室", floor="1", map_mode="fixed", is_bookable="true")
    assert api.post(path, headers=admin, data=data).status_code == 403
    data["csrf"] = re.search(r'name="csrf" value="([^"]+)"', form.text)[1]
    created = api.post(path, headers=admin, data=data)
    assert created.status_code == 200 and "map=1" in str(created.url)
    assert 'aria-label="管116 研討室"' in created.text
    assert 'aria-label="管116 研討室"' in api.get(path, headers=admin).text
    room = next(r for r in api.get("/api/rooms").json() if r["room_code"] == "管116")
    assert room["is_bookable"] and not room["is_schedulable"]


def test_floor_validation_on_api_and_web_forms(api):
    admin = headers(api, "admin1")
    api.get("/spaces", headers=admin)
    csrf = api.cookies["csrf_token"]
    room = dict(room_code="測試教室", name="樓層測試")
    for floor in ("2F", "二樓", "B2", "99", "0", "  ", "1" * 40):
        data = dict(room, floor=floor)
        assert api.post("/api/admin/rooms", headers=admin, json=data).status_code == 422
        response = api.post("/admin/rooms", headers=admin, data=dict(data, csrf=csrf),
                            follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"].startswith("/spaces?error=")
    assert len(api.get("/api/rooms").json()) == 34

    for floor in ("B1", "1", "2", "3", "4", "5"):
        data = dict(room, room_code=f"測試{floor}", floor=f" {floor} ")
        result = api.post("/api/admin/rooms", headers=admin, json=data)
        assert result.status_code == 201 and result.json()["floor"] == floor
    api.post("/admin/rooms", headers=admin, data=dict(room, csrf=csrf, floor=" 2 "))
    rows = api.get("/api/rooms").json()
    assert next(r for r in rows if r["room_code"] == room["room_code"])["floor"] == "2"


def test_legacy_floor_sorting_and_repair_across_modules(api):
    admin = headers(api, "admin1")
    legacy = ("2F", "二樓", "B2", "99", "9" * 40, "")
    with connect() as db:
        for i, floor in enumerate(legacy):
            db.execute("INSERT INTO rooms (room_code, name, floor) VALUES (%s, '測試', %s)",
                       (f"OLD{i}", floor))

    rows = api.get("/api/rooms").json()
    assert len(rows) == 34 + len(legacy)
    assert [r["floor"] for r in rows[-len(legacy):]] == list(legacy)
    levels = ["B1", "1", "2", "3", "4", "5"]
    valid = rows[:-len(legacy)]
    assert [r["floor"] for r in valid] == sorted((r["floor"] for r in valid), key=levels.index)
    assert api.get("/api/scheduling/bootstrap", headers=admin).json()["rooms"] == rows
    calendar = api.get("/bookings/calendar", headers=admin)
    assert calendar.status_code == 200 and "OLD0" in calendar.text
    listing = api.get("/spaces")
    assert listing.status_code == 200 and "樓層待確認" in listing.text
    assert listing.text.index('id="floor-5"') < listing.text.index('id="floor-unknown"') < listing.text.index("OLD0")

    room = rows[-len(legacy)]
    rid = room["room_id"]
    assert "/spaces#floor-unknown" in api.get(f"/spaces/{rid}").text
    path = f"/admin/spaces/{rid}/edit"
    edit = api.get(path, headers=admin)
    assert "請重新選擇樓層" in edit.text
    version = re.search(r'name="version" value="([^"]+)"', edit.text).group(1)
    form = dict(csrf=api.cookies["csrf_token"], version=version, name=room["name"])
    assert api.post(path, headers=admin, data=dict(form, floor="6")).status_code == 422
    saved = api.post(path, headers=admin, data=dict(form, floor=" 3 "))
    assert saved.status_code == 200 and "/spaces#floor-3" in saved.text
    repaired = api.get("/api/rooms").json()
    assert next(r for r in repaired if r["room_id"] == rid)["floor"] == "3"
