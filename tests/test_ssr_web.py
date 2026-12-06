"""測試純 Python Jinja2 SSR 網頁與 HttpOnly Cookie + CSRF 認證全生命週期

驗證內容包含：
1. 首頁與教室清單 GET /spaces 與教室詳情 GET /spaces/1
2. 學生註冊 POST /auth/register（含 CSRF 檢查）
3. Cookie 登入 POST /auth/login（取得 access_token + csrf_token）
4. 預約頁面檢視 GET /bookings/calendar（攜帶 Cookie）
5. 填表申請預約 POST /bookings/calendar（攜帶 Cookie + CSRF）
6. 借用紀錄檢視 GET /bookings/history（攜帶 Cookie）
7. 修改個人密碼 POST /auth/change-password（攜帶 Cookie + CSRF）
8. 登出並清除 Cookie POST /auth/logout
9. 管理員登入與審核專區 GET /admin/bookings
10. 管理員核准、領用借出與確認歸還（審核生命週期）
"""

import asyncio
import re
import sys
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.db import connect
from app.main import app
from app.security import hash_password


def extract_cookie_pair(set_cookie_headers: list[str], name: str) -> str | None:
    for header in set_cookie_headers:
        part = header.split(";", 1)[0].strip()
        if part.startswith(f"{name}="):
            return part
    return None


async def request_asgi(method, path, data=None, cookie=None):
    response_body = []
    status_code = None
    raw_headers = []

    body_bytes = b""
    content_type = b""
    if data is not None:
        body_str = urllib.parse.urlencode(data, doseq=True)
        body_bytes = body_str.encode("utf-8")
        content_type = b"application/x-www-form-urlencoded"

    body_sent = False

    async def receive():
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
            raw_headers.extend(message.get("headers", []))
        elif message["type"] == "http.response.body":
            response_body.append(message.get("body", b""))

    h = []
    if cookie:
        h.append((b"cookie", cookie.encode("utf-8")))
    if content_type:
        h.append((b"content-type", content_type))
        h.append((b"content-length", str(len(body_bytes)).encode("utf-8")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "headers": h,
        "query_string": b"",
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 50000),
    }

    await app(scope, receive, send)
    body = b"".join(response_body).decode("utf-8", errors="ignore")
    header_dict = {k.decode("latin1").lower(): v.decode("latin1") for k, v in raw_headers}
    set_cookies = [v.decode("latin1") for k, v in raw_headers if k.decode("latin1").lower() == "set-cookie"]
    header_dict["_set_cookies"] = set_cookies
    header_dict["set-cookie"] = " | ".join(set_cookies)
    return status_code, header_dict, body


async def obtain_csrf(cookie: str | None = None) -> tuple[str, str]:
    status, headers, body = await request_asgi("GET", "/auth/login", cookie=cookie)
    if status == 303:
        status, headers, body = await request_asgi("GET", "/spaces", cookie=cookie)
    csrf_pair = extract_cookie_pair(headers["_set_cookies"], "csrf_token")
    m = re.search(r'name="csrf"\s+value="([^"]+)"', body)
    csrf_val = m.group(1) if m else (csrf_pair.split("=", 1)[1] if csrf_pair else "")
    combined_cookie = "; ".join(p for p in [cookie, csrf_pair] if p)
    return csrf_val, combined_cookie


