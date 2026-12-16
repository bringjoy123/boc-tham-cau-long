import sqlite3
import secrets
import time
import json
from typing import List
from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

# 1. CẤU HÌNH HỆ THỐNG & BẢO MẬT
ADMIN_PASSWORD = "BTC_CAULONG_2026"  # Đổi mật khẩu Ban Tổ Chức tại đây
DB_FILE = "giaidau.db"
THOI_GIAN_CHON_GIAY = 20

limiter = Limiter(key_func=get_remote_address)
app = FastAPI(title="Hệ Thống Bốc Thăm Cầu Lông Bảo Mật")
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 2. KHỞI TẠO CƠ SỞ DỮ LIỆU SQLITE
def get_db():
    conn = sqlite3.connect(DB_FILE, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    c = conn.cursor()
    # Bảng cấu hình giải đấu (trạng thái công bố)
    c.execute("""
        CREATE TABLE IF NOT EXISTS cau_hinh (
            id INTEGER PRIMARY KEY,
            da_cong_bo INTEGER DEFAULT 0
        )
    """)
    c.execute("INSERT OR IGNORE INTO cau_hinh (id, da_cong_bo) VALUES (1, 0)")

    # Bảng 16 vị trí thi đấu
    c.execute("""
        CREATE TABLE IF NOT EXISTS vi_tri (
            so_vi_tri INTEGER PRIMARY KEY,
            trang_thai TEXT DEFAULT 'TRONG', -- TRONG | DA_CHON
            vdv_id INTEGER DEFAULT NULL
        )
    """)
    for i in range(1, 17):
        c.execute("INSERT OR IGNORE INTO vi_tri (so_vi_tri, trang_thai) VALUES (?, 'TRONG')", (i,))

    # Bảng vận động viên & mã Key riêng
    c.execute("""
        CREATE TABLE IF NOT EXISTS van_dong_vien (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ten_vdv TEXT NOT NULL,
            don_vi TEXT DEFAULT '',
            ma_key TEXT UNIQUE NOT NULL,
            da_boc INTEGER DEFAULT 0, -- 0: Chưa bốc, 1: Đang chọn (20s), 2: Đã chốt
            ba_so_random TEXT DEFAULT NULL,
            thoi_gian_het_han REAL DEFAULT 0,
            vi_tri_chot INTEGER DEFAULT NULL
        )
    """)

    # Bảng nhật ký đối soát chống gian lận
    c.execute("""
        CREATE TABLE IF NOT EXISTS nhat_ky (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thoi_gian TEXT,
            ip_address TEXT,
            hanh_dong TEXT,
            chi_tiet TEXT
        )
    """)
    conn.commit()
    conn.close()

init_db()

def ghi_log(conn, ip: str, hanh_dong: str, chi_tiet: str):
    thoi_gian_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    conn.execute(
        "INSERT INTO nhat_ky (thoi_gian, ip_address, hanh_dong, chi_tiet) VALUES (?, ?, ?, ?)",
        (thoi_gian_str, ip, hanh_dong, chi_tiet)
    )

# Hàm dọn dẹp các phiên quá 20 giây mà VĐV chưa bấm chọn (Tự động gán)
def kiem_tra_qua_han(conn):
    now = time.time()
    # Cộng thêm 2 giây bù trễ mạng
    qua_han = conn.execute(
        "SELECT * FROM van_dong_vien WHERE da_boc = 1 AND thoi_gian_het_han < ?",
        (now - 2,)
    ).fetchall()

    for vdv in qua_han:
        danh_sach_3_so = json.loads(vdv["ba_so_random"])
        # Lọc lại các số vẫn còn trống trong danh sách 3 số
        con_trong = []
        for so in danh_sach_3_so:
            row = conn.execute("SELECT trang_thai FROM vi_tri WHERE so_vi_tri = ?", (so,)).fetchone()
            if row and row["trang_thai"] == "TRONG":
                con_trong.append(so)
        
        if con_trong:
            so_tu_dong = secrets.choice(con_trong)
            conn.execute("UPDATE vi_tri SET trang_thai = 'DA_CHON', vdv_id = ? WHERE so_vi_tri = ?", (vdv["id"], so_tu_dong))
            conn.execute("UPDATE van_dong_vien SET da_boc = 2, vi_tri_chot = ? WHERE id = ?", (so_tu_dong, vdv["id"]))
            ghi_log(conn, "SYSTEM", "AUTO_ASSIGN", f"VĐV {vdv['ten_vdv']} hết 20s -> Hệ thống tự gán vị trí {so_tu_dong}")

# 3. CÁC MODEL DỮ LIỆU ĐẦU VÀO
class DanhSachVDV(BaseModel):
    danh_sach: List[dict] # [{"ten": "Nguyễn Văn A", "don_vi": "CLB A"}, ...]

class YeuCauQuaySo(BaseModel):
    ma_key: str

class YeuCauChotViTri(BaseModel):
    ma_key: str
    so_chon: int

# 4. API DÀNH CHO BAN TỔ CHỨC (ADMIN)
def xac_thuc_admin(x_admin_password: str):
    if x_admin_password != ADMIN_PASSWORD:
        raise HTTPException(status_code=401, detail="Sai mật khẩu Ban Tổ Chức!")

@app.post("/api/admin/tao-giai-dau")
def tao_giai_dau(data: DanhSachVDV, request: Request, x_admin_password: str = Header(None)):
    xac_thuc_admin(x_admin_password)
    if len(data.danh_sach) == 0 or len(data.danh_sach) > 16:
        raise HTTPException(status_code=400, detail="Số lượng VĐV phải từ 1 đến 16 người!")

    conn = get_db()
    conn.execute("BEGIN IMMEDIATE")
    try:
        # Reset toàn bộ dữ liệu cũ để bắt đầu giải mới
        conn.execute("DELETE FROM van_dong_vien")
        conn.execute("DELETE FROM nhat_ky")
        conn.execute("UPDATE vi_tri SET trang_thai = 'TRONG', vdv_id = NULL")
        conn.execute("UPDATE cau_hinh SET da_cong_bo = 0 WHERE id = 1")

        ket_qua_key = []
        for idx, item in enumerate(data.danh_sach, start=1):
            # Tạo mã Key ngẫu nhiên khó đoán: VD: VDV01-8F3A9C
            token = secrets.token_hex(3).upper()
            ma_key = f"VDV{idx:02d}-{token}"
            conn.execute(
                "INSERT INTO van_dong_vien (ten_vdv, don_vi, ma_key) VALUES (?, ?, ?)",
                (item["ten"].strip(), item.get("don_vi", "").strip(), ma_key)
            )
            ket_qua_key.append({"stt": idx, "ten": item["ten"], "don_vi": item.get("don_vi", ""), "ma_key": ma_key})

        ghi_log(conn, request.client.host, "ADMIN_RESET", f"BTC khởi tạo giải đấu mới với {len(data.danh_sach)} VĐV")
        conn.commit()
        return {"thong_bao": "Khởi tạo thành công!", "danh_sach_key": ket_qua_key}
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()

@app.post("/api/admin/cong-bo")
def cong_bo_ket_qua(request: Request, x_admin_password: str = Header(None)):
    xac_thuc_admin(x_admin_password)
    conn = get_db()
    conn.execute("BEGIN IMMEDIATE")
    kiem_tra_qua_han(conn)
    conn.execute("UPDATE cau_hinh SET da_cong_bo = 1 WHERE id = 1")
    ghi_log(conn, request.client.host, "ADMIN_PUBLISH", "BTC đã mở niêm phong và công bố toàn bộ kết quả!")
    conn.commit()
    conn.close()
    return {"thong_bao": "Đã công bố toàn bộ danh tính vận động viên!"}

@app.get("/api/admin/giam-sat")
def giam_sat_admin(x_admin_password: str = Header(None)):
    xac_thuc_admin(x_admin_password)
    conn = get_db()
    kiem_tra_qua_han(conn)
    conn.commit()
    vdvs = [dict(row) for row in conn.execute("SELECT * FROM van_dong_vien").fetchall()]
    logs = [dict(row) for row in conn.execute("SELECT * FROM nhat_ky ORDER BY id DESC LIMIT 50").fetchall()]
    conn.close()
    return {"van_dong_vien": vdvs, "nhat_ky": logs}

# 5. API CÔNG KHAI & VẬN ĐỘNG VIÊN BỐC THĂM
@app.get("/api/trang-thai")
def lay_trang_thai_so_do():
    conn = get_db()
    conn.execute("BEGIN IMMEDIATE")
    kiem_tra_qua_han(conn)
    conn.commit()

    cau_hinh = conn.execute("SELECT da_cong_bo FROM cau_hinh WHERE id = 1").fetchone()
    da_cong_bo = bool(cau_hinh["da_cong_bo"])

    rows = conn.execute("""
        SELECT v.so_vi_tri, v.trang_thai, vdv.ten_vdv, vdv.don_vi
        FROM vi_tri v
        LEFT JOIN van_dong_vien vdv ON v.vdv_id = vdv.id
        ORDER BY v.so_vi_tri ASC
    """).fetchall()
    conn.close()

    so_do = []
    for r in rows:
        if r["trang_thai"] == "TRONG":
            so_do.append({
                "so_vi_tri": r["so_vi_tri"],
                "trang_thai": "TRONG",
                "hien_thi": "Vị trí trống"
            })
        else:
            # BẢO MẬT: Nếu chưa công bố, tuyệt đối không gửi tên VĐV ra ngoài
            if da_cong_bo:
                ten_hien_thi = f"{r['ten_vdv']} ({r['don_vi']})" if r['don_vi'] else r['ten_vdv']
            else:
                ten_hien_thi = "🔒 Đã niêm phong"
            so_do.append({
                "so_vi_tri": r["so_vi_tri"],
                "trang_thai": "DA_CHON",
                "hien_thi": ten_hien_thi
            })

    return {"da_cong_bo": da_cong_bo, "so_do": so_do}

@app.post("/api/boc-tham/quay-so")
@limiter.limit("10/minute") # Chống brute-force dò Key
def quay_ba_vi_tri(data: YeuCauQuaySo, request: Request):
    ma_key = data.ma_key.strip().upper()
    conn = get_db()
    conn.execute("BEGIN IMMEDIATE")
    try:
        kiem_tra_qua_han(conn)
        vdv = conn.execute("SELECT * FROM van_dong_vien WHERE ma_key = ?", (ma_key,)).fetchone()
        
        if not vdv:
            ghi_log(conn, request.client.host, "KEY_INVALID", f"Nhập sai mã Key: {ma_key}")
            conn.commit()
            raise HTTPException(status_code=403, detail="Mã Key không hợp lệ!")

        if vdv["da_boc"] == 2:
            conn.commit()
            raise HTTPException(status_code=400, detail=f"Bạn đã hoàn thành bốc thăm và chốt vị trí số {vdv['vi_tri_chot']} rồi!")

        # Nếu VĐV đang trong phiên 20s (lỡ tải lại trang), trả lại đúng 3 số cũ và thời gian còn lại
        if vdv["da_boc"] == 1:
            con_lai = int(vdv["thoi_gian_het_han"] - time.time())
            if con_lai > 0:
                conn.commit()
                return {
                    "ten_vdv": vdv["ten_vdv"],
                    "ba_so": json.loads(vdv["ba_so_random"]),
                    "giay_con_lai": con_lai
                }

        # Lấy danh sách các ô còn trống trên sơ đồ
        o_trong = [r["so_vi_tri"] for r in conn.execute("SELECT so_vi_tri FROM vi_tri WHERE trang_thai = 'TRONG'").fetchall()]
        if not o_trong:
            conn.commit()
            raise HTTPException(status_code=400, detail="Tất cả 16 vị trí đã được chọn hết!")

        # Random tối đa 3 vị trí bằng thư viện chuẩn mật mã secrets
        so_luong_lay = min(3, len(o_trong))
        ba_so_ngau_nhien = sorted(secrets.SystemRandom().sample(o_trong, so_luong_lay))
        het_han = time.time() + THOI_GIAN_CHON_GIAY

        conn.execute(
            "UPDATE van_dong_vien SET da_boc = 1, ba_so_random = ?, thoi_gian_het_han = ? WHERE id = ?",
            (json.dumps(ba_so_ngau_nhien), het_han, vdv["id"])
        )
        ghi_log(conn, request.client.host, "ROLL_3", f"VĐV {vdv['ten_vdv']} quay ra 3 số: {ba_so_ngau_nhien}")
        conn.commit()

        return {
            "ten_vdv": vdv["ten_vdv"],
            "ba_so": ba_so_ngau_nhien,
            "giay_con_lai": THOI_GIAN_CHON_GIAY
        }
    except HTTPException:
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()

@app.post("/api/boc-tham/chot-vi-tri")
def chot_vi_tri(data: YeuCauChotViTri, request: Request):
    ma_key = data.ma_key.strip().upper()
    conn = get_db()
    conn.execute("BEGIN IMMEDIATE")
    try:
        vdv = conn.execute("SELECT * FROM van_dong_vien WHERE ma_key = ?", (ma_key,)).fetchone()
        if not vdv or vdv["da_boc"] != 1:
            conn.commit()
            raise HTTPException(status_code=400, detail="Phiên bốc thăm không hợp lệ hoặc đã kết thúc!")

        # Kiểm tra thời gian 20s trên máy chủ (cho phép trễ mạng tối đa 2 giây)
        if time.time() > vdv["thoi_gian_het_han"] + 2:
            kiem_tra_qua_han(conn)
            conn.commit()
            raise HTTPException(status_code=408, detail="Đã hết 20 giây! Hệ thống đã tự động chọn ngẫu nhiên 1 vị trí cho bạn.")

        ba_so_hop_le = json.loads(vdv["ba_so_random"])
        if data.so_chon not in ba_so_hop_le:
            ghi_log(conn, request.client.host, "CHEAT_ATTEMPT", f"VĐV {vdv['ten_vdv']} cố gửi số {data.so_chon} ngoài danh sách {ba_so_hop_le}")
            conn.commit()
            raise HTTPException(status_code=403, detail="Cảnh báo bảo mật: Vị trí chọn không nằm trong 3 số được cấp!")

        # Kiểm tra xem ô đó có vừa bị ai khác chọn trước không
        o_db = conn.execute("SELECT trang_thai FROM vi_tri WHERE so_vi_tri = ?", (data.so_chon,)).fetchone()
        if not o_db or o_db["trang_thai"] != "TRONG":
            conn.commit()
            raise HTTPException(status_code=409, detail="Vị trí này vừa có người chọn trước đó! Vui lòng chọn số khác trong 3 số của bạn.")

        # Khóa vị trí vĩnh viễn cho VĐV
        conn.execute("UPDATE vi_tri SET trang_thai = 'DA_CHON', vdv_id = ? WHERE so_vi_tri = ?", (vdv["id"], data.so_chon))
        conn.execute("UPDATE van_dong_vien SET da_boc = 2, vi_tri_chot = ? WHERE id = ?", (data.so_chon, vdv["id"]))
        ghi_log(conn, request.client.host, "LOCK_SLOT", f"VĐV {vdv['ten_vdv']} chốt thành công vị trí số {data.so_chon}")
        conn.commit()

        return {
            "thong_bao": f"Chúc mừng {vdv['ten_vdv']}! Bạn đã chốt thành công VỊ TRÍ SỐ {data.so_chon}. Thông tin của bạn đã được niêm phong cho đến giờ công bố.",
            "vi_tri_chot": data.so_chon
        }
    except HTTPException:
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()
# 6. PHỤC VỤ GIAO DIỆN WEB TRỰC TIẾP QUA ĐƯỜNG LINK
@app.get("/")
def trang_chu():
    return FileResponse("index.html")

@app.get("/admin")
def trang_quan_tri():
    return FileResponse("admin.html")       