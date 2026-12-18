import hashlib
import json
import urllib.parse
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from psycopg.errors import ForeignKeyViolation, UniqueViolation
from pydantic import BaseModel, Field, field_validator
from starlette.routing import NoMatchFound

from ..auth import admin, optional_user
from ..db import connect
from ..pages import page, redirect, templates, verify_form
from ..services.scheduling import scheduling_lock

router = APIRouter()

FLOORS = {"B1": "地下一樓", "1": "一樓", "2": "二樓", "3": "三樓", "4": "四樓", "5": "五樓"}
FLOOR_ERROR = "請選擇管院樓層（B1、1 至 5 樓）。"
# Unknown legacy values have no array position and sort last without a numeric cast.
ROOM_ORDER = " ORDER BY array_position(%s::text[], floor) NULLS LAST, room_code"


class RoomCreate(BaseModel):
    room_code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=100)
    floor: str
    capacity: int | None = Field(default=None, gt=0)
    is_bookable: bool = True
    is_schedulable: bool = True

    @field_validator("floor")
    @classmethod
    def validate_floor(cls, value: str) -> str:
        value = value.strip()
        if value not in FLOORS:
            raise ValueError(FLOOR_ERROR)
        return value


@router.get("/", include_in_schema=False)
def home():
    return redirect("/spaces")


def list_rooms(db):
    return db.execute(
        "SELECT room_id,room_code,name,floor,capacity,is_bookable,is_schedulable FROM rooms" + ROOM_ORDER,
        (list(FLOORS),),
    ).fetchall()


@router.get("/api/rooms")
def rooms():
    with connect() as db:
        return list_rooms(db)


@router.post("/api/admin/rooms", status_code=201, dependencies=[Depends(admin)])
def create_room(data: RoomCreate):
    clean_code = data.room_code.strip()
    clean_name = data.name.strip()
    try:
        with connect() as db:
            return db.execute(
                """
                INSERT INTO rooms (room_code, name, floor, capacity, is_bookable, is_schedulable)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING room_id, room_code, name, floor, capacity, is_bookable, is_schedulable
                """,
                (clean_code, clean_name, data.floor, data.capacity, data.is_bookable, data.is_schedulable),
            ).fetchone()
    except UniqueViolation:
        raise HTTPException(status_code=409, detail=f"教室代碼「{clean_code}」已存在，請勿重複新增")


@router.get("/spaces", include_in_schema=False)
def spaces(request: Request, user=Depends(optional_user)):
    with connect() as db:
        entries = db.execute(
            "SELECT room_id, room_code, name, floor, capacity, is_bookable, is_schedulable, cover_url FROM rooms "
            "LEFT JOIN room_profiles USING (room_id)" + ROOM_ORDER,
            (list(FLOORS),),
        ).fetchall()
    return page(request, "spaces/list.html", user=user, levels=FLOORS,
                floors=_rooms_by_floor(entries), count=len(entries))


def _rooms_by_floor(entries):
    floors = {floor: [] for floor in FLOORS}
    for entry in entries:
        floor = entry["floor"] if entry["floor"] in FLOORS else "unknown"
        floors.setdefault(floor, []).append(entry)
    return floors


@router.get("/admin/rooms", include_in_schema=False)
def create_room_page(request: Request, user=Depends(admin)):
    with connect() as db:
        floors = _rooms_by_floor(list_rooms(db))
    return page(request, "spaces/create.html", user=user, levels=FLOORS, floors=floors)


def _booking_url(request: Request, room_id: int):
    try:
        return request.url_for("calendar_page").include_query_params(room_id=room_id)
    except NoMatchFound:
        return None


@router.get("/api/rooms/{room_id}")
def api_room_detail(request: Request, room_id: int, user=Depends(optional_user)):
    room = get_room(room_id)
    booking_url = _booking_url(request, room_id)
    is_admin = bool(user and user["role"] == "admin")
    return {
        "room": room,
        "booking_url": str(booking_url) if booking_url else None,
        "edit_url": f"/admin/spaces/{room_id}/edit" if is_admin else None,
        "photos_url": f"/admin/spaces/{room_id}/photos" if is_admin else None,
    }


