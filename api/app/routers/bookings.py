"""空間與物品預約借用路由 (Bookings Router)

提供可借用物品清單、週檢視占用狀況、新增預約申請、
借用紀錄查詢、管理員審核、領用借出與確認歸還等功能。
"""

import urllib.parse
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, Field

from ..auth import admin, current_user, optional_user
from ..db import connect
from ..pages import page, redirect, verify_form
from .spaces import list_rooms
from ..services import scheduling as sched_store
from ..services.availability import (
    assert_items_availability_for_booking,
    assert_no_conflict,
    expire_pending_bookings,
    get_room_weekly_availability,
    lock_room_for_update,
)

router = APIRouter(tags=["bookings"])


class BookingCreate(BaseModel):
    room_id: int
    booking_date: date
    start_time: time
    end_time: time
    purpose: str = Field(min_length=1, max_length=500)
    item_ids: list[int] = Field(default_factory=list)


class ReviewDecision(BaseModel):
    status: Literal["approved", "rejected"]
    review_comment: str | None = Field(default=None, max_length=500)


class ItemCreate(BaseModel):
    item_name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    total_quantity: int = Field(default=1, ge=0)
    is_active: bool = True


class ItemQuantityUpdate(BaseModel):
    total_quantity: int = Field(ge=0)


def _format_booking_row(b: dict[str, Any], items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "booking_id": b["booking_id"],
        "room_id": b["room_id"],
        "room_code": b.get("room_code"),
        "room_name": b.get("room_name"),
        "floor": b.get("floor"),
        "user_id": b["user_id"],
        "applicant_username": b.get("applicant_username"),
        "applicant_role": b.get("applicant_role"),
        "booking_date": b["booking_date"].isoformat() if hasattr(b["booking_date"], "isoformat") else str(b["booking_date"]),
        "start_time": b["start_time"].strftime("%H:%M") if hasattr(b["start_time"], "strftime") else str(b["start_time"]),
        "end_time": b["end_time"].strftime("%H:%M") if hasattr(b["end_time"], "strftime") else str(b["end_time"]),
        "purpose": b["purpose"],
        "status": b["status"],
        "duplicate_pending": b.get("duplicate_pending", False),
        "cancelled_at": b["cancelled_at"].isoformat() if b.get("cancelled_at") else None,
        "review_comment": b.get("review_comment"),
        "reviewed_by": b.get("reviewed_by"),
        "reviewer_username": b.get("reviewer_username"),
        "reviewed_at": b["reviewed_at"].isoformat() if b.get("reviewed_at") else None,
        "checked_out_by": b.get("checked_out_by"),
        "checkout_operator": b.get("checkout_operator"),
        "checked_out_at": b["checked_out_at"].isoformat() if b.get("checked_out_at") else None,
        "returned_by": b.get("returned_by"),
        "return_operator": b.get("return_operator"),
        "returned_at": b["returned_at"].isoformat() if b.get("returned_at") else None,
        "created_at": b["created_at"].isoformat() if b.get("created_at") else None,
        "items": items or [],
    }


KEY_CREATE_ERROR = "教室鑰匙與教室鎖死綁定，無法手動新增；僅能透過新增教室建立。"
KEY_QTY_ERROR = "教室鑰匙每間教室固定 1 把，無法手動修改數量。"


def _room_key_status(booking_status: str) -> str:
    if booking_status == "checked_out":
        return "checked_out"
    if booking_status == "returned":
        return "returned"
    if booking_status in ("rejected", "cancelled", "expired"):
        return "released"
    return "reserved"


def _build_room_key_item(
    room_code: str,
    booking_status: str,
    checked_out_at: Any = None,
    returned_at: Any = None,
) -> dict[str, Any]:
    return {
        "item_id": None,
        "item_name": f"{room_code} 教室鑰匙",
        "quantity": 1,
        "status": _room_key_status(booking_status),
        "checked_out_at": checked_out_at.isoformat() if hasattr(checked_out_at, "isoformat") and checked_out_at else None,
        "returned_at": returned_at.isoformat() if hasattr(returned_at, "isoformat") and returned_at else None,
    }


