"""Route browser tabs independently while keeping JWTs in path-scoped HttpOnly cookies."""
import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import HTMLResponse

TAB_PATH = re.compile(r"^(/_tab/[a-f0-9]{32})(/.*)$")
BOOTSTRAP = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<title>管院空間系統</title><script src="/static/tab-session.js"></script></head>
<body><noscript>請啟用 JavaScript 以使用獨立分頁登入。</noscript></body></html>"""


class TabSessions:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        path = scope["path"]
        match = TAB_PATH.fullmatch(path)
        if not match:
            # Plain API clients and non-browser callers retain the original URLs.
            if (scope["method"] == "GET" and Headers(scope=scope).get("sec-fetch-dest") == "document"
                    and not path.startswith(("/api/", "/static/", "/docs", "/redoc", "/openapi.json"))):
                response = HTMLResponse(BOOTSTRAP, headers={"Cache-Control": "no-store", "Vary": "Sec-Fetch-Dest"})
                return await response(scope, receive, send)
            return await self.app(scope, receive, send)

        prefix, route = match.groups()
        scope = dict(scope, path=route, raw_path=route.encode())
        scope["state"] = {**scope.get("state", {}), "tab_prefix": prefix}

        async def send_scoped(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                location = headers.get("location", "")
                if location.startswith("/") and not location.startswith("//"):
                    headers["location"] = prefix + location
                headers["Referrer-Policy"] = "same-origin"
                headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_scoped)


def cookie_name(request, name):
    # Ignore pre-upgrade root cookies, even on the first request of a new tab.
    return "tab_" + name if getattr(request.state, "tab_prefix", "") else name


def read_cookie(request, name, default=None):
    return request.cookies.get(cookie_name(request, name), default)


def cookie_path(request):
    return getattr(request.state, "tab_prefix", "") + "/"


def clear_cookie(request, response, name):
    response.delete_cookie(cookie_name(request, name), path=cookie_path(request))
