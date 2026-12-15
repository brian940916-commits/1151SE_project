from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from conftest import ROOT, course, headers, slot
from app.db import connect
from app.services import scheduling


def request_data():
    return dict(room_id=1, booking_date="2027-02-02", start_time="10:00",
                end_time="12:00", purpose="課堂討論", item_ids=[1])


def test_pending_owner_cancel_and_resubmit(api):
    student = headers(api, "student1")
    admin = headers(api, "admin1")
    other = headers(api, "teacher2")
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: api.post("/api/bookings", headers=student, json=request_data()), range(2)))
    assert sorted(r.status_code for r in responses) == [201, 409]
    bid = next(r.json()["booking_id"] for r in responses if r.status_code == 201)
    cancel = f"/api/bookings/{bid}/cancel"
    assert api.post(cancel, headers=other).status_code == 404
    assert api.post(cancel, headers=student).status_code == 200
    assert api.post(cancel, headers=student).status_code == 409
    assert api.post(f"/api/admin/bookings/{bid}/review", headers=admin, json={"status":"approved"}).status_code == 409
    row = api.get("/api/bookings", headers=student).json()[0]
    assert row["status"] == "cancelled" and row["items"][0]["status"] == "released"
    replacement = api.post("/api/bookings", headers=student, json=request_data())
    assert replacement.status_code == 201
    new_id = replacement.json()["booking_id"]
    approved = api.post(f"/api/admin/bookings/{new_id}/review", headers=admin, json={"status": "approved"})
    assert approved.status_code == 200
    assert api.post(f"/api/bookings/{new_id}/cancel", headers=student).status_code == 409


def test_review_and_cancel_are_mutually_exclusive(api):
    student = headers(api, "student1")
    admin = headers(api, "admin1")
    bid = api.post("/api/bookings", headers=student, json=request_data()).json()["booking_id"]
    with ThreadPoolExecutor(2) as pool:
        cancel = pool.submit(api.post, f"/api/bookings/{bid}/cancel", headers=student)
        review = pool.submit(api.post, f"/api/admin/bookings/{bid}/review", headers=admin, json={"status":"approved"})
        assert sorted([cancel.result().status_code, review.result().status_code]) == [200, 409]
    row = api.get("/api/bookings", headers=student).json()[0]
    assert (row["status"], row["items"][0]["status"]) in {("cancelled", "released"), ("approved", "reserved")}


def test_expiration_and_legacy_duplicates(api, monkeypatch):
    student = headers(api, "student1")
    admin = headers(api, "admin1")
    bid = api.post("/api/bookings", headers=student, json=request_data()).json()["booking_id"]
    with connect() as db:
        db.execute("DROP INDEX uq_pending_booking_slot")
        db.execute("""INSERT INTO bookings(user_id,room_id,booking_date,start_time,end_time,purpose)
                      SELECT user_id,room_id,booking_date,start_time,end_time,purpose FROM bookings""")
        sql = (ROOT / "database/migrations/007_booking_review.sql").read_text(encoding="utf8")
        db.execute(sql)
        db.execute(sql)
    rows = api.get("/api/bookings?status=pending", headers=admin).json()
    assert len(rows) == 2 and all(row["duplicate_pending"] for row in rows)
    monkeypatch.setattr(scheduling, "local_now", lambda: datetime(2027, 2, 2, 10))
    for status in ("approved", "rejected"):
        assert api.post(f"/api/admin/bookings/{bid}/review", headers=admin, json={"status":status}).status_code == 409
    assert api.post("/api/bookings", headers=student, json=request_data()).status_code == 400
    assert api.get("/api/bookings?status=pending", headers=admin).json() == []
    rows = api.get("/api/bookings?status=expired", headers=student).json()
    assert len(rows) == 2 and rows[-1]["items"][0]["status"] == "released"
    page = api.get("/admin/bookings?status=expired", headers=admin)
    assert "已逾期" in page.text and "核准申請" not in page.text
    weekly = api.get("/api/bookings/weekly?room_id=1&week_start=2027-02-01", headers=student)
    assert weekly.json()["bookings"] == []


def test_room_eligibility_and_web_session(api):
    with connect() as db:
        db.execute("UPDATE rooms SET is_schedulable=false WHERE room_id=2")
    teacher = headers(api)
    cid = course(api, teacher)
    path = f"/api/scheduling/courses/{cid}/preferences"
    assert api.post(path, headers=teacher, json=slot(room_id=2)).status_code == 409
    assert api.post(path, headers=teacher, json=slot(room_id=3)).status_code == 201
    api.get("/scheduling")
    response = api.post("/auth/login", data=dict(username="teacher1", password="password123",
                        csrf=api.cookies["csrf_token"], destination="scheduling"))
    assert response.url.path == "/scheduling"
    assert "teacher1" in api.get("/spaces").text
    assert "teacher1" in api.get("/scheduling").text
    calendar = api.get("/bookings/calendar?room_id=2").text
    assert calendar.count("<select") == 1
    assert 'name="room_id" value="2"' in calendar
    assert api.post("/bookings/1/cancel").status_code == 403