@router.get("/api/items")
def list_items(user=Depends(current_user)):
    """取得可借用共用物品清單（需登入；教室鑰匙已鎖定隨空間自動附帶）。"""
    with connect() as db:
        return db.execute(
            "SELECT item_id, item_name, description, total_quantity, is_active "
            "FROM borrowable_items WHERE is_active = true AND item_name <> '教室鑰匙' ORDER BY item_id"
        ).fetchall()


@router.get("/api/admin/items", dependencies=[Depends(admin)])
def admin_list_items():
    """取得所有共用物品清單（含停用項目，限管理員；排除舊通用鑰匙列）。"""
    with connect() as db:
        return db.execute(
            "SELECT item_id, item_name, description, total_quantity, is_active "
            "FROM borrowable_items WHERE item_name <> '教室鑰匙' ORDER BY item_id"
        ).fetchall()


@router.post("/api/admin/items", status_code=201, dependencies=[Depends(admin)])
def create_item(data: ItemCreate):
    """新增共用可租借物品項目（限管理員；禁止手動新增鑰匙）。"""
    clean_name = data.item_name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="物品名稱不可為空白")
    if "鑰匙" in clean_name:
        raise HTTPException(status_code=400, detail=KEY_CREATE_ERROR)
    clean_desc = data.description.strip() if data.description else None
    try:
        with connect() as db:
            return db.execute(
                """
                INSERT INTO borrowable_items (item_name, description, total_quantity, is_active)
                VALUES (%s, %s, %s, %s)
                RETURNING item_id, item_name, description, total_quantity, is_active
                """,
                (clean_name, clean_desc, data.total_quantity, data.is_active),
            ).fetchone()
    except UniqueViolation:
        raise HTTPException(status_code=409, detail=f"物品名稱「{clean_name}」已存在，請勿重複新增")


@router.patch("/api/admin/items/{item_id}/quantity", dependencies=[Depends(admin)])
def update_item_quantity(item_id: int, data: ItemQuantityUpdate):
    """更新共用租借物品庫存數量（限管理員；禁止修改鑰匙數量）。"""
    with connect() as db:
        existing = db.execute(
            "SELECT item_id, item_name FROM borrowable_items WHERE item_id = %s FOR UPDATE",
            (item_id,),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="找不到指定物品項目")
        if existing["item_name"] == "教室鑰匙" or "鑰匙" in existing["item_name"]:
            raise HTTPException(status_code=400, detail=KEY_QTY_ERROR)
        return db.execute(
            """
            UPDATE borrowable_items
            SET total_quantity = %s
            WHERE item_id = %s
            RETURNING item_id, item_name, description, total_quantity, is_active
            """,
            (data.total_quantity, item_id),
        ).fetchone()


@router.get("/api/bookings/weekly")
def get_weekly_bookings(
    room_id: int = Query(...),
    week_start: date | None = Query(None),
    user=Depends(current_user),
):
    """以週為單位回傳指定教室當週的借用占用狀況與預留正式課表結構。"""
    if week_start is None:
        today = sched_store.local_now().date()
        week_start = today - timedelta(days=today.weekday())  # 預設為當週週一

    with connect() as db:
        return get_room_weekly_availability(db, room_id, week_start)


