import os
from contextlib import contextmanager
from pathlib import Path

from dotenv import load_dotenv
from psycopg.rows import dict_row
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

_engines = {}


def get_engine():
    url = os.environ["DATABASE_URL"]
    eng = _engines.get(url)
    if eng is None:
        eng = create_engine(
            url,
            pool_size=10,
            max_overflow=5,
            pool_pre_ping=True,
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
