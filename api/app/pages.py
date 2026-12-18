import secrets
from typing import Annotated

from fastapi import Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from .auth import check_csrf
from .db import ROOT
from .tab_sessions import clear_cookie, cookie_name, cookie_path, read_cookie

templates = Jinja2Templates(directory=ROOT / "templates")
notices = {
    "registered": "學生帳號已建立，請登入。",
    "pending": "老師帳號已送審，核准後即可登入。",
    "login": "登入成功。",
    "logout": "已登出。",
    "reviewed": "已處理申請。",
    "password-changed": "密碼已成功修改！",
    "photo-updated": "已更新照片。",
    "room-updated": "已儲存教室資料。",
    "room-deleted": "已刪除教室及其照片。",
    "room-created": "已成功新增空間教室！",
    "photo-removed": "已移除照片。",
    "booking-cancelled": "已取消借用申請。",
    "booking-created": "借用申請已成功送出，請等待管理員審核。",
    "booking-approved": "已核准借用申請。",
    "booking-rejected": "已退件該借用申請。",
    "booking-checked-out": "已完成借出領用登記。",
    "booking-returned": "已確認歸還完成。",
    "item-created": "已成功新增租借物品！",
    "item-updated": "物品庫存總量已成功更新！",
}


def verify_form(request: Request, csrf: Annotated[str, Form()] = ""):
    check_csrf(request, csrf)


def cookie_options(request: Request):
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto") == "https"
    )
    return {"path": cookie_path(request), "httponly": True, "samesite": "lax", "secure": is_https}


def page(request: Request, template: str, *, user=None, status=200, **context):
    expired = hasattr(request.state, "user") and user is None and read_cookie(request, "access_token") is not None
    csrf = read_cookie(request, "csrf_token") or secrets.token_urlsafe(32)
    notice_key = request.query_params.get("notice")
    msg = context.pop("message", None)
    if msg is None:
        if expired:
            msg = "登入已過期，請重新登入。"
        elif notice_key in notices:
            msg = notices[notice_key]
        else:
            msg = request.query_params.get("message")
    err = context.pop("error", None)
    if err is None:
        err = request.query_params.get("error")

    response = templates.TemplateResponse(
        request=request,
        name=template,
        context={
            "user": user,
            "csrf": csrf,
            "message": msg,
            "error": err,
            **context,
        },
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )
    if not read_cookie(request, "csrf_token"):
        response.set_cookie(cookie_name(request, "csrf_token"), csrf, **cookie_options(request))
    if expired:
        clear_cookie(request, response, "access_token")
    return response


def redirect(path: str):
    return RedirectResponse(path, status_code=303, headers={"Cache-Control": "no-store"})
