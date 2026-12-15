"""共用時段判斷、正式課表與空間／物品可用性整合服務 (Unified Availability Service)

此模組同時服務「空間／物品預約借用 (Module 2)」與「志願排課與調課 (Module 3)」：
1. 正式課表事件展開與衝突檢查 (series_events, calendar_events, conflict, ensure_available)
2. 空間借用重疊判斷與跨教室物品庫存檢查 (check_room_overlap, check_item_inventory_overlap, assert_items_availability_for_booking)
3. 雙向整合防撞期：
   - 預約與核准借用時，檢查是否與正式課表重疊 (check_formal_schedule_conflict)
   - 排定正式課表與核准調課時，檢查是否與已核准/借出中空間借用重疊 (ensure_available)
"""

from datetime import date, time, timedelta
from itertools import combinations
from typing import Any

from fastapi import HTTPException

from . import scheduling
from .scheduling_time import occurrences, overlaps


# =========================================================================
# Module 3: 正式課表占用與衝突檢查
# =========================================================================


def series_events(db, series, start_date=date.min, end_date=date.max, exceptions=None):
    if exceptions is None:
        exceptions = db.execute(
            "SELECT * FROM schedule_exceptions WHERE series_id=%s",
            (series["series_id"],),
        ).fetchall()
    return occurrences(series, exceptions, start_date, end_date)


def calendar_events(db, start_date, end_date, exclude_series=None, exclude_course=None):
    # Also fetch moved-in exceptions whose origin series is outside this week.
    rows = db.execute(
        "SELECT s.*, c.title, u.username AS teacher_username "
        "FROM schedule_series s JOIN courses c USING(course_id) "
        "JOIN users u ON s.teacher_id = u.user_id "
        "WHERE s.active AND c.active ORDER BY series_id"
    ).fetchall()
    exceptions = db.execute("SELECT * FROM schedule_exceptions").fetchall()
    grouped = {}
    for row in exceptions:
        grouped.setdefault(row["series_id"], []).append(row)
    result = []
    for row in rows:
        if row["series_id"] == exclude_series or row["course_id"] == exclude_course:
            continue
        result.extend(series_events(db, row, start_date, end_date, grouped.get(row["series_id"], [])))
    return sorted(result, key=lambda r: (r["date"], r["start_time"], r["series_id"]))


def booking_events_for_range(db, start_date: date, end_date: date, room_ids: list[int] | None = None) -> list[dict[str, Any]]:
    """取得指定日期區間內已核准或借出中的空間借用紀錄。"""
    query = """
        SELECT b.booking_id, b.room_id, b.booking_date, b.start_time, b.end_time,
               b.status, b.purpose, b.user_id, u.username AS applicant_username
        FROM bookings b
        JOIN users u ON b.user_id = u.user_id
        WHERE b.booking_date >= %s
          AND b.booking_date <= %s
          AND b.status IN ('approved', 'checked_out')
    """
    params: list[Any] = [start_date, end_date]
    if room_ids:
        query += " AND b.room_id = ANY(%s)"
        params.append(room_ids)
    query += " ORDER BY b.booking_date, b.start_time, b.booking_id"
    return db.execute(query, tuple(params)).fetchall()


def conflict(a, b):
    kinds = []
    if overlaps(a, b):
        if a["room_id"] == b["room_id"]:
            kinds.append("room")
        if a.get("teacher_id") is not None and b.get("teacher_id") is not None and a["teacher_id"] == b["teacher_id"]:
            kinds.append("teacher")
    return {"kinds": kinds, "first": a, "second": b} if kinds else None


