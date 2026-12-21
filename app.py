import os
import sqlite3
import secrets
from datetime import datetime, timedelta
from typing import List, Optional
from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

limiter = Limiter(key_func=get_remote_address)
app = FastAPI(title="Hệ Thống Bốc Thăm & Điều Hành Giải Cầu Lông")
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "BTC_CAULONG_2026")
DB_PATH = "giaidau.db"
MAX_NOI_DUNG = 5
MAX_DOI_HE_THONG = 128

def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS noi_dung (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ten_noi_dung TEXT NOT NULL UNIQUE,
            so_luong_toi_da INTEGER NOT NULL DEFAULT 16,
            so_bang INTEGER NOT NULL DEFAULT 1,
            da_cong_bo INTEGER NOT NULL DEFAULT 0
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS van_dong_vien (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            noi_dung_id INTEGER NOT NULL,
            ten TEXT NOT NULL,
            ma_key TEXT NOT NULL UNIQUE,
            vi_tri_chot INTEGER,
            thoi_gian_chot TEXT,
            goi_y_hien_tai TEXT,
            han_chot_goi_y TEXT,
            FOREIGN KEY (noi_dung_id) REFERENCES noi_dung(id) ON DELETE CASCADE
        )
    """)
    # Bảng mới: Lưu kết quả từng trận đấu (Trận 1, Trận 2...)
    c.execute("""
        CREATE TABLE IF NOT EXISTS ket_qua_tran (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            noi_dung_id INTEGER NOT NULL,
            match_key TEXT NOT NULL,
            tieu_de TEXT NOT NULL,
            ty_so TEXT DEFAULT '',
            nguoi_thang TEXT DEFAULT '',
            trang_thai TEXT DEFAULT 'cho_dau',
            UNIQUE(noi_dung_id, match_key),
            FOREIGN KEY (noi_dung_id) REFERENCES noi_dung(id) ON DELETE CASCADE
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thoi_gian TEXT NOT NULL,
            hanh_dong TEXT NOT NULL,
            chi_tiet TEXT NOT NULL
        )
    """)
    # Nâng cấp DB cũ nếu chưa có cột so_bang
    try:
        c.execute("ALTER TABLE noi_dung ADD COLUMN so_bang INTEGER NOT NULL DEFAULT 1")
    except sqlite3.OperationalError:
        pass
    conn.commit()
    conn.close()

init_db()

def ghi_log(conn, hanh_dong: str, chi_tiet: str):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO audit_log (thoi_gian, hanh_dong, chi_tiet) VALUES (?, ?, ?)",
        (now, hanh_dong, chi_tiet)
    )

def kiem_tra_admin(x_admin_pass: Optional[str]):
    if x_admin_pass != ADMIN_PASSWORD:
        raise HTTPException(status_code=401, detail="Sai mật khẩu Ban Tổ Chức!")

# --- MODELS ---
class TaoNoiDungReq(BaseModel):
    ten_noi_dung: str
    so_luong_toi_da: Optional[int] = None
    so_bang: int = 1
    danh_sach_vdv: List[str]

class KeyReq(BaseModel):
    ma_key: str

class ChotViTriReq(BaseModel):
    ma_key: str
    vi_tri_chon: int

class CapNhatTranReq(BaseModel):
    noi_dung_id: int
    match_key: str
    tieu_de: str
    ty_so: str = ""
    nguoi_thang: str = ""
    trang_thai: str = "cho_dau"  # cho_dau | dang_dau | ket_thuc

# --- ROUTES GIAO DIỆN ---
@app.get("/")
def trang_chu():
    return FileResponse("index.html")

@app.get("/admin")
def trang_quan_tri():
    return FileResponse("admin.html")

# --- API CÔNG KHAI CHO VĐV & KHÁN GIẢ ---
@app.get("/api/noi-dung")
def lay_danh_sach_noi_dung():
    conn = get_db()
    rows = conn.execute("SELECT id, ten_noi_dung, so_luong_toi_da, so_bang, da_cong_bo FROM noi_dung ORDER BY id ASC").fetchall()
    conn.close()
    return [dict(r) for r in rows]

@app.get("/api/so-do/{noi_dung_id}")
def lay_so_do(noi_dung_id: int):
    conn = get_db()
    nd = conn.execute("SELECT * FROM noi_dung WHERE id = ?", (noi_dung_id,)).fetchone()
    if not nd:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy nội dung thi đấu")

    vdvs = conn.execute(
        "SELECT ten, vi_tri_chot FROM van_dong_vien WHERE noi_dung_id = ? AND vi_tri_chot IS NOT NULL",
        (noi_dung_id,)
    ).fetchall()
    tong_vdv = conn.execute(
        "SELECT COUNT(*) as cnt FROM van_dong_vien WHERE noi_dung_id = ?",
        (noi_dung_id,)
    ).fetchone()["cnt"]
    matches = conn.execute(
        "SELECT match_key, tieu_de, ty_so, nguoi_thang, trang_thai FROM ket_qua_tran WHERE noi_dung_id = ?",
        (noi_dung_id,)
    ).fetchall()
    conn.close()

    vi_tri_map = {}
    for v in vdvs:
        if nd["da_cong_bo"] == 1:
            vi_tri_map[v["vi_tri_chot"]] = v["ten"]
        else:
            vi_tri_map[v["vi_tri_chot"]] = "🔒 ĐÃ NIÊM PHONG"

    ket_qua_map = {m["match_key"]: dict(m) for m in matches}

    return {
        "noi_dung": dict(nd),
        "tong_vdv": tong_vdv,
        "da_boc": len(vdvs),
        "so_do": vi_tri_map,
        "ket_qua": ket_qua_map
    }

@app.post("/api/vdv/lay-goi-y")
@limiter.limit("15/minute")
def lay_goi_y_boc_tham(request: Request, data: KeyReq):
    ma_key = data.ma_key.strip().upper()
    conn = get_db()
    vdv = conn.execute("SELECT * FROM van_dong_vien WHERE ma_key = ?", (ma_key,)).fetchone()
    if not vdv:
        conn.close()
        raise HTTPException(status_code=404, detail="Mã Key không hợp lệ hoặc không tồn tại!")

    nd = conn.execute("SELECT * FROM noi_dung WHERE id = ?", (vdv["noi_dung_id"],)).fetchone()
    if vdv["vi_tri_chot"] is not None:
        conn.close()
        raise HTTPException(
            status_code=400,
            detail=f"Bạn đã hoàn tất bốc thăm ở nội dung [{nd['ten_noi_dung']}]. Chờ BTC công bố kết quả!"
        )

    now = datetime.now()
    if vdv["goi_y_hien_tai"] and vdv["han_chot_goi_y"]:
        han_chot = datetime.strptime(vdv["han_chot_goi_y"], "%Y-%m-%d %H:%M:%S")
        if now < han_chot:
            cac_so = [int(x) for x in vdv["goi_y_hien_tai"].split(",")]
            giay_con_lai = int((han_chot - now).total_seconds())
            conn.close()
            return {
                "ten_vdv": vdv["ten"],
                "ten_noi_dung": nd["ten_noi_dung"],
                "noi_dung_id": nd["id"],
                "cac_lua_chon": cac_so,
                "giay_con_lai": giay_con_lai
            }

    da_chot_rows = conn.execute(
        "SELECT vi_tri_chot FROM van_dong_vien WHERE noi_dung_id = ? AND vi_tri_chot IS NOT NULL",
        (nd["id"],)
    ).fetchall()
    da_chot = {r["vi_tri_chot"] for r in da_chot_rows}
    con_trong = [i for i in range(1, nd["so_luong_toi_da"] + 1) if i not in da_chot]

    if not con_trong:
        conn.close()
        raise HTTPException(status_code=400, detail="Nội dung này đã kín toàn bộ vị trí!")

    so_luong_lay = min(3, len(con_trong))
    pool = con_trong.copy()
    lua_chon = []
    for _ in range(so_luong_lay):
        idx = secrets.randbelow(len(pool))
        lua_chon.append(pool.pop(idx))
    lua_chon.sort()

    han_chot_moi = now + timedelta(seconds=20)
    conn.execute(
        "UPDATE van_dong_vien SET goi_y_hien_tai = ?, han_chot_goi_y = ? WHERE id = ?",
        (",".join(map(str, lua_chon)), han_chot_moi.strftime("%Y-%m-%d %H:%M:%S"), vdv["id"])
    )
    ghi_log(conn, "MỞ PHIÊN BỐC THĂM", f"[{nd['ten_noi_dung']}] {vdv['ten']} nhận 3 lựa chọn: {lua_chon}")
    conn.commit()
    conn.close()

    return {
        "ten_vdv": vdv["ten"],
        "ten_noi_dung": nd["ten_noi_dung"],
        "noi_dung_id": nd["id"],
        "cac_lua_chon": lua_chon,
        "giay_con_lai": 20
    }

@app.post("/api/vdv/chot-vi-tri")
@limiter.limit("20/minute")
def chot_vi_tri(request: Request, data: ChotViTriReq):
    ma_key = data.ma_key.strip().upper()
    conn = get_db()
    vdv = conn.execute("SELECT * FROM van_dong_vien WHERE ma_key = ?", (ma_key,)).fetchone()
    if not vdv:
        conn.close()
        raise HTTPException(status_code=404, detail="Mã Key không hợp lệ!")

    nd = conn.execute("SELECT * FROM noi_dung WHERE id = ?", (vdv["noi_dung_id"],)).fetchone()
    if vdv["vi_tri_chot"] is not None:
        conn.close()
        return {"thong_bao": "Vị trí của bạn đã được ghi nhận trước đó!", "noi_dung_id": nd["id"]}

    if not vdv["goi_y_hien_tai"]:
        conn.close()
        raise HTTPException(status_code=400, detail="Bạn chưa bấm lấy số bốc thăm!")

    cac_so = [int(x) for x in vdv["goi_y_hien_tai"].split(",")]
    if data.vi_tri_chon not in cac_so:
        conn.close()
        raise HTTPException(status_code=400, detail="Vị trí chọn không nằm trong 3 số được cấp!")

    trung = conn.execute(
        "SELECT id FROM van_dong_vien WHERE noi_dung_id = ? AND vi_tri_chot = ?",
        (nd["id"], data.vi_tri_chon)
    ).fetchone()

    vi_tri_cuoi = data.vi_tri_chon
    if trung:
        da_chot_rows = conn.execute(
            "SELECT vi_tri_chot FROM van_dong_vien WHERE noi_dung_id = ? AND vi_tri_chot IS NOT NULL",
            (nd["id"],)
        ).fetchall()
        da_chot = {r["vi_tri_chot"] for r in da_chot_rows}
        con_trong = [i for i in range(1, nd["so_luong_toi_da"] + 1) if i not in da_chot]
        if not con_trong:
            conn.close()
            raise HTTPException(status_code=400, detail="Rất tiếc, tất cả vị trí đã kín!")
        vi_tri_cuoi = con_trong[secrets.randbelow(len(con_trong))]

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "UPDATE van_dong_vien SET vi_tri_chot = ?, thoi_gian_chot = ?, goi_y_hien_tai = NULL WHERE id = ?",
        (vi_tri_cuoi, now_str, vdv["id"])
    )
    ghi_log(conn, "CHỐT VỊ TRÍ (NIÊM PHONG)", f"[{nd['ten_noi_dung']}] {vdv['ten']} đã chốt vị trí số {vi_tri_cuoi}")
    conn.commit()
    conn.close()

    return {
        "thong_bao": "Đã khóa và niêm phong vị trí thành công!",
        "noi_dung_id": nd["id"]
    }

# --- API QUẢN TRỊ ADMIN ---
@app.get("/api/admin/tong-quan")
def admin_tong_quan(x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    conn = get_db()
    nds = conn.execute("SELECT * FROM noi_dung ORDER BY id ASC").fetchall()
    vdvs = conn.execute("""
        SELECT v.*, n.ten_noi_dung 
        FROM van_dong_vien v 
        JOIN noi_dung n ON v.noi_dung_id = n.id 
        ORDER BY n.id ASC, v.id ASC
    """).fetchall()
    matches = conn.execute("SELECT * FROM ket_qua_tran").fetchall()
    logs = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 50").fetchall()
    conn.close()
    return {
        "noi_dung": [dict(r) for r in nds],
        "van_dong_vien": [dict(r) for r in vdvs],
        "ket_qua_tran": [dict(r) for r in matches],
        "logs": [dict(r) for r in logs]
    }

@app.post("/api/admin/tao-noi-dung")
def admin_tao_noi_dung(data: TaoNoiDungReq, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    ten_nd = data.ten_noi_dung.strip()
    if not ten_nd:
        raise HTTPException(status_code=400, detail="Tên nội dung không được để trống!")

    ds_sach = [x.strip() for x in data.danh_sach_vdv if x.strip()]
    if len(ds_sach) < 2:
        raise HTTPException(status_code=400, detail="Cần ít nhất 2 VĐV/Đội để tạo nội dung thi đấu!")

    so_luong = data.so_luong_toi_da if (data.so_luong_toi_da and data.so_luong_toi_da > 0) else len(ds_sach)
    so_bang = data.so_bang if data.so_bang in (1, 2, 4) else 1

    if so_luong < 2 or so_luong > MAX_DOI_HE_THONG:
        raise HTTPException(status_code=400, detail=f"Số lượng vị trí phải từ 2 đến {MAX_DOI_HE_THONG}!")
    if len(ds_sach) > so_luong:
        raise HTTPException(
            status_code=400,
            detail=f"Bạn nhập {len(ds_sach)} đội, vượt quá số lượng tối đa {so_luong} vị trí đã đặt!"
        )

    conn = get_db()
    so_nd_hien_tai = conn.execute("SELECT COUNT(*) as cnt FROM noi_dung").fetchone()["cnt"]
    if so_nd_hien_tai >= MAX_NOI_DUNG:
        conn.close()
        raise HTTPException(status_code=400, detail=f"Hệ thống chỉ cho phép tối đa {MAX_NOI_DUNG} nội dung cùng lúc!")

    try:
        cur = conn.execute(
            "INSERT INTO noi_dung (ten_noi_dung, so_luong_toi_da, so_bang, da_cong_bo) VALUES (?, ?, ?, 0)",
            (ten_nd, so_luong, so_bang)
        )
        nd_id = cur.lastrowid
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=400, detail="Tên nội dung này đã tồn tại!")

    for ten_vdv in ds_sach:
        while True:
            ma_key = "CL-" + secrets.token_hex(3).upper()
            ton_tai = conn.execute("SELECT id FROM van_dong_vien WHERE ma_key = ?", (ma_key,)).fetchone()
            if not ton_tai:
                break
        conn.execute(
            "INSERT INTO van_dong_vien (noi_dung_id, ten, ma_key) VALUES (?, ?, ?)",
            (nd_id, ten_vdv, ma_key)
        )

    ghi_log(conn, "TẠO NỘI DUNG MỚI", f"Tạo [{ten_nd}] ({len(ds_sach)}/{so_luong} đội, {so_bang} bảng)")
    conn.commit()
    conn.close()
    return {"thong_bao": f"Đã tạo thành công [{ten_nd}] ({len(ds_sach)}/{so_luong} đội, chia {so_bang} bảng)!"}

@app.post("/api/admin/cap-nhat-tran")
def admin_cap_nhat_tran(data: CapNhatTranReq, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    conn = get_db()
    conn.execute("""
        INSERT INTO ket_qua_tran (noi_dung_id, match_key, tieu_de, ty_so, nguoi_thang, trang_thai)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(noi_dung_id, match_key) DO UPDATE SET
            tieu_de = excluded.tieu_de,
            ty_so = excluded.ty_so,
            nguoi_thang = excluded.nguoi_thang,
            trang_thai = excluded.trang_thai
    """, (data.noi_dung_id, data.match_key, data.tieu_de, data.ty_so, data.nguoi_thang, data.trang_thai))
    ghi_log(conn, "CẬP NHẬT TRẬN ĐẤU", f"{data.tieu_de} | Tỷ số: {data.ty_so or '-'} | Thắng: {data.nguoi_thang or '-'}")
    conn.commit()
    conn.close()
    return {"thong_bao": f"Đã cập nhật kết quả {data.tieu_de}!"}

@app.post("/api/admin/cong-bo/{noi_dung_id}")
def admin_cong_bo(noi_dung_id: int, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    conn = get_db()
    nd = conn.execute("SELECT * FROM noi_dung WHERE id = ?", (noi_dung_id,)).fetchone()
    if not nd:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy nội dung!")

    trang_thai_moi = 0 if nd["da_cong_bo"] == 1 else 1
    conn.execute("UPDATE noi_dung SET da_cong_bo = ? WHERE id = ?", (trang_thai_moi, noi_dung_id))
    hanh_dong = "MỞ NIÊM PHONG CÔNG BỐ" if trang_thai_moi == 1 else "KHÓA LẠI NIÊM PHONG"
    ghi_log(conn, hanh_dong, f"Nội dung [{nd['ten_noi_dung']}]")
    conn.commit()
    conn.close()
    return {"thong_bao": f"Đã {hanh_dong.lower()} cho nội dung [{nd['ten_noi_dung']}]!"}

@app.delete("/api/admin/xoa-noi-dung/{noi_dung_id}")
def admin_xoa_noi_dung(noi_dung_id: int, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    conn = get_db()
    nd = conn.execute("SELECT * FROM noi_dung WHERE id = ?", (noi_dung_id,)).fetchone()
    if not nd:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy nội dung!")

    conn.execute("DELETE FROM ket_qua_tran WHERE noi_dung_id = ?", (noi_dung_id,))
    conn.execute("DELETE FROM van_dong_vien WHERE noi_dung_id = ?", (noi_dung_id,))
    conn.execute("DELETE FROM noi_dung WHERE id = ?", (noi_dung_id,))
    ghi_log(conn, "XÓA NỘI DUNG", f"Đã xóa toàn bộ nội dung [{nd['ten_noi_dung']}]")
    conn.commit()
    conn.close()
    return {"thong_bao": f"Đã xóa nội dung [{nd['ten_noi_dung']}]!"}
