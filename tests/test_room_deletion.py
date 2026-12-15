import re
from concurrent.futures import ThreadPoolExecutor

from app.db import connect
from conftest import ROOT, course, headers, slot


def test_room_delete_form_and_permissions(api):
    admin = headers(api, "admin1")
    teacher = headers(api)
    room = api.get("/api/rooms").json()[0]
    rid = room["room_id"]
    url = f"/api/admin/rooms/{rid}"
    edit = f"/admin/spaces/{rid}/edit"
    delete = f"/admin/spaces/{rid}/delete"
    assert api.delete(url).status_code == 401
    assert api.delete(url, headers=teacher).status_code == 403
    assert api.delete(url, headers=headers(api, "student1")).status_code == 403
    page = api.get(edit, headers=admin)
    assert delete in page.text
    version = re.search(r'name="version" value="([^"]+)"', page.text).group(1)
    form = dict(confirm_code=room["room_code"], version=version)
    assert api.post(delete, headers=admin, data=form).status_code == 403
    form["csrf"] = api.cookies["csrf_token"]
    assert api.post(delete, headers=teacher, data=form).status_code == 403
    assert api.post(delete, headers=admin, data={**form, "confirm_code": "wrong"}).status_code == 422
    with connect() as db:
        db.execute("UPDATE rooms SET is_bookable=false WHERE room_id=%s", (rid,))
        db.execute("INSERT INTO room_profiles(room_id) VALUES (%s)", (rid,))
        db.execute("INSERT INTO room_images VALUES (%s, 'cover', %s)", (rid, b"photo"))
    stale = api.post(delete, headers=admin, data=form)
    assert stale.status_code == 409
    form["version"] = re.search(r'name="version" value="([^"]+)"', stale.text).group(1)
    result = api.post(delete, headers=admin, data=form)
    assert result.status_code == 200 and "已刪除教室" in result.text
    assert api.get(f"/spaces/{rid}").status_code == 404
    assert api.delete(url, headers=admin).status_code == 404
    assert rid not in [r["room_id"] for r in api.get("/api/rooms").json()]
    assert "原教室已不存在" in api.get(f"/bookings/calendar?room_id={rid}", headers=admin).text
    with connect() as db:
        assert not db.execute("SELECT 1 FROM room_profiles WHERE room_id=%s", (rid,)).fetchone()
        assert not db.execute("SELECT 1 FROM room_images WHERE room_id=%s", (rid,)).fetchone()


def test_room_delete_protects_history_and_preferences(api):
    admin, student, teacher = headers(api, "admin1"), headers(api, "student1"), headers(api)
    booking = dict(room_id=1, booking_date="2027-02-02", start_time="10:00",
                   end_time="12:00", purpose="討論", item_ids=[1])
    bid = api.post("/api/bookings", headers=student, json=booking).json()["booking_id"]
    assert api.post(f"/api/bookings/{bid}/cancel", headers=student).status_code == 200
    assert api.delete("/api/admin/rooms/1", headers=admin).status_code == 409
    assert api.get("/api/bookings", headers=student).json()[0]["status"] == "cancelled"
    cid = course(api, teacher)
    path = f"/api/scheduling/courses/{cid}"
    assert api.post(path + "/preferences", headers=teacher, json=slot(room_id=3)).status_code == 201
    assert api.delete("/api/admin/rooms/3", headers=admin).status_code == 409
    assert api.get(path + "/preferences", headers=teacher).json()[0]["room_id"] == 3
    assert api.post(path + "/series", headers=admin, json=slot(room_id=2)).status_code == 201
    assert api.delete("/api/admin/rooms/2", headers=admin).status_code == 409
    assert api.delete(path, headers=admin).json()["action"] == "deactivated"
    assert api.delete("/api/admin/rooms/2", headers=admin).status_code == 409
    assert api.get(path + "/series", headers=admin).json()[0]["active"] is False


def test_room_delete_racing_with_booking(api):
    admin, student = headers(api, "admin1"), headers(api, "student1")
    data = dict(room_id=1, booking_date="2027-02-02", start_time="10:00",
                end_time="12:00", purpose="討論")
    with ThreadPoolExecutor(max_workers=2) as pool:
        delete = pool.submit(api.delete, "/api/admin/rooms/1", headers=admin)
        booking = pool.submit(api.post, "/api/bookings", headers=student, json=data)
    assert (delete.result().status_code, booking.result().status_code) in {(204, 404), (409, 201)}


def test_last_room_deleted(api):
    admin = headers(api, "admin1")
    with connect() as db:
        db.execute("DELETE FROM rooms WHERE room_id <> 1")
    assert api.delete("/api/admin/rooms/1", headers=admin).status_code == 204
    with connect() as db:
        for script in ("seed.sql", "room_profiles.sql"):
            db.execute((ROOT / "database" / script).read_text(encoding="utf-8"))
    assert api.get("/api/rooms").json() == []
    assert "目前沒有教室" in api.get("/bookings/calendar", headers=admin).text
    assert api.get("/api/scheduling/bootstrap", headers=admin).json()["rooms"] == []