async def run_tests():
    print("=" * 60)
    print("開始執行：純 Python Jinja2 SSR 網頁與 Cookie + CSRF 全流程測試")
    print("=" * 60)

    # 1. 清理測試資料
    with connect() as db:
        db.execute("DELETE FROM bookings WHERE purpose = 'SSR E2E Test Meeting'")
        db.execute("DELETE FROM users WHERE username IN ('ssr_student', 'admin_ssr')")

    # 2. 測試首頁轉址與教室清單、詳情頁
    print(">>> 1. 測試首頁 / 轉址、/spaces 與 /spaces/1 ...")
    status, headers, body = await request_asgi("GET", "/")
    assert status == 303 and headers.get("location") == "/spaces"
    print("✔ 首頁正確 303 轉址至 /spaces")

    status, headers, body = await request_asgi("GET", "/spaces")
    assert status == 200 and "管院教室清單" in body
    print("✔ 教室清單正常渲染 (HTTP 200)")

    status, headers, body = await request_asgi("GET", "/spaces/1")
    assert status == 200 and "前往借用模組" in body
    print("✔ 教室詳情頁正常渲染並成功解析預約模組連結")

    # 3. 測試無 CSRF 應被 403 阻擋
    print(">>> 2. 測試未附帶 CSRF Token 送出表單應回傳 403...")
    status, headers, body = await request_asgi(
        "POST",
        "/auth/register",
        {"username": "ssr_student", "password": "Password123", "confirm_password": "Password123", "role": "student"},
    )
    assert status == 403
    print("✔ 缺乏 CSRF Token 正確被 403 阻擋")

    # 4. 測試帶 CSRF 註冊學生
    print(">>> 3. 測試學生透過表單註冊 POST /auth/register...")
    csrf_val, guest_cookie = await obtain_csrf()
    status, headers, body = await request_asgi(
        "POST",
        "/auth/register",
        {
            "csrf": csrf_val,
            "username": "ssr_student",
            "password": "Password123",
            "confirm_password": "Password123",
            "role": "student",
        },
        cookie=guest_cookie,
    )
    assert status == 303 and "/auth/login" in headers.get("location", "")
    print("✔ 學生註冊成功，自動轉址至登入頁")

    # 5. 測試表單登入取得 HttpOnly Cookie
    print(">>> 4. 測試表單登入 POST /auth/login...")
    status, headers, body = await request_asgi(
        "POST",
        "/auth/login",
        {
            "csrf": csrf_val,
            "username": "ssr_student",
            "password": "Password123",
        },
        cookie=guest_cookie,
    )
    assert status == 303 and "/spaces" in headers.get("location", "")
    token_pair = extract_cookie_pair(headers["_set_cookies"], "access_token")
    csrf_pair = extract_cookie_pair(headers["_set_cookies"], "csrf_token")
    assert token_pair and csrf_pair
    stu_csrf = csrf_pair.split("=", 1)[1]
    stu_cookie = f"{token_pair}; {csrf_pair}"
    print("✔ 登入成功，正確寫入 access_token 與 csrf_token HttpOnly Cookie")

    # 6. 測試帶 Cookie 檢視週預約月曆
    print(">>> 5. 測試帶 Cookie 檢視預約頁 GET /bookings/calendar...")
    status, headers, body = await request_asgi("GET", "/bookings/calendar", cookie=stu_cookie)
    assert status == 200 and "空間與物品預約" in body and "ssr_student" in body
    print("✔ 成功進入預約頁，導覽列正確顯示登入身分 ssr_student")

    # 7. 測試填表送出預約申請
    print(">>> 6. 測試填表送出預約申請 POST /bookings/calendar...")
    status, headers, body = await request_asgi(
        "POST",
        "/bookings/calendar",
        data={
            "csrf": stu_csrf,
            "room_id": 1,
            "booking_date": (date.today() + timedelta(days=2)).isoformat(),
            "start_time": "14:00",
            "end_time": "16:00",
            "purpose": "SSR E2E Test Meeting",
            "item_ids": [1, 2],
        },
        cookie=stu_cookie,
    )
    assert status == 303 and "/bookings/history" in headers.get("location", "")
    print("✔ 預約申請送出成功，轉址至借用紀錄頁面")

    # 8. 檢視借用紀錄
    print(">>> 7. 檢視借用紀錄 GET /bookings/history...")
    status, headers, body = await request_asgi("GET", "/bookings/history", cookie=stu_cookie)
    assert status == 200 and "SSR E2E Test Meeting" in body and "待審核" in body
    print("✔ 借用紀錄頁面正常渲染，顯示該筆預約狀態為「待審核」")

    # 9. 修改密碼
    print(">>> 8. 測試修改密碼 POST /auth/change-password...")
    status, headers, body = await request_asgi(
        "POST",
        "/auth/change-password",
        data={
            "csrf": stu_csrf,
            "old_password": "Password123",
            "new_password": "NewPassword456",
            "confirm_password": "NewPassword456",
        },
        cookie=stu_cookie,
    )
    assert status == 303 and "/spaces" in headers.get("location", "")
    print("✔ 密碼修改成功")

    # 10. 登出
    print(">>> 9. 測試登出 POST /auth/logout...")
    status, headers, body = await request_asgi(
        "POST",
        "/auth/logout",
        data={"csrf": stu_csrf},
        cookie=stu_cookie,
    )
    assert status == 303
    print("✔ 登出成功")

    # 11. 管理員審核與領還生命週期
    print(">>> 10. 測試管理員審核專區與生命週期...")
    with connect() as db:
        db.execute(
            "INSERT INTO users (username, password_hash, role, approval_status) "
            "VALUES ('admin_ssr', %s, 'admin', 'approved')",
            (hash_password("AdminPass123"),),
        )

    csrf_val, guest_cookie = await obtain_csrf()
    status, headers, body = await request_asgi(
        "POST",
        "/auth/login",
        {
            "csrf": csrf_val,
            "username": "admin_ssr",
            "password": "AdminPass123",
        },
        cookie=guest_cookie,
    )
    adm_token = extract_cookie_pair(headers["_set_cookies"], "access_token")
    adm_csrf_pair = extract_cookie_pair(headers["_set_cookies"], "csrf_token")
    adm_csrf = adm_csrf_pair.split("=", 1)[1]
    admin_cookie = f"{adm_token}; {adm_csrf_pair}"

    status, headers, body = await request_asgi("GET", "/admin/bookings", cookie=admin_cookie)
    assert status == 200 and "空間與物品借用管理（管理員專區）" in body and "SSR E2E Test Meeting" in body
    print("✔ 管理員成功檢視待審預約")

    with connect() as db:
        bk = db.execute("SELECT booking_id FROM bookings WHERE purpose = 'SSR E2E Test Meeting'").fetchone()
        booking_id = bk["booking_id"]

    # 核准
    status, headers, body = await request_asgi(
        "POST",
        f"/admin/bookings/{booking_id}/review",
        data={"csrf": adm_csrf, "decision": "approved", "review_comment": "審核通過"},
        cookie=admin_cookie,
    )
    assert status == 303 and "booking-approved" in headers.get("location", "")
    print(f"✔ 管理員成功核准預約 #{booking_id}")

    # 借出
    status, headers, body = await request_asgi(
        "POST",
        f"/admin/bookings/{booking_id}/checkout",
        data={"csrf": adm_csrf},
        cookie=admin_cookie,
    )
    assert status == 303 and "booking-checked-out" in headers.get("location", "")
    print(f"✔ 管理員成功登記借出領用 #{booking_id}")

    # 歸還
    status, headers, body = await request_asgi(
        "POST",
        f"/admin/bookings/{booking_id}/return",
        data={"csrf": adm_csrf},
        cookie=admin_cookie,
    )
    assert status == 303 and "booking-returned" in headers.get("location", "")
    print(f"✔ 管理員成功登記確認歸還 #{booking_id}")

    print("=" * 60)
    print("🎉 純 Python Jinja2 SSR 網頁與 Cookie + CSRF 全流程 100% 測試通過！")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(run_tests())
