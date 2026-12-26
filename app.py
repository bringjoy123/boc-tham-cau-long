import os
import re
import sqlite3
import secrets
from datetime import datetime
from typing import List, Optional
from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
USE_POSTGRES = DATABASE_URL.startswith("postgres://") or DATABASE_URL.startswith("postgresql://")

if USE_POSTGRES:
    import psycopg2
    from psycopg2.extras import RealDictCursor

limiter = Limiter(key_func=get_remote_address)
app = FastAPI(title="Hệ Thống Điều Hành Giải Cầu Lông")
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "BTC_CAULONG_2026")
DB_PATH = "giaidau_v2.db"
MAX_NOI_DUNG = 5
MAX_DOI_HE_THONG = 128

class DBConnection:
    def __init__(self):
        if USE_POSTGRES:
            self.conn = psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)
        else:
            self.conn = sqlite3.connect(DB_PATH, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row

    def _fmt(self, query: str) -> str:
        return query.replace("?", "%s") if USE_POSTGRES else query

    def execute(self, query: str, params=()):
        cur = self.conn.cursor()
        cur.execute(self._fmt(query), params)
        return cur

    def fetchone(self, query: str, params=()):
        cur = self.execute(query, params)
        row = cur.fetchone()
        return dict(row) if row else None

    def fetchall(self, query: str, params=()):
        cur = self.execute(query, params)
        return [dict(r) for r in cur.fetchall()]

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()

def init_db():
    db = DBConnection()
    pk = "SERIAL PRIMARY KEY" if USE_POSTGRES else "INTEGER PRIMARY KEY AUTOINCREMENT"
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS v2_noi_dung (
            id {pk},
            ten_noi_dung TEXT NOT NULL UNIQUE,
            so_luong_toi_da INTEGER NOT NULL DEFAULT 16,
            che_do_so_do TEXT NOT NULL DEFAULT 'direct',
            da_cong_bo INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS v2_vdv (
            id {pk},
            noi_dung_id INTEGER NOT NULL REFERENCES v2_noi_dung(id) ON DELETE CASCADE,
            ten TEXT NOT NULL,
            mssv TEXT NOT NULL,
            vi_tri_chot INTEGER,
            thoi_gian_chot TEXT,
            UNIQUE(noi_dung_id, mssv),
            UNIQUE(noi_dung_id, vi_tri_chot)
        )
    """)
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS v2_tran_dau (
            id {pk},
            noi_dung_id INTEGER NOT NULL REFERENCES v2_noi_dung(id) ON DELETE CASCADE,
            round_idx INTEGER NOT NULL,
            match_idx INTEGER NOT NULL,
            tieu_de TEXT NOT NULL,
            ty_so TEXT DEFAULT '',
            nguoi_thang TEXT DEFAULT '',
            trang_thai TEXT DEFAULT 'cho_dau',
            san_dau TEXT DEFAULT '',
            UNIQUE(noi_dung_id, round_idx, match_idx)
        )
    """)
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS v2_audit_log (
            id {pk},
            thoi_gian TEXT NOT NULL,
            hanh_dong TEXT NOT NULL,
            chi_tiet TEXT NOT NULL,
            ip_addr TEXT DEFAULT ''
        )
    """)
    db.commit()
    # Tự động bổ sung cột san_dau nếu DB cũ trên Neon chưa có
    try:
        db.execute("ALTER TABLE v2_tran_dau ADD COLUMN san_dau TEXT DEFAULT ''")
        db.commit()
    except Exception:
        db.rollback()
    db.close()

init_db()

def chuan_hoa_ten(s: str) -> str:
    return re.sub
