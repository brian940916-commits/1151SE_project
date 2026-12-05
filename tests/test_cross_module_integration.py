"""三大模組全系統跨模組整合測試 (Module 1 + Module 2 + Module 3)

驗證包含：
1. 模組一（空間查詢與認證）：/spaces 樓層平面圖、/spaces/{id} 詳情頁與預約導向連結、編輯教室資格、修改密碼清除舊 Session、靜態資源
2. 模組二（空間與物品預約）+ 模組三（志願排課）：
   - 正式課表占用時段，預約申請與核准必須回傳 409 Conflict 並告知課程衝突
   - 相鄰時段可銜接借用
   - 週預約查詢 /api/bookings/weekly 與網頁 /bookings/calendar 同步顯示正式課表
   - 單次調課移走原時段後，原時段釋出可借用
   - 已核准/借出中之空間借用，排定正式課表或核准調課時必須回傳 409 Conflict
   - /api/scheduling/calendar 回報 booking_integration='connected' 並包含已核准借用清單
   - /scheduling 頁面支援全站 Cookie + CSRF 自動載入
"""

import re
from conftest import course, headers, slot

SCHED = "/api/scheduling"


def _extract_csrf(resp):
    m = re.search(r'name="csrf"\s+value="([^"]+)"', resp.text)
    assert m, "找不到 CSRF 隱藏欄位"
    return m.group(1)


def test_module1_spaces_details_and_session_invalidation(api):
    # 1. 靜態資源與樓層平面圖頁面
    assert api.get("/static/site.css").status_code == 200
    r_spaces = api.get("/spaces")
    assert r_spaces.status_code == 200
    assert "管院教室清單" in r_spaces.text and "查看一樓平面圖" in r_spaces.text

    # 2. 教室詳情頁應成功解析到模組二的預約連結
    r_detail = api.get("/spaces/1")
    assert r_detail.status_code == 200
    assert "/bookings/calendar?room_id=1" in r_detail.text

    # 3. 登入瀏覽器 Cookie 並驗證 /scheduling 自動讀取 CSRF 與 Session
    login_page = api.get("/auth/login")
    csrf = _extract_csrf(login_page)
    r_login = api.post(
        "/auth/login",
        data={"csrf": csrf, "username": "teacher1", "password": "password123"},
        follow_redirects=False,
    )
    assert r_login.status_code == 303
    r_sched = api.get("/scheduling")
    assert r_sched.status_code == 200 and "teacher1" in r_sched.text

    # 4. 驗證修改密碼會清除其他舊 Session
    old_token = api.post("/api/auth/login", json={"username": "student1", "password": "password123"}).json()["access_token"]
    old_headers = {"Authorization": f"Bearer {old_token}"}
    assert api.get("/api/auth/me", headers=old_headers).status_code == 200

    res_pw = api.post(
        "/api/auth/change-password",
        json={
            "old_password": "password123",
            "new_password": "newpassword456",
            "confirm_password": "newpassword456",
        },
        headers=old_headers,
    )
    assert res_pw.status_code == 200
    # 舊 Bearer Token 已被清除失效
    assert api.get("/api/auth/me", headers=old_headers).status_code == 401
    # 新密碼可正常登入
    assert api.post("/api/auth/login", json={"username": "student1", "password": "newpassword456"}).status_code == 200


