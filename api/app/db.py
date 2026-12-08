import os
from contextlib import contextmanager
from pathlib import Path

from dotenv import load_dotenv
from psycopg.rows import dict_row
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

_engines = {}


def _normalize_sqlalchemy_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def get_engine():
    raw_url = os.environ["DATABASE_URL"]
    url = _normalize_sqlalchemy_url(raw_url)
    eng = _engines.get(url)
    if eng is None:
        connect_args = {"connect_timeout": 10}
        if "-pooler" in raw_url or "neon.tech" in raw_url:
            connect_args["prepare_threshold"] = None
        eng = create_engine(
            url,
            pool_size=5,
            max_overflow=5,
            pool_pre_ping=True,
            pool_recycle=300,
            connect_args=connect_args,
        )
        _engines[url] = eng
    return eng


@contextmanager
def connect():
    conn_fairy = get_engine().raw_connection()
    dbapi_conn = conn_fairy.dbapi_connection
    original_row_factory = dbapi_conn.row_factory
    dbapi_conn.row_factory = dict_row
    try:
        with dbapi_conn.transaction():
            yield dbapi_conn
    finally:
        dbapi_conn.row_factory = original_row_factory
        conn_fairy.close()