@router.post("/api/bookings", status_code=201)
def create_booking(
    data: BookingCreate,
    user=Depends(current_user),
):
    """新增預約申請（空間、日期、起訖時間、多選物品、事由）。"""
    if data.start_time >= data.end_time:
        raise HTTPException(status_code=400, detail="結束時間必須晚於開始時間")

    if datetime.combine(data.booking_date, data.start_time) <= sched_store.local_now():
        raise HTTPException(status_code=400, detail="不可預約已開始的時段")

    with connect() as db:
        # 1. 檢查教室是否存在且開放借用
        sched_store.scheduling_lock(db)
        room = lock_room_for_update(db, data.room_id)
        if room["is_bookable"] is False:
            raise HTTPException(status_code=400, detail="該空間目前不開放預約借用")

        # 2. 衝突判斷（同教室相鄰不衝突，重疊已核准借用或正式課表則回傳 409）
        duplicate = db.execute(
            """SELECT booking_id FROM bookings
               WHERE user_id=%s AND room_id=%s AND booking_date=%s
                 AND start_time=%s AND end_time=%s AND status='pending'
               ORDER BY booking_id LIMIT 1""",
            (user["user_id"], data.room_id, data.booking_date, data.start_time, data.end_time),
        ).fetchone()
        if duplicate:
            raise HTTPException(409, f"相同時段已有待審申請 #{duplicate['booking_id']}，請勿重複送件。")
        assert_no_conflict(db, data.room_id, data.booking_date, data.start_time, data.end_time)

        # 3. 檢查物品合法性
        item_rows = []
        if data.item_ids:
            unique_item_ids = list(set(data.item_ids))
            item_rows = db.execute(
                "SELECT item_id, item_name FROM borrowable_items WHERE item_id = ANY(%s) AND is_active = true",
                (unique_item_ids,),
            ).fetchall()
            if len(item_rows) != len(unique_item_ids):
                raise HTTPException(status_code=400, detail="選取的借用物品包含無效或未啟用的項目")

        # 4. 寫入預約主表 (bookings)
        created_booking = db.execute(
            """
            INSERT INTO bookings (room_id, user_id, booking_date, start_time, end_time, purpose, status)
            VALUES (%s, %s, %s, %s, %s, %s, 'pending')
            ON CONFLICT DO NOTHING
            RETURNING booking_id, room_id, user_id, booking_date, start_time, end_time, purpose, status, created_at
            """,
            (
                data.room_id,
                user["user_id"],
                data.booking_date,
                data.start_time,
                data.end_time,
                data.purpose,
            ),
        ).fetchone()

        if not created_booking:
            raise HTTPException(409, "相同時段已有待審申請，請勿重複送件。")
        booking_id = created_booking["booking_id"]

        # 5. 寫入借用明細 (booking_items)，並強制自動附帶本教室專屬鑰匙
        attached_items = [_build_room_key_item(room["room_code"], "pending")]
        for it in item_rows:
            if it["item_name"] == "教室鑰匙":
                continue
            db.execute(
                "INSERT INTO booking_items (booking_id, item_id, quantity, status) VALUES (%s, %s, 1, 'reserved')",
                (booking_id, it["item_id"]),
            )
            attached_items.append({
                "item_id": it["item_id"],
                "item_name": it["item_name"],
                "quantity": 1,
                "status": "reserved",
            })

        booking_data = dict(created_booking)
        booking_data["room_code"] = room["room_code"]
        booking_data["room_name"] = room["name"]
        booking_data["applicant_username"] = user["username"]
        booking_data["applicant_role"] = user["role"]

        return _format_booking_row(booking_data, attached_items)


