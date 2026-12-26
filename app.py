import os
import re
import time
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
THOI_GIAN_BOC_THAM_GIAY = 15 * 60  # Giới hạn 15 phút (900 giây)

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
            da_cong_bo INTEGER NOT NULL DEFAULT 0,
            han_boc_tham BIGINT NOT NULL DEFAULT 0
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
    # Tự động bổ sung cột mới nếu DB cũ trên Neon chưa có
    for alter_sql in [
        "ALTER TABLE v2_tran_dau ADD COLUMN san_dau TEXT DEFAULT ''",
        "ALTER TABLE v2_noi_dung ADD COLUMN han_boc_tham BIGINT NOT NULL DEFAULT 0",
    ]:
        try:
            db.execute(alter_sql)
            db.commit()
        except Exception:
            db.rollback()
    db.close()

init_db()

def chuan_hoa_ten(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())

def chuan_hoa_mssv(s: str) -> str:
    return re.sub(r"\s+", "", s.strip().upper())

def bo_sung_thoi_gian(nd: dict) -> dict:
    now_ts = int(time.time())
    han = int(nd.get("han_boc_tham") or 0)
    if han == 0:
        nd["trang_thai_boc"] = "chua_mo"
        nd["giay_con_lai"] = 0
    elif han > now_ts:
        nd["trang_thai_boc"] = "dang_mo"
        nd["giay_con_lai"] = han - now_ts
    else:
        nd["trang_thai_boc"] = "het_gio"
        nd["giay_con_lai"] = 0
    return nd

def ghi_log(db: DBConnection, hanh_dong: str, chi_tiet: str, ip_addr: str = ""):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        "INSERT INTO v2_audit_log (thoi_gian, hanh_dong, chi_tiet, ip_addr) VALUES (?, ?, ?, ?)",
        (now, hanh_dong, chi_tiet, ip_addr)
    )

def kiem_tra_admin(x_admin_pass: Optional[str]):
    if not x_admin_pass or not secrets.compare_digest(x_admin_pass, ADMIN_PASSWORD):
        raise HTTPException(status_code=401, detail="Sai mật khẩu Ban Tổ Chức!")

# --- MODELS ---
class TaoNoiDungReq(BaseModel):
    ten_noi_dung: str
    so_luong_toi_da: Optional[int] = None
    che_do_so_do: str = "direct"
    danh_sach_vdv: List[str]

class BocThamReq(BaseModel):
    noi_dung_id: int
    ho_ten: str
    mssv: str

class CapNhatTranReq(BaseModel):
    noi_dung_id: int
    round_idx: int
    match_idx: int
    tieu_de: str
    ty_so: str = ""
    nguoi_thang: str = ""
    trang_thai: str = "cho_dau"
    san_dau: str = ""

# --- HEALTH CHECK ---
@app.get("/health")
def health_check():
    return {"status": "ok", "database": "postgresql" if USE_POSTGRES else "sqlite"}

# --- GIAO DIỆN ---
@app.get("/")
def trang_chu():
    return FileResponse("index.html")

@app.get("/admin")
def trang_quan_tri():
    return FileResponse("admin.html")

# --- API CÔNG KHAI ---
@app.get("/api/noi-dung")
def lay_danh_sach_noi_dung():
    db = DBConnection()
    rows = db.fetchall("SELECT id, ten_noi_dung, so_luong_toi_da, che_do_so_do, da_cong_bo, han_boc_tham FROM v2_noi_dung ORDER BY id ASC")
    db.close()
    return [bo_sung_thoi_gian(r) for r in rows]

@app.get("/api/so-do/{noi_dung_id}")
def lay_so_do(noi_dung_id: int):
    db = DBConnection()
    nd = db.fetchone("SELECT * FROM v2_noi_dung WHERE id = ?", (noi_dung_id,))
    if not nd:
        db.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy nội dung thi đấu")

    vdvs = db.fetchall(
        "SELECT ten, mssv, vi_tri_chot FROM v2_vdv WHERE noi_dung_id = ? AND vi_tri_chot IS NOT NULL",
        (noi_dung_id,)
    )
    tong_vdv = db.fetchone("SELECT COUNT(*) as cnt FROM v2_vdv WHERE noi_dung_id = ?", (noi_dung_id,))["cnt"]
    matches = db.fetchall(
        "SELECT round_idx, match_idx, tieu_de, ty_so, nguoi_thang, trang_thai, san_dau FROM v2_tran_dau WHERE noi_dung_id = ?",
        (noi_dung_id,)
    )
    db.close()

    vi_tri_map = {}
    for v in vdvs:
        if nd["da_cong_bo"] == 1:
            vi_tri_map[str(v["vi_tri_chot"])] = v["ten"]
        else:
            vi_tri_map[str(v["vi_tri_chot"])] = "🔒 ĐÃ NIÊM PHONG"

    ket_qua_map = {f"{m['round_idx']}_{m['match_idx']}": m for m in matches}
    return {
        "noi_dung": bo_sung_thoi_gian(nd),
        "tong_vdv": tong_vdv,
        "da_boc": len(vdvs),
        "so_do": vi_tri_map,
        "ket_qua": ket_qua_map
    }

