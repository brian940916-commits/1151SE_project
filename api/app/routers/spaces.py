import urllib.parse
from typing import Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, Field

from ..auth import admin, optional_user, public_fields
from ..db import connect
from ..templates import render_template

router = APIRouter(tags=["spaces"])


class Decision(BaseModel):
    status: Literal["approved", "rejected"]


class RoomCreate(BaseModel):
    room_code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=100)
    floor: str = Field(min_length=1, max_length=20)
    capacity: int | None = Field(default=None, gt=0)
    is_bookable: bool = True
    is_schedulable: bool = True


# =========================================================================
# REST API Endpoints
# =========================================================================


@router.get("/api/rooms")
def rooms():
    with connect() as db:
        return db.execute(
            "SELECT room_id,room_code,name,floor,capacity,is_bookable,is_schedulable FROM rooms "
            "ORDER BY CASE WHEN floor='B1' THEN 0 ELSE floor::integer END,room_code"
        ).fetchall()


@router.post("/api/admin/rooms", status_code=201, dependencies=[Depends(admin)])
def create_room(data: RoomCreate):
    clean_code = data.room_code.strip()
    clean_name = data.name.strip()
    clean_floor = data.floor.strip()
    try:
        with connect() as db:
            return db.execute(
                """
                INSERT INTO rooms (room_code, name, floor, capacity, is_bookable, is_schedulable)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING room_id, room_code, name, floor, capacity, is_bookable, is_schedulable
                """,
                (clean_code, clean_name, clean_floor, data.capacity, data.is_bookable, data.is_schedulable),
            ).fetchone()
    except UniqueViolation:
        raise HTTPException(status_code=409, detail=f"教室代碼「{clean_code}」已存在，請勿重複新增")


@router.get("/api/admin/pending", dependencies=[Depends(admin)])
def pending():
    with connect() as db:
        return db.execute(
            f"SELECT {public_fields} FROM users WHERE approval_status='pending' ORDER BY user_id"
        ).fetchall()


@router.post("/api/admin/users/{user_id}/review", dependencies=[Depends(admin)])
def review(user_id: int, decision: Decision):
    with connect() as db:
        result = db.execute(
            f"UPDATE users SET approval_status=%s WHERE user_id=%s AND approval_status='pending' RETURNING {public_fields}",
            (decision.status, user_id),
        ).fetchone()
        if not result:
            raise HTTPException(409, "申請不存在或已由其他人處理")
        return result


# =========================================================================
# SSR Web Endpoints
# =========================================================================


@router.get("/")
def home():
    return RedirectResponse(url="/spaces", status_code=303)


@router.get("/spaces")
def spaces_page(request: Request, user=Depends(optional_user)):
    with connect() as db:
        all_rooms = db.execute(
            "SELECT room_id,room_code,name,floor,capacity,is_bookable,is_schedulable FROM rooms "
            "ORDER BY CASE WHEN floor='B1' THEN 0 ELSE floor::integer END,room_code"
        ).fetchall()

    message = request.query_params.get("message")
    error = request.query_params.get("error")
    return render_template(
        request,
        "spaces/rooms.html",
        {
            "user": user,
            "rooms": all_rooms,
            "message": message,
            "error": error,
        },
    )


@router.get("/admin/users")
def admin_users_page(request: Request, user=Depends(optional_user)):
    if not user:
        return RedirectResponse(
            url=f"/auth/login?error={urllib.parse.quote('請先登入系統')}",
            status_code=303,
        )
    if user["role"] != "admin":
        return render_template(
            request,
            "spaces/admin_users.html",
            {
                "user": user,
                "pending_users": [],
                "error": "需要管理員權限",
            },
            status_code=403,
        )

    with connect() as db:
        pending_list = db.execute(
            f"SELECT {public_fields} FROM users WHERE approval_status='pending' ORDER BY user_id"
        ).fetchall()

    message = request.query_params.get("message")
    error = request.query_params.get("error")
    return render_template(
        request,
        "spaces/admin_users.html",
        {
            "user": user,
            "pending_users": pending_list,
            "message": message,
            "error": error,
        },
    )


@router.post("/admin/users/{user_id}/review")
def admin_users_review(
    request: Request,
    user_id: int,
    decision: str = Form(...),
    user=Depends(optional_user),
):
    if not user or user["role"] != "admin":
        return RedirectResponse(
            url=f"/auth/login?error={urllib.parse.quote('需要管理員權限')}",
            status_code=303,
        )
    if decision not in ("approved", "rejected"):
        decision = "approved"

    with connect() as db:
        result = db.execute(
            f"UPDATE users SET approval_status=%s WHERE user_id=%s AND approval_status='pending' RETURNING {public_fields}",
            (decision, user_id),
        ).fetchone()

    msg = "已核准帳號申請" if decision == "approved" else "已退件帳號申請"
    if not result:
        msg = "申請不存在或已由其他人處理"

    return RedirectResponse(
        url=f"/admin/users?message={urllib.parse.quote(msg)}",
        status_code=303,
    )


@router.post("/admin/rooms")
def web_create_room(
    request: Request,
    room_code: str = Form(...),
    name: str = Form(...),
    floor: str = Form(...),
    capacity: str | None = Form(None),
    is_bookable: str | None = Form(None),
    is_schedulable: str | None = Form(None),
    user=Depends(optional_user),
):
    if not user or user["role"] != "admin":
        return RedirectResponse(
            url=f"/auth/login?error={urllib.parse.quote('需要管理員權限')}",
            status_code=303,
        )

    clean_code = room_code.strip()
    clean_name = name.strip()
    clean_floor = floor.strip()
    if not clean_code or not clean_name or not clean_floor:
        return RedirectResponse(
            url=f"/spaces?error={urllib.parse.quote('房號、名稱與樓層為必填欄位')}",
            status_code=303,
        )

    parsed_capacity: int | None = None
    if capacity and capacity.strip():
        try:
            parsed_capacity = int(capacity.strip())
            if parsed_capacity <= 0:
                raise ValueError()
        except ValueError:
            return RedirectResponse(
                url=f"/spaces?error={urllib.parse.quote('容納人數必須為大於 0 的正整數')}",
                status_code=303,
            )

    bookable_bool = is_bookable in ("true", "on", "1", "yes") if is_bookable is not None else False
    schedulable_bool = is_schedulable in ("true", "on", "1", "yes") if is_schedulable is not None else False

    try:
        with connect() as db:
            db.execute(
                """
                INSERT INTO rooms (room_code, name, floor, capacity, is_bookable, is_schedulable)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (clean_code, clean_name, clean_floor, parsed_capacity, bookable_bool, schedulable_bool),
            )
        return RedirectResponse(
            url=f"/spaces?message={urllib.parse.quote(f'已成功新增空間教室「{clean_code} - {clean_name}」！')}",
            status_code=303,
        )
    except UniqueViolation:
        return RedirectResponse(
            url=f"/spaces?error={urllib.parse.quote(f'教室房號「{clean_code}」已存在，請勿重複新增。')}",
            status_code=303,
        )
    except Exception as ex:
        return RedirectResponse(
            url=f"/spaces?error={urllib.parse.quote(f'新增教室失敗: {ex}')}",
            status_code=303,
        )