@router.get("/api/bookings")
def list_bookings(
    status: str | None = None,
    room_id: int | None = None,
    user_id: int | None = None,
    user=Depends(current_user),
):
    """瀏覽借用紀錄。一般使用者只看自己；管理員可看全部並支援依 status、room_id 篩選（供排課模組查詢）。"""
    with connect() as db:
        expire_pending_bookings(db)
        query = """
            SELECT b.*,
                   (b.status = 'pending' AND count(*) OVER (
                       PARTITION BY b.user_id, b.room_id, b.booking_date, b.start_time, b.end_time, b.status
                   ) > 1) AS duplicate_pending,
                   r.room_code, r.name AS room_name, r.floor,
                   u.username AS applicant_username, u.role AS applicant_role,
                   rev.username AS reviewer_username,
                   cho.username AS checkout_operator,
                   ret.username AS return_operator
            FROM bookings b
            JOIN rooms r ON b.room_id = r.room_id
            JOIN users u ON b.user_id = u.user_id
            LEFT JOIN users rev ON b.reviewed_by = rev.user_id
            LEFT JOIN users cho ON b.checked_out_by = cho.user_id
            LEFT JOIN users ret ON b.returned_by = ret.user_id
            WHERE 1=1
        """
        params: list[Any] = []

        # 權限過濾：非管理員強制只能看自己的紀錄
        if user["role"] != "admin":
            query += " AND b.user_id = %s"
            params.append(user["user_id"])
        else:
            if user_id is not None:
                query += " AND b.user_id = %s"
                params.append(user_id)

        if status:
            query += " AND b.status = %s"
            params.append(status)

        if room_id is not None:
            query += " AND b.room_id = %s"
            params.append(room_id)

        query += " ORDER BY b.booking_date DESC, b.start_time DESC, b.booking_id DESC"
        rows = db.execute(query, tuple(params)).fetchall()

        if not rows:
            return []

        # 一併批次抓取 items 明細
        booking_ids = [r["booking_id"] for r in rows]
        item_rows = db.execute(
            """
            SELECT bi.booking_item_id, bi.booking_id, bi.item_id, bi.quantity, bi.status,
                   bi.checked_out_at, bi.returned_at,
                   i.item_name, i.description
            FROM booking_items bi
            JOIN borrowable_items i ON bi.item_id = i.item_id
            WHERE bi.booking_id = ANY(%s)
            ORDER BY bi.booking_item_id
            """,
            (booking_ids,),
        ).fetchall()

        items_map: dict[int, list[dict[str, Any]]] = {
            r["booking_id"]: [
                _build_room_key_item(
                    r["room_code"],
                    r["status"],
                    r.get("checked_out_at"),
                    r.get("returned_at"),
                )
            ]
            for r in rows
        }
        for item in item_rows:
            if item["item_name"] == "教室鑰匙":
                continue
            items_map[item["booking_id"]].append({
                "booking_item_id": item["booking_item_id"],
                "item_id": item["item_id"],
                "item_name": item["item_name"],
                "quantity": item["quantity"],
                "status": item["status"],
                "checked_out_at": item["checked_out_at"].isoformat() if item["checked_out_at"] else None,
                "returned_at": item["returned_at"].isoformat() if item["returned_at"] else None,
            })

        return [_format_booking_row(r, items_map.get(r["booking_id"], [])) for r in rows]


@router.post("/api/admin/bookings/{booking_id}/review")
def review_booking(
    booking_id: int,
    decision: ReviewDecision,
    admin_user=Depends(admin),
):
    """審核預約（限管理員）：核准 (approved) 或退件 (rejected)，可填意見。核准時鎖定教室資料列並重查重疊。"""
    with connect() as db:
        sched_store.scheduling_lock(db)
        # 1. 查詢並行鎖定目前預約
        booking = db.execute(
            "SELECT * FROM bookings WHERE booking_id = %s FOR UPDATE",
            (booking_id,),
        ).fetchone()
        if not booking:
            raise HTTPException(status_code=404, detail="找不到此預約申請")
        if booking["status"] != "pending":
            raise HTTPException(status_code=409, detail=f"該申請狀態為 {booking['status']}，已無法重複審核")

        if datetime.combine(booking["booking_date"], booking["start_time"]) <= sched_store.local_now():
            raise HTTPException(409, "借用時段已開始，申請已逾期。")

        # 2. 若為核准，必須鎖定教室並重新檢查衝突（含正式課表），且檢查跨所有教室的物品重疊庫存
        if decision.status == "approved":
            room_row = lock_room_for_update(db, booking["room_id"])
            if room_row["is_bookable"] is False:
                raise HTTPException(status_code=400, detail="該空間目前已停用預約借用")
            assert_no_conflict(
                db,
                booking["room_id"],
                booking["booking_date"],
                booking["start_time"],
                booking["end_time"],
                exclude_booking_id=booking_id,
            )
            assert_items_availability_for_booking(db, booking_id)
            updated = db.execute(
                """
                UPDATE bookings
                SET status = 'approved',
                    review_comment = %s,
                    reviewed_by = %s,
                    reviewed_at = now()
                WHERE booking_id = %s
                RETURNING *
                """,
                (decision.review_comment, admin_user["user_id"], booking_id),
            ).fetchone()
        else:
            release_items(db, booking_id)
            updated = db.execute(
                """
                UPDATE bookings
                SET status = 'rejected',
                    review_comment = %s,
                    reviewed_by = %s,
                    reviewed_at = now()
                WHERE booking_id = %s
                RETURNING *
                """,
                (decision.review_comment, admin_user["user_id"], booking_id),
            ).fetchone()

        return _format_booking_row(dict(updated))


