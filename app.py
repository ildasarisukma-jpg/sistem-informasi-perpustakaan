"""
Sistem Perpustakaan Digital Kampus — versi minimal (satu file aplikasi).
Flask + SQLite. Struktur folder:
    app.py
    templates/*.html
    static/style.css

Implementasi ERD, wireframe, dan use case diagram:
- Mahasiswa : login, cari buku, pinjam buku, perpanjang pinjaman, lihat riwayat
- Pustakawan: proses pengembalian, kelola data buku, cetak laporan

Cara jalankan:
    pip install flask
    python app.py            # buka http://127.0.0.1:5000
Akun demo dibuat otomatis saat pertama jalan (lihat bawah file).
"""
import os
import sqlite3
import secrets
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Flask, g, render_template, request, redirect, url_for,
                   session, flash, abort)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "ganti-secret-key-di-pythonanywhere-2026")

# ---------- Konstanta bisnis ----------
LOAN_DAYS = 7
MAX_PERPANJANGAN = 1
DENDA_PER_HARI = 1000
MAKS_PINJAMAN_AKTIF = 3
DEFAULT_PUSTAKAWAN = 1

BULAN = {1: "Jan", 2: "Feb", 3: "Mar", 4: "Apr", 5: "Mei", 6: "Jun",
         7: "Jul", 8: "Agu", 9: "Sep", 10: "Okt", 11: "Nov", 12: "Des"}

DB_PATH = os.environ.get(
    "DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "perpustakaan.db"),
)

