import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from pydantic import ValidationError

from .. import accounts, mfa
from ..auth import admin, current_user, optional_user, revoke, session_token
from ..pages import cookie_options, page, redirect, verify_form
from ..tab_sessions import clear_cookie, cookie_name, read_cookie

router = APIRouter()
api = APIRouter(prefix="/api")
web = APIRouter(include_in_schema=False)

api.post("/auth/register", status_code=201)(accounts.register)
api.post("/auth/login")(accounts.login)
api.post("/auth/verify")(mfa.verify)
api.get("/admin/pending", dependencies=[Depends(admin)])(accounts.pending)
api.post("/admin/users/{user_id}/review", dependencies=[Depends(admin)])(accounts.review)


@api.get("/auth/me")
def me(user=Depends(current_user)):
    return user


@api.post("/auth/change-password")
def change_password(
    data: accounts.ChangePassword,
    request: Request = None,
    user=Depends(current_user),
):
    keep_token = read_cookie(request, "access_token") if request is not None else None
    return accounts.change_user_password(data, user, keep_token=keep_token)


@api.post("/auth/logout", status_code=204)
def api_logout(request: Request, token=Depends(session_token)):
    revoke(token)
    response = Response(status_code=204)
    if token and token == read_cookie(request, "access_token"):
        clear_cookie(request, response, "access_token")
    return response


@web.get("/auth/register")
def register_page(request: Request, user=Depends(optional_user)):
    if user:
        return redirect("/spaces")
    return page(request, "auth/register.html", user=user)


@web.post("/auth/register", dependencies=[Depends(verify_form)])
def register_form(
    request: Request,
    username: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    confirm_password: Annotated[str, Form()] = "",
    role: Annotated[str, Form()] = "student",
    user=Depends(optional_user),
):
    try:
        if not confirm_password:
            raise HTTPException(422, "請再次輸入密碼。")
        if password != confirm_password:
            raise HTTPException(422, "兩次輸入的密碼不一致，請重新輸入。")
        account = accounts.register(
            accounts.Registration(username=username, password=password, confirm_password=confirm_password, role=role)
        )
    except (ValidationError, HTTPException) as exc:
        error = exc.detail if isinstance(exc, HTTPException) else "請確認帳號、密碼長度與申請身分。"
        status = exc.status_code if isinstance(exc, HTTPException) else 422
        return page(request, "auth/register.html", user=user, error=error, status=status, username=username, role=role)
    notice = "registered" if account["approval_status"] == "approved" else "pending"
    return redirect(f"/auth/login?notice={notice}")


@web.get("/auth/login")
def login_page(request: Request, user=Depends(optional_user)):
    if user:
        return redirect("/spaces")
    return page(request, "auth/login.html", user=user)


@web.post("/auth/login", dependencies=[Depends(verify_form)])
def login_form(
    request: Request,
    destination: Annotated[str, Form()] = "",
    username: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    user=Depends(optional_user),
):
    try:
        result = accounts.login(accounts.Credentials(username=username, password=password))
    except (ValidationError, HTTPException) as exc:
        error = exc.detail if isinstance(exc, HTTPException) else "請確認帳號格式及密碼長度。"
        status = exc.status_code if isinstance(exc, HTTPException) else 422
        return page(request, "auth/login.html", user=user, error=error, status=status, username=username, destination=destination)
    if result.get("requires_2fa"):
        return page(request, "auth/verify.html", challenge=result["challenge"], destination=destination)
    return finish_login(request, result, destination)


@web.post("/auth/verify", dependencies=[Depends(verify_form)])
def verify_login(request: Request, challenge: Annotated[str, Form()], code: Annotated[str, Form()],
                 destination: Annotated[str, Form()] = ""):
    try:
        result = mfa.verify(mfa.Verification(challenge=challenge, code=code.strip()))
    except (HTTPException, ValidationError) as exc:
        if isinstance(exc, ValidationError):
            raise HTTPException(422, "驗證資料格式錯誤。") from None
        return page(request, "auth/verify.html", challenge=challenge, destination=destination,
                    status=exc.status_code, error=exc.detail)
    return finish_login(request, result, destination)