@router.post("/api/admin/bookings/{booking_id}/checkout")
def checkout_booking(
    booking_id: int,
    admin_user=Depends(admin),
):
    """領用教室鑰匙與物品時註記借出（限管理員：approved -> checked_out）。"""
    with connect() as db:
        booking = db.execute(
            "SELECT * FROM bookings WHERE booking_id = %s FOR UPDATE",
            (booking_id,),
        ).fetchone()
        if not booking:
            raise HTTPException(status_code=404, detail="找不到此預約申請")
        if booking["status"] != "approved":
            raise HTTPException(
                status_code=409,
                detail=f"目前預約狀態為 {booking['status']}，只有已核准 (approved) 的預約才能登記借出領用",
            )

        updated = db.execute(
            """
            UPDATE bookings
            SET status = 'checked_out',
                checked_out_by = %s,
                checked_out_at = now()
            WHERE booking_id = %s
            RETURNING *
            """,
            (admin_user["user_id"], booking_id),
        ).fetchone()

        db.execute(
            """
            UPDATE booking_items
            SET status = 'checked_out',
                checked_out_at = now()
            WHERE booking_id = %s
            """,
            (booking_id,),
        )

        return _format_booking_row(dict(updated))


@router.post("/api/admin/bookings/{booking_id}/return")
def return_booking(
    booking_id: int,
    admin_user=Depends(admin),
):
    """歸還時確認註記歸還（限管理員：checked_out -> returned）。"""
    with connect() as db:
        booking = db.execute(
            "SELECT * FROM bookings WHERE booking_id = %s FOR UPDATE",
            (booking_id,),
        ).fetchone()
        if not booking:
            raise HTTPException(status_code=404, detail="找不到此預約申請")
        if booking["status"] != "checked_out":
            raise HTTPException(
                status_code=409,
                detail=f"目前預約狀態為 {booking['status']}，只有借出中 (checked_out) 的預約才能登記歸還",
            )

        updated = db.execute(
            """
            UPDATE bookings
            SET status = 'returned',
                returned_by = %s,
                returned_at = now()
            WHERE booking_id = %s
            RETURNING *
            """,
            (admin_user["user_id"], booking_id),
        ).fetchone()

        db.execute(
            """
            UPDATE booking_items
            SET status = 'returned',
                returned_at = now()
            WHERE booking_id = %s
            """,
            (booking_id,),
        )

        return _format_booking_row(dict(updated))


# =========================================================================
# SSR Web Endpoints
# =========================================================================