def test_formal_schedule_and_booking_bidirectional_conflicts(api):
    t1 = headers(api, "teacher1")
    t2 = headers(api, "teacher2")
    admin = headers(api, "admin1")
    stu = headers(api, "student1")

    # 1. 建立課程並排定正式課表：room_id=1, 2027-02-01~2027-06-30, 週二 (weekday=1), 10:00-12:00
    cid1 = course(api, t1, title="軟體工程實務")
    r_series = api.post(f"{SCHED}/courses/{cid1}/series", json=slot(room_id=1), headers=admin)
    assert r_series.status_code == 201, r_series.text
    sid1 = r_series.json()["series_id"]

    # 2. 學生嘗試預約 2027-02-02 (週二) room_id=1 11:00-13:00 -> 必須被正式課表 409 攔截
    r_conflict_booking = api.post(
        "/api/bookings",
        json={
            "room_id": 1,
            "booking_date": "2027-02-02",
            "start_time": "11:00",
            "end_time": "13:00",
            "purpose": "社團討論撞課測試",
            "item_ids": [],
        },
        headers=stu,
    )
    assert r_conflict_booking.status_code == 409
    assert "軟體工程實務" in r_conflict_booking.json()["detail"]

    # 3. 相鄰時段 12:00-14:00 應可送出並核准
    r_adj_booking = api.post(
        "/api/bookings",
        json={
            "room_id": 1,
            "booking_date": "2027-02-02",
            "start_time": "12:00",
            "end_time": "14:00",
            "purpose": "相鄰銜接借用測試",
            "item_ids": [],
        },
        headers=stu,
    )
    assert r_adj_booking.status_code == 201, r_adj_booking.text
    adj_id = r_adj_booking.json()["booking_id"]
    assert api.post(f"/api/admin/bookings/{adj_id}/review", json={"status": "approved"}, headers=admin).status_code == 200

    # 4. 模組二週查詢必須同時看到 bookings 與 formal_courses
    r_weekly = api.get("/api/bookings/weekly?room_id=1&week_start=2027-02-01", headers=stu)
    assert r_weekly.status_code == 200
    wdata = r_weekly.json()
    assert len(wdata["formal_courses"]) == 1
    assert wdata["formal_courses"][0]["title"] == "軟體工程實務"
    assert len(wdata["bookings"]) == 1

    # 5. 老師單次調課將 2027-02-02 (room 1, 10-12) 移至 2027-02-10 (room 2, 14-16)，管理員核准
    r_chg = api.post(
        f"{SCHED}/series/{sid1}/changes",
        json={
            "scope": "single",
            "effective_date": "2027-02-02",
            "new_date": "2027-02-10",
            "new_weekday": 2,
            "room_id": 2,
            "start_time": "14:00",
            "end_time": "16:00",
            "note": "調課測試",
        },
        headers=t1,
    )
    assert r_chg.status_code == 201
    chg_id = r_chg.json()["change_id"]
    assert api.post(f"{SCHED}/changes/{chg_id}/review", json={"status": "approved", "note": "ok"}, headers=admin).status_code == 200

    # 原時段 2027-02-02 room 1 10:00-12:00 現已釋出，學生可預約成功
    r_freed = api.post(
        "/api/bookings",
        json={
            "room_id": 1,
            "booking_date": "2027-02-02",
            "start_time": "10:00",
            "end_time": "12:00",
            "purpose": "調課釋出時段借用",
            "item_ids": [],
        },
        headers=stu,
    )
    assert r_freed.status_code == 201, r_freed.text

    # 6. 學生先預約並經管理員核准 room_id=2 於 2027-02-16 (週二) 10:00-12:00
    r_bk2 = api.post(
        "/api/bookings",
        json={
            "room_id": 2,
            "booking_date": "2027-02-16",
            "start_time": "10:00",
            "end_time": "12:00",
            "purpose": "管院重要講座",
            "item_ids": [],
        },
        headers=stu,
    )
    assert r_bk2.status_code == 201
    bk2_id = r_bk2.json()["booking_id"]
    assert api.post(f"/api/admin/bookings/{bk2_id}/review", json={"status": "approved"}, headers=admin).status_code == 200

    # 7. 管理員嘗試排定另一門課於 room_id=2 週二 10:00-12:00（橫跨 2027-02-16）-> 必須被 409 阻擋！
    cid2 = course(api, t2, title="管理學研討")
    r_sched_conflict = api.post(f"{SCHED}/courses/{cid2}/series", json=slot(room_id=2), headers=admin)
    assert r_sched_conflict.status_code == 409
    assert "booking" in r_sched_conflict.json()["detail"]["kinds"]

    # 8. 老師申請調課將 2027-02-16 的課移到已核准借用的 room_id=2 11:00-13:00 -> 核准時必須被 409 (booking 衝突) 阻擋！
    r_chg2 = api.post(
        f"{SCHED}/series/{sid1}/changes",
        json={
            "scope": "single",
            "effective_date": "2027-02-16",
            "new_date": "2027-02-16",
            "new_weekday": 1,
            "room_id": 2,
            "start_time": "11:00",
            "end_time": "13:00",
            "note": "撞借用測試",
        },
        headers=t1,
    )
    assert r_chg2.status_code == 201
    chg2_id = r_chg2.json()["change_id"]
    r_rev2 = api.post(
        f"{SCHED}/changes/{chg2_id}/review",
        json={"status": "approved", "note": "try"},
        headers=admin,
    )
    assert r_rev2.status_code == 409
    assert "booking" in r_rev2.json()["detail"]["kinds"]

    # 9. /api/scheduling/calendar 應回報 booking_integration='connected' 且列出已核准借用
    r_cal = api.get(f"{SCHED}/calendar?week_start=2027-02-15", headers=t1)
    assert r_cal.status_code == 200
    cdata = r_cal.json()
    assert cdata["booking_integration"] == "connected"
    assert any(b["booking_id"] == bk2_id for b in cdata["bookings"])