# =====================================================================
# SKEMA DATABASE (terjemahan ERD PlantUML) — 10 tabel
# =====================================================================
SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS mahasiswa (
    nim              VARCHAR(15)  PRIMARY KEY,
    nama             VARCHAR(100) NOT NULL,
    prodi            VARCHAR(50)  NOT NULL,
    email            VARCHAR(100) NOT NULL UNIQUE,
    no_hp            VARCHAR(15),
    password_hash    VARCHAR(255) NOT NULL,
    tanggal_daftar   DATE         NOT NULL,
    status_aktif     BOOLEAN      NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS pustakawan (
    id_pustakawan    INTEGER      PRIMARY KEY AUTOINCREMENT,
    nama             VARCHAR(100) NOT NULL,
    username         VARCHAR(50)  NOT NULL UNIQUE,
    password_hash    VARCHAR(255) NOT NULL,
    jabatan          VARCHAR(50),
    no_hp            VARCHAR(15)
);

CREATE TABLE IF NOT EXISTS token_reset_password (
    id_token         INTEGER      PRIMARY KEY AUTOINCREMENT,
    nim              VARCHAR(15)  NOT NULL REFERENCES mahasiswa(nim),
    token            VARCHAR(255) NOT NULL,
    kadaluarsa       DATETIME     NOT NULL,
    digunakan        BOOLEAN      NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS kategori_buku (
    id_kategori      INTEGER      PRIMARY KEY AUTOINCREMENT,
    nama_kategori    VARCHAR(50)  NOT NULL UNIQUE,
    deskripsi        TEXT
);

CREATE TABLE IF NOT EXISTS buku (
    id_buku          INTEGER      PRIMARY KEY AUTOINCREMENT,
    id_kategori      INTEGER      NOT NULL REFERENCES kategori_buku(id_kategori),
    judul            VARCHAR(200) NOT NULL,
    penulis          VARCHAR(150) NOT NULL,
    tahun_terbit     INTEGER      NOT NULL,
    penerbit         VARCHAR(100),
    sinopsis         TEXT,
    lokasi_rak       VARCHAR(50)
);

CREATE TABLE IF NOT EXISTS eksemplar_buku (
    id_eksemplar     INTEGER      PRIMARY KEY AUTOINCREMENT,
    id_buku          INTEGER      NOT NULL REFERENCES buku(id_buku),
    kode_eksemplar   VARCHAR(20)  NOT NULL UNIQUE,
    status           TEXT         NOT NULL CHECK(status IN ('tersedia','dipinjam','rusak','hilang')),
    kondisi          TEXT         NOT NULL DEFAULT 'baik' CHECK(kondisi IN ('baik','rusak','hilang'))
);

CREATE TABLE IF NOT EXISTS peminjaman (
    id_peminjaman    INTEGER      PRIMARY KEY AUTOINCREMENT,
    nim              VARCHAR(15)  NOT NULL REFERENCES mahasiswa(nim),
    id_eksemplar     INTEGER      NOT NULL REFERENCES eksemplar_buku(id_eksemplar),
    id_pustakawan    INTEGER      NOT NULL REFERENCES pustakawan(id_pustakawan),
    tanggal_pinjam   DATE         NOT NULL,
    jatuh_tempo      DATE         NOT NULL,
    status           TEXT         NOT NULL CHECK(status IN ('aktif','terlambat','selesai','batal')),
    jumlah_perpanjangan INTEGER   NOT NULL DEFAULT 0,
    catatan          TEXT
);

CREATE TABLE IF NOT EXISTS perpanjangan (
    id_perpanjangan  INTEGER      PRIMARY KEY AUTOINCREMENT,
    id_peminjaman    INTEGER      NOT NULL REFERENCES peminjaman(id_peminjaman),
    id_pustakawan    INTEGER      NOT NULL REFERENCES pustakawan(id_pustakawan),
    tanggal_perpanjang DATE       NOT NULL,
    jatuh_tempo_baru DATE         NOT NULL
);

CREATE TABLE IF NOT EXISTS pengembalian (
    id_pengembalian  INTEGER      PRIMARY KEY AUTOINCREMENT,
    id_peminjaman    INTEGER      NOT NULL UNIQUE REFERENCES peminjaman(id_peminjaman),
    id_pustakawan    INTEGER      NOT NULL REFERENCES pustakawan(id_pustakawan),
    tanggal_kembali  DATE         NOT NULL,
    kondisi_eksemplar TEXT        NOT NULL CHECK(kondisi_eksemplar IN ('baik','rusak','hilang')),
    denda            DECIMAL(10,2) NOT NULL DEFAULT 0,
    status_lunas     BOOLEAN      NOT NULL DEFAULT 1,
    catatan          TEXT
);

CREATE TABLE IF NOT EXISTS notifikasi (
    id_notifikasi    INTEGER      PRIMARY KEY AUTOINCREMENT,
    nim              VARCHAR(15)  NOT NULL REFERENCES mahasiswa(nim),
    jenis            TEXT         NOT NULL CHECK(jenis IN ('peminjaman','jatuh_tempo','perpanjangan','pengembalian')),
    judul            VARCHAR(100) NOT NULL,
    isi              TEXT,
    waktu_kirim      DATETIME     NOT NULL,
    dibaca           BOOLEAN      NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_buku_judul     ON buku(judul);
CREATE INDEX IF NOT EXISTS idx_buku_penulis   ON buku(penulis);
CREATE INDEX IF NOT EXISTS idx_peminjaman_nim ON peminjaman(nim);
CREATE INDEX IF NOT EXISTS idx_eksemplar_buku ON eksemplar_buku(id_buku);
"""

# =====================================================================
# KONEKSI DATABASE
# =====================================================================
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# =====================================================================
# DATA DEMO (dijalankan otomatis bila tabel buku masih kosong)
# Akun mahasiswa: 2021001/2021002/2021003 password 123456
# Akun pustakawan: admin/admin123, petugas/petugas123
# =====================================================================
def seed_data(db):
    db.execute(
        "INSERT INTO pustakawan (nama, username, password_hash, jabatan, no_hp) VALUES (?,?,?,?,?)",
        ("Pustakawan Utama", "admin", generate_password_hash("admin123"), "Kepala Perpustakaan", "081200000001"),
    )
    db.execute(
        "INSERT INTO pustakawan (nama, username, password_hash, jabatan, no_hp) VALUES (?,?,?,?,?)",
        ("Petugas Layanan", "petugas", generate_password_hash("petugas123"), "Petugas Sirkulasi", "081200000002"),
    )

    for nim, nama, prodi, email, hp in [
        ("2021001", "Budi Santoso", "Teknik Informatika", "budi@mail.test", "081311111101"),
        ("2021002", "Sari Wijaya", "Sastra Indonesia", "sari@mail.test", "081311111102"),
        ("2021003", "Andi Pratama", "Teknik Elektro", "andi@mail.test", "081311111103"),
    ]:
        db.execute(
            "INSERT INTO mahasiswa (nim, nama, prodi, email, no_hp, password_hash, tanggal_daftar, status_aktif)"
            " VALUES (?,?,?,?,?,?,?,1)",
            (nim, nama, prodi, email, hp, generate_password_hash("123456"), date.today().isoformat()),
        )

    nama_kat = {}
    for nama, desc in [("Teknik", "Buku ilmiah dan teknik"), ("Novel", "Fiksi dan novel"),
                       ("Sejarah", "Buku sejarah dan biografi"), ("Komik", "Komik dan manga")]:
        cur = db.execute("INSERT INTO kategori_buku (nama_kategori, deskripsi) VALUES (?,?)", (nama, desc))
        nama_kat[nama] = cur.lastrowid

    buku_list = [
        ("Pemrograman Web dengan Flask", "Budi Raharjo", 2023, "Informatika", "Teknik",
         "Panduan membangun aplikasi web modern dengan Python dan Flask, dari routing hingga database."),
        ("Dasar-Dasar Basis Data Relasional", "Eko Mulyono", 2022, "Deepublish", "Teknik",
         "Konsep ERD, normalisasi, dan SQL dasar untuk pemula."),
        ("Jaringan Komputer untuk Pemula", "Rizal Hamdani", 2021, "Andi Offset", "Teknik",
         "Mengenal protokol TCP/IP, topologi jaringan, dan konfigurasi dasar."),
        ("Laskar Pelangi", "Andrea Hirata", 2005, "Bentang Pustaka", "Novel",
         "Kisah perjuangan sepuluh anak di Belitung mengejar pendidikan."),
        ("Sang Pemimpi", "Andrea Hirata", 2006, "Bentang Pustaka", "Novel",
         "Lanjutan kisah Ikal, Arai, dan Jimbron mengejar mimpi."),
        ("Pulang", "Tere Liye", 2015, "Gramedia Pustaka Utama", "Novel",
         "Perjalanan seorang pembunuh profesional yang mencari makna pulang."),
        ("Sejarah Nasional Indonesia", "Sartono Kartodirdjo", 2019, "Rajawali Pers", "Sejarah",
         "Rangkuman perjalanan bangsa Indonesia dari masa prasejarah hingga reformasi."),
        ("Mengenal Pahlawan Nusantara", "Tim Sejarah Nusantara", 2020, "Ombak", "Sejarah",
         "Profil singkat 50 pahlawan nasional dan perjuangannya."),
        ("Naruto Vol. 1", "Masashi Kishimoto", 2000, "Elex Media Komputindo", "Komik",
         "Naruto Uzumaki, ninja muda yang ingin menjadi Hokage."),
        ("One Piece Vol. 1", "Eiichiro Oda", 1997, "Elex Media Komputindo", "Komik",
         "Petualangan Monkey D. Luffy mencari harta legendaris One Piece."),
    ]
    buku_ids = []
    for judul, penulis, tahun, penerbit, kat, sinopsis in buku_list:
        cur = db.execute(
            "INSERT INTO buku (id_kategori, judul, penulis, tahun_terbit, penerbit, sinopsis, lokasi_rak)"
            " VALUES (?,?,?,?,?,?,?)",
            (nama_kat[kat], judul, penulis, tahun, penerbit, sinopsis, f"Rak {kat[:1].upper()}-{len(buku_ids)+1}"),
        )
        buku_ids.append(cur.lastrowid)

    for bid in buku_ids:
        for i in (1, 2, 3):
            db.execute(
                "INSERT INTO eksemplar_buku (id_buku, kode_eksemplar, status, kondisi) VALUES (?,?,?,?)",
                (bid, f"B{bid}-0{i}", "tersedia", "baik"),
            )

    today = date.today()
    # Pinjaman aktif Budi (buku 1)
    b1 = buku_ids[0]
    db.execute("UPDATE eksemplar_buku SET status='dipinjam' WHERE kode_eksemplar=?", (f"B{b1}-01",))
    ek1 = db.execute("SELECT id_eksemplar FROM eksemplar_buku WHERE kode_eksemplar=?", (f"B{b1}-01",)).fetchone()
    db.execute(
        "INSERT INTO peminjaman (nim, id_eksemplar, id_pustakawan, tanggal_pinjam, jatuh_tempo, status, jumlah_perpanjangan)"
        " VALUES (?,?,?,?,?,?,0)",
        ("2021001", ek1["id_eksemplar"], 1,
         (today - timedelta(days=2)).isoformat(), (today + timedelta(days=5)).isoformat(), "aktif"),
    )
    db.execute(
        "INSERT INTO notifikasi (nim, jenis, judul, isi, waktu_kirim, dibaca) VALUES (?,?,?,?,?,0)",
        ("2021001", "peminjaman", "Buku berhasil dipinjam",
         f"Silakan ambil buku di rak. Jatuh tempo {(today + timedelta(days=5)).strftime('%d %b %Y')}.",
         (today - timedelta(days=2)).isoformat()),
    )

    # Pinjaman terlambat Andi (buku 2)
    b2 = buku_ids[1]
    db.execute("UPDATE eksemplar_buku SET status='dipinjam' WHERE kode_eksemplar=?", (f"B{b2}-01",))
    ek2 = db.execute("SELECT id_eksemplar FROM eksemplar_buku WHERE kode_eksemplar=?", (f"B{b2}-01",)).fetchone()
    db.execute(
        "INSERT INTO peminjaman (nim, id_eksemplar, id_pustakawan, tanggal_pinjam, jatuh_tempo, status, jumlah_perpanjangan)"
        " VALUES (?,?,?,?,?,?,0)",
        ("2021003", ek2["id_eksemplar"], 1,
         (today - timedelta(days=20)).isoformat(), (today - timedelta(days=13)).isoformat(), "terlambat"),
    )

    # Pinjaman selesai Budi (buku 4) yang sudah dikembalikan
    b4 = buku_ids[3]
    ek4 = db.execute("SELECT id_eksemplar FROM eksemplar_buku WHERE kode_eksemplar=?", (f"B{b4}-01",)).fetchone()
    db.execute(
        "INSERT INTO peminjaman (nim, id_eksemplar, id_pustakawan, tanggal_pinjam, jatuh_tempo, status, jumlah_perpanjangan)"
        " VALUES (?,?,?,?,?,?,0)",
        ("2021001", ek4["id_eksemplar"], 1,
         (today - timedelta(days=20)).isoformat(), (today - timedelta(days=13)).isoformat(), "selesai"),
    )
    id_pjm3 = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    db.execute(
        "INSERT INTO pengembalian (id_peminjaman, id_pustakawan, tanggal_kembali, kondisi_eksemplar, denda, status_lunas, catatan)"
        " VALUES (?,?,?,?,?,?,?)",
        (id_pjm3, 1, (today - timedelta(days=15)).isoformat(), "baik", 0, 1, "Dikembalikan tepat waktu."),
    )
    db.execute("UPDATE eksemplar_buku SET status='tersedia', kondisi='baik' WHERE id_eksemplar=?", (ek4["id_eksemplar"],))
    db.execute(
        "INSERT INTO notifikasi (nim, jenis, judul, isi, waktu_kirim, dibaca) VALUES (?,?,?,?,?,0)",
        ("2021001", "pengembalian", "Buku dikembalikan",
         "Pengembalian buku Anda telah dicatat pustakawan. Terima kasih.",
         (today - timedelta(days=15)).isoformat()),
    )


def init_db():
    db = get_db()
    db.executescript(SCHEMA_SQL)
    db.commit()
    if db.execute("SELECT COUNT(*) AS c FROM buku").fetchone()["c"] == 0:
        seed_data(db)
        db.commit()


# =====================================================================
# UTILITAS
# =====================================================================
@app.template_filter("ribuan")
def ribuan(n):
    try:
        return f"{int(round(float(n))):,}".replace(",", ".")
    except (TypeError, ValueError):
        return str(n)


def tgl_id(iso):
    if not iso:
        return "-"
    try:
        d = datetime.strptime(iso[:10], "%Y-%m-%d").date()
        return f"{d.day} {BULAN[d.month]} {d.year}"
    except ValueError:
        return iso


def now_str():
    return datetime.now().isoformat(timespec="seconds")


def cek_terlambat():
    db = get_db()
    db.execute("UPDATE peminjaman SET status='terlambat' "
               "WHERE status='aktif' AND jatuh_tempo < ?", (date.today().isoformat(),))


def kirim_notif(nim, jenis, judul, isi):
    db = get_db()
    db.execute("INSERT INTO notifikasi (nim, jenis, judul, isi, waktu_kirim, dibaca)"
               " VALUES (?,?,?,?,?,0)", (nim, jenis, judul, isi, now_str()))


# ---------- Decorator ----------
def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("role"):
            flash("Silakan login terlebih dahulu.", "info")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return wrapper


def mahasiswa_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if session.get("role") != "mahasiswa":
            abort(403)
        return f(*args, **kwargs)
    return wrapper


def pustakawan_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if session.get("role") != "pustakawan":
            abort(403)
        return f(*args, **kwargs)
    return wrapper


@app.context_processor
def globals_template():
    unread = 0
    if session.get("role") == "mahasiswa" and session.get("nim"):
        unread = get_db().execute(
            "SELECT COUNT(*) c FROM notifikasi WHERE nim=? AND dibaca=0",
            (session["nim"],)).fetchone()["c"]
    return {"unread_notif": unread, "tgl_id": tgl_id}


# =====================================================================
# BERANDA AWAL
# =====================================================================
@app.route("/")
def home():
    if session.get("role") == "mahasiswa":
        return redirect(url_for("beranda"))
    if session.get("role") == "pustakawan":
        return redirect(url_for("admin_dashboard"))
    return redirect(url_for("login"))


# =====================================================================
# AUTH (wireframe #1 Login)
# =====================================================================
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        role = request.form.get("role")
        db = get_db()
        if role == "mahasiswa":
            nim = request.form.get("nim", "").strip()
            sandi = request.form.get("password", "")
            row = db.execute("SELECT * FROM mahasiswa WHERE nim=?", (nim,)).fetchone()
            if row and check_password_hash(row["password_hash"], sandi) and row["status_aktif"]:
                session.clear()
                session.update(role="mahasiswa", nim=row["nim"], nama=row["nama"])
                return redirect(url_for("beranda"))
            flash("NIM atau kata sandi mahasiswa salah.", "danger")
        elif role == "pustakawan":
            username = request.form.get("username", "").strip()
            sandi = request.form.get("password", "")
            row = db.execute("SELECT * FROM pustakawan WHERE username=?", (username,)).fetchone()
            if row and check_password_hash(row["password_hash"], sandi):
                session.clear()
                session.update(role="pustakawan", id_pustakawan=row["id_pustakawan"], nama=row["nama"])
                return redirect(url_for("admin_dashboard"))
            flash("Username atau kata sandi pustakawan salah.", "danger")
        else:
            flash("Pilih jenis akun terlebih dahulu.", "warning")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/lupa-password", methods=["GET", "POST"])
def lupa_password():
    pesan = None
    if request.method == "POST":
        nim = request.form.get("nim", "").strip()
        db = get_db()
        row = db.execute("SELECT * FROM mahasiswa WHERE nim=?", (nim,)).fetchone()
        if not row:
            flash("NIM tidak terdaftar.", "danger")
        else:
            token = secrets.token_urlsafe(24)
            kadaluarsa = (datetime.now() + timedelta(hours=1)).isoformat(timespec="seconds")
            db.execute("INSERT INTO token_reset_password (nim, token, kadaluarsa, digunakan)"
                       " VALUES (?,?,?,0)", (nim, token, kadaluarsa))
            db.commit()
            pesan = (f"Token reset untuk NIM {nim}: {token}. "
                     "Tunjukkan token ini ke pustakawan untuk mereset kata sandi.")
    return render_template("lupa_password.html", pesan=pesan)


# =====================================================================
# MAHASISWA
# =====================================================================
def daftar_buku(q=None, kategori=None):
    db = get_db()
    sql = """SELECT b.*, k.nama_kategori,
       (SELECT COUNT(*) FROM eksemplar_buku e WHERE e.id_buku=b.id_buku AND e.status='tersedia') AS tersedia,
       (SELECT COUNT(*) FROM eksemplar_buku e WHERE e.id_buku=b.id_buku) AS total_eksemplar
       FROM buku b JOIN kategori_buku k ON k.id_kategori = b.id_kategori WHERE 1=1"""
    args = []
    if q:
        sql += " AND (b.judul LIKE ? OR b.penulis LIKE ?)"
        args += [f"%{q}%", f"%{q}%"]
    if kategori and kategori != "Semua":
        sql += " AND k.nama_kategori = ?"
        args.append(kategori)
    sql += " ORDER BY b.judul"
    return db.execute(sql, args).fetchall()


@app.route("/beranda")
@login_required
def beranda():
    cek_terlambat()
    q = request.args.get("q", "").strip()
    kat = request.args.get("kategori", "Semua")
    db = get_db()
    kategori_list = ["Semua"] + [r["nama_kategori"] for r in
                                 db.execute("SELECT nama_kategori FROM kategori_buku ORDER BY nama_kategori")]
    books = daftar_buku(q, kat)
    return render_template("beranda.html", books=books, q=q, kategori=kat, kategori_list=kategori_list)


@app.route("/buku/<int:id_buku>")
@login_required
def detail_buku(id_buku):
    db = get_db()
    book = db.execute("""SELECT b.*, k.nama_kategori,
       (SELECT COUNT(*) FROM eksemplar_buku e WHERE e.id_buku=b.id_buku AND e.status='tersedia') AS tersedia,
       (SELECT COUNT(*) FROM eksemplar_buku e WHERE e.id_buku=b.id_buku) AS total_eksemplar
       FROM buku b JOIN kategori_buku k ON k.id_kategori=b.id_kategori WHERE b.id_buku=?""",
                       (id_buku,)).fetchone()
    if not book:
        abort(404)
    return render_template("detail_buku.html", book=book)


@app.route("/buku/<int:id_buku>/pinjam", methods=["POST"])
@mahasiswa_required
def pinjam_buku(id_buku):
    db = get_db()
    nim = session["nim"]

    aktif = db.execute("SELECT COUNT(*) c FROM peminjaman WHERE nim=? AND status IN ('aktif','terlambat')",
                        (nim,)).fetchone()["c"]
    if aktif >= MAKS_PINJAMAN_AKTIF:
        flash(f"Maaf, maksimal {MAKS_PINJAMAN_AKTIF} buku pinjaman aktif.", "danger")
        return redirect(url_for("detail_buku", id_buku=id_buku))

    eks = db.execute("SELECT * FROM eksemplar_buku WHERE id_buku=? AND status='tersedia' "
                     "ORDER BY id_eksemplar LIMIT 1", (id_buku,)).fetchone()
    if not eks:
        flash("Stok eksemplar sedang habis.", "danger")
        return redirect(url_for("detail_buku", id_buku=id_buku))

    book = db.execute("SELECT judul FROM buku WHERE id_buku=?", (id_buku,)).fetchone()
    hari_ini = date.today()
    jatuh_tempo = hari_ini + timedelta(days=LOAN_DAYS)

    db.execute("INSERT INTO peminjaman (nim, id_eksemplar, id_pustakawan, tanggal_pinjam, jatuh_tempo, status)"
               " VALUES (?,?,?,?,?,'aktif')",
               (nim, eks["id_eksemplar"], DEFAULT_PUSTAKAWAN, hari_ini.isoformat(), jatuh_tempo.isoformat()))
    db.execute("UPDATE eksemplar_buku SET status='dipinjam' WHERE id_eksemplar=?", (eks["id_eksemplar"],))
    kirim_notif(nim, "peminjaman", "Buku berhasil dipinjam",
                f"\"{book['judul']}\" (kode {eks['kode_eksemplar']}). "
                f"Jatuh tempo {tgl_id(jatuh_tempo.isoformat())}.")
    db.commit()
    flash(f"Buku \"{book['judul']}\" berhasil dipinjam. Jatuh tempo {tgl_id(jatuh_tempo.isoformat())}.", "success")
    return redirect(url_for("riwayat"))


@app.route("/riwayat")
@mahasiswa_required
def riwayat():
    cek_terlambat()
    tab = request.args.get("tab", "aktif")
    db = get_db()
    base = """SELECT p.*, b.judul, b.penulis, e.kode_eksemplar, k.nama_kategori,
                     pg.tanggal_kembali, pg.denda, pg.kondisi_eksemplar
              FROM peminjaman p
              JOIN eksemplar_buku e ON e.id_eksemplar = p.id_eksemplar
              JOIN buku b ON b.id_buku = e.id_buku
              JOIN kategori_buku k ON k.id_kategori = b.id_kategori
              LEFT JOIN pengembalian pg ON pg.id_peminjaman = p.id_peminjaman
              WHERE p.nim = ?"""
    if tab == "selesai":
        raw = db.execute(base + " AND p.status='selesai' ORDER BY COALESCE(pg.tanggal_kembali,p.jatuh_tempo) DESC",
                         (session["nim"],)).fetchall()
        rows = [dict(r) for r in raw]
    else:
        tab = "aktif"
        raw = db.execute(base + " AND p.status IN ('aktif','terlambat') ORDER BY p.jatuh_tempo",
                         (session["nim"],)).fetchall()
        rows = []
        for r in raw:
            d = dict(r)
            d["terlambat_hari"] = max(0, (date.today() - date.fromisoformat(r["jatuh_tempo"])).days)
            rows.append(d)
    return render_template("riwayat.html", rows=rows, tab=tab)


@app.route("/pinjaman/<int:id_peminjaman>/perpanjang", methods=["POST"])
@mahasiswa_required
def perpanjang(id_peminjaman):
    db = get_db()
    row = db.execute("SELECT * FROM peminjaman WHERE id_peminjaman=? AND nim=?",
                     (id_peminjaman, session["nim"])).fetchone()
    if not row:
        abort(403)
    if row["status"] not in ("aktif", "terlambat"):
        flash("Hanya pinjaman aktif yang dapat diperpanjang.", "warning")
    elif row["jumlah_perpanjangan"] >= MAX_PERPANJANGAN:
        flash(f"Pinjaman ini sudah mencapai maksimal {MAX_PERPANJANGAN}x perpanjangan.", "danger")
    else:
        jatuh_baru = (date.fromisoformat(row["jatuh_tempo"]) + timedelta(days=LOAN_DAYS)).isoformat()
        db.execute("INSERT INTO perpanjangan (id_peminjaman, id_pustakawan, tanggal_perpanjang, jatuh_tempo_baru)"
                   " VALUES (?,?,?,?)", (id_peminjaman, DEFAULT_PUSTAKAWAN, date.today().isoformat(), jatuh_baru))
        db.execute("UPDATE peminjaman SET jatuh_tempo=?, jumlah_perpanjangan=jumlah_perpanjangan+1 "
                   "WHERE id_peminjaman=?", (jatuh_baru, id_peminjaman))
        kirim_notif(session["nim"], "perpanjangan", "Perpanjangan disetujui",
                    f"Jatuh tempo diperpanjang menjadi {tgl_id(jatuh_baru)}.")
        db.commit()
        flash(f"Jatuh tempo diperpanjang hingga {tgl_id(jatuh_baru)}.", "success")
    return redirect(url_for("riwayat", tab="aktif"))


@app.route("/notifikasi")
@mahasiswa_required
def notifikasi():
    db = get_db()
    rows = db.execute("SELECT * FROM notifikasi WHERE nim=? ORDER BY waktu_kirim DESC",
                      (session["nim"],)).fetchall()
    return render_template("notifikasi.html", rows=rows)


@app.route("/notifikasi/<int:id_notif>/baca", methods=["POST"])
@mahasiswa_required
def notif_baca(id_notif):
    db = get_db()
    db.execute("UPDATE notifikasi SET dibaca=1 WHERE id_notifikasi=? AND nim=?",
               (id_notif, session["nim"]))
    db.commit()
    return redirect(url_for("notifikasi"))


@app.route("/notifikasi/baca-semua", methods=["POST"])
@mahasiswa_required
def notif_baca_semua():
    db = get_db()
    db.execute("UPDATE notifikasi SET dibaca=1 WHERE nim=?", (session["nim"],))
    db.commit()
    return redirect(url_for("notifikasi"))


@app.route("/profil")
@login_required
def profil():
    db = get_db()
    if session["role"] == "mahasiswa":
        stats = db.execute("""SELECT
            (SELECT COUNT(*) FROM peminjaman WHERE nim=? AND status IN ('aktif','terlambat')) AS aktif,
            (SELECT COUNT(*) FROM peminjaman WHERE nim=? AND status='selesai') AS selesai""",
                           (session["nim"], session["nim"])).fetchone()
        user = db.execute("SELECT * FROM mahasiswa WHERE nim=?", (session["nim"],)).fetchone()
        return render_template("profil.html", user=user, stats=stats)
    user = db.execute("SELECT * FROM pustakawan WHERE id_pustakawan=?",
                      (session["id_pustakawan"],)).fetchone()
    return render_template("profil.html", user=user, stats=None)


# =====================================================================
# PUSTAKAWAN
# =====================================================================
@app.route("/admin")
@pustakawan_required
def admin_dashboard():
    cek_terlambat()
    db = get_db()
    stats = db.execute("""SELECT
        (SELECT COUNT(*) FROM buku) AS total_buku,
        (SELECT COUNT(*) FROM eksemplar_buku WHERE status='tersedia') AS tersedia,
        (SELECT COUNT(*) FROM peminjaman WHERE status IN ('aktif','terlambat')) AS aktif,
        (SELECT COALESCE(SUM(denda),0) FROM pengembalian) AS total_denda""").fetchone()
    aktif = db.execute("""SELECT p.*, m.nama, m.nim, b.judul, e.kode_eksemplar
        FROM peminjaman p
        JOIN mahasiswa m ON m.nim=p.nim
        JOIN eksemplar_buku e ON e.id_eksemplar=p.id_eksemplar
        JOIN buku b ON b.id_buku=e.id_buku
        WHERE p.status IN ('aktif','terlambat') ORDER BY p.jatuh_tempo""").fetchall()
    return render_template("admin_dashboard.html", stats=stats, aktif=aktif)


@app.route("/admin/buku")
@pustakawan_required
def admin_buku():
    db = get_db()
    rows = db.execute("""SELECT b.*, k.nama_kategori,
        (SELECT COUNT(*) FROM eksemplar_buku e WHERE e.id_buku=b.id_buku AND e.status='tersedia') AS tersedia,
        (SELECT COUNT(*) FROM eksemplar_buku e WHERE e.id_buku=b.id_buku) AS total_eksemplar
        FROM buku b JOIN kategori_buku k ON k.id_kategori=b.id_kategori
        ORDER BY b.judul""").fetchall()
    kategori = db.execute("SELECT * FROM kategori_buku ORDER BY nama_kategori").fetchall()
    return render_template("admin_buku.html", rows=rows, kategori=kategori)


def _kategori_dari_form(db):
    baru = request.form.get("kategori_baru", "").strip()
    if baru:
        db.execute("INSERT OR IGNORE INTO kategori_buku (nama_kategori) VALUES (?)", (baru,))
        row = db.execute("SELECT id_kategori FROM kategori_buku WHERE nama_kategori=?", (baru,)).fetchone()
        return row["id_kategori"]
    return int(request.form["id_kategori"])


@app.route("/admin/buku/tambah", methods=["GET", "POST"])
@pustakawan_required
def admin_buku_tambah():
    db = get_db()
    if request.method == "POST":
        id_kategori = _kategori_dari_form(db)
        db.execute("""INSERT INTO buku (id_kategori, judul, penulis, tahun_terbit, penerbit, sinopsis, lokasi_rak)
                      VALUES (?,?,?,?,?,?,?)""",
                   (id_kategori, request.form["judul"].strip(), request.form["penulis"].strip(),
                    int(request.form["tahun_terbit"])), request.form.get("penerbit", "").strip(),
                   request.form.get("sinopsis", "").strip(), request.form.get("lokasi_rak", "").strip())
        db.commit()
        flash("Buku baru ditambahkan.", "success")
        return redirect(url_for("admin_buku"))
    kategori = db.execute("SELECT * FROM kategori_buku ORDER BY nama_kategori").fetchall()
    return render_template("admin_buku_form.html", buku=None, kategori=kategori)


@app.route("/admin/buku/<int:id_buku>/edit", methods=["GET", "POST"])
@pustakawan_required
def admin_buku_edit(id_buku):
    db = get_db()
    buku = db.execute("SELECT * FROM buku WHERE id_buku=?", (id_buku,)).fetchone()
    if not buku:
        abort(404)
    if request.method == "POST":
        id_kategori = _kategori_dari_form(db)
        db.execute("""UPDATE buku SET id_kategori=?, judul=?, penulis=?, tahun_terbit=?,
                      penerbit=?, sinopsis=?, lokasi_rak=? WHERE id_buku=?""",
                   (id_kategori, request.form["judul"].strip(), request.form["penulis"].strip(),
                    int(request.form["tahun_terbit"])), request.form.get("penerbit", "").strip(),
                   request.form.get("sinopsis", "").strip(), request.form.get("lokasi_rak", "").strip(), id_buku)
        db.commit()
        flash("Data buku diperbarui.", "success")
        return redirect(url_for("admin_buku"))
    kategori = db.execute("SELECT * FROM kategori_buku ORDER BY nama_kategori").fetchall()
    return render_template("admin_buku_form.html", buku=buku, kategori=kategori)


@app.route("/admin/buku/<int:id_buku>/hapus", methods=["POST"])
@pustakawan_required
def admin_buku_hapus(id_buku):
    db = get_db()
    dipakai = db.execute("""SELECT COUNT(*) c FROM peminjaman p
        JOIN eksemplar_buku e ON e.id_eksemplar=p.id_eksemplar WHERE e.id_buku=?""",
                         (id_buku,)).fetchone()["c"]
    if dipakai:
        flash("Buku tidak bisa dihapus karena sudah ada riwayat peminjaman.", "danger")
    else:
        db.execute("DELETE FROM eksemplar_buku WHERE id_buku=?", (id_buku,))
        db.execute("DELETE FROM buku WHERE id_buku=?", (id_buku,))
        db.commit()
        flash("Buku dihapus.", "success")
    return redirect(url_for("admin_buku"))


@app.route("/admin/buku/<int:id_buku>/eksemplar", methods=["GET", "POST"])
@pustakawan_required
def admin_eksemplar(id_buku):
    db = get_db()
    buku = db.execute("SELECT * FROM buku WHERE id_buku=?", (id_buku,)).fetchone()
    if not buku:
        abort(404)
    if request.method == "POST":
        count = db.execute("SELECT COUNT(*) c FROM eksemplar_buku WHERE id_buku=?", (id_buku,)).fetchone()["c"]
        kode = f"B{id_buku}-{count + 1:02d}"
        db.execute("INSERT INTO eksemplar_buku (id_buku, kode_eksemplar, status, kondisi) VALUES (?,?,?,?)",
                   (id_buku, kode, request.form.get("status", "tersedia"), request.form.get("kondisi", "baik")))
        db.commit()
        flash(f"Eksemplar {kode} ditambahkan.", "success")
        return redirect(url_for("admin_eksemplar", id_buku=id_buku))
    rows = db.execute("SELECT * FROM eksemplar_buku WHERE id_buku=? ORDER BY kode_eksemplar",
                      (id_buku,)).fetchall()
    return render_template("admin_eksemplar.html", buku=buku, rows=rows)


@app.route("/admin/eksemplar/<int:id_eks>/hapus", methods=["POST"])
@pustakawan_required
def admin_eksemplar_hapus(id_eks):
    db = get_db()
    row = db.execute("SELECT * FROM eksemplar_buku WHERE id_eksemplar=?", (id_eks,)).fetchone()
    if row and row["status"] != "dipinjam":
        db.execute("DELETE FROM eksemplar_buku WHERE id_eksemplar=?", (id_eks,))
        db.commit()
        flash("Eksemplar dihapus.", "success")
    else:
        flash("Eksemplar yang sedang dipinjam tidak dapat dihapus.", "danger")
    return redirect(url_for("admin_eksemplar", id_buku=row["id_buku"]))


@app.route("/admin/pengembalian", methods=["GET", "POST"])
@pustakawan_required
def admin_pengembalian():
    cek_terlambat()
    db = get_db()
    today = date.today()
    raw = db.execute("""SELECT p.*, m.nama, m.nim, b.judul, b.id_buku, e.kode_eksemplar, e.id_eksemplar
        FROM peminjaman p
        JOIN mahasiswa m ON m.nim=p.nim
        JOIN eksemplar_buku e ON e.id_eksemplar=p.id_eksemplar
        JOIN buku b ON b.id_buku=e.id_buku
        WHERE p.status IN ('aktif','terlambat') ORDER BY p.jatuh_tempo""").fetchall()
    rows = []
    for r in raw:
        d = dict(r)
        d["late_days"] = max(0, (today - date.fromisoformat(r["jatuh_tempo"])).days)
        rows.append(d)
    return render_template("admin_pengembalian.html", rows=rows, today=today,
                           denda_per_hari=DENDA_PER_HARI)


@app.route("/admin/pengembalian/<int:id_peminjaman>/proses", methods=["POST"])
@pustakawan_required
def admin_proses_kembali(id_peminjaman):
    db = get_db()
    row = db.execute("""SELECT p.*, e.id_eksemplar FROM peminjaman p
        JOIN eksemplar_buku e ON e.id_eksemplar=p.id_eksemplar WHERE p.id_peminjaman=?""",
                     (id_peminjaman,)).fetchone()
    if not row or row["status"] not in ("aktif", "terlambat"):
        flash("Data pinjaman tidak valid.", "danger")
        return redirect(url_for("admin_pengembalian"))

    today = date.today()
    jatuh = date.fromisoformat(row["jatuh_tempo"])
    selisih = (today - jatuh).days
    denda = max(0, selisih) * DENDA_PER_HARI if selisih > 0 else 0
    kondisi = request.form.get("kondisi", "baik")
    catatan = request.form.get("catatan", "").strip()

    db.execute("""INSERT INTO pengembalian (id_peminjaman, id_pustakawan, tanggal_kembali,
                   kondisi_eksemplar, denda, status_lunas, catatan) VALUES (?,?,?,?,?,?,?)""",
               (id_peminjaman, session["id_pustakawan"], today.isoformat(), kondisi, denda,
                1 if denda == 0 else 0, catatan))
    db.execute("UPDATE peminjaman SET status='selesai' WHERE id_peminjaman=?", (id_peminjaman,))
    if kondisi == "baik":
        db.execute("UPDATE eksemplar_buku SET status='tersedia', kondisi='baik' WHERE id_eksemplar=?",
                   (row["id_eksemplar"],))
    else:
        db.execute("UPDATE eksemplar_buku SET status=?, kondisi=? WHERE id_eksemplar=?",
                   (kondisi, kondisi, row["id_eksemplar"]))
    kirim_notif(row["nim"], "pengembalian", "Buku dikembalikan",
                f"Pengembalian dicatat pustakawan. Denda Rp {denda:,.0f}." if denda > 0
                else "Pengembalian dicatat. Terima kasih sudah mengembalikan tepat waktu.")
    db.commit()
    flash(f"Pengembalian diproses. Denda Rp {denda:,.0f}.", "success")
    return redirect(url_for("admin_pengembalian"))


@app.route("/admin/laporan")
@pustakawan_required
def admin_laporan():
    db = get_db()
    dari = request.args.get("dari", "")
    sampai = request.args.get("sampai", "")
    sql = """SELECT p.id_peminjaman, p.tanggal_pinjam, p.jatuh_tempo, p.status,
                    m.nim, m.nama, b.judul, pg.tanggal_kembali, pg.denda, pg.kondisi_eksemplar
             FROM peminjaman p
             JOIN mahasiswa m ON m.nim=p.nim
             JOIN eksemplar_buku e ON e.id_eksemplar=p.id_eksemplar
             JOIN buku b ON b.id_buku=e.id_buku
             LEFT JOIN pengembalian pg ON pg.id_peminjaman=p.id_peminjaman
             WHERE 1=1"""
    args = []
    if dari:
        sql += " AND p.tanggal_pinjam >= ?"; args.append(dari)
    if sampai:
        sql += " AND p.tanggal_pinjam <= ?"; args.append(sampai)
    sql += " ORDER BY p.tanggal_pinjam DESC"
    rows = db.execute(sql, args).fetchall()
    total_denda = sum(r["denda"] or 0 for r in rows)
    dikembalikan = sum(1 for r in rows if r["tanggal_kembali"])
    return render_template("admin_laporan.html", rows=rows, dari=dari, sampai=sampai,
                           total_denda=total_denda, dikembalikan=dikembalikan,
                           total_transaksi=len(rows))


# =====================================================================
# JALANKAN
# =====================================================================
with app.app_context():
    init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)