import os
import re
import time
import sqlite3
import secrets
import unicodedata
from datetime import datetime
from typing import List, Optional, Dict, Any

from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from slowapi import Limiter
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)
USE_POSTGRES = DATABASE_URL.startswith("postgresql://")

if USE_POSTGRES:
    import psycopg2
    from psycopg2.extras import RealDictCursor


def get_client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    return get_remote_address(request) or "unknown"


limiter = Limiter(key_func=get_client_ip)
app = FastAPI(title="Hệ Thống Điều Hành Giải Cầu Lông")
app.state.limiter = limiter


@app.exception_handler(RateLimitExceeded)
async def custom_rate_limit_handler(request: Request, exc: RateLimitExceeded):
    return JSONResponse(
        status_code=429,
        content={"detail": "Bạn thao tác quá nhanh! Vui lòng chờ vài giây rồi thử lại."},
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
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
DB_PATH = os.path.join(BASE_DIR, "giaidau_v2.db")
MAX_NOI_DUNG = 5
MAX_DOI_HE_THONG = 128
THOI_GIAN_BOC_THAM_GIAY = 15 * 60


class DBConnection:
    def __init__(self):
        if USE_POSTGRES:
            self.conn = psycopg2.connect(
                DATABASE_URL,
                cursor_factory=RealDictCursor,
                connect_timeout=10,
            )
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
        try:
            self.conn.close()
        except Exception:
            pass


def init_db():
    db = DBConnection()
    try:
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

        # Tự động bổ sung cột mới nếu database cũ trên Neon chưa có
        for alter_sql in [
            "ALTER TABLE v2_tran_dau ADD COLUMN san_dau TEXT DEFAULT ''",
            "ALTER TABLE v2_noi_dung ADD COLUMN han_boc_tham BIGINT NOT NULL DEFAULT 0",
        ]:
            try:
                db.execute(alter_sql)
                db.commit()
            except Exception:
                db.rollback()
    finally:
        db.close()


init_db()


def chuan_hoa_ten(s: str) -> str:
    s = unicodedata.normalize("NFC", s or "")
    return re.sub(r"\s+", " ", s.strip().lower())


def chuan_hoa_ten_hien_thi(s: str) -> str:
    s = unicodedata.normalize("NFC", s or "")
    return re.sub(r"\s+", " ", s.strip())


def chuan_hoa_mssv(s: str) -> str:
    return re.sub(r"\s+", "", (s or "").strip().upper())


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
        (now, hanh_dong, chi_tiet[:1800], ip_addr),
    )


def kiem_tra_admin(x_admin_pass: Optional[str]):
    if not x_admin_pass or not secrets.compare_digest(x_admin_pass, ADMIN_PASSWORD):
        raise HTTPException(status_code=401, detail="Sai mật khẩu Ban Tổ Chức!")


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


class SlotItem(BaseModel):
    vdv_id: int
    vi_tri_chot: Optional[int] = None


class SuaSoDoReq(BaseModel):
    noi_dung_id: int
    slots: List[SlotItem]


class ThemVdvReq(BaseModel):
    noi_dung_id: int
    ho_ten: str
    mssv: str
    vi_tri_chot: Optional[int] = None


class SuaVdvReq(BaseModel):
    ho_ten: str
    mssv: str


class KhoiPhucReq(BaseModel):
    noi_dung: List[Dict[str, Any]]
    van_dong_vien: List[Dict[str, Any]] = []
    ket_qua_tran: List[Dict[str, Any]] = []


# Hỗ trợ cả GET và HEAD để UptimeRobot không báo lỗi 404/405
@app.api_route("/health", methods=["GET", "HEAD"])
def health_check(request: Request):
    if request.method == "HEAD":
        return Response(status_code=200)
    return {"status": "ok", "database": "postgresql" if USE_POSTGRES else "sqlite"}


@app.api_route("/", methods=["GET", "HEAD"])
def trang_chu(request: Request):
    if request.method == "HEAD":
        return Response(status_code=200)
    return FileResponse(os.path.join(BASE_DIR, "index.html"))


@app.get("/admin")
def trang_quan_tri():
    return FileResponse(os.path.join(BASE_DIR, "admin.html"))


@app.get("/api/noi-dung")
def lay_danh_sach_noi_dung():
    db = DBConnection()
    try:
        rows = db.fetchall(
            "SELECT id, ten_noi_dung, so_luong_toi_da, che_do_so_do, da_cong_bo, han_boc_tham "
            "FROM v2_noi_dung ORDER BY id ASC"
        )
        return [bo_sung_thoi_gian(r) for r in rows]
    finally:
        db.close()