@router.get("/bookings/calendar", include_in_schema=False)
def calendar_page(
    request: Request,
    room_id: int | None = Query(None),
    week_start: date | None = Query(None),
    user=Depends(optional_user),
):
    if not user:
        return redirect(f"/auth/login?error={urllib.parse.quote('請先登入系統')}")

    with connect() as db:
        rooms = list_rooms(db)
        items = db.execute(
            "SELECT item_id, item_name, description FROM borrowable_items "
            "WHERE is_active = true AND item_name <> '教室鑰匙' ORDER BY item_id"
        ).fetchall()

    if not rooms:
        return page(request, "bookings/calendar.html", user=user, rooms=[])
    if room_id is not None and any(r["room_id"] == room_id for r in rooms):
        selected_room_id = room_id
    elif room_id is not None:
        return redirect("/bookings/calendar?error=" + urllib.parse.quote("原教室已不存在，請重新選擇教室。"))
    else:
        bookable = [r for r in rooms if r["is_bookable"] is not False]
        selected_room_id = bookable[0]["room_id"] if bookable else rooms[0]["room_id"]

    today = sched_store.local_now().date()
    if week_start is None:
        target_week_start = today - timedelta(days=today.weekday())
    else:
        target_week_start = week_start

    with connect() as db:
        weekly_data = get_room_weekly_availability(db, selected_room_id, target_week_start)

    prev_week = (target_week_start - timedelta(days=7)).isoformat()
    next_week = (target_week_start + timedelta(days=7)).isoformat()
    current_week = (today - timedelta(days=today.weekday())).isoformat()

    days_of_week = ["一", "二", "三", "四", "五", "六", "日"]
    day_slots = []
    bookings_by_date: dict[str, list] = {}
    courses_by_date: dict[str, list] = {}
    for b in weekly_data.get("bookings", []):
        bookings_by_date.setdefault(b["booking_date"], []).append(b)
    for fc in weekly_data.get("formal_courses", []):
        courses_by_date.setdefault(fc["date"], []).append(fc)

    for i in range(7):
        slot_date = target_week_start + timedelta(days=i)
        date_str = slot_date.isoformat()
        day_slots.append({
            "date": date_str,
            "label": f"週{days_of_week[i]} ({slot_date.strftime('%m/%d')})",
            "bookings": bookings_by_date.get(date_str, []),
            "formal_courses": courses_by_date.get(date_str, []),
        })

    selected_room = next((r for r in rooms if r["room_id"] == selected_room_id), None)
    form_booking_date = max(today.isoformat(), weekly_data["week_start"])
    return page(
        request,
        "bookings/calendar.html",
        user=user,
        rooms=rooms,
        items=items,
        selected_room=selected_room,
        selected_room_id=selected_room_id,
        weekly_data=weekly_data,
        prev_week=prev_week,
        next_week=next_week,
        current_week=current_week,
        day_slots=day_slots,
        today=today.isoformat(),
        form_booking_date=form_booking_date,
    )


@router.post("/bookings/calendar", dependencies=[Depends(verify_form)], include_in_schema=False)
def web_create_booking(
    request: Request,
    room_id: int = Form(...),
    booking_date: str = Form(...),
    start_time: str = Form(...),
    end_time: str = Form(...),
    purpose: str = Form(...),
    item_ids: list[int] = Form(default=[]),
    user=Depends(current_user),
):
    try:
        booking_data = BookingCreate(
            room_id=room_id,
            booking_date=date.fromisoformat(booking_date),
            start_time=time.fromisoformat(start_time),
            end_time=time.fromisoformat(end_time),
            purpose=purpose.strip(),
            item_ids=item_ids,
        )
        create_booking(booking_data, user=user)
        return redirect("/bookings/history?notice=booking-created")
    except HTTPException as ex:
        return redirect(f"/bookings/calendar?room_id={room_id}&error={urllib.parse.quote(str(ex.detail))}")
    except Exception as ex:
        return redirect(f"/bookings/calendar?room_id={room_id}&error={urllib.parse.quote(f'預約失敗: {ex}')}")


def release_items(db, booking_id: int):
    db.execute(
        "UPDATE booking_items SET status='released' WHERE booking_id=%s AND status='reserved'",
        (booking_id,),
    )


@router.post("/api/bookings/{booking_id}/cancel")
def cancel_booking(booking_id: int, user=Depends(current_user)):
    with connect() as db:
        booking = db.execute(
            "SELECT * FROM bookings WHERE booking_id=%s AND user_id=%s FOR UPDATE",
            (booking_id, user["user_id"]),
        ).fetchone()
        if not booking:
            raise HTTPException(404, "找不到自己的借用申請。")
        if booking["status"] != "pending":
            raise HTTPException(409, "只能取消待審核的申請。")
        if datetime.combine(booking["booking_date"], booking["start_time"]) <= sched_store.local_now():
            raise HTTPException(409, "借用時段已開始，申請已逾期。")
        db.execute("UPDATE bookings SET status='cancelled', cancelled_at=now() WHERE booking_id=%s", (booking_id,))
        release_items(db, booking_id)
    return {"booking_id": booking_id, "status": "cancelled"}