@app.post("/api/vdv/boc-tham-tu-dong")
@limiter.limit("6/minute")
def boc_tham_tu_dong(request: Request, data: BocThamReq):
    ip_addr = get_remote_address(request)
    mssv_in = chuan_hoa_mssv(data.mssv)
    ten_in = chuan_hoa_ten(data.ho_ten)

    if not mssv_in or not ten_in:
        raise HTTPException(status_code=400, detail="Vui lòng nhập đầy đủ Họ và tên và MSSV!")

    db = DBConnection()
    nd = db.fetchone("SELECT * FROM v2_noi_dung WHERE id = ?", (data.noi_dung_id,))
    if not nd:
        db.close()
        raise HTTPException(status_code=404, detail="Nội dung thi đấu không tồn tại!")

    vdv = db.fetchone(
        "SELECT * FROM v2_vdv WHERE noi_dung_id = ? AND mssv = ?",
        (data.noi_dung_id, mssv_in)
    )
    if not vdv or chuan_hoa_ten(vdv["ten"]) != ten_in:
        ghi_log(db, "CẢNH BÁO ĐĂNG NHẬP SAI", f"Thử sai MSSV={mssv_in}, Tên={data.ho_ten} ở [{nd['ten_noi_dung']}]", ip_addr)
        db.commit()
        db.close()
        raise HTTPException(status_code=401, detail="Họ và tên hoặc MSSV không khớp với danh sách đăng ký!")

    if vdv["vi_tri_chot"] is not None:
        db.close()
        if nd["da_cong_bo"] == 1:
            return {
                "thong_bao": f"Bạn đã bốc thăm trước đó! Vị trí của bạn là số {vdv['vi_tri_chot']}.",
                "da_boc_truoc_do": True,
                "vi_tri": vdv["vi_tri_chot"]
            }
        return {
            "thong_bao": "Bạn đã hoàn tất bốc thăm trước đó! Kết quả đang được niêm phong, chờ BTC công bố.",
            "da_boc_truoc_do": True
        }

    # Kiểm tra giới hạn thời gian 15 phút trên máy chủ
    han = int(nd.get("han_boc_tham") or 0)
    now_ts = int(time.time())
    if han == 0:
        db.close()
        raise HTTPException(status_code=403, detail="Ban Tổ Chức chưa mở cổng bốc thăm cho nội dung này!")
    if now_ts > han:
        db.close()
        raise HTTPException(status_code=403, detail="Đã hết thời gian bốc thăm (15 phút)! Vui lòng liên hệ Ban Tổ Chức.")

    for _ in range(5):
        da_chot_rows = db.fetchall(
            "SELECT vi_tri_chot FROM v2_vdv WHERE noi_dung_id = ? AND vi_tri_chot IS NOT NULL",
            (nd["id"],)
        )
        da_chot = {r["vi_tri_chot"] for r in da_chot_rows}
        con_trong = [i for i in range(1, nd["so_luong_toi_da"] + 1) if i not in da_chot]

        if not con_trong:
            db.close()
            raise HTTPException(status_code=400, detail="Nội dung này đã kín toàn bộ vị trí!")

        vi_tri_ngau_nhien = con_trong[secrets.randbelow(len(con_trong))]
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            db.execute(
                "UPDATE v2_vdv SET vi_tri_chot = ?, thoi_gian_chot = ? WHERE id = ? AND vi_tri_chot IS NULL",
                (vi_tri_ngau_nhien, now_str, vdv["id"])
            )
            ghi_log(db, "BỐC THĂM TỰ ĐỘNG", f"[{nd['ten_noi_dung']}] {vdv['ten']} ({vdv['mssv']}) -> Vị trí #{vi_tri_ngau_nhien}", ip_addr)
            db.commit()
            db.close()
            msg = (
                f"Bốc thăm thành công! Vị trí của [{vdv['ten']}] là số {vi_tri_ngau_nhien}."
                if nd["da_cong_bo"] == 1
                else f"Bốc thăm thành công cho [{vdv['ten']}]! Vị trí đã được khóa và niêm phong an toàn."
            )
            return {"thong_bao": msg, "da_boc_truoc_do": False}
        except Exception:
            db.rollback()
            continue

    db.close()
    raise HTTPException(status_code=500, detail="Hệ thống đang bận, vui lòng bấm lại sau 2 giây!")

# --- API QUẢN TRỊ ADMIN ---
@app.get("/api/admin/tong-quan")
@limiter.limit("60/minute")
def admin_tong_quan(request: Request, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    db = DBConnection()
    nds = db.fetchall("SELECT * FROM v2_noi_dung ORDER BY id ASC")
    vdvs = db.fetchall("""
        SELECT v.*, n.ten_noi_dung 
        FROM v2_vdv v 
        JOIN v2_noi_dung n ON v.noi_dung_id = n.id 
        ORDER BY n.id ASC, v.id ASC
    """)
    matches = db.fetchall("SELECT * FROM v2_tran_dau")
    logs = db.fetchall("SELECT * FROM v2_audit_log ORDER BY