@app.get("/api/so-do/{noi_dung_id}")
def lay_so_do(noi_dung_id: int):
    db = DBConnection()
    try:
        nd = db.fetchone("SELECT * FROM v2_noi_dung WHERE id = ?", (noi_dung_id,))
        if not nd:
            raise HTTPException(status_code=404, detail="Không tìm thấy nội dung thi đấu")

        vdvs = db.fetchall(
            "SELECT ten, mssv, vi_tri_chot FROM v2_vdv WHERE noi_dung_id = ? AND vi_tri_chot IS NOT NULL",
            (noi_dung_id,),
        )
        tong_row = db.fetchone("SELECT COUNT(*) as cnt FROM v2_vdv WHERE noi_dung_id = ?", (noi_dung_id,))
        tong_vdv = tong_row["cnt"] if tong_row else 0
        matches = db.fetchall(
            "SELECT round_idx, match_idx, tieu_de, ty_so, nguoi_thang, trang_thai, san_dau "
            "FROM v2_tran_dau WHERE noi_dung_id = ?",
            (noi_dung_id,),
        )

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
            "ket_qua": ket_qua_map,
        }
    finally:
        db.close()


@app.post("/api/vdv/boc-tham-tu-dong")
@limiter.limit("20/minute")
def boc_tham_tu_dong(request: Request, data: BocThamReq):
    ip_addr = get_client_ip(request)
    mssv_in = chuan_hoa_mssv(data.mssv)
    ten_in = chuan_hoa_ten(data.ho_ten)

    if not mssv_in or not ten_in:
        raise HTTPException(status_code=400, detail="Vui lòng nhập đầy đủ Họ và tên và MSSV!")

    db = DBConnection()
    try:
        nd = db.fetchone("SELECT * FROM v2_noi_dung WHERE id = ?", (data.noi_dung_id,))
        if not nd:
            raise HTTPException(status_code=404, detail="Nội dung thi đấu không tồn tại!")

        vdv = db.fetchone(
            "SELECT * FROM v2_vdv WHERE noi_dung_id = ? AND mssv = ?",
            (data.noi_dung_id, mssv_in),
        )
        if not vdv or chuan_hoa_ten(vdv["ten"]) != ten_in:
            ghi_log(
                db,
                "CẢNH BÁO ĐĂNG NHẬP SAI",
                f"Thử sai MSSV={mssv_in}, Tên={data.ho_ten} ở [{nd['ten_noi_dung']}]",
                ip_addr,
            )
            db.commit()
            raise HTTPException(status_code=401, detail="Họ và tên hoặc MSSV không khớp với danh sách đăng ký!")

        # Luôn hiện số đã bốc cho chính VĐV (kể cả khi đang niêm phong hoặc đã hết 15 phút)
        if vdv["vi_tri_chot"] is not None:
            return {
                "thong_bao": f"Bạn đã có vị trí! Số thứ tự của [{vdv['ten']}] là #{vdv['vi_tri_chot']}.",
                "da_boc_truoc_do": True,
                "vi_tri": vdv["vi_tri_chot"],
                "ho_ten": vdv["ten"],
                "mssv": vdv["mssv"],
                "ten_noi_dung": nd["ten_noi_dung"],
                "thoi_gian_chot": vdv["thoi_gian_chot"] or "",
                "da_cong_bo": nd["da_cong_bo"] == 1,
            }

        han = int(nd.get("han_boc_tham") or 0)
        now_ts = int(time.time())
        if han == 0:
            raise HTTPException(status_code=403, detail="Ban Tổ Chức chưa mở cổng bốc thăm cho nội dung này!")
        if now_ts > han:
            raise HTTPException(
                status_code=403,
                detail="Đã hết thời gian bốc thăm (15 phút)! Vui lòng liên hệ Ban Tổ Chức.",
            )

        for _ in range(5):
            da_chot_rows = db.fetchall(
                "SELECT vi_tri_chot FROM v2_vdv WHERE noi_dung_id = ? AND vi_tri_chot IS NOT NULL",
                (nd["id"],),
            )
            da_chot = {r["vi_tri_chot"] for r in da_chot_rows}
            con_trong = [i for i in range(1, nd["so_luong_toi_da"] + 1) if i not in da_chot]

            if not con_trong:
                raise HTTPException(status_code=400, detail="Nội dung này đã kín toàn bộ vị trí!")

            vi_tri_ngau_nhien = con_trong[secrets.randbelow(len(con_trong))]
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            try:
                cur = db.execute(
                    "UPDATE v2_vdv SET vi_tri_chot = ?, thoi_gian_chot = ? "
                    "WHERE id = ? AND vi_tri_chot IS NULL",
                    (vi_tri_ngau_nhien, now_str, vdv["id"]),
                )
                if cur.rowcount == 0:
                    db.rollback()
                    vdv_lai = db.fetchone(
                        "SELECT vi_tri_chot, thoi_gian_chot FROM v2_vdv WHERE id = ?",
                        (vdv["id"],),
                    )
                    if vdv_lai and vdv_lai["vi_tri_chot"] is not None:
                        return {
                            "thong_bao": f"Bạn đã có vị trí! Số thứ tự của [{vdv['ten']}] là #{vdv_lai['vi_tri_chot']}.",
                            "da_boc_truoc_do": True,
                            "vi_tri": vdv_lai["vi_tri_chot"],
                            "ho_ten": vdv["ten"],
                            "mssv": vdv["mssv"],
                            "ten_noi_dung": nd["ten_noi_dung"],
                            "thoi_gian_chot": vdv_lai["thoi_gian_chot"] or "",
                            "da_cong_bo": nd["da_cong_bo"] == 1,
                        }
                    continue

                ghi_log(
                    db,
                    "BỐC THĂM TỰ ĐỘNG",
                    f"[{nd['ten_noi_dung']}] {vdv['ten']} ({vdv['mssv']}) -> Vị trí #{vi_tri_ngau_nhien}",
                    ip_addr,
                )
                db.commit()
                return {
                    "thong_bao": f"Bốc thăm thành công! Số thứ tự của [{vdv['ten']}] là #{vi_tri_ngau_nhien}.",
                    "da_boc_truoc_do": False,
                    "vi_tri": vi_tri_ngau_nhien,
                    "ho_ten": vdv["ten"],
                    "mssv": vdv["mssv"],
                    "ten_noi_dung": nd["ten_noi_dung"],
                    "thoi_gian_chot": now_str,
                    "da_cong_bo": nd["da_cong_bo"] == 1,
                }
            except Exception:
                db.rollback()
                continue

        raise HTTPException(status_code=500, detail="Hệ thống đang bận, vui lòng bấm lại sau 2 giây!")
    finally:
        db.close()


