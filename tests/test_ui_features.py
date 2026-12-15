"""測試固定導覽列、藍白主題樣式、平面圖分割檢視與課表懸停預覽功能。"""

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient


def test_api_room_detail_permissions_and_404():
    from app.main import app

    sample_room = {
        "room_id": 5,
        "room_code": "管112",
        "name": "一般教室",
        "floor": "1",
        "capacity": 50,
        "is_bookable": True,
        "is_schedulable": True,
        "managing_office": "資管系辦公室",
        "key_instructions": "向系辦登記領取",
        "equipment": ["投影機", "麥克風"],
        "cover_url": None,
        "photo_url": None,
        "panorama_embed_url": None,
        "source_url": None,
    }
    admin_user = {"user_id": 1, "username": "adm", "role": "admin", "approval_status": "approved"}
    student_user = {"user_id": 2, "username": "stu", "role": "student", "approval_status": "approved"}

    class FakeResult:
        def __init__(self, row):
            self._row = row

        def fetchone(self):
            return self._row

    class FakeDB:
        def execute(self, sql, params=()):
            if "WHERE room_id = %s" in sql and params == (5,):
                return FakeResult(sample_room)
            return FakeResult(None)

    @contextmanager
    def fake_connect():
        yield FakeDB()

    client = TestClient(app)

    with patch("app.routers.spaces.connect", side_effect=fake_connect):
        r_guest = client.get("/api/rooms/5")
        assert r_guest.status_code == 200
        data_guest = r_guest.json()
        assert data_guest["room"]["room_code"] == "管112"
        assert data_guest["edit_url"] is None
        assert data_guest["photos_url"] is None
        assert data_guest["booking_url"] and "room_id=5" in data_guest["booking_url"]

        assert client.get("/api/rooms/9999").status_code == 404

    with patch("app.auth.get_user_by_token", return_value=student_user), \
         patch("app.routers.spaces.connect", side_effect=fake_connect):
        r_stu = client.get("/api/rooms/5", headers={"Authorization": "Bearer tok"})
        assert r_stu.status_code == 200
        assert r_stu.json()["edit_url"] is None

    with patch("app.auth.get_user_by_token", return_value=admin_user), \
         patch("app.routers.spaces.connect", side_effect=fake_connect):
        r_adm = client.get("/api/rooms/5", headers={"Authorization": "Bearer tok"})
        assert r_adm.status_code == 200
        data_adm = r_adm.json()
        assert data_adm["edit_url"] == "/admin/spaces/5/edit"
        assert data_adm["photos_url"] == "/admin/spaces/5/photos"


def test_spaces_split_view_scheduling_hover_and_css_rules():
    from app.main import app

    sample_rooms = [
        {
            "room_id": 5,
            "room_code": "管112",
            "name": "一般教室",
            "floor": "1",
            "capacity": 50,
            "is_bookable": True,
            "is_schedulable": True,
            "cover_url": None,
        }
    ]

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class FakeDB:
        def execute(self, sql, params=()):
            return FakeResult(sample_rooms)

    @contextmanager
    def fake_connect():
        yield FakeDB()

    client = TestClient(app)

    with patch("app.routers.spaces.connect", side_effect=fake_connect):
        r_spaces = client.get("/spaces")
        assert r_spaces.status_code == 200
        assert 'class="floor-workspace"' in r_spaces.text
        assert 'class="floor-inspector hidden"' in r_spaces.text
        assert 'class="map-room-link"' in r_spaces.text
        assert 'data-room-id="5"' in r_spaces.text
        assert "點選藍色房號查看教室" in r_spaces.text

    r_sched = client.get("/scheduling")
    assert r_sched.status_code == 200
    assert 'id="clusterHoverPopover"' in r_sched.text
    assert "showClusterHover" in r_sched.text
    assert "buildClusterItemRow" in r_sched.text

    r_css = client.get("/static/site.css")
    assert r_css.status_code == 200
    css = r_css.text
    assert "--im-navy: #0B2D72;" in css
    assert "--im-blue: #1D4ED8;" in css
    assert ".floor-workspace.is-split" in css
    assert ".sched-hover-popover" in css
    # 僅固定 header，不固定公告文字條 .brutal-marquee
    header_block = css.split("header {", 1)[1].split("}", 1)[0]
    marquee_block = css.split(".brutal-marquee {", 1)[1].split("}", 1)[0]
    assert "position: sticky;" in header_block
    assert "position: sticky" not in marquee_block and "position: fixed" not in marquee_block

    # 檢查模板與 Python 程式碼中不含 inline style、style 標籤或 innerHTML
    root = Path(__file__).resolve().parents[1]
    for folder in ("templates", "api/app"):
        for path in (root / folder).rglob("*"):
            if path.suffix in (".html", ".py"):
                content = path.read_text(encoding="utf-8")
                assert "<style" not in content.lower(), f"Found <style> in {path}"
                assert "style=" not in content.lower(), f"Found inline style= in {path}"
                assert "innerhtml" not in content.lower(), f"Found innerHTML in {path}"


def test_api_room_detail_integration(api):
    r = api.get("/api/rooms/1")
    assert r.status_code == 200
    payload = r.json()
    assert payload["room"]["room_id"] == 1
    assert payload["booking_url"] and "room_id=1" in payload["booking_url"]
    assert payload["edit_url"] is None
