"""測試「免改資料庫、純前後端鎖死教室鑰匙」邏輯與畫面規範。"""

from contextlib import contextmanager
from datetime import date, time, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


def test_locked_room_key_frontend_and_api_rules():
    from app.main import app

    admin_user = {"user_id": 1, "username": "adm", "role": "admin", "approval_status": "approved"}
    student_user = {"user_id": 2, "username": "stu", "role": "student", "approval_status": "approved"}
    tomorrow = date.today() + timedelta(days=2)

    class FakeDB:
        def execute(self, sql, params=()):
            if "FROM rooms" in sql and "WHERE room_id" in sql:
                return _FakeResult([{"room_id": 24, "room_code": "管212", "name": "一般教室", "is_bookable": True}])
            if "FROM rooms" in sql:
                return _FakeResult([{"room_id": 24, "room_code": "管212", "name": "一般教室", "floor": "2", "capacity": 40, "is_bookable": True, "is_schedulable": True}])
            if "SELECT item_id, item_name FROM borrowable_items WHERE item_id =" in sql:
                return _FakeResult([{"item_id": 1, "item_name": "教室鑰匙"}])
            if "FROM borrowable_items" in sql:
                return _FakeResult([{"item_id": 2, "item_name": "投影筆", "description": "雷射簡報筆", "total_quantity": 10, "is_active": True}])
            if "SELECT booking_id FROM bookings" in sql:
                return _FakeResult([])
            if "INSERT INTO bookings" in sql:
                return _FakeResult([
                    {
                        "booking_id": 77,
                        "room_id": 24,
                        "user_id": 2,
                        "booking_date": tomorrow,
                        "start_time": time(10, 0),
                        "end_time": time(12, 0),
                        "purpose": "專題討論",
                        "status": "pending",
                        "created_at": None,
                    }
                ])
            if "FROM bookings b" in sql:
                return _FakeResult([
                    {
                        "booking_id": 77,
                        "room_id": 24,
                        "room_code": "管212",
                        "room_name": "一般教室",
                        "floor": "2",
                        "user_id": 2,
                        "applicant_username": "stu",
                        "applicant_role": "student",
                        "booking_date": tomorrow,
                        "start_time": time(10, 0),
                        "end_time": time(12, 0),
                        "purpose": "專題討論",
                        "status": "checked_out",
                        "review_comment": None,
                        "reviewed_by": 1,
                        "reviewer_username": "adm",
                        "reviewed_at": None,
                        "checked_out_by": 1,
                        "checkout_operator": "adm",
                        "checked_out_at": None,
                        "returned_by": None,
                        "return_operator": None,
                        "returned_at": None,
                        "created_at": None,
                    }
                ])
            if "FROM booking_items bi" in sql:
                return _FakeResult([
                    {
                        "booking_item_id": 1,
                        "booking_id": 77,
                        "item_id": 1,
                        "quantity": 1,
                        "status": "checked_out",
                        "checked_out_at": None,
                        "returned_at": None,
                        "item_name": "教室鑰匙",
                        "description": "舊通用鑰匙",
                    }
                ])
            return _FakeResult([])

    @contextmanager
    def fake_connect():
        yield FakeDB()

    client = TestClient(app)

    with patch("app.auth.get_user_by_token", return_value=admin_user), \
         patch("app.routers.bookings.connect", side_effect=fake_connect):
        h = {"Authorization": "Bearer tok"}
        # 1. 禁止手動新增鑰匙或改動舊通用鑰匙數量
        assert client.post("/api/admin/items", json={"item_name": "備用鑰匙", "total_quantity": 3}, headers=h).status_code == 400
        assert client.patch("/api/admin/items/1/quantity", json={"total_quantity": 99}, headers=h).status_code == 400

        # 2. /admin/items 畫面顯示唯讀教室鑰匙清單且不含「新增鑰匙」輸入選項
        r_admin = client.get("/admin/items", headers=h)
        assert r_admin.status_code == 200
        assert "管212 教室鑰匙" in r_admin.text and "共 1 間教室、合計 1 把" in r_admin.text

        # 3. /bookings/calendar 維持原格局並在借用物品呈現半透明、鎖定必借鑰匙
        r_cal = client.get("/bookings/calendar", headers=h)
        assert r_cal.status_code == 200
        assert 'class="booking-item-option is-room-key"' in r_cal.text
        assert "checked disabled" in r_cal.text
        assert "管212 教室鑰匙" in r_cal.text
        assert "投影筆" in r_cal.text

    with patch("app.auth.get_user_by_token", return_value=student_user), \
         patch("app.routers.bookings.connect", side_effect=fake_connect), \
         patch("app.routers.bookings.sched_store.scheduling_lock"), \
         patch("app.routers.bookings.assert_no_conflict"), \
         patch("app.routers.bookings.expire_pending_bookings"):
        h = {"Authorization": "Bearer tok"}
        # 4. 預約時未帶 item_ids 也會強制預設借用該教室鑰匙
        r_post = client.post(
            "/api/bookings",
            json={
                "room_id": 24,
                "booking_date": tomorrow.isoformat(),
                "start_time": "10:00",
                "end_time": "12:00",
                "purpose": "專題討論",
                "item_ids": [],
            },
            headers=h,
        )
        assert r_post.status_code == 201, r_post.text
        items_out = r_post.json()["items"]
        assert len(items_out) == 1
        assert items_out[0]["item_name"] == "管212 教室鑰匙"
        assert items_out[0]["quantity"] == 1
        assert items_out[0]["status"] == "reserved"

        # 5. 借用紀錄會將舊通用「教室鑰匙」乾淨轉譯為該教室專屬鑰匙，無重複
        r_list = client.get("/api/bookings", headers=h)
        assert r_list.status_code == 200
        row_items = r_list.json()[0]["items"]
        assert len(row_items) == 1
        assert row_items[0]["item_name"] == "管212 教室鑰匙"
        assert row_items[0]["status"] == "checked_out"


