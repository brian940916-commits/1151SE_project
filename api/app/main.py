"""核心入口 (Main FastAPI Application)

整合三大模組路由：
- auth: 認證、帳號審核與密碼修改（REST API 與 Jinja2 SSR）
- spaces / room_photos: 空間查詢、樓層互動平面圖、教室管理與全景照片
- bookings: 空間與物品預約借用、跨教室庫存計算與管理員審核領還
- scheduling / scheduling_pages: 志願排課、正式課表與調課審核
"""

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.staticfiles import StaticFiles

from . import accounts
from .db import ROOT
from .tab_sessions import TabSessions
from .pages import page
from .routers import (
    auth,
    bookings,
    room_photos,
    scheduling,
    scheduling_pages,
    spaces,
)

app = FastAPI(title="1151 SE 管院空間系統")
app.add_middleware(TabSessions)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

# 掛載所有模組路由
app.include_router(auth.router)
app.include_router(spaces.router)
app.include_router(room_photos.router)
app.include_router(bookings.router)
app.include_router(scheduling.router)
app.include_router(scheduling_pages.router)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return await http_exception_handler(request, exc)
    return page(
        request,
        "auth/error.html",
        user=getattr(request.state, "user", None),
        error=exc.detail,
        status=exc.status_code,
    )


# 向上相容導出（供既有單元與整合測試引用）
Credentials = accounts.Credentials
Registration = accounts.Registration
ChangePassword = accounts.ChangePassword
Decision = accounts.Decision
login = accounts.login
register = accounts.register
me = auth.me
change_password = auth.change_password
logout = auth.api_logout
pending = accounts.pending
review = accounts.review

rooms = spaces.rooms
RoomCreate = spaces.RoomCreate
create_room = spaces.create_room

ItemCreate = bookings.ItemCreate
ItemQuantityUpdate = bookings.ItemQuantityUpdate
create_item = bookings.create_item
update_item_quantity = bookings.update_item_quantity