def ensure_available(db, proposed, exclude_series=None, exclude_course=None):
    if not proposed:
        raise HTTPException(422, "週期內沒有上課日")
    min_date = min(r["date"] for r in proposed)
    max_date = max(r["date"] for r in proposed)
    existing = calendar_events(db, min_date, max_date, exclude_series, exclude_course)

    for a, b in combinations(proposed, 2):
        if conflict(a, b):
            raise HTTPException(409, "調課造成同一課程的時段重疊")

    for a in proposed:
        for b in existing:
            if conflict(a, b):
                raise HTTPException(
                    409,
                    {
                        "message": "正式課表時段衝突",
                        "date": str(a["date"]),
                        "series_id": b["series_id"],
                        "kinds": conflict(a, b)["kinds"],
                    },
                )

    # 跨模組檢查：核准正式課表或調課時，檢查是否與已核准/借出中之空間借用撞期
    room_ids = sorted({r["room_id"] for r in proposed})
    active_bookings = booking_events_for_range(db, min_date, max_date, room_ids=room_ids)
    for a in proposed:
        for bk in active_bookings:
            if (
                bk["room_id"] == a["room_id"]
                and bk["booking_date"] == a["date"]
                and a["start_time"] < bk["end_time"]
                and bk["start_time"] < a["end_time"]
            ):
                raise HTTPException(
                    409,
                    {
                        "message": "正式課表時段與已核准空間借用衝突",
                        "date": str(a["date"]),
                        "booking_id": bk["booking_id"],
                        "kinds": ["room", "booking"],
                    },
                )


# =========================================================================
# Module 2: 空間與物品借用衝突檢查與跨教室庫存計算
# =========================================================================


def lock_room_for_update(db, room_id: int) -> dict[str, Any]:
    """在目前資料庫交易中鎖定特定教室資料列 (SELECT ... FOR UPDATE)

    防止多個管理員或預約程序同時核准重疊時段造成撞期。
    """
    room = db.execute(
        "SELECT room_id, room_code, name, is_bookable, is_schedulable FROM rooms WHERE room_id = %s FOR UPDATE",
        (room_id,),
    ).fetchone()
    if not room:
        raise HTTPException(status_code=404, detail="找不到指定教室")
    return room


def check_room_overlap(
    db,
    room_id: int,
    booking_date: date,
    start_time: time,
    end_time: time,
    exclude_booking_id: int | None = None,
) -> list[dict[str, Any]]:
    """檢查指定教室在特定日期的借用時段是否有衝突。"""
    query = """
        SELECT booking_id, room_id, booking_date, start_time, end_time, status, purpose
        FROM bookings
        WHERE room_id = %s
          AND booking_date = %s
          AND status IN ('approved', 'checked_out')
          AND start_time < %s
          AND end_time > %s
    """
    params: list[Any] = [room_id, booking_date, end_time, start_time]

    if exclude_booking_id is not None:
        query += " AND booking_id <> %s"
        params.append(exclude_booking_id)

    query += " ORDER BY start_time"
    return db.execute(query, tuple(params)).fetchall()


def check_formal_schedule_conflict(
    db,
    room_id: int,
    booking_date: date,
    start_time: time,
    end_time: time,
) -> list[dict[str, Any]]:
    """檢查指定教室在特定日期與時段是否與排課模組（模組三）正式課表衝突。"""
    events = calendar_events(db, booking_date, booking_date)
    return [
        e
        for e in events
        if e["room_id"] == room_id
        and e["date"] == booking_date
        and e["start_time"] < end_time
        and start_time < e["end_time"]
    ]


def assert_no_conflict(
    db,
    room_id: int,
    booking_date: date,
    start_time: time,
    end_time: time,
    exclude_booking_id: int | None = None,
) -> None:
    """綜合衝突驗證：若有借用重疊或正式課表撞期則直接拋出 409 Conflict。"""
    # 1. 檢查借用占用
    overlaps_list = check_room_overlap(
        db, room_id, booking_date, start_time, end_time, exclude_booking_id
    )
    if overlaps_list:
        c = overlaps_list[0]
        s_str = c["start_time"].strftime("%H:%M") if hasattr(c["start_time"], "strftime") else str(c["start_time"])
        e_str = c["end_time"].strftime("%H:%M") if hasattr(c["end_time"], "strftime") else str(c["end_time"])
        raise HTTPException(
            status_code=409,
            detail=f"該時段已被已核准借用佔用 ({s_str} - {e_str})，請選擇其他時段",
        )

    # 2. 檢查正式課表占用
    schedule_conflicts = check_formal_schedule_conflict(
        db, room_id, booking_date, start_time, end_time
    )
    if schedule_conflicts:
        c = schedule_conflicts[0]
        s_str = c["start_time"].strftime("%H:%M") if hasattr(c["start_time"], "strftime") else str(c["start_time"])
        e_str = c["end_time"].strftime("%H:%M") if hasattr(c["end_time"], "strftime") else str(c["end_time"])
        raise HTTPException(
            status_code=409,
            detail=f"該時段與正式課表「{c['title']}」({s_str} - {e_str}) 衝突，請選擇其他時段",
        )