@router.get("/spaces/{room_id}", include_in_schema=False)
def room_detail(request: Request, room_id: int, user=Depends(optional_user)):
    room = get_room(room_id)
    booking_url = _booking_url(request, room_id)
    return page(request, "spaces/detail.html", user=user, room=room, levels=FLOORS, booking_url=booking_url)


def get_room(room_id: int):
    with connect() as db:
        return _read_room(db, room_id)


def _read_room(db, room_id: int, *, lock=False):
    if lock:
        # Read the profile in a new snapshot after any concurrent editor commits.
        db.execute("SELECT room_id FROM rooms WHERE room_id=%s FOR UPDATE", (room_id,))
    room = db.execute(
        "SELECT room_id, room_code, name, floor, capacity, is_bookable, is_schedulable, "
        "managing_office, key_instructions, equipment, cover_url, photo_url, panorama_embed_url, source_url "
        "FROM rooms LEFT JOIN room_profiles USING (room_id) WHERE room_id = %s",
        (room_id,),
    ).fetchone()
    if room is None:
        raise HTTPException(404, "找不到這間教室。")
    return room


def edit_version(room):
    return hashlib.sha256(json.dumps(room, sort_keys=True).encode()).hexdigest()


def _delete_room(room_id: int, *, version=None, confirm_code=None):
    try:
        with connect() as db:
            scheduling_lock(db)
            room = _read_room(db, room_id, lock=True)
            if version is not None and version != edit_version(room):
                raise HTTPException(409, "教室資料已變更，請重新整理並確認後再刪除。")
            if confirm_code is not None and confirm_code.strip() != room["room_code"]:
                raise HTTPException(422, "輸入的房號不符，未刪除教室。")
            # Only profiles and photos cascade. All booking and schedule FKs restrict deletion.
            db.execute("DELETE FROM rooms WHERE room_id=%s", (room_id,))
    except ForeignKeyViolation as exc:
        raise HTTPException(
            409, "此教室已有借用、志願、課表或調課紀錄，無法刪除。若要停用，請關閉借用並禁止排課。"
        ) from exc


@router.delete("/api/admin/rooms/{room_id}", status_code=204, dependencies=[Depends(admin)])
def delete_room(room_id: int):
    _delete_room(room_id)


@router.post("/admin/spaces/{room_id}/delete", dependencies=[Depends(admin), Depends(verify_form)],
             include_in_schema=False)
def web_delete_room(request: Request, room_id: int, version: Annotated[str, Form()],
                    confirm_code: Annotated[str, Form()], user=Depends(admin)):
    try:
        _delete_room(room_id, version=version, confirm_code=confirm_code)
    except HTTPException as exc:
        if exc.status_code not in (409, 422):
            raise
        room = get_room(room_id)
        return page(request, "spaces/edit.html", user=user, room=room, levels=FLOORS, version=edit_version(room),
                    status=exc.status_code, error=exc.detail)
    return redirect("/spaces?notice=room-deleted")


@router.get("/admin/spaces/{room_id}/edit", include_in_schema=False)
def edit_room(request: Request, room_id: int, user=Depends(admin)):
    room = get_room(room_id)
    return page(request, "spaces/edit.html", user=user, room=room, levels=FLOORS, version=edit_version(room))


