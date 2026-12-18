"""Signed access tokens backed by revocable, hashed sessions."""
import os
import secrets
import time

import jwt
from fastapi import HTTPException

from .security import token_hash

ISSUER = "ncnu-spaces"
AUDIENCE = "spaces-api"


def signing_key():
    key = os.getenv("JWT_SECRET", "")
    if len(key.encode()) < 32:
        raise HTTPException(503, "登入服務尚未設定簽章金鑰。")
    return key


def issue(db, user_id):
    now = int(time.time())
    claims = dict(iss=ISSUER, aud=AUDIENCE, sub=str(user_id), iat=now,
                  exp=now + 28800, jti=secrets.token_urlsafe(24))
    token = jwt.encode(claims, signing_key(), algorithm="HS256")
    db.execute("DELETE FROM auth_sessions WHERE expires_at <= now()")
    db.execute(
        "INSERT INTO auth_sessions (token_hash,user_id,expires_at) VALUES (%s,%s,to_timestamp(%s))",
        (token_hash(token), user_id, claims["exp"]),
    )
    return {"access_token": token, "token_type": "bearer"}


def subject(token):
    try:
        claims = jwt.decode(token, signing_key(), algorithms=["HS256"],
                            issuer=ISSUER, audience=AUDIENCE,
                            options={"require": ["sub", "iat", "exp", "jti"]})
        return int(claims["sub"])
    except (jwt.InvalidTokenError, ValueError, TypeError):
        return None
