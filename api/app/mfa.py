"""Authenticator enrollment and one-use password challenges."""
import base64
import io
import os
import re
import secrets
import time

import pyotp
import qrcode
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, Field

from .db import connect
from .security import matches, token_hash
from .tokens import issue


class Verification(BaseModel):
    challenge: str = Field(min_length=43, max_length=43)
    code: str = Field(min_length=1, max_length=64)


def cipher():
    try:
        return Fernet(os.environ["TOTP_KEY"].encode())
    except (ValueError, KeyError):
        raise HTTPException(503, "尚未設定驗證器加密金鑰。") from None


def enabled(user):
    with connect() as db:
        return bool(db.execute("SELECT 1 FROM user_totp WHERE user_id=%s AND enabled",
                               (user["user_id"],)).fetchone())


def begin(user, password):
    with connect() as db:
        row = db.execute("SELECT password_hash FROM users WHERE user_id=%s FOR UPDATE",
                         (user["user_id"],)).fetchone()
        if not matches(password, row["password_hash"]):
            raise HTTPException(400, "目前密碼不正確。")
        secret = pyotp.random_base32()
        saved = db.execute(
            """INSERT INTO user_totp (user_id,encrypted_secret,setup_until)
               VALUES (%s,%s,now()+interval '10 minutes')
               ON CONFLICT (user_id) DO UPDATE SET encrypted_secret=excluded.encrypted_secret,
               setup_until=excluded.setup_until WHERE NOT user_totp.enabled RETURNING user_id""",
            (user["user_id"], cipher().encrypt(secret.encode()).decode()),
        ).fetchone()
        if not saved:
            raise HTTPException(409, "已啟用兩步驟驗證。")
        uri = pyotp.TOTP(secret).provisioning_uri(user["username"], issuer_name="NCNU Spaces")
        image = io.BytesIO()
        qrcode.make(uri).save(image, format="PNG")
        return dict(secret=secret, qr=base64.b64encode(image.getvalue()).decode())


def after_password(db, user_id):
    challenge = secrets.token_urlsafe(32)
    row = db.execute(
        """UPDATE user_totp SET challenge_hash=%s, challenge_until=now()+interval '5 minutes'
           WHERE user_id=%s AND enabled RETURNING user_id""", (token_hash(challenge), user_id)
    ).fetchone()
    if row:
        return {"requires_2fa": True, "challenge": challenge}
    return issue(db, user_id)


def _step(row, code):
    if not re.fullmatch(r"[0-9]{6}", code):
        return None
    try:
        otp = pyotp.TOTP(cipher().decrypt(row["encrypted_secret"].encode()).decode())
    except InvalidToken:
        raise HTTPException(503, "驗證器金鑰無法解密，請聯絡管理員。") from None
    current = int(time.time()) // otp.interval
    for step in (current, current - 1, current + 1):
        if step > row["last_step"] and secrets.compare_digest(otp.generate_otp(step), code):
            return step
    return None


def verify(data: Verification):
    return _check("login", data.code, challenge=data.challenge)


def configure(user, action, code, password):
    return _check(action, code, user_id=user["user_id"], password=password)


def _check(action, code, *, user_id=None, challenge=None, password=None):
    with connect() as db:
        if action == "login":
            target = db.execute("SELECT user_id FROM user_totp WHERE challenge_hash=%s",
                                (token_hash(challenge),)).fetchone()
            if not target:
                raise HTTPException(401, "登入驗證已失效，請重新登入。")
            user_id = target["user_id"]
        account = db.execute("SELECT password_hash FROM users WHERE user_id=%s "
                             "AND approval_status='approved' FOR UPDATE", (user_id,)).fetchone()
        row = db.execute(
            """SELECT *, locked_until > now() AS locked, setup_until > now() AS pending,
               challenge_until > now() AS active FROM user_totp WHERE user_id=%s FOR UPDATE""",
            (user_id,),
        ).fetchone()
        if not account or not row or row["enabled"] != (action != "enable"):
            raise HTTPException(401, "驗證狀態已變更，請重新開始。")
        if action == "login" and (not row["active"] or row["challenge_hash"] != token_hash(challenge)):
            raise HTTPException(401, "登入驗證已失效，請重新登入。")
        if action == "enable" and not row["pending"]:
            raise HTTPException(400, "設定已逾時，請重新綁定。")
        if row["locked"]:
            raise HTTPException(429, "嘗試次數過多，請在五分鐘後重試。")
        if action != "login" and not matches(password, account["password_hash"]):
            raise HTTPException(400, "目前密碼不正確。")
        step = _step(row, code)
        recovery = row["enabled"] and secrets.compare_digest(token_hash(code), row["recovery_hash"] or "")
        if step is not None or recovery:
            if action == "disable":
                db.execute("DELETE FROM user_totp WHERE user_id=%s", (user_id,))
            else:
                backup = secrets.token_hex(12) if action == "enable" or recovery else None
                db.execute(
                    """UPDATE user_totp SET enabled=true, last_step=coalesce(%s,last_step),
                       recovery_hash=coalesce(%s,recovery_hash), challenge_hash=NULL,
                       challenge_until=NULL, failures=0, locked_until=NULL WHERE user_id=%s""",
                    (step, token_hash(backup) if backup else None, user_id),
                )
                if action == "login":
                    result = issue(db, user_id)
                    if backup:
                        result["recovery_code"] = backup
                    return result
            db.execute("DELETE FROM auth_sessions WHERE user_id=%s", (user_id,))
            return {"recovery_code": backup} if action == "enable" else {}
        # Commit the failure counter before reporting an error to FastAPI.
        db.execute(
            """UPDATE user_totp SET failures=(failures+1) %% 5,
               locked_until=CASE WHEN failures>=4 THEN now()+interval '5 minutes' END
               WHERE user_id=%s""", (user_id,),
        )
    raise HTTPException(401, "驗證碼錯誤或已使用，請等候下一組驗證碼。")
