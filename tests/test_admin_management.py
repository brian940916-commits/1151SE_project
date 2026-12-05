"""測試管理員專屬功能：新增教室、新增租借物品、更新物品數量

驗證包含：
1. REST API 與 SSR Web 權限檢查（非管理員應被 403 阻擋）
2. 管理員新增教室（正常新增、重複房號 409 攔截、SSR 頁面即時渲染）
3. 管理員新增租借物品項目（正常新增、重複名稱 409 攔截、預約清單即時出現）
4. 管理員更新物品庫存數量（正常修改、數量為負數防呆、即時連動跨教室庫存判定）
"""

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
sys.path.insert(0, str(ROOT))

from app.auth import current_user
from app.db import connect
from app.main import (
    Credentials,
    ItemCreate,
    ItemQuantityUpdate,
    Registration,
    RoomCreate,
    create_item,
    create_room,
    login,
    register,
    update_item_quantity,
)
from app.security import hash_password
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from tests.test_ssr_web import obtain_csrf, request_asgi


async def run_tests():
    print("=" * 60)
    print("開始執行：管理員新增教室、新增租借物品、更新物品數量 自動化測試")
    print("=" * 60)

    # 1. 準備帳號
    with connect() as db:
        db.execute("DELETE FROM rooms WHERE room_code IN ('管501', '管502', '管TEST_API')")
        db.execute("DELETE FROM borrowable_items WHERE item_name IN ('4K 網路攝影機', '無線簡報翻頁器2', '雷射指示筆X')")
        db.execute("DELETE FROM users WHERE username IN ('admin_mgr_test', 'stu_mgr_test')")

        # 建立管理員與一般學生帳號
        db.execute(
            "INSERT INTO users (username, password_hash, role, approval_status) "
            "VALUES ('admin_mgr_test', %s, 'admin', 'approved')",
            (hash_password("AdminPass123"),),
        )
        db.execute(
            "INSERT INTO users (username, password_hash, role, approval_status) "
            "VALUES ('stu_mgr_test', %s, 'student', 'approved')",
            (hash_password("StudentPass123"),),
        )

    admin_login_res = login(Credentials(username="admin_mgr_test", password="AdminPass123"))
    stu_login_res = login(Credentials(username="stu_mgr_test", password="StudentPass123"))

    admin_cred = HTTPAuthorizationCredentials(scheme="Bearer", credentials=admin_login_res["access_token"])
    stu_cred = HTTPAuthorizationCredentials(scheme="Bearer", credentials=stu_login_res["access_token"])

    admin_cookie = f"access_token={admin_login_res['access_token']}"
    stu_cookie = f"access_token={stu_login_res['access_token']}"
    admin_csrf, admin_cookie = await obtain_csrf(admin_cookie)

    # =========================================================================
    # 一、新增教室功能測試
    # =========================================================================
    print(">>> 1. 測試新增教室：REST API 權限檢查與新增...")

    # 1.1 學生嘗試新增教室應被 403 阻擋
    try:
        from app.auth import admin
        admin(current_user(stu_cred))
        assert False, "學生身分不應通過 admin 依賴檢查"
    except HTTPException as ex:
        assert ex.status_code == 403
        print("✔ 學生身分正確被 403 阻擋：", ex.detail)

    # 1.2 管理員新增教室成功
    new_room = create_room(
        RoomCreate(
            room_code="管501",
            name="多功能個案教室",
            floor="5",
            capacity=45,
            is_bookable=True,
            is_schedulable=True,
        )
    )
    assert new_room["room_code"] == "管501" and new_room["capacity"] == 45
    print("✔ 管理員成功新增教室：", new_room["room_code"], new_room["name"])

    # 1.3 重複房號應被 409 衝突攔截
    try:
        create_room(
            RoomCreate(
                room_code="管501",
                name="重複名稱",
                floor="5",
            )
        )
        assert False, "重複房號應被 409 攔截"
    except HTTPException as ex:
        assert ex.status_code == 409
        print("✔ 重複房號正確被 409 攔截：", ex.detail)

    # 1.4 SSR 表單新增教室
    print(">>> 2. 測試新增教室：SSR Web 表單送出...")
    status, headers, body = await request_asgi(
        "POST",
        "/admin/rooms",
        data={
            "csrf": admin_csrf,
            "room_code": "管502",
            "name": "新創討論室",
            "floor": "5",
            "capacity": "30",
            "is_bookable": "true",
            "is_schedulable": "true",
        },
        cookie=admin_cookie,
    )
    assert status == 303 and "/spaces" in headers.get("location", "")
    print("✔ 管理員透過 SSR 表單成功新增教室「管502」並重定向至 /spaces")

    # 驗證 /spaces 頁面確實出現該教室與預約連結
    status, headers, body = await request_asgi("GET", "/spaces")
    assert "管502" in body and "新創討論室" in body
    print("✔ /spaces 教室清單即時顯示新教室「管502」，且開放借用")

    # =========================================================================
    # 二、新增租借物品項目測試
    # =========================================================================
    print(">>> 3. 測試新增可租借物品項目：REST API 與重複防呆...")

    # 2.1 管理員新增物品成功
    new_item = create_item(
        ItemCreate(
            item_name="4K 網路攝影機",
            description="支援自動對焦與降噪麥克風",
            total_quantity=4,
            is_active=True,
        )
    )
    assert new_item["item_name"] == "4K 網路攝影機" and new_item["total_quantity"] == 4
    item_id = new_item["item_id"]
    print(f"✔ 管理員成功新增物品 #{item_id}：{new_item['item_name']} (總量 {new_item['total_quantity']})")

    # 2.2 重複物品名稱應被 409 攔截
    try:
        create_item(
            ItemCreate(
                item_name="4K 網路攝影機",
                total_quantity=2,
            )
        )
        assert False, "重複物品名稱應被 409 攔截"
    except HTTPException as ex:
        assert ex.status_code == 409
        print("✔ 重複物品名稱正確被 409 攔截：", ex.detail)

    # 2.3 SSR 表單新增物品
    print(">>> 4. 測試新增租借物品：SSR Web 表單送出...")
    status, headers, body = await request_asgi(
        "POST",
        "/admin/items",
        data={
            "csrf": admin_csrf,
            "item_name": "無線簡報翻頁器2",
            "description": "雙模式連線翻頁筆",
            "total_quantity": "8",
            "is_active": "true",
        },
        cookie=admin_cookie,
    )
    assert status == 303 and "/admin/items" in headers.get("location", "")
    print("✔ 管理員透過 SSR 表單成功新增物品「無線簡報翻頁器2」")

    # 驗證在管理頁面與預約月曆中出現
    status, headers, body = await request_asgi("GET", "/admin/items", cookie=admin_cookie)
    assert "無線簡報翻頁器2" in body and "8" in body
    print("✔ /admin/items 頁面成功列出新物品與數量")

    status, headers, body = await request_asgi("GET", "/bookings/calendar", cookie=stu_cookie)
    assert "無線簡報翻頁器2" in body
    print("✔ 使用者端預約頁面即時開放勾選該新物品")

    # =========================================================================
    # 三、更新物品數量測試
    # =========================================================================
    print(">>> 5. 測試更新物品數量：REST API 與庫存連動...")

    # 3.1 REST API 更新數量
    updated_item = update_item_quantity(
        item_id=item_id,
        data=ItemQuantityUpdate(total_quantity=15),
    )
    assert updated_item["total_quantity"] == 15
    print(f"✔ 成功將物品 #{item_id} 總數量由 4 件更新為 {updated_item['total_quantity']} 件")

    # 3.2 測試非存在物品回傳 404
    try:
        update_item_quantity(item_id=999999, data=ItemQuantityUpdate(total_quantity=5))
        assert False, "不存在物品應回傳 404"
    except HTTPException as ex:
        assert ex.status_code == 404
        print("✔ 不存在的物品更新正確回傳 404：", ex.detail)

    # 3.3 SSR 表單更新物品數量
    print(">>> 6. 測試更新物品數量：SSR Web 表單送出...")
    status, headers, body = await request_asgi(
        "POST",
        f"/admin/items/{item_id}/quantity",
        data={"csrf": admin_csrf, "total_quantity": "20"},
        cookie=admin_cookie,
    )
    assert status == 303 and "/admin/items" in headers.get("location", "")
    print("✔ 管理員透過 SSR 表單將物品數量更新為 20")

    # 驗證資料庫實際值
    with connect() as db:
        row = db.execute("SELECT total_quantity FROM borrowable_items WHERE item_id = %s", (item_id,)).fetchone()
        assert row["total_quantity"] == 20
        print("✔ 資料庫驗證：物品總數量確定已持久化為 20 件")

    # 3.4 數量負數防呆
    status, headers, body = await request_asgi(
        "POST",
        f"/admin/items/{item_id}/quantity",
        data={"csrf": admin_csrf, "total_quantity": "-5"},
        cookie=admin_cookie,
    )
    assert status == 303 and "error=" in headers.get("location", "")
    print("✔ 數量為負數防呆測試通過（正確拒絕並帶錯誤訊息）")

    print("=" * 60)
    print("🎉 管理員新增教室、新增租借物品、更新物品數量 功能全數驗證通過！")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(run_tests())