@router.post("/bookings/{booking_id}/cancel", dependencies=[Depends(verify_form)], include_in_schema=False)
def web_cancel_booking(booking_id: int, user=Depends(current_user)):
    try:
        cancel_booking(booking_id, user)
    except HTTPException as exc:
        return redirect(f"/bookings/history?error={urllib.parse.quote(exc.detail)}")
    return redirect("/bookings/history?notice=booking-cancelled")


@router.get("/bookings/history", include_in_schema=False)
def history_page(request: Request, user=Depends(optional_user)):
    if not user:
        return redirect(f"/auth/login?error={urllib.parse.quote('請先登入系統')}")
    bookings = list_bookings(status=None, user_id=user["user_id"], user=user)
    return page(request, "bookings/history.html", user=user, bookings=bookings)


@router.get("/admin/bookings", include_in_schema=False)
def admin_bookings_page(
    request: Request,
    status: str | None = Query(None),
    user=Depends(optional_user),
):
    if not user:
        return redirect(f"/auth/login?error={urllib.parse.quote('請先登入系統')}")
    if user["role"] != "admin":
        return page(
            request,
            "bookings/admin.html",
            user=user,
            status=403,
            bookings=[],
            current_status=status or "",
            error="需要管理員權限",
        )

    bookings = list_bookings(status=status if status else None, user=user)
    return page(
        request,
        "bookings/admin.html",
        user=user,
        bookings=bookings,
        current_status=status or "",
    )


@router.post("/admin/bookings/{booking_id}/review", dependencies=[Depends(verify_form)], include_in_schema=False)
def web_review_booking(
    request: Request,
    booking_id: int,
    decision: str = Form(...),
    review_comment: str | None = Form(None),
    user=Depends(admin),
):
    if decision not in ("approved", "rejected"):
        return redirect(f"/admin/bookings?error={urllib.parse.quote('無效的審核決策參數')}")

    try:
        dec = ReviewDecision(status=decision, review_comment=review_comment.strip() if review_comment else None)
        review_booking(booking_id=booking_id, decision=dec, admin_user=user)
        notice = "booking-approved" if decision == "approved" else "booking-rejected"
        return redirect(f"/admin/bookings?notice={notice}")
    except HTTPException as ex:
        return redirect(f"/admin/bookings?error={urllib.parse.quote(str(ex.detail))}")
    except Exception as ex:
        return redirect(f"/admin/bookings?error={urllib.parse.quote(f'審核操作失敗: {ex}')}")


@router.post("/admin/bookings/{booking_id}/checkout", dependencies=[Depends(verify_form)], include_in_schema=False)
def web_checkout_booking(
    request: Request,
    booking_id: int,
    user=Depends(admin),
):
    try:
        checkout_booking(booking_id=booking_id, admin_user=user)
        return redirect("/admin/bookings?notice=booking-checked-out")
    except HTTPException as ex:
        return redirect(f"/admin/bookings?error={urllib.parse.quote(str(ex.detail))}")
    except Exception as ex:
        return redirect(f"/admin/bookings?error={urllib.parse.quote(f'借出登記失敗: {ex}')}")


@router.post("/admin/bookings/{booking_id}/return", dependencies=[Depends(verify_form)], include_in_schema=False)
def web_return_booking(
    request: Request,
    booking_id: int,
    user=Depends(admin),
):
    try:
        return_booking(booking_id=booking_id, admin_user=user)
        return redirect("/admin/bookings?notice=booking-returned")
    except HTTPException as ex:
        return redirect(f"/admin/bookings?error={urllib.parse.quote(str(ex.detail))}")
    except Exception as ex:
        return redirect(f"/admin/bookings?error={urllib.parse.quote(f'歸還登記失敗: {ex}')}")