def check_item_inventory_overlap(
    db,
    item_id: int,
    booking_date: date,
    start_time: time,
    end_time: time,
    requested_qty: int = 1,
    exclude_booking_id: int | None = None,
) -> tuple[bool, int, int, int, time | None]:
    """檢查指定物品在特定日期與時段的跨教室庫存占用狀況。"""
    item = db.execute(
        "SELECT item_id, item_name, total_quantity FROM borrowable_items WHERE item_id = %s FOR UPDATE",
        (item_id,),
    ).fetchone()
    if not item:
        raise HTTPException(status_code=404, detail="找不到指定的借用物品")

    total_quantity = item["total_quantity"]

    query = """
        SELECT b.booking_id, b.room_id, b.start_time, b.end_time, bi.quantity
        FROM bookings b
        JOIN booking_items bi ON b.booking_id = bi.booking_id
        WHERE bi.item_id = %s
          AND b.booking_date = %s
          AND b.status IN ('approved', 'checked_out')
          AND b.start_time < %s
          AND b.end_time > %s
    """
    params: list[Any] = [item_id, booking_date, end_time, start_time]
    if exclude_booking_id is not None:
        query += " AND b.booking_id <> %s"
        params.append(exclude_booking_id)

    query += " ORDER BY b.start_time"
    overlapping_bookings = db.execute(query, tuple(params)).fetchall()

    if not overlapping_bookings:
        is_avail = requested_qty <= total_quantity
        return is_avail, total_quantity, 0, requested_qty, start_time

    critical_times = {start_time}
    for b in overlapping_bookings:
        bst = b["start_time"]
        if start_time <= bst < end_time:
            critical_times.add(bst)

    max_existing_used = 0
    peak_time = start_time

    for t in sorted(critical_times):
        active_qty = sum(
            b["quantity"]
            for b in overlapping_bookings
            if b["start_time"] <= t < b["end_time"]
        )
        if active_qty > max_existing_used:
            max_existing_used = active_qty
            peak_time = t

    peak_with_requested = max_existing_used + requested_qty
    is_avail = peak_with_requested <= total_quantity

    return is_avail, total_quantity, max_existing_used, peak_with_requested, peak_time


def assert_items_availability_for_booking(
    db,
    booking_id: int,
    exclude_booking_id: int | None = None,
) -> None:
    """核准預約時驗證此筆預約所含的所有物品，在重疊時段內跨教室合計數量是否超過庫存總量。"""
    booking = db.execute(
        "SELECT booking_id, booking_date, start_time, end_time FROM bookings WHERE booking_id = %s",
        (booking_id,),
    ).fetchone()
    if not booking:
        raise HTTPException(status_code=404, detail="找不到指定預約")

    booking_items = db.execute(
        """
        SELECT bi.booking_item_id, bi.item_id, bi.quantity, i.item_name
        FROM booking_items bi
        JOIN borrowable_items i ON bi.item_id = i.item_id
        WHERE bi.booking_id = %s
        ORDER BY bi.item_id
        """,
        (booking_id,),
    ).fetchall()

    for bi in booking_items:
        is_avail, total_qty, used_qty, peak_qty, peak_time = check_item_inventory_overlap(
            db=db,
            item_id=bi["item_id"],
            booking_date=booking["booking_date"],
            start_time=booking["start_time"],
            end_time=booking["end_time"],
            requested_qty=bi["quantity"],
            exclude_booking_id=booking_id if exclude_booking_id is None else exclude_booking_id,
        )
        if not is_avail:
            peak_str = peak_time.strftime("%H:%M") if hasattr(peak_time, "strftime") else str(peak_time)
            s_str = booking["start_time"].strftime("%H:%M") if hasattr(booking["start_time"], "strftime") else str(booking["start_time"])
            e_str = booking["end_time"].strftime("%H:%M") if hasattr(booking["end_time"], "strftime") else str(booking["end_time"])
            raise HTTPException(
                status_code=409,
                detail=(
                    f"物品「{bi['item_name']}」庫存不足無法核准："
                    f"全校總庫存量為 {total_qty} 件，"
                    f"申請時段 {s_str}–{e_str}（重疊高峰約 {peak_str}）全校已核准/借出共 {used_qty} 件，"
                    f"本申請需借用 {bi['quantity']} 件，合計將達 {peak_qty} 件超出庫存上限。"
                ),
            )


