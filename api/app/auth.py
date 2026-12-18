"""Shared authentication, CSRF protection, and role dependencies."""
import secrets

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .db import connect
from .security import token_hash
from .tokens import subject
from .tab_sessions import read_cookie

bearer = HTTPBearer(auto_error=False)


def check_csrf(request: Request, submitted: str):
    expected = read_cookie(request, "csrf_token", "")
    if not expected or not submitted or not secrets.compare_digest(expected.encode(), submitted.encode()):
        raise HTTPException(403, "表單已失效，請重新整理後再試。")


def session_token(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if "authorization" in request.headers:
        return auth.credentials if auth else None
    token = read_cookie(request, "access_token")
    if token and request.url.path.startswith("/api/") and request.method not in {"GET", "HEAD", "OPTIONS"}:
        if request.url.path != "/api/auth/logout" or read_cookie(request, "csrf_token") is not None:
            check_csrf(request, request.headers.get("X-CSRF-Token", ""))
    return token


def get_user_by_token(token: str | None) -> dict | None:
    if not token:
        return None
    user_id = subject(token)
    if user_id is None:
        return None
    with connect() as db:
        return db.execute(
            "SELECT u.user_id, username, role, approval_status FROM users u "
            "JOIN auth_sessions s USING (user_id) WHERE token_hash=%s AND u.user_id=%s "
            "AND expires_at > now() AND approval_status='approved'",
            (token_hash(token), user_id),
        ).fetchone()


def optional_user(request: Request, token: str | None = Depends(session_token)):
    request.state.user = get_user_by_token(token)
    return request.state.user


def current_user(user=Depends(optional_user)):
    if isinstance(user, HTTPAuthorizationCredentials):
        found = get_user_by_token(user.credentials)
        if found:
            return found
        raise HTTPException(401, "請先登入或重新登入")
    if user is None:
        raise HTTPException(401, "請先登入或重新登入")
    return user


def admin(user=Depends(current_user)):
    if user["role"] != "admin":
        raise HTTPException(403, "需要管理員權限")
    return user


def revoke(token: str | None):
    if token:
        with connect() as db:
            db.execute("DELETE FROM auth_sessions WHERE token_hash=%s", (token_hash(token),))