def test_locked_room_keys_integration(api):
    from conftest import headers

    adm = headers(api, "admin1")
    stu = headers(api, "student1")

    # /api/items 不再暴露通用「教室鑰匙」
    public_items = api.get("/api/items", headers=stu).json()
    assert not any(it["item_name"] == "教室鑰匙" for it in public_items)

    # 禁止手動新增或修改鑰匙數量
    assert api.post("/api/admin/items", json={"item_name": "教室鑰匙2", "total_quantity": 2}, headers=adm).status_code == 400
    assert api.patch("/api/admin/items/1/quantity", json={"total_quantity": 50}, headers=adm).status_code == 400

    # 預約未勾選任何器材時，仍強制預設附帶該教室鑰匙
    from app.services import scheduling
    tomorrow = (scheduling.local_now().date() + timedelta(days=3)).isoformat()
    r = api.post(
        "/api/bookings",
        json={
            "room_id": 1,
            "booking_date": tomorrow,
            "start_time": "10:00",
            "end_time": "12:00",
            "purpose": "驗證鎖定鑰匙",
            "item_ids": [],
        },
        headers=stu,
    )
    assert r.status_code == 201
    assert r.json()["items"][0]["item_name"].endswith("教室鑰匙")
    assert r.json()["items"][0]["quantity"] == 1

    # 新增一間教室，/admin/items 鑰匙總數自動 +1（34 -> 35）
    assert "合計 34 把" in api.get("/admin/items", headers=adm).text
    r_room = api.post("/api/admin/rooms", json={"room_code": "管588", "name": "測試新教室", "floor": "5"}, headers=adm)
    assert r_room.status_code == 201
    admin_html = api.get("/admin/items", headers=adm).text
    assert "合計 35 把" in admin_html and "管588 教室鑰匙" in admin_html