@app.get("/api/admin/tong-quan")
@limiter.limit("60/minute")
def admin_tong_quan(request: Request, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    db = DBConnection()
    try:
        nds = db.fetchall("SELECT * FROM v2_noi_dung ORDER BY id ASC")
        vdvs = db.fetchall(
            "SELECT v.*, n.ten_noi_dung "
            "FROM v2_vdv v "
            "JOIN v2_noi_dung n ON v.noi_dung_id = n.id "
            "ORDER BY n.id ASC, v.id ASC"
        )
        matches = db.fetchall("SELECT * FROM v2_tran_dau")
        logs = db.fetchall("SELECT * FROM v2_audit_log ORDER BY id DESC LIMIT 60")
        return {
            "noi_dung": [bo_sung_thoi_gian(r) for r in nds],
            "van_dong_vien": vdvs,
            "ket_qua_tran": matches,
            "logs": logs,
        }
    finally:
        db.close()


@app.post("/api/admin/tao-noi-dung")
def admin_tao_noi_dung(request: Request, data: TaoNoiDungReq, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    ten_nd = data.ten_noi_dung.strip()
    if not ten_nd:
        raise HTTPException(status_code=400, detail="Tên nội dung không được để trống!")

    che_do = data.che_do_so_do if data.che_do_so_do in ("direct", "group_8") else "direct"
    ds_hop_le = []
    mssv_seen = set()

    for idx, line in enumerate(data.danh_sach_vdv, start=1):
        raw = line.strip()
        if not raw:
            continue
        if "|" not in raw:
            raise HTTPException(
                status_code=400,
                detail=f"Dòng {idx} ('{raw}') sai định dạng! Vui lòng nhập theo mẫu: Họ và tên | MSSV",
            )
        parts = raw.split("|", 1)
        ten_vdv = chuan_hoa_ten_hien_thi(parts[0])
        mssv_vdv = chuan_hoa_mssv(parts[1])
        if not ten_vdv or not mssv_vdv:
            raise HTTPException(status_code=400, detail=f"Dòng {idx} bị thiếu Họ tên hoặc MSSV!")
        if mssv_vdv in mssv_seen:
            raise HTTPException(status_code=400, detail=f"MSSV '{mssv_vdv}' bị trùng lặp trong danh sách!")
        mssv_seen.add(mssv_vdv)
        ds_hop_le.append((ten_vdv, mssv_vdv))

    if len(ds_hop_le) < 2:
        raise HTTPException(status_code=400, detail="Cần ít nhất 2 VĐV/Đội để tạo nội dung thi đấu!")

    so_luong = data.so_luong_toi_da if (data.so_luong_toi_da and data.so_luong_toi_da > 0) else len(ds_hop_le)
    if so_luong < 2 or so_luong > MAX_DOI_HE_THONG:
        raise HTTPException(status_code=400, detail=f"Số lượng vị trí phải từ 2 đến {MAX_DOI_HE_THONG}!")
    if len(ds_hop_le) > so_luong:
        raise HTTPException(
            status_code=400,
            detail=f"Danh sách có {len(ds_hop_le)} đội, vượt quá giới hạn {so_luong} vị trí!",
        )

    db = DBConnection()
    try:
        so_nd = db.fetchone("SELECT COUNT(*) as cnt FROM v2_noi_dung")["cnt"]
        if so_nd >= MAX_NOI_DUNG:
            raise HTTPException(
                status_code=400,
                detail=f"Hệ thống chỉ cho phép tối đa {MAX_NOI_DUNG} nội dung cùng lúc!",
            )

        try:
            if USE_POSTGRES:
                nd_id = db.fetchone(
                    "INSERT INTO v2_noi_dung (ten_noi_dung, so_luong_toi_da, che_do_so_do, da_cong_bo, han_boc_tham) "
                    "VALUES (?, ?, ?, 0, 0) RETURNING id",
                    (ten_nd, so_luong, che_do),
                )["id"]
            else:
                cur = db.execute(
                    "INSERT INTO v2_noi_dung (ten_noi_dung, so_luong_toi_da, che_do_so_do, da_cong_bo, han_boc_tham) "
                    "VALUES (?, ?, ?, 0, 0)",
                    (ten_nd, so_luong, che_do),
                )
                nd_id = cur.lastrowid

            for ten_vdv, mssv_vdv in ds_hop_le:
                db.execute(
                    "INSERT INTO v2_vdv (noi_dung_id, ten, mssv) VALUES (?, ?, ?)",
                    (nd_id, ten_vdv, mssv_vdv),
                )
            ghi_log(
                db,
                "TẠO NỘI DUNG",
                f"Tạo [{ten_nd}] ({len(ds_hop_le)}/{so_luong} đội, chế độ: {che_do})",
                get_client_ip(request),
            )
            db.commit()
        except Exception as e:
            db.rollback()
            raise HTTPException(
                status_code=400,
                detail=f"Không thể tạo nội dung (có thể bị trùng tên): {str(e)}",
            )

        return {"thong_bao": f"Đã tạo [{ten_nd}] ({len(ds_hop_le)} đội). Bấm 'Mở bốc thăm 15p' khi sẵn sàng!"}
    finally:
        db.close()


@app.post("/api/admin/sua-so-do")
def admin_sua_so_do(request: Request, data: SuaSoDoReq, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    db = DBConnection()
    try:
        nd = db.fetchone("SELECT * FROM v2_noi_dung WHERE id = ?", (data.noi_dung_id,))
        if not nd:
            raise HTTPException(status_code=404, detail="Không tìm thấy nội dung thi đấu!")

        rows = db.fetchall(
            "SELECT id, ten, mssv, vi_tri_chot, thoi_gian_chot FROM v2_vdv WHERE noi_dung_id = ?",
            (data.noi_dung_id,),
        )
        existing = {r["id"]: r for r in rows}

        seen_vdv = set()
        seen_pos = set()
        new_pos_map: Dict[int, int] = {}

        for item in data.slots:
            if item.vdv_id not in existing:
                raise HTTPException(status_code=400, detail="Có VĐV không thuộc nội dung thi đấu này!")
            if item.vdv_id in seen_vdv:
                raise HTTPException(
                    status_code=400,
                    detail=f"VĐV [{existing[item.vdv_id]['ten']}] bị gán trùng vào nhiều vị trí!",
                )
            seen_vdv.add(item.vdv_id)

            if item.vi_tri_chot is not None:
                pos = int(item.vi_tri_chot)
                if pos < 1 or pos > nd["so_luong_toi_da"]:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Vị trí #{pos} nằm ngoài phạm vi 1 → {nd['so_luong_toi_da']}!",
                    )
                if pos in seen_pos:
                    raise HTTPException(status_code=400, detail=f"Vị trí #{pos} bị gán trùng cho 2 VĐV!")
                seen_pos.add(pos)
                new_pos_map[item.vdv_id] = pos

        changes = []
        for vdv_id, info in existing.items():
            old_p = info["vi_tri_chot"]
            new_p = new_pos_map.get(vdv_id)
            if old_p != new_p:
                old_lbl = f"#{old_p}" if old_p is not None else "Trống"
                new_lbl = f"#{new_p}" if new_p is not None else "Trống"
                changes.append(f"{info['ten']} ({old_lbl}→{new_lbl})")

        if not changes:
            return {"thong_bao": "Sơ đồ không có thay đổi nào mới."}

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            # Xóa tạm toàn bộ vị trí trong cùng 1 transaction để đổi chỗ không vướng UNIQUE
            db.execute("UPDATE v2_vdv SET vi_tri_chot = NULL WHERE noi_dung_id = ?", (data.noi_dung_id,))

            for vdv_id, info in existing.items():
                new_p = new_pos_map.get(vdv_id)
                if new_p is not None:
                    if info["vi_tri_chot"] == new_p and info["thoi_gian_chot"]:
                        tg = info["thoi_gian_chot"]
                    else:
                        tg = f"{now_str} (BTC sửa)"
                    db.execute(
                        "UPDATE v2_vdv SET vi_tri_chot = ?, thoi_gian_chot = ? WHERE id = ? AND noi_dung_id = ?",
                        (new_p, tg, vdv_id, data.noi_dung_id),
                    )
                elif info["vi_tri_chot"] is not None:
                    db.execute(
                        "UPDATE v2_vdv SET thoi_gian_chot = NULL WHERE id = ? AND noi_dung_id = ?",
                        (vdv_id, data.noi_dung_id),
                    )

            ghi_log(
                db,
                "CHỈNH SỬA SƠ ĐỒ",
                f"[{nd['ten_noi_dung']}] ({len(changes)} thay đổi): " + "; ".join(changes),
                get_client_ip(request),
            )
            db.commit()
        except Exception as e:
            db.rollback()
            raise HTTPException(status_code=500, detail=f"Lỗi lưu sơ đồ: {str(e)}")

        return {"thong_bao": f"Đã lưu sơ đồ [{nd['ten_noi_dung']}] ({len(changes)} thay đổi đã ghi nhật ký)!"}
    finally:
        db.close()


@app.post("/api/admin/them-vdv")
def admin_them_vdv(request: Request, data: ThemVdvReq, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    ten_vdv = chuan_hoa_ten_hien_thi(data.ho_ten)
    mssv_vdv = chuan_hoa_mssv(data.mssv)
    if not ten_vdv or not mssv_vdv:
        raise HTTPException(status_code=400, detail="Vui lòng nhập đầy đủ Họ tên và MSSV!")

    db = DBConnection()
    try:
        nd = db.fetchone("SELECT * FROM v2_noi_dung WHERE id = ?", (data.noi_dung_id,))
        if not nd:
            raise HTTPException(status_code=404, detail="Không tìm thấy nội dung thi đấu!")

        dup = db.fetchone(
            "SELECT id, ten FROM v2_vdv WHERE noi_dung_id = ? AND mssv = ?",
            (data.noi_dung_id, mssv_vdv),
        )
        if dup:
            raise HTTPException(
                status_code=400,
                detail=f"MSSV '{mssv_vdv}' đã tồn tại trong nội dung này ({dup['ten']})!",
            )

        cnt = db.fetchone("SELECT COUNT(*) as cnt FROM v2_vdv WHERE noi_dung_id = ?", (data.noi_dung_id,))["cnt"]
        so_luong_moi = nd["so_luong_toi_da"]
        if cnt + 1 > so_luong_moi:
            so_luong_moi = cnt + 1
        if data.vi_tri_chot is not None and data.vi_tri_chot > so_luong_moi:
            so_luong_moi = data.vi_tri_chot

        if so_luong_moi > MAX_DOI_HE_THONG:
            raise HTTPException(status_code=400, detail=f"Không thể vượt quá {MAX_DOI_HE_THONG} vị trí!")

        pos = data.vi_tri_chot
        tg = None
        if pos is not None:
            if pos < 1:
                raise HTTPException(status_code=400, detail="Vị trí phải từ 1 trở lên!")
            occ = db.fetchone(
                "SELECT ten FROM v2_vdv WHERE noi_dung_id = ? AND vi_tri_chot = ?",
                (data.noi_dung_id, pos),
            )
            if occ:
                raise HTTPException(
                    status_code=400,
                    detail=f"Vị trí #{pos} đang do [{occ['ten']}] giữ! Hãy để trống ô vị trí rồi chỉnh trong sơ đồ.",
                )
            tg = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} (BTC thêm)"

        if so_luong_moi != nd["so_luong_toi_da"]:
            db.execute("UPDATE v2_noi_dung SET so_luong_toi_da = ? WHERE id = ?", (so_luong_moi, data.noi_dung_id))

        db.execute(
            "INSERT INTO v2_vdv (noi_dung_id, ten, mssv, vi_tri_chot, thoi_gian_chot) VALUES (?, ?, ?, ?, ?)",
            (data.noi_dung_id, ten_vdv, mssv_vdv, pos, tg),
        )
        ghi_log(
            db,
            "THÊM VĐV BỔ SUNG",
            f"[{nd['ten_noi_dung']}] {ten_vdv} ({mssv_vdv}) -> {'#' + str(pos) if pos else 'Chưa xếp vị trí'}",
            get_client_ip(request),
        )
        db.commit()
        return {"thong_bao": f"Đã thêm [{ten_vdv}] vào [{nd['ten_noi_dung']}]!"}
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Không thể thêm VĐV: {str(e)}")
    finally:
        db.close()


@app.put("/api/admin/sua-vdv/{vdv_id}")
def admin_sua_vdv(request: Request, vdv_id: int, data: SuaVdvReq, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    ten_moi = chuan_hoa_ten_hien_thi(data.ho_ten)
    mssv_moi = chuan_hoa_mssv(data.mssv)
    if not ten_moi or not mssv_moi:
        raise HTTPException(status_code=400, detail="Họ tên và MSSV không được để trống!")

    db = DBConnection()
    try:
        vdv = db.fetchone("SELECT * FROM v2_vdv WHERE id = ?", (vdv_id,))
        if not vdv:
            raise HTTPException(status_code=404, detail="Không tìm thấy VĐV!")

        dup = db.fetchone(
            "SELECT id, ten FROM v2_vdv WHERE noi_dung_id = ? AND mssv = ? AND id <> ?",
            (vdv["noi_dung_id"], mssv_moi, vdv_id),
        )
        if dup:
            raise HTTPException(status_code=400, detail=f"MSSV '{mssv_moi}' đang bị trùng với [{dup['ten']}]!")

        db.execute("UPDATE v2_vdv SET ten = ?, mssv = ? WHERE id = ?", (ten_moi, mssv_moi, vdv_id))
        ghi_log(
            db,
            "SỬA THÔNG TIN VĐV",
            f"Từ '{vdv['ten']} ({vdv['mssv']})' -> '{ten_moi} ({mssv_moi})'",
            get_client_ip(request),
        )
        db.commit()
        return {"thong_bao": f"Đã cập nhật thông tin thành [{ten_moi} - {mssv_moi}]!"}
    finally:
        db.close()


@app.get("/api/admin/sao-luu")
def admin_sao_luu(x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    db = DBConnection()
    try:
        nds = db.fetchall("SELECT * FROM v2_noi_dung ORDER BY id ASC")
        vdvs = db.fetchall("SELECT * FROM v2_vdv ORDER BY id ASC")
        matches = db.fetchall("SELECT * FROM v2_tran_dau ORDER BY id ASC")
        return {
            "phien_ban": 2,
            "thoi_gian_xuat": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "noi_dung": nds,
            "van_dong_vien": vdvs,
            "ket_qua_tran": matches,
        }
    finally:
        db.close()


@app.post("/api/admin/khoi-phuc")
def admin_khoi_phuc(request: Request, data: KhoiPhucReq, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    if not data.noi_dung:
        raise HTTPException(status_code=400, detail="File sao lưu không có nội dung thi đấu nào!")

    db = DBConnection()
    try:
        existing_nds = db.fetchall("SELECT ten_noi_dung FROM v2_noi_dung")
        existing_names = {r["ten_noi_dung"] for r in existing_nds}
        incoming_names = {str(nd.get("ten_noi_dung") or "").strip() for nd in data.noi_dung if str(nd.get("ten_noi_dung") or "").strip()}
        if not incoming_names:
            raise HTTPException(status_code=400, detail="File sao lưu thiếu tên nội dung hợp lệ!")

        total_after = len(existing_names | incoming_names)
        if total_after > MAX_NOI_DUNG:
            raise HTTPException(
                status_code=400,
                detail=f"Sau khi khôi phục sẽ có {total_after} nội dung (vượt giới hạn {MAX_NOI_DUNG})! Hãy xóa bớt nội dung cũ trước.",
            )

        restored_vdv = 0
        restored_match = 0
        try:
            for nd in data.noi_dung:
                ten_nd = str(nd.get("ten_noi_dung") or "").strip()
                if not ten_nd:
                    continue
                old_id = nd.get("id")
                so_luong = max(2, min(MAX_DOI_HE_THONG, int(nd.get("so_luong_toi_da") or 2)))
                che_do = nd.get("che_do_so_do") if nd.get("che_do_so_do") in ("direct", "group_8") else "direct"
                da_cong_bo = 1 if int(nd.get("da_cong_bo") or 0) == 1 else 0
                han_boc_tham = int(nd.get("han_boc_tham") or 0)

                # Thay thế nội dung trùng tên nếu đã có sẵn
                old_row = db.fetchone("SELECT id FROM v2_noi_dung WHERE ten_noi_dung = ?", (ten_nd,))
                if old_row:
                    db.execute("DELETE FROM v2_tran_dau WHERE noi_dung_id = ?", (old_row["id"],))
                    db.execute("DELETE FROM v2_vdv WHERE noi_dung_id = ?", (old_row["id"],))
                    db.execute("DELETE FROM v2_noi_dung WHERE id = ?", (old_row["id"],))

                if USE_POSTGRES:
                    new_nd_id = db.fetchone(
                        "INSERT INTO v2_noi_dung (ten_noi_dung, so_luong_toi_da, che_do_so_do, da_cong_bo, han_boc_tham) "
                        "VALUES (?, ?, ?, ?, ?) RETURNING id",
                        (ten_nd, so_luong, che_do, da_cong_bo, han_boc_tham),
                    )["id"]
                else:
                    cur = db.execute(
                        "INSERT INTO v2_noi_dung (ten_noi_dung, so_luong_toi_da, che_do_so_do, da_cong_bo, han_boc_tham) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (ten_nd, so_luong, che_do, da_cong_bo, han_boc_tham),
                    )
                    new_nd_id = cur.lastrowid

                for v in data.van_dong_vien:
                    if v.get("noi_dung_id") == old_id:
                        pos = v.get("vi_tri_chot")
                        pos_val = int(pos) if pos is not None and str(pos).strip() != "" else None
                        db.execute(
                            "INSERT INTO v2_vdv (noi_dung_id, ten, mssv, vi_tri_chot, thoi_gian_chot) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (
                                new_nd_id,
                                chuan_hoa_ten_hien_thi(str(v.get("ten") or "")),
                                chuan_hoa_mssv(str(v.get("mssv") or "")),
                                pos_val,
                                v.get("thoi_gian_chot"),
                            ),
                        )
                        restored_vdv += 1

                for m in data.ket_qua_tran:
                    if m.get("noi_dung_id") == old_id:
                        db.execute(
                            "INSERT INTO v2_tran_dau "
                            "(noi_dung_id, round_idx, match_idx, tieu_de, ty_so, nguoi_thang, trang_thai, san_dau) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                new_nd_id,
                                int(m.get("round_idx") or 1),
                                int(m.get("match_idx") or 0),
                                str(m.get("tieu_de") or ""),
                                str(m.get("ty_so") or ""),
                                str(m.get("nguoi_thang") or ""),
                                str(m.get("trang_thai") or "cho_dau"),
                                str(m.get("san_dau") or ""),
                            ),
                        )
                        restored_match += 1

            ghi_log(
                db,
                "KHÔI PHỤC SAO LƯU",
                f"Khôi phục {len(incoming_names)} nội dung, {restored_vdv} VĐV, {restored_match} trận đấu",
                get_client_ip(request),
            )
            db.commit()
        except Exception as e:
            db.rollback()
            raise HTTPException(status_code=400, detail=f"File sao lưu không hợp lệ hoặc bị lỗi dữ liệu: {str(e)}")

        return {
            "thong_bao": f"Khôi phục thành công {len(incoming_names)} nội dung, {restored_vdv} VĐV và {restored_match} trận đấu!"
        }
    finally:
        db.close()


@app.post("/api/admin/mo-boc-tham/{noi_dung_id}")
def admin_mo_boc_tham(request: Request, noi_dung_id: int, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    db = DBConnection()
    try:
        nd = db.fetchone("SELECT * FROM v2_noi_dung WHERE id = ?", (noi_dung_id,))
        if not nd:
            raise HTTPException(status_code=404, detail="Không tìm thấy nội dung!")

        han_moi = int(time.time()) + THOI_GIAN_BOC_THAM_GIAY
        db.execute("UPDATE v2_noi_dung SET han_boc_tham = ? WHERE id = ?", (han_moi, noi_dung_id))
        ghi_log(db, "MỞ BỐC THĂM 15 PHÚT", f"Nội dung [{nd['ten_noi_dung']}]", get_client_ip(request))
        db.commit()
        return {"thong_bao": f"Đã mở cổng bốc thăm 15 phút cho [{nd['ten_noi_dung']}]!"}
    finally:
        db.close()


@app.post("/api/admin/dong-boc-tham/{noi_dung_id}")
def admin_dong_boc_tham(request: Request, noi_dung_id: int, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    db = DBConnection()
    try:
        nd = db.fetchone("SELECT * FROM v2_noi_dung WHERE id = ?", (noi_dung_id,))
        if not nd:
            raise HTTPException(status_code=404, detail="Không tìm thấy nội dung!")

        db.execute("UPDATE v2_noi_dung SET han_boc_tham = 1 WHERE id = ?", (noi_dung_id,))
        ghi_log(db, "ĐÓNG CỔNG BỐC THĂM", f"Nội dung [{nd['ten_noi_dung']}]", get_client_ip(request))
        db.commit()
        return {"thong_bao": f"Đã đóng cổng bốc thăm cho [{nd['ten_noi_dung']}]!"}
    finally:
        db.close()


@app.post("/api/admin/cap-nhat-tran")
def admin_cap_nhat_tran(request: Request, data: CapNhatTranReq, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    db = DBConnection()
    try:
        db.execute(
            """
            INSERT INTO v2_tran_dau (noi_dung_id, round_idx, match_idx, tieu_de, ty_so, nguoi_thang, trang_thai, san_dau)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(noi_dung_id, round_idx, match_idx) DO UPDATE SET
                tieu_de = excluded.tieu_de,
                ty_so = excluded.ty_so,
                nguoi_thang = excluded.nguoi_thang,
                trang_thai = excluded.trang_thai,
                san_dau = excluded.san_dau
            """,
            (
                data.noi_dung_id,
                data.round_idx,
                data.match_idx,
                data.tieu_de,
                data.ty_so,
                data.nguoi_thang,
                data.trang_thai,
                data.san_dau,
            ),
        )
        ghi_log(
            db,
            "CẬP NHẬT TRẬN",
            f"{data.tieu_de} | {data.san_dau or 'Chưa xếp sân'} | Tỷ số: {data.ty_so or '-'} | Thắng: {data.nguoi_thang or '-'}",
            get_client_ip(request),
        )
        db.commit()
        return {"thong_bao": f"Đã lưu {data.tieu_de}!"}
    finally:
        db.close()


@app.post("/api/admin/cong-bo/{noi_dung_id}")
def admin_cong_bo(request: Request, noi_dung_id: int, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    db = DBConnection()
    try:
        nd = db.fetchone("SELECT * FROM v2_noi_dung WHERE id = ?", (noi_dung_id,))
        if not nd:
            raise HTTPException(status_code=404, detail="Không tìm thấy nội dung!")

        trang_thai_moi = 0 if nd["da_cong_bo"] == 1 else 1
        db.execute("UPDATE v2_noi_dung SET da_cong_bo = ? WHERE id = ?", (trang_thai_moi, noi_dung_id))
        hanh_dong = "MỞ NIÊM PHONG CÔNG BỐ" if trang_thai_moi == 1 else "KHÓA LẠI NIÊM PHONG"
        ghi_log(db, hanh_dong, f"Nội dung [{nd['ten_noi_dung']}]", get_client_ip(request))
        db.commit()
        return {"thong_bao": f"Đã {hanh_dong.lower()} cho [{nd['ten_noi_dung']}]!"}
    finally:
        db.close()


@app.delete("/api/admin/xoa-noi-dung/{noi_dung_id}")
def admin_xoa_noi_dung(request: Request, noi_dung_id: int, x_admin_pass: Optional[str] = Header(None)):
    kiem_tra_admin(x_admin_pass)
    db = DBConnection()
    try:
        nd = db.fetchone("SELECT * FROM v2_noi_dung WHERE id = ?", (noi_dung_id,))
        if not nd:
            raise HTTPException(status_code=404, detail="Không tìm thấy nội dung!")

        db.execute("DELETE FROM v2_tran_dau WHERE noi_dung_id = ?", (noi_dung_id,))
        db.execute("DELETE FROM v2_vdv WHERE noi_dung_id = ?", (noi_dung_id,))
        db.execute("DELETE FROM v2_noi_dung WHERE id = ?", (noi_dung_id,))
        ghi_log(db, "XÓA NỘI DUNG", f"Đã xóa [{nd['ten_noi_dung']}]", get_client_ip(request))
        db.commit()
        return {"thong_bao": f"Đã xóa nội dung [{nd['ten_noi_dung']}]!"}
    finally:
        db.close()