@router.post("/admin/spaces/{room_id}/edit", dependencies=[Depends(verify_form)], include_in_schema=False)
def update_room(
    request: Request,
    room_id: int,
    name: Annotated[str, Form()],
    floor: Annotated[str, Form()],
    version: Annotated[str, Form()],
    capacity: Annotated[str, Form()] = "",
    managing_office: Annotated[str, Form()] = "",
    key_instructions: Annotated[str, Form()] = "",
    equipment: Annotated[str, Form()] = "",
    update_qualifications: Annotated[str, Form()] = "",
    is_bookable: Annotated[str | None, Form()] = None,
    is_schedulable: Annotated[str | None, Form()] = None,
    user=Depends(admin),
):
    items = [line.strip() for line in equipment.splitlines() if line.strip()]
    floor = floor.strip()
    values = dict(
        name=name.strip(),
        floor=floor,
        capacity=capacity.strip(),
        managing_office=managing_office.strip(),
        key_instructions=key_instructions.strip(),
        equipment=items,
    )
    error = None
    if not values["name"] or "\x00" in (name + managing_office + key_instructions + equipment):
        error = "請填寫教室名稱，並確認文字內容有效。"
    elif floor not in FLOORS:
        error = FLOOR_ERROR
    elif values["capacity"] and not (
        values["capacity"].isascii()
        and values["capacity"].isdigit()
        and len(values["capacity"]) <= 10
        and 0 < int(values["capacity"]) <= 2147483647
    ):
        error = "容量請填正整數；待確認可留白。"
    if error:
        return page(
            request,
            "spaces/edit.html",
            levels=FLOORS,
            user=user,
            room=get_room(room_id) | values,
            version=version,
            status=422,
            error=error,
        )
    with connect() as db:
        current = _read_room(db, room_id, lock=True)
        if edit_version(current) != version:
            return page(
                request,
                "spaces/edit.html",
                levels=FLOORS,
                user=user,
                room=current | values,
                version=version,
                conflict=True,
                status=409,
                error="教室資料已被更新。請另開最新版本比對後再編輯。",
            )
        if update_qualifications == "1":
            bookable_val = is_bookable in ("true", "on", "1", "yes")
            schedulable_val = None if is_schedulable == "pending" else is_schedulable in ("true", "on", "1", "yes")
            db.execute(
                "UPDATE rooms SET name=%s, floor=%s, capacity=%s, is_bookable=%s, is_schedulable=%s WHERE room_id=%s",
                (values["name"], floor, int(capacity) if values["capacity"] else None, bookable_val, schedulable_val, room_id),
            )
        else:
            db.execute(
                "UPDATE rooms SET name=%s, floor=%s, capacity=%s WHERE room_id=%s",
                (values["name"], floor, int(capacity) if values["capacity"] else None, room_id),
            )
        db.execute(
            "INSERT INTO room_profiles (room_id, managing_office, key_instructions, equipment) VALUES (%s,%s,%s,%s) "
            "ON CONFLICT (room_id) DO UPDATE SET managing_office=EXCLUDED.managing_office, "
            "key_instructions=EXCLUDED.key_instructions, equipment=EXCLUDED.equipment",
            (room_id, values["managing_office"] or None, values["key_instructions"] or None, items),
        )
    return redirect(f"/spaces/{room_id}?notice=room-updated")


@router.post("/admin/rooms", dependencies=[Depends(verify_form)], include_in_schema=False)
def web_create_room(
    request: Request,
    room_code: Annotated[str, Form()] = "",
    name: Annotated[str, Form()] = "",
    floor: Annotated[str, Form()] = "",
    capacity: Annotated[str | None, Form()] = None,
    is_bookable: Annotated[str | None, Form()] = None,
    is_schedulable: Annotated[str | None, Form()] = None,
    map_mode: Annotated[str, Form()] = "",
    user=Depends(admin),
):
    clean_code = room_code.strip()
    clean_name = name.strip()
    clean_floor = floor.strip()
    if not clean_code or not clean_name or not clean_floor:
        return redirect(f"/spaces?error={urllib.parse.quote('房號、名稱與樓層為必填欄位')}")
    if clean_floor not in FLOORS:
        return redirect(f"/spaces?error={urllib.parse.quote(FLOOR_ERROR)}")

    if map_mode == "fixed":
        plan = templates.env.get_template(f"spaces/plans/{clean_floor}.html").module
        if not any(num and kind == "room" and clean_code == f"管{num}"
                   for *_, num, label, kind in plan.blocks):
            raise HTTPException(422, "請選擇該樓層平面圖上的教室房號。")

    parsed_capacity: int | None = None
    if capacity and capacity.strip():
        try:
            parsed_capacity = int(capacity.strip())
            if parsed_capacity <= 0:
                raise ValueError()
        except ValueError:
            return redirect(f"/spaces?error={urllib.parse.quote('容納人數必須為大於 0 的正整數')}")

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
        return redirect(f"/spaces?message={urllib.parse.quote(f'已成功新增空間教室「{clean_code} - {clean_name}」！')}&map={clean_floor}#floor-{clean_floor}")
    except UniqueViolation:
        return redirect(f"/spaces?error={urllib.parse.quote(f'教室房號「{clean_code}」已存在，請勿重複新增。')}")
    except Exception as ex:
        return redirect(f"/spaces?error={urllib.parse.quote(f'新增教室失敗: {ex}')}")