@router.get("/admin/items", include_in_schema=False)
def admin_items_page(request: Request, user=Depends(optional_user)):
    """物品管理頁面（限管理員）。"""
    if not user:
        return redirect(f"/auth/login?error={urllib.parse.quote('請先登入系統')}")
    if user["role"] != "admin":
        return page(
            request,
            "bookings/items_admin.html",
            user=user,
            status=403,
            items=[],
            error="需要管理員權限",
        )

    with connect() as db:
        rooms = list_rooms(db)
        items = db.execute(
            "SELECT item_id, item_name, description, total_quantity, is_active "
            "FROM borrowable_items WHERE item_name <> '教室鑰匙' ORDER BY item_id"
        ).fetchall()

    return page(request, "bookings/items_admin.html", user=user, items=items, rooms=rooms)


@router.post("/admin/items", dependencies=[Depends(verify_form)], include_in_schema=False)
def web_create_item(
    request: Request,
    item_name: str = Form(...),
    description: str | None = Form(None),
    total_quantity: int = Form(1),
    is_active: str | None = Form(None),
    user=Depends(admin),
):
    """管理員新增共用可租借物品項目（禁止手動新增鑰匙）。"""
    clean_name = item_name.strip()
    if not clean_name:
        return redirect(f"/admin/items?error={urllib.parse.quote('物品名稱為必填欄位')}")
    if "鑰匙" in clean_name:
        return redirect(f"/admin/items?error={urllib.parse.quote(KEY_CREATE_ERROR)}")
    if total_quantity < 0:
        return redirect(f"/admin/items?error={urllib.parse.quote('物品數量不得為負數')}")

    active_bool = is_active in ("true", "on", "1", "yes") if is_active is not None else False
    clean_desc = description.strip() if description and description.strip() else None

    try:
        with connect() as db:
            db.execute(
                """
                INSERT INTO borrowable_items (item_name, description, total_quantity, is_active)
                VALUES (%s, %s, %s, %s)
                """,
                (clean_name, clean_desc, total_quantity, active_bool),
            )
        return redirect(f"/admin/items?message={urllib.parse.quote(f'已成功新增租借物品「{clean_name}」！')}")
    except UniqueViolation:
        return redirect(f"/admin/items?error={urllib.parse.quote(f'物品名稱「{clean_name}」已存在，請勿重複新增。')}")
    except Exception as ex:
        return redirect(f"/admin/items?error={urllib.parse.quote(f'新增物品失敗: {ex}')}")


@router.post("/admin/items/{item_id}/quantity", dependencies=[Depends(verify_form)], include_in_schema=False)
def web_update_item_quantity(
    request: Request,
    item_id: int,
    total_quantity: int = Form(...),
    user=Depends(admin),
):
    """管理員更新共用物品數量（禁止修改鑰匙數量）。"""
    if total_quantity < 0:
        return redirect(f"/admin/items?error={urllib.parse.quote('物品數量不可小於 0')}")

    with connect() as db:
        existing = db.execute(
            "SELECT item_id, item_name FROM borrowable_items WHERE item_id = %s FOR UPDATE",
            (item_id,),
        ).fetchone()
        if not existing:
            return redirect(f"/admin/items?error={urllib.parse.quote('找不到指定的物品項目')}")
        if existing["item_name"] == "教室鑰匙" or "鑰匙" in existing["item_name"]:
            return redirect(f"/admin/items?error={urllib.parse.quote(KEY_QTY_ERROR)}")
        updated = db.execute(
            """
            UPDATE borrowable_items
            SET total_quantity = %s
            WHERE item_id = %s
            RETURNING item_name, total_quantity
            """,
            (total_quantity, item_id),
        ).fetchone()

    item_title = updated["item_name"]
    msg = f"物品「{item_title}」庫存總量已成功更新為 {total_quantity} 件！"
    return redirect(f"/admin/items?message={urllib.parse.quote(msg)}")


