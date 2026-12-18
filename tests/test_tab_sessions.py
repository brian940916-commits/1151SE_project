import re

from conftest import headers

ADMIN = "/_tab/" + "a" * 32
TEACHER = "/_tab/" + "b" * 32
STUDENT = "/_tab/" + "c" * 32


def csrf(response):
    return re.search(r'name="csrf" value="([^"]+)"', response.text)[1]


def test_browser_bootstrap_and_static_assets(api):
    nav = {"Sec-Fetch-Dest": "document"}
    landing = api.get("/auth/login", headers=nav)
    assert "tab-session.js" in landing.text and not landing.cookies
    assert "sessionStorage" in api.get("/static/tab-session.js").text
    assert api.get("/api/auth/me", headers=nav).status_code == 401
    form = api.get(ADMIN + "/auth/login", headers=nav)
    assert csrf(form)
    assert f"Path={ADMIN}/" in form.headers["set-cookie"]
    assert "HttpOnly" in form.headers["set-cookie"]


def test_independent_logins_refresh_permissions_and_logout(api):
    roles = {ADMIN: "admin1", TEACHER: "teacher1", STUDENT: "student1"}
    forms = {tab: csrf(api.get(tab + "/auth/login")) for tab in roles}
    for tab, username in roles.items():
        response = api.post(tab + "/auth/login", data=dict(
            username=username, password="password123", csrf=forms[tab],
            destination="scheduling" if tab == TEACHER else "",
        ), follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"].startswith(tab + ("/scheduling" if tab == TEACHER else "/spaces"))
        assert all("HttpOnly" in h and f"Path={tab}/" in h for h in response.headers.get_list("set-cookie"))

    def identity(tab):
        return api.get(tab + "/api/auth/me").json()["username"]

    tokens = {}
    for tab, username in roles.items():
        assert identity(tab) == username
        page = api.get(tab + "/spaces")
        assert username in page.text and username in api.get(tab + "/spaces").text
        tokens[tab] = csrf(page)
        assert api.get(tab + "/admin/rooms").status_code == (200 if tab == ADMIN else 403)
        assert api.get(tab + "/api/scheduling/bootstrap").status_code == (403 if tab == STUDENT else 200)
        assert api.get(tab + "/bookings/calendar").status_code == 200
    assert len(set(tokens.values())) == 3
    assert api.get("/api/auth/me").status_code == 401
    assert api.post(ADMIN + "/auth/logout", data={"csrf": tokens[TEACHER]}).status_code == 403
    assert api.post(TEACHER + "/api/auth/logout", headers={"X-CSRF-Token": tokens[ADMIN]}).status_code == 403
    assert identity(ADMIN) == "admin1"
    assert api.post(ADMIN + "/auth/logout", data={"csrf": tokens[ADMIN]}).status_code == 200
    assert api.get(ADMIN + "/api/auth/me").status_code == 401
    assert identity(TEACHER) == "teacher1" and identity(STUDENT) == "student1"
    assert api.post(TEACHER + "/api/auth/logout", headers={"X-CSRF-Token": tokens[TEACHER]}).status_code == 204
    assert api.get(TEACHER + "/api/auth/me").status_code == 401
    assert identity(STUDENT) == "student1"


def test_tab_ignores_old_global_cookie_and_supports_bearer(api):
    auth = headers(api, "admin1")
    api.cookies.set("access_token", auth["Authorization"][7:])
    assert api.get(STUDENT + "/admin/rooms").status_code == 401
    assert api.get(STUDENT + "/api/auth/me", headers=auth).json()["role"] == "admin"
    assert api.get("/api/auth/me").json()["role"] == "admin"
