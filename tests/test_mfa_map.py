import re
import secrets
import time

import jwt
import pyotp

from app import tokens
from app.db import connect
from conftest import headers

LOGIN = dict(username="student1", password="password123")


def field(response, name):
    return re.search(fr'name="{name}" value="([^"]+)"', response.text)[1]


def enroll(api):
    auth = headers(api, "student1")
    csrf = field(api.get("/auth/two-factor", headers=auth), "csrf")
    form = dict(csrf=csrf, password=LOGIN["password"])
    url = "/auth/two-factor"
    setup = api.post(url, headers=auth, data=dict(form, action="begin"))
    assert "data:image/png" in setup.text
    secret = re.search(r'class="factor-key">([^<]+)', setup.text)[1]
    otp = pyotp.TOTP(secret)
    code = otp.now()
    done = api.post(url, headers=auth, data=dict(form, action="enable", code=code))
    assert api.get("/api/auth/me", headers=auth).status_code == 401
    return otp, code, re.search(r'class="factor-key">([^<]+)', done.text)[1]


def test_jwt_claims_and_signature(monkeypatch):
    key = secrets.token_urlsafe(48)
    monkeypatch.setenv("JWT_SECRET", key)
    now = int(time.time())
    claims = dict(sub="123", iss=tokens.ISSUER, aud=tokens.AUDIENCE,
                  iat=now, exp=now + 600, jti="unique-id")
    assert tokens.subject(jwt.encode(claims, key, algorithm="HS256")) == 123
    for override in [dict(iss="other"), dict(aud="other"), dict(exp=now - 1), dict(iat=now + 60)]:
        assert tokens.subject(jwt.encode(claims | override, key, algorithm="HS256")) is None
    assert tokens.subject(jwt.encode(claims, secrets.token_urlsafe(48), algorithm="HS256")) is None
    assert tokens.subject(jwt.encode(claims, key, algorithm="HS384")) is None
    assert tokens.subject("old-session-token") is None


def test_jwt_and_challenge(api):
    otp, used, backup = enroll(api)
    result = api.post("/api/auth/login", json=LOGIN).json()
    assert result["requires_2fa"] and "access_token" not in result
    verify = dict(challenge=result["challenge"], code=used)
    url = "/api/auth/verify"
    assert api.post(url, json=verify).status_code == 401
    verify["code"] = otp.generate_otp(int(time.time()) // 30 + 1)
    token = api.post(url, json=verify).json()["access_token"]
    assert api.post(url, json=verify).status_code == 401
    claims = jwt.decode(token, options={"verify_signature": False})
    assert claims["exp"] - claims["iat"] == 28800
    auth = {"Authorization": "Bearer " + token}
    assert api.get("/api/auth/me", headers=auth).json()["username"] == LOGIN["username"]
    assert api.get("/api/auth/me", headers={"Authorization": "Bearer " + token + "z"}).status_code == 401
    assert api.post("/api/auth/logout", headers=auth).status_code == 204
    assert api.get("/api/auth/me", headers=auth).status_code == 401
    verify["challenge"] = api.post("/api/auth/login", json=LOGIN).json()["challenge"]
    with connect() as db:
        db.execute("UPDATE user_totp SET challenge_until=now()-interval '1 second'")
    assert api.post(url, json=dict(verify, code=backup)).status_code == 401


def test_web_recovery_and_disable(api):
    _, _, backup = enroll(api)
    csrf = field(api.get("/auth/login"), "csrf")
    response = api.post("/auth/login", data=dict(LOGIN, csrf=csrf))
    assert "access_token" not in api.cookies
    data = dict(csrf=csrf, challenge=field(response, "challenge"), code=backup)
    done = api.post("/auth/verify", data=data)
    new_code = re.search(r'class="factor-key">([^<]+)', done.text)[1]
    assert new_code != backup and "access_token" in api.cookies
    form = dict(csrf=api.cookies["csrf_token"], password=LOGIN["password"], action="disable")
    assert api.post("/auth/two-factor", data=dict(form, code=backup)).status_code == 401
    assert api.post("/auth/two-factor", data=dict(form, code=new_code)).status_code == 200
    assert "access_token" not in api.cookies
    assert "access_token" in api.post("/api/auth/login", json=LOGIN).json()


def test_factor_throttle(api):
    enroll(api)
    url = "/api/auth/login"
    challenge = api.post(url, json=LOGIN).json()["challenge"]
    for _ in range(5):
        assert api.post("/api/auth/verify", json=dict(challenge=challenge, code="wrong")).status_code == 401
    challenge = api.post(url, json=LOGIN).json()["challenge"]
    assert api.post("/api/auth/verify", json=dict(challenge=challenge, code="wrong")).status_code == 429


def test_map_sync(api):
    auth = headers(api, "admin1")
    path = "/admin/rooms"
    form = api.get(path, headers=auth)
    data = dict(csrf=field(form, "csrf"), room_code="管116", floor="1", name="新研討室", map_mode="fixed")
    for invalid in [dict(room_code="管999"), dict(floor="3"), dict(room_code="管中庭")]:
        assert api.post(path, headers=auth, data=data | invalid).status_code == 422
    original = api.get("/spaces").text
    assert 'data-code="管116"' in original
    assert 'aria-label="管116 ' not in original
    page = api.post(path, headers=auth, data=data).text
    assert page.count('class="map-block ') == original.count('class="map-block ')
    assert 'map-pin' not in page and '<circle' not in page
    assert re.search(r'aria-label="管116 新研討室">\s*<g data-code="管116"[^>]+class="map-block room linked"', page)
    rid = next(r["room_id"] for r in api.get("/api/rooms").json() if r["room_code"] == "管116")
    edit = f"/admin/spaces/{rid}/edit"
    form = api.get(edit, headers=auth)
    assert "map-picker.js" not in form.text
    values = dict(csrf=field(form, "csrf"), version=field(form, "version"), floor="1", name="已更新")
    assert api.post(edit, data=values, headers=auth).status_code == 200
    assert 'aria-label="管116 已更新"' in api.get("/spaces").text
    assert api.delete(f"/api/admin/rooms/{rid}", headers=auth).status_code == 204
    restored = api.get("/spaces").text
    assert 'data-code="管116"' in restored and 'aria-label="管116 ' not in restored