def finish_login(request, result, destination):
    revoke(read_cookie(request, "access_token"))
    response = redirect("/scheduling" if destination == "scheduling" else "/spaces?notice=login")
    if result.get("recovery_code"):
        response = page(request, "auth/two_factor.html", recovery_code=result["recovery_code"],
                        signed_in=True, destination=response.headers["location"])
    options = cookie_options(request)
    response.set_cookie(cookie_name(request, "access_token"), result["access_token"], max_age=28800, **options)
    response.set_cookie(cookie_name(request, "csrf_token"), secrets.token_urlsafe(32), **options)
    return response


@web.get("/auth/two-factor")
def two_factor(request: Request, user=Depends(current_user)):
    return page(request, "auth/two_factor.html", user=user, enabled=mfa.enabled(user))


@web.post("/auth/two-factor", dependencies=[Depends(verify_form)])
def manage_factor(request: Request, action: Annotated[str, Form()], password: Annotated[str, Form()],
                  code: Annotated[str, Form()] = "", user=Depends(current_user)):
    try:
        if action == "begin":
            return page(request, "auth/two_factor.html", user=user, **mfa.begin(user, password))
        if action not in ("enable", "disable"):
            raise HTTPException(400, "請選擇有效操作。")
        result = mfa.configure(user, action, code.strip(), password)
    except HTTPException as exc:
        return page(request, "auth/two_factor.html", user=user, enabled=mfa.enabled(user),
                    retry=action == "enable", error=exc.detail, status=exc.status_code)
    response = page(request, "auth/two_factor.html", completed=True, **result)
    clear_cookie(request, response, "access_token")
    clear_cookie(request, response, "csrf_token")
    return response


@web.get("/auth/change-password")
def change_password_page(request: Request, user=Depends(optional_user)):
    if not user:
        return redirect("/auth/login?error=請先登入系統")
    return page(request, "auth/change_password.html", user=user)


@web.post("/auth/change-password", dependencies=[Depends(verify_form)])
def change_password_form(
    request: Request,
    old_password: Annotated[str, Form()] = "",
    new_password: Annotated[str, Form()] = "",
    confirm_password: Annotated[str, Form()] = "",
    user=Depends(current_user),
):
    try:
        data = accounts.ChangePassword(
            old_password=old_password,
            new_password=new_password,
            confirm_password=confirm_password,
        )
        accounts.change_user_password(data, user, keep_token=read_cookie(request, "access_token"))
    except (ValidationError, HTTPException) as exc:
        error = exc.detail if isinstance(exc, HTTPException) else "新密碼格式不符或兩次輸入不一致。"
        status = exc.status_code if isinstance(exc, HTTPException) else 422
        return page(request, "auth/change_password.html", user=user, error=error, status=status)
    return redirect("/spaces?notice=password-changed")


@web.post("/auth/logout", dependencies=[Depends(verify_form)])
def logout_form(request: Request):
    revoke(read_cookie(request, "access_token"))
    response = redirect("/auth/login?notice=logout")
    clear_cookie(request, response, "access_token")
    clear_cookie(request, response, "csrf_token")
    return response


@web.get("/admin/users")
def pending_page(request: Request, user=Depends(admin)):
    return page(request, "auth/review.html", user=user, people=accounts.pending())


@web.post("/admin/users/{user_id}/review", dependencies=[Depends(verify_form)])
def review_form(request: Request, user_id: int, decision: Annotated[str, Form()] = "", user=Depends(admin)):
    try:
        accounts.review(user_id, accounts.Decision(status=decision))
    except (ValidationError, HTTPException) as exc:
        error = exc.detail if isinstance(exc, HTTPException) else "請選擇核准或退件。"
        status = exc.status_code if isinstance(exc, HTTPException) else 422
        return page(request, "auth/review.html", user=user, people=accounts.pending(), error=error, status=status)
    return redirect("/admin/users?notice=reviewed")


router.include_router(api)
router.include_router(web)