def expire_pending_bookings(db):
    """Close unreviewed requests at the start of the Taipei booking slot."""
    db.execute("""
        WITH expired AS (
            UPDATE bookings SET status = 'expired'
            WHERE status = 'pending'
              AND booking_date + start_time <= %s
            RETURNING booking_id
        )
        UPDATE booking_items SET status = 'released'
        WHERE status = 'reserved' AND booking_id IN (SELECT booking_id FROM expired)
    """, (scheduling.local_now(),))


def get_room_weekly_availability(
    db,
    room_id: int,
    week_start: date,
) -> dict[str, Any]:
    """取得指定教室在某週 (週一至週日) 的全部預約與正式課表占用狀況。"""
    room = db.execute(
        "SELECT room_id, room_code, name, floor, capacity, is_bookable, is_schedulable FROM rooms WHERE room_id = %s",
        (room_id,),
    ).fetchone()
    if not room:
        raise HTTPException(status_code=404, detail="找不到指定教室")

    week_end = week_start + timedelta(days=6)

    # 1. 查詢當週借用
    expire_pending_bookings(db)
    bookings = db.execute(
        """
        SELECT b.booking_id, b.room_id, b.booking_date, b.start_time, b.end_time,
               b.status, b.purpose, b.user_id, u.username AS applicant_username
        FROM bookings b
        JOIN users u ON b.user_id = u.user_id
        WHERE b.room_id = %s
          AND b.booking_date >= %s
          AND b.booking_date <= %s
          AND b.status IN ('approved', 'checked_out', 'pending')
        ORDER BY b.booking_date, b.start_time
        """,
        (room_id, week_start, week_end),
    ).fetchall()

    formatted_bookings = [
        {
            "booking_id": b["booking_id"],
            "booking_date": b["booking_date"].isoformat() if hasattr(b["booking_date"], "isoformat") else str(b["booking_date"]),
            "start_time": b["start_time"].strftime("%H:%M") if hasattr(b["start_time"], "strftime") else str(b["start_time"]),
            "end_time": b["end_time"].strftime("%H:%M") if hasattr(b["end_time"], "strftime") else str(b["end_time"]),
            "status": b["status"],
            "purpose": b["purpose"],
            "user_id": b["user_id"],
            "applicant_username": b["applicant_username"],
        }
        for b in bookings
    ]

    # 2. 查詢當週正式課表（整合模組三）
    formal_events = [
        e
        for e in calendar_events(db, week_start, week_end)
        if e["room_id"] == room_id
    ]
    formal_courses = [
        {
            "series_id": e["series_id"],
            "course_id": e["course_id"],
            "title": e["title"],
            "teacher_id": e["teacher_id"],
            "date": e["date"].isoformat() if hasattr(e["date"], "isoformat") else str(e["date"]),
            "start_time": e["start_time"].strftime("%H:%M") if hasattr(e["start_time"], "strftime") else str(e["start_time"]),
            "end_time": e["end_time"].strftime("%H:%M") if hasattr(e["end_time"], "strftime") else str(e["end_time"]),
        }
        for e in formal_events
    ]

    return {
        "room": room,
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "bookings": formatted_bookings,
        "formal_courses": formal_courses,
    }
