"""
Koneksi ke Neon Postgres (lewat integrasi Vercel Postgres/Neon).
Semua data sheet disimpan sebagai JSONB: 'original' (snapshot upload, read-only)
dan 'working' (versi yang boleh dimanipulasi user). File lokal user TIDAK PERNAH disentuh.
"""
import os
import json
import hashlib
import threading
from collections import OrderedDict
import time
import logging
import uuid
from datetime import datetime, timezone

import psycopg2
import psycopg2.extensions
import psycopg2.extras
from flask import g, has_app_context

DATABASE_URL = (
    os.environ.get("DATABASE_URL")
    or os.environ.get("POSTGRES_URL")
    or os.environ.get("POSTGRES_PRISMA_URL")
)


# Isi password_hash untuk akun Google. Bukan hash yang valid -> tidak pernah cocok dengan kata sandi
# apa pun; awalan "!" = akun terkunci untuk login kata sandi (konvensi Unix). Akun Google masuk
# hanya lewat tombol Google, kata sandinya dikelola Google. Kalau kelak user membuat kata sandi
# sendiri, nilai ini diganti hash asli.
GOOGLE_NO_PASSWORD = "!google-oauth"


# Migrasi kolom ringan yang dijalankan otomatis sekali per proses (idempoten).
# Tujuannya: setiap kali kolom baru ditambah di kode, database Neon menyusul sendiri
# tanpa harus membuka /api/_init-db manual. Kalau tabel belum ada (DB baru), dilewati
# diam-diam dan init_db() yang membuatnya.
_SCHEMA_MIGRATIONS = (
    "CREATE TABLE IF NOT EXISTS feedback_images (id BIGSERIAL PRIMARY KEY, feedback_id BIGINT NOT NULL, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS feedback (id BIGSERIAL PRIMARY KEY, user_id TEXT, kind TEXT NOT NULL, message TEXT NOT NULL, steps TEXT, rating INTEGER, created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS formula_columns JSONB NOT NULL DEFAULT '{}'",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS formula_cells JSONB NOT NULL DEFAULT '{}'",
    "ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS rating SMALLINT",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS row_order_dirty BOOLEAN NOT NULL DEFAULT false",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS column_letters JSONB NOT NULL DEFAULT '{}'",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS original_meta JSONB NOT NULL DEFAULT '{}'",
    "ALTER TABLE files ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'upload'",
    "ALTER TABLE files ADD COLUMN IF NOT EXISTS content_hash TEXT",
    "ALTER TABLE files ADD COLUMN IF NOT EXISTS source_key TEXT",
    "CREATE INDEX IF NOT EXISTS idx_files_session_hash ON files(session_id, content_hash)",
    "CREATE INDEX IF NOT EXISTS idx_files_session_srckey ON files(session_id, source_key)",
    """CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            google_sub TEXT NOT NULL UNIQUE,
            email TEXT NOT NULL,
            name TEXT,
            picture TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_login_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )""",
    "CREATE INDEX IF NOT EXISTS idx_users_email ON users(lower(email))",
    "ALTER TABLE users ALTER COLUMN google_sub DROP NOT NULL",
    "ALTER TABLE users ALTER COLUMN email DROP NOT NULL",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS username TEXT",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash TEXT",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS failed_attempts INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS locked_until TIMESTAMPTZ",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username ON users(username) WHERE username IS NOT NULL",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS provider TEXT",
    "UPDATE users SET provider = CASE WHEN password_hash IS NOT NULL THEN 'manual' ELSE 'google' END WHERE provider IS NULL",
    # Pembeda akun manual vs Google kini kolom `provider` (bukan isi password_hash)
    "DROP INDEX IF EXISTS idx_users_email_manual",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_manual_v2 ON users(lower(email)) WHERE provider = 'manual'",
    # Akun Google lama: isi password_hash dengan penanda "terkunci" (bukan hash asli, tidak bisa dipakai login)
    "UPDATE users SET password_hash = '" + GOOGLE_NO_PASSWORD + "' WHERE provider = 'google' AND password_hash IS NULL",
    "CREATE TABLE IF NOT EXISTS rate_limits (key TEXT NOT NULL, bucket TEXT NOT NULL, window_id BIGINT NOT NULL, count INTEGER NOT NULL DEFAULT 0, expires_at TIMESTAMPTZ NOT NULL, PRIMARY KEY (key, bucket, window_id))",
    "CREATE INDEX IF NOT EXISTS idx_rate_limits_exp ON rate_limits(expires_at)",
    "CREATE TABLE IF NOT EXISTS usage_events (id BIGSERIAL PRIMARY KEY, user_id TEXT, session_id TEXT, kind TEXT NOT NULL, credits INTEGER NOT NULL DEFAULT 0, tokens_in INTEGER, tokens_out INTEGER, model TEXT, provider TEXT, file_id TEXT, ok BOOLEAN NOT NULL DEFAULT true, created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_usage_user ON usage_events(user_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_usage_session ON usage_events(session_id, created_at)",
    # Token lupa kata sandi (yang disimpan hanya hash-nya)
    "CREATE TABLE IF NOT EXISTS password_resets (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires_at TIMESTAMPTZ NOT NULL)",
    # Pendaftaran manual yang menunggu klik tautan verifikasi email (akun baru dibuat setelah diverifikasi)
    "CREATE TABLE IF NOT EXISTS pending_registrations (token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL, password_hash TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), expires_at TIMESTAMPTZ NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_pending_reg_email ON pending_registrations(lower(email))",
    # pendaftar Google juga wajib klik tautan email: tanpa username/kata sandi, dengan identitas Google
    "ALTER TABLE pending_registrations ADD COLUMN IF NOT EXISTS google_sub TEXT",
    "ALTER TABLE pending_registrations ADD COLUMN IF NOT EXISTS picture TEXT",
    "ALTER TABLE pending_registrations ALTER COLUMN username DROP NOT NULL",
    "ALTER TABLE pending_registrations ALTER COLUMN password_hash DROP NOT NULL",
)
_schema_ready = False


# Kode galat Postgres yang sifatnya sementara: tabel belum ada (DB baru), lock timeout, deadlock.
# Hanya ini yang membuat migrasi diulang di koneksi berikutnya.
_RETRYABLE_PGCODES = {"42P01", "55P03", "40001", "40P01"}


_initializing = False  # cegah init_db() memanggil dirinya sendiri lewat get_conn()

# Penanda versi skema: daftar migrasi di-hash, dan hash terakhir yang sukses disimpan di tabel
# schema_version. Server baru yang "bangun" (cold start) cukup membaca 1 baris itu, bukan menjalankan
# puluhan perintah ALTER/CREATE yang menyentuh database (dan menahannya tetap menyala).
_SCHEMA_HASH = hashlib.sha1("\n".join(_SCHEMA_MIGRATIONS).encode("utf-8")).hexdigest()[:16]


def _schema_is_current(conn):
    try:
        cur = conn.cursor()
        cur.execute("SELECT hash FROM schema_version WHERE id = 1")
        row = cur.fetchone()
        cur.close()
        conn.rollback()
        return bool(row) and row[0] == _SCHEMA_HASH
    except psycopg2.Error:
        conn.rollback()  # tabel penanda belum ada (database baru / belum pernah dimigrasi)
        return False


def _mark_schema_current(conn):
    try:
        cur = conn.cursor()
        cur.execute("CREATE TABLE IF NOT EXISTS schema_version (id INT PRIMARY KEY, hash TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now())")
        cur.execute(
            "INSERT INTO schema_version (id, hash) VALUES (1, %s) "
            "ON CONFLICT (id) DO UPDATE SET hash = EXCLUDED.hash, updated_at = now()",
            (_SCHEMA_HASH,),
        )
        conn.commit()
        cur.close()
    except psycopg2.Error:
        conn.rollback()  # penanda gagal ditulis: tidak fatal, migrasi hanya diulang di cold start berikutnya


def _ensure_schema(conn, allow_init=True):
    """Jalankan migrasi ringan. Jalur cepat: semua dalam satu transaksi (SET LOCAL, aman untuk pooler Neon).
    Kalau gagal PERMANEN (mis. indeks unik terbentur data ganda), diulang per perintah supaya satu
    perintah rusak tidak memblokir sisanya dan migrasi tidak diulang di setiap koneksi. Gagal sementara
    (tabel belum ada / lock timeout) -> dicoba lagi di koneksi berikutnya. Kegagalan dicatat di log."""
    global _schema_ready
    log = logging.getLogger(__name__)
    if _schema_is_current(conn):
        _schema_ready = True
        return
    try:
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '3s'")
        for stmt in _SCHEMA_MIGRATIONS:
            cur.execute(stmt)
        conn.commit()
        cur.close()
        _mark_schema_current(conn)
        _schema_ready = True
        return
    except psycopg2.Error as e:
        conn.rollback()
        code = getattr(e, "pgcode", None)
        if code == "42P01":
            # Database baru/kosong: buat tabel inti (init_db) otomatis sekali, lalu ulangi migrasi.
            # Jadi pindah ke database baru cukup ganti DATABASE_URL, tanpa langkah manual.
            global _initializing
            if allow_init and not _initializing:
                _initializing = True
                try:
                    init_db()
                except Exception:
                    log.exception("Pembuatan tabel awal gagal")
                finally:
                    _initializing = False
                return _ensure_schema(conn, allow_init=False)
            return
        if code in _RETRYABLE_PGCODES:
            return  # coba lagi di koneksi berikutnya
    except Exception:
        conn.rollback()
        log.exception("Migrasi skema gagal")
        return

    retry = False
    for stmt in _SCHEMA_MIGRATIONS:
        try:
            cur = conn.cursor()
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute(stmt)
            conn.commit()
            cur.close()
        except psycopg2.Error as e:
            conn.rollback()
            if getattr(e, "pgcode", None) in _RETRYABLE_PGCODES:
                retry = True
            else:
                log.error("Migrasi skema dilewati (%s): %s | %s", getattr(e, "pgcode", "?"),
                          stmt[:90].replace("\n", " "), str(e).splitlines()[0] if str(e) else "")
    if not retry:
        _mark_schema_current(conn)
        _schema_ready = True


class _Shared:
    """Satu koneksi nyata yang dipakai bergantian oleh semua query dalam SATU request."""

    def __init__(self, raw):
        self.raw = raw
        self.in_use = False
        self.last_used = time.monotonic()

    def usable(self):
        """Koneksi masih hidup? Kalau lama menganggur (mis. menunggu balasan AI), uji dulu dengan SELECT 1."""
        if self.raw.closed:
            return False
        if time.monotonic() - self.last_used > 20:
            try:
                cur = self.raw.cursor()
                cur.execute("SELECT 1")
                cur.close()
                self.raw.rollback()
            except Exception:
                return False
        return True

    def release(self):
        try:
            if not self.raw.closed:
                if self.raw.status != psycopg2.extensions.STATUS_READY:
                    self.raw.rollback()  # sama seperti close() biasa: perubahan yang belum di-commit dibuang
                if self.raw.autocommit:
                    self.raw.autocommit = False
        except Exception:
            pass
        self.in_use = False
        self.last_used = time.monotonic()


class _Handle:
    """Pegangan sekali pakai ke koneksi bersama. Dipakai persis seperti koneksi biasa, tetapi close()
    hanya mengembalikannya ke request (koneksi nyata ditutup di akhir request). Dua kali close() aman."""

    __slots__ = ("_shared", "_released")

    def __init__(self, shared):
        object.__setattr__(self, "_shared", shared)
        object.__setattr__(self, "_released", False)

    def __getattr__(self, name):
        return getattr(self._shared.raw, name)

    def __setattr__(self, name, value):
        setattr(self._shared.raw, name, value)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self._shared.raw.__exit__(exc_type, exc, tb)  # commit / rollback seperti `with conn:` biasa
        return False

    def close(self):
        if not self._released:
            object.__setattr__(self, "_released", True)
            self._shared.release()


def _safe_close(conn):
    try:
        conn.close()
    except Exception:
        pass


def close_request_conn(exc=None):
    """Dipasang sebagai app.teardown_appcontext: tutup koneksi bersama saat request selesai."""
    shared = g.pop("_tk_conn", None)
    if shared is not None:
        _safe_close(shared.raw)


def get_conn():
    """Di dalam request Flask: satu koneksi dipakai ulang untuk semua query request itu (hemat waktu
    database menyala dan jumlah koneksi). Panggilan bersarang (koneksi sedang dipegang fungsi lain) dan
    pemanggilan di luar request (thread latar, skrip) tetap mendapat koneksi baru yang terpisah."""
    if not has_app_context():
        return _new_conn()
    shared = g.get("_tk_conn")
    if shared is not None and shared.in_use:
        return _new_conn()
    if shared is None or not shared.usable():
        if shared is not None:
            _safe_close(shared.raw)
        fresh = _Shared(_new_conn())
        stale = g.get("_tk_conn")  # mungkin terisi selama pembuatan tabel awal (init_db)
        if stale is not None and stale is not shared:
            _safe_close(stale.raw)
        g._tk_conn = shared = fresh
    shared.in_use = True
    return _Handle(shared)


def _new_conn():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL / POSTGRES_URL belum di-set di environment variable")
    # Neon (scale-to-zero) kadang menolak/memutus koneksi pertama: coba lagi sebentar sebelum menyerah
    last_err = None
    for attempt in range(3):
        try:
            conn = psycopg2.connect(DATABASE_URL, sslmode="require", connect_timeout=8)
            break
        except psycopg2.OperationalError as e:
            last_err = e
            time.sleep(0.4 * (attempt + 1))
    else:
        raise last_err
    if not _schema_ready:
        _ensure_schema(conn)
    return conn


def init_db():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS files (
            id UUID PRIMARY KEY,
            session_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            sheet_names JSONB NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'ready',
            uploaded_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE IF NOT EXISTS sheets (
            file_id UUID NOT NULL REFERENCES files(id) ON DELETE CASCADE,
            sheet_name TEXT NOT NULL,
            original_data JSONB NOT NULL,
            working_data JSONB NOT NULL,
            columns JSONB NOT NULL DEFAULT '[]',
            formula_columns JSONB NOT NULL DEFAULT '{}',
            formula_cells JSONB NOT NULL DEFAULT '{}',
            row_order_dirty BOOLEAN NOT NULL DEFAULT false,
            column_letters JSONB NOT NULL DEFAULT '{}',
            original_meta JSONB NOT NULL DEFAULT '{}',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (file_id, sheet_name)
        );

        ALTER TABLE sheets ADD COLUMN IF NOT EXISTS formula_columns JSONB NOT NULL DEFAULT '{}';
        ALTER TABLE sheets ADD COLUMN IF NOT EXISTS formula_cells JSONB NOT NULL DEFAULT '{}';
        ALTER TABLE sheets ADD COLUMN IF NOT EXISTS row_order_dirty BOOLEAN NOT NULL DEFAULT false;
        ALTER TABLE sheets ADD COLUMN IF NOT EXISTS column_letters JSONB NOT NULL DEFAULT '{}';
        ALTER TABLE sheets ADD COLUMN IF NOT EXISTS original_meta JSONB NOT NULL DEFAULT '{}';
        ALTER TABLE files ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'upload';
        ALTER TABLE files ADD COLUMN IF NOT EXISTS content_hash TEXT;
        ALTER TABLE files ADD COLUMN IF NOT EXISTS source_key TEXT;

        CREATE TABLE IF NOT EXISTS chat_messages (
            id SERIAL PRIMARY KEY,
            session_id TEXT NOT NULL,
            file_id UUID NOT NULL REFERENCES files(id) ON DELETE CASCADE,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS rating SMALLINT;

        CREATE INDEX IF NOT EXISTS idx_files_session ON files(session_id);
        CREATE INDEX IF NOT EXISTS idx_chat_file ON chat_messages(file_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_files_session_hash ON files(session_id, content_hash);
        CREATE INDEX IF NOT EXISTS idx_files_session_srckey ON files(session_id, source_key);

        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            google_sub TEXT NOT NULL UNIQUE,
            email TEXT NOT NULL,
            name TEXT,
            picture TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_login_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS idx_users_email ON users(lower(email));
        ALTER TABLE users ALTER COLUMN google_sub DROP NOT NULL;
        ALTER TABLE users ALTER COLUMN email DROP NOT NULL;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS username TEXT;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash TEXT;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS failed_attempts INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS locked_until TIMESTAMPTZ;
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username ON users(username) WHERE username IS NOT NULL;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS provider TEXT;
        DROP INDEX IF EXISTS idx_users_email_manual;
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_manual_v2 ON users(lower(email)) WHERE provider = 'manual';

        CREATE TABLE IF NOT EXISTS rate_limits (
            key TEXT NOT NULL, bucket TEXT NOT NULL, window_id BIGINT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0, expires_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (key, bucket, window_id)
        );
        CREATE INDEX IF NOT EXISTS idx_rate_limits_exp ON rate_limits(expires_at);
        CREATE TABLE IF NOT EXISTS usage_events (
            id BIGSERIAL PRIMARY KEY, user_id TEXT, session_id TEXT, kind TEXT NOT NULL,
            credits INTEGER NOT NULL DEFAULT 0, tokens_in INTEGER, tokens_out INTEGER,
            model TEXT, provider TEXT, file_id TEXT, ok BOOLEAN NOT NULL DEFAULT true,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS idx_usage_user ON usage_events(user_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_usage_session ON usage_events(session_id, created_at);
        CREATE TABLE IF NOT EXISTS password_resets (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires_at TIMESTAMPTZ NOT NULL);
        CREATE TABLE IF NOT EXISTS pending_registrations (token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL, password_hash TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), expires_at TIMESTAMPTZ NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_pending_reg_email ON pending_registrations(lower(email));
        ALTER TABLE pending_registrations ADD COLUMN IF NOT EXISTS google_sub TEXT;
        ALTER TABLE pending_registrations ADD COLUMN IF NOT EXISTS picture TEXT;
        ALTER TABLE pending_registrations ALTER COLUMN username DROP NOT NULL;
        ALTER TABLE pending_registrations ALTER COLUMN password_hash DROP NOT NULL;
        """
    )
    conn.commit()
    cur.close()
    conn.close()


# ---------- Users (login Google) ----------

def username_from_email(email):
    """Username dari bagian sebelum '@' di email (mis. budi.santoso+kerja@gmail.com -> budi.santoso).
    Disesuaikan dgn aturan username aplikasi: huruf kecil/angka/titik/garis bawah, 3-30 karakter."""
    import re as _re
    local = (email or "").split("@")[0].split("+")[0].lower()
    base = _re.sub(r"[^a-z0-9_.]", "", local).strip("._")
    if len(base) < 3:
        base = "user" + base
    return base[:24]  # sisakan ruang untuk angka pembeda bila bentrok


def assign_username(user_id, email):
    """Isi username akun (yang masih kosong) dari email. Bila sudah dipakai orang lain,
    ditambah angka: budi, budi2, budi3, ... Aman dari balapan karena dijaga indeks unik di database."""
    import secrets as _secrets
    base = username_from_email(email)
    candidates = [base] + [f"{base}{n}" for n in range(2, 60)] + [f"{base}{_secrets.token_hex(3)}"]
    conn = get_conn()
    cur = conn.cursor()
    try:
        for cand in candidates:
            try:
                cur.execute(
                    "UPDATE users SET username=%s WHERE id=%s AND username IS NULL RETURNING username",
                    (cand, user_id),
                )
                row = cur.fetchone()
                conn.commit()
                if row:
                    return row[0]
                # tidak ada baris yang berubah: username sudah terisi (mis. oleh login lain bersamaan)
                cur.execute("SELECT username FROM users WHERE id=%s", (user_id,))
                got = cur.fetchone()
                return got[0] if got else None
            except Exception as e:
                conn.rollback()
                if getattr(e, "pgcode", None) != "23505":  # 23505 = unique_violation -> coba kandidat berikutnya
                    raise
        return None
    finally:
        cur.close()
        conn.close()


def upsert_user(google_sub, email, name, picture):
    """Daftar lewat Google bila akun belum ada, atau perbarui profil bila sudah ada (masuk).
    Identitas dikunci ke `sub` Google, bukan email, karena email bisa berubah.

    Akun Google: provider='google', username otomatis dari email, dan password_hash berisi penanda
    terkunci (GOOGLE_NO_PASSWORD), bukan hash asli: kata sandinya dikelola Google, user selalu
    masuk lewat tombol Google."""
    import uuid as _uuid
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        """
        INSERT INTO users (id, google_sub, email, name, picture, provider, password_hash)
        VALUES (%s,%s,%s,%s,%s,'google',%s)
        ON CONFLICT (google_sub) DO UPDATE
           SET email=EXCLUDED.email, name=EXCLUDED.name, picture=EXCLUDED.picture,
               provider=COALESCE(users.provider, 'google'),
               password_hash=COALESCE(users.password_hash, EXCLUDED.password_hash),
               last_login_at=now()
        RETURNING id, username, email, name, picture, (xmax = 0) AS is_new
        """,
        (str(_uuid.uuid4()), google_sub, email, name, picture, GOOGLE_NO_PASSWORD),
    )
    row = dict(cur.fetchone())
    conn.commit()
    cur.close()
    conn.close()
    if not row.get("username"):  # akun baru, atau akun Google lama yang belum punya username
        row["username"] = assign_username(row["id"], email)
    return row


def find_user_by_google_sub(google_sub):
    """Cari akun lewat identitas Google (`sub`). Dipakai /login untuk menolak akun yang belum daftar."""
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("SELECT id FROM users WHERE google_sub=%s", (google_sub,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return dict(row) if row else None


def get_user(user_id):
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        "SELECT id, username, email, name, picture, provider, "
        "(password_hash IS NOT NULL AND password_hash NOT LIKE '!%%') AS has_password "
        "FROM users WHERE id=%s",
        (user_id,),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return dict(row) if row else None


def find_manual_account_by_email(email):
    """True bila ada akun daftar-manual (username + kata sandi, belum tertaut Google) dengan email ini.
    Dipakai sisi Google: email yang sama tidak boleh membuat akun kedua (data pengguna jadi dobel)."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT 1 FROM users WHERE lower(email)=%s AND provider='manual' AND google_sub IS NULL LIMIT 1",
            (email.lower(),),
        )
        found = cur.fetchone() is not None
        cur.close()
        return found
    finally:
        conn.close()


def find_register_conflict(username, email):
    """Cek bentrok sebelum daftar manual. Mengembalikan kode error atau None:
    username_taken  -> username sudah dipakai
    email_taken     -> email sudah dipakai akun manual lain
    email_google    -> email itu sudah terdaftar lewat Google (arahkan user ke tombol Google)"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM users WHERE username=%s", (username,))
    if cur.fetchone():
        code = "username_taken"
    else:
        cur.execute(
            "SELECT (password_hash IS NOT NULL AND password_hash NOT LIKE '!%%') FROM users WHERE lower(email)=%s "
            "ORDER BY (password_hash IS NOT NULL AND password_hash NOT LIKE '!%%') DESC LIMIT 1",
            (email,),
        )
        row = cur.fetchone()
        code = None if not row else ("email_taken" if row[0] else "email_google")
    cur.close()
    conn.close()
    return code


def create_manual_user(username, name, email, password_hash):
    """Daftar manual (username + email + kata sandi). Mengembalikan user, atau None bila bentrok
    (mis. dua orang mendaftar bersamaan dengan username/email yang sama)."""
    import uuid as _uuid
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        """
        INSERT INTO users (id, username, email, name, password_hash, provider)
        VALUES (%s,%s,%s,%s,%s,'manual')
        ON CONFLICT DO NOTHING
        RETURNING id, username, email, name, picture
        """,
        (str(_uuid.uuid4()), username, email, name, password_hash),
    )
    row = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return dict(row) if row else None


def create_pending_registration(token_hash, username, name, email, password_hash, minutes, google_sub=None, picture=None):
    """Simpan pendaftaran yang menunggu verifikasi email. Data lama untuk email yang sama (dan yang
    sudah kedaluwarsa) dibuang, jadi mendaftar ulang = tautan lama mati dan tautan baru berlaku."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM pending_registrations WHERE lower(email)=%s OR expires_at < now()", (email.lower(),))
        cur.execute(
            "INSERT INTO pending_registrations (token_hash, username, name, email, password_hash, google_sub, picture, expires_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s, now() + make_interval(mins => %s))",
            (token_hash, username, name, email, password_hash, google_sub, picture, minutes),
        )
        conn.commit()
        cur.close()
    finally:
        conn.close()


def delete_pending_registration(token_hash):
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM pending_registrations WHERE token_hash=%s", (token_hash,))
        conn.commit()
        cur.close()
    finally:
        conn.close()


def get_pending_registration(token_hash):
    """{username, name, email} bila tautan verifikasi masih berlaku (tanpa memakainya), selain itu None."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(
            "SELECT username, name, email FROM pending_registrations WHERE token_hash=%s AND expires_at > now()",
            (token_hash,),
        )
        row = cur.fetchone()
        cur.close()
        return dict(row) if row else None
    finally:
        conn.close()


def complete_pending_registration(token_hash):
    """Pakai tautan verifikasi (sekali saja) dan buat akunnya. Return (user, None) atau (None, kode):
    token_invalid | username_taken | email_taken | email_google. Username/email dicek ulang karena
    bisa saja sudah dipakai orang lain sejak pendaftaran dikirim."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(
            "DELETE FROM pending_registrations WHERE token_hash=%s AND expires_at > now() "
            "RETURNING username, name, email, password_hash, google_sub, picture",
            (token_hash,),
        )
        p = cur.fetchone()
        if not p:
            conn.commit()
            return None, "token_invalid"
        if p["google_sub"]:
            return _complete_google_registration(conn, cur, p)
        cur.execute("SELECT 1 FROM users WHERE username=%s", (p["username"],))
        if cur.fetchone():
            conn.commit()
            return None, "username_taken"
        cur.execute(
            "SELECT (password_hash IS NOT NULL AND password_hash NOT LIKE '!%%') AS is_manual FROM users "
            "WHERE lower(email)=%s ORDER BY is_manual DESC LIMIT 1",
            (p["email"].lower(),),
        )
        row = cur.fetchone()
        if row:
            conn.commit()
            return None, ("email_taken" if row["is_manual"] else "email_google")
        cur.execute(
            """
            INSERT INTO users (id, username, email, name, password_hash, provider)
            VALUES (%s,%s,%s,%s,%s,'manual')
            ON CONFLICT DO NOTHING
            RETURNING id, username, email, name, picture
            """,
            (str(uuid.uuid4()), p["username"], p["email"], p["name"], p["password_hash"]),
        )
        user = cur.fetchone()
        conn.commit()
        cur.close()
        return (dict(user), None) if user else (None, "username_taken")
    finally:
        conn.close()


def _complete_google_registration(conn, cur, p):
    """Akun Google dibuat HANYA setelah tautan email diklik. Akun dengan `sub` yang sama dipakai ulang."""
    cur.execute(
        "SELECT 1 FROM users WHERE lower(email)=%s AND google_sub IS DISTINCT FROM %s "
        "AND password_hash IS NOT NULL AND password_hash NOT LIKE '!%%' LIMIT 1",
        (p["email"].lower(), p["google_sub"]),
    )
    if cur.fetchone():
        conn.commit()
        return None, "email_taken"
    conn.commit()
    cur.close()
    conn.close()
    user = upsert_user(p["google_sub"], p["email"], p["name"], p["picture"])
    return {k: user.get(k) for k in ("id", "username", "email", "name", "picture")}, None


def get_user_for_login(identifier):
    """Cari akun manual untuk login berdasarkan username ATAU email (identifier berisi '@' = email).
    Hanya akun yang punya kata sandi ASLI (manual, atau akun Google yang membuat kata sandi di Pengaturan);
    akun Google tanpa kata sandi (penanda "!...") tidak pernah cocok di sini.
    Menyertakan status kunci akun."""
    by_email = "@" in identifier
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        """
        SELECT id, username, email, name, picture, password_hash,
               (locked_until IS NOT NULL AND locked_until > now()) AS is_locked,
               CEIL(GREATEST(EXTRACT(EPOCH FROM (locked_until - now())), 0) / 60.0)::int AS lock_minutes
        FROM users
        WHERE password_hash IS NOT NULL AND password_hash NOT LIKE '!%%'
          AND """ + ("lower(email)=%s" if by_email else "username=%s") + """
        ORDER BY (provider = 'manual') DESC LIMIT 1""",
        (identifier,),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return dict(row) if row else None


def update_username(user_id, username):
    """Ganti username. Mengembalikan False bila sudah dipakai akun lain (dijaga indeks unik)."""
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("UPDATE users SET username=%s WHERE id=%s", (username, user_id))
        conn.commit()
        return True
    except Exception as e:
        conn.rollback()
        if getattr(e, "pgcode", None) == "23505":  # unique_violation
            return False
        raise
    finally:
        cur.close()
        conn.close()


def get_user_auth(user_id):
    """Data kredensial akun yang sedang login (untuk ganti kata sandi), termasuk status kunci akun."""
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        """
        SELECT id, username, email, password_hash,
               (locked_until IS NOT NULL AND locked_until > now()) AS is_locked,
               CEIL(GREATEST(EXTRACT(EPOCH FROM (locked_until - now())), 0) / 60.0)::int AS lock_minutes
        FROM users WHERE id=%s
        """,
        (user_id,),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return dict(row) if row else None


def set_password(user_id, password_hash):
    """Simpan kata sandi baru (hash asli). Untuk akun Google ini menggantikan penanda "!google-oauth"."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE users SET password_hash=%s, failed_attempts=0, locked_until=NULL WHERE id=%s",
        (password_hash, user_id),
    )
    conn.commit()
    cur.close()
    conn.close()


# ---------- Lupa kata sandi ----------

def find_users_by_email(email):
    """Semua akun dengan email ini (akun manual dan akun Google bisa memakai email yang sama)."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(
            "SELECT id, username, name, email, provider FROM users WHERE lower(email)=lower(%s) "
            "ORDER BY (provider = 'manual') DESC NULLS LAST, last_login_at DESC",
            (email,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows
    finally:
        conn.close()


def create_password_reset(user_id, token_hash, minutes):
    """Simpan token baru; token lama milik user (dan token kedaluwarsa) dibuang."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM password_resets WHERE user_id=%s OR expires_at < now()", (user_id,))
        cur.execute(
            "INSERT INTO password_resets (token_hash, user_id, expires_at) "
            "VALUES (%s, %s, now() + make_interval(mins => %s))",
            (token_hash, user_id, minutes),
        )
        conn.commit()
        cur.close()
    finally:
        conn.close()


def get_password_reset_user(token_hash):
    """user_id bila token masih berlaku (tanpa memakainya), selain itu None."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM password_resets WHERE token_hash=%s AND expires_at > now()", (token_hash,))
        row = cur.fetchone()
        cur.close()
        return row[0] if row else None
    finally:
        conn.close()


def reset_password_with_token(token_hash, password_hash):
    """Pakai token (sekali saja) sekaligus ganti kata sandi dalam satu transaksi. Return user_id / None."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "DELETE FROM password_resets WHERE token_hash=%s AND expires_at > now() RETURNING user_id",
            (token_hash,),
        )
        row = cur.fetchone()
        if row:
            cur.execute(
                "UPDATE users SET password_hash=%s, failed_attempts=0, locked_until=NULL WHERE id=%s",
                (password_hash, row[0]),
            )
        conn.commit()
        cur.close()
        return row[0] if row else None
    finally:
        conn.close()


def record_login_failure(user_id, max_attempts, lock_minutes):
    """Catat gagal login; setelah max_attempts gagal berturut-turut, akun dikunci sementara."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE users SET
          locked_until = CASE WHEN failed_attempts + 1 >= %s
                              THEN now() + make_interval(mins => %s) ELSE locked_until END,
          failed_attempts = CASE WHEN failed_attempts + 1 >= %s THEN 0 ELSE failed_attempts + 1 END
        WHERE id=%s
        """,
        (max_attempts, lock_minutes, max_attempts, user_id),
    )
    conn.commit()
    cur.close()
    conn.close()


def reset_login_failures(user_id):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE users SET failed_attempts=0, locked_until=NULL, last_login_at=now() WHERE id=%s",
        (user_id,),
    )
    conn.commit()
    cur.close()
    conn.close()


def adopt_session(old_session_id, new_session_id):
    """Pindahkan file & riwayat chat milik sesi tamu ke akun yang baru login."""
    if not old_session_id or old_session_id == new_session_id:
        return
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE files SET session_id=%s WHERE session_id=%s", (new_session_id, old_session_id))
    cur.execute("UPDATE chat_messages SET session_id=%s WHERE session_id=%s", (new_session_id, old_session_id))
    conn.commit()
    cur.close()
    conn.close()


# ---------- Files ----------

def create_file(file_id, session_id, filename, sheet_names, source="upload",
                content_hash=None, source_key=None):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO files (id, session_id, filename, sheet_names, source, content_hash, source_key) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (file_id, session_id, filename, json.dumps(sheet_names), source, content_hash, source_key),
    )
    conn.commit()
    cur.close()
    conn.close()


def update_file_sheets(file_id, sheet_names):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE files SET sheet_names=%s WHERE id=%s",
        (json.dumps(sheet_names), file_id),
    )
    conn.commit()
    cur.close()
    conn.close()


def rename_by_source(session_id, source_key, filename):
    """Ganti nama tampilan semua salinan dari link sumber yang sama (mis. nama asli spreadsheet)."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE files SET filename=%s WHERE session_id=%s AND source_key=%s", (filename, session_id, source_key))
    conn.commit()
    cur.close()
    conn.close()


def find_duplicate(session_id, content_hash=None, source_key=None):
    """Cari file di sesi ini yang sama dgn yang mau diunggah.
    Cocok kalau isi file identik (content_hash) atau link sumbernya sama (source_key).
    Mengembalikan baris file terbaru yang cocok, atau None."""
    if not content_hash and not source_key:
        return None
    conditions, params = [], [session_id]
    if content_hash:
        conditions.append("content_hash=%s")
        params.append(content_hash)
    if source_key:
        conditions.append("source_key=%s")
        params.append(source_key)
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        "SELECT id, filename, sheet_names, source, uploaded_at FROM files "
        "WHERE session_id=%s AND status<>'deleted' AND (" + " OR ".join(conditions) + ") "
        "ORDER BY uploaded_at DESC LIMIT 1",
        params,
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    if not row:
        return None
    return dict(row, uploaded_at=row["uploaded_at"].isoformat())


def list_files(session_id):
    """Daftar file sesi ini, SATU baris per file unik (yang terbaru).
    Kunci unik: link sumber > hash isi file > nama file (untuk file lama yang belum punya hash)."""
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        """
        SELECT id, filename, sheet_names, status, source, uploaded_at FROM (
            SELECT DISTINCT ON (COALESCE(source_key, content_hash, 'name:' || lower(filename)))
                   id, filename, sheet_names, status, source, uploaded_at
            FROM files
            WHERE session_id=%s
            ORDER BY COALESCE(source_key, content_hash, 'name:' || lower(filename)), uploaded_at DESC
        ) uniq
        ORDER BY uploaded_at DESC
        """,
        (session_id,),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [dict(r, uploaded_at=r["uploaded_at"].isoformat()) for r in rows]


def get_file(file_id):
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("SELECT * FROM files WHERE id=%s", (file_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return dict(row) if row else None


def delete_all_files_for_owner(session_id):
    """Hapus SEMUA file milik satu pemilik (uuid tamu atau 'user:<id>'). Sheet dan riwayat chat ikut
    terhapus lewat ON DELETE CASCADE. Referensi file di catatan pemakaian dikosongkan. Return jumlah file."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM files WHERE session_id=%s", (session_id,))
        n = cur.rowcount
        cur.execute("UPDATE usage_events SET file_id=NULL WHERE session_id=%s", (session_id,))
        conn.commit()
        cur.close()
        return n
    finally:
        conn.close()


def delete_user_account(user_id):
    """Hapus akun beserta semua file/chat-nya. Catatan pemakaian AI tidak dihapus tetapi dilepas dari
    identitas (user_id/session_id/file_id dikosongkan) supaya tinggal data biaya anonim. Return jumlah file."""
    sid = f"user:{user_id}"
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM files WHERE session_id=%s", (sid,))
        n = cur.rowcount
        cur.execute(
            "UPDATE usage_events SET user_id=NULL, session_id=NULL, file_id=NULL WHERE user_id=%s OR session_id=%s",
            (str(user_id), sid),
        )
        cur.execute("DELETE FROM users WHERE id=%s", (user_id,))
        conn.commit()
        cur.close()
        return n
    finally:
        conn.close()


def purge_expired(guest_days):
    """Retensi otomatis (dipanggil cron harian): hapus file milik TAMU yang diunggah lebih dari
    `guest_days` hari lalu, baris rate_limits yang sudah kedaluwarsa, dan catatan pemakaian AI > 12 bulan.
    File milik akun login tidak disentuh. Return dict jumlah baris terhapus."""
    guest_days = max(1, int(guest_days))
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "DELETE FROM files WHERE session_id NOT LIKE 'user:%%' AND uploaded_at < now() - make_interval(days => %s)",
            (guest_days,),
        )
        files = cur.rowcount
        cur.execute("DELETE FROM rate_limits WHERE expires_at < now()")
        limits = cur.rowcount
        cur.execute("DELETE FROM pending_registrations WHERE expires_at < now()")
        pending = cur.rowcount
        cur.execute("DELETE FROM usage_events WHERE created_at < now() - interval '12 months'")
        usage = cur.rowcount
        conn.commit()
        cur.close()
        return {"guest_files": files, "rate_limits": limits, "usage_events": usage, "pending_registrations": pending}
    finally:
        conn.close()


def get_file_owner(file_id):
    """session_id pemilik file (uuid tamu atau 'user:<id>'), atau None kalau file tidak ada /
    sudah dihapus / id bukan UUID yang valid."""
    try:
        fid = str(uuid.UUID(str(file_id)))
    except (ValueError, TypeError, AttributeError):
        return None
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT session_id FROM files WHERE id=%s AND status<>'deleted'", (fid,))
        row = cur.fetchone()
        cur.close()
    finally:
        conn.close()
    return row[0] if row else None


def delete_file(session_id, file_id):
    """Hapus file beserta salinan duplikatnya (kunci sama: link sumber / hash isi / nama file
    lama) di sesi ini. Tanpa ini, duplikat lama yang tersembunyi akan muncul lagi di daftar
    setelah file yang tampil dihapus, seolah-olah tombol Hapus tidak bekerja."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        DELETE FROM files
        WHERE session_id=%s AND COALESCE(source_key, content_hash, 'name:' || lower(filename)) = (
            SELECT COALESCE(source_key, content_hash, 'name:' || lower(filename))
            FROM files WHERE id=%s AND session_id=%s
        )
        """,
        (session_id, file_id, session_id),
    )
    cur.execute("DELETE FROM files WHERE id=%s AND session_id=%s", (file_id, session_id))
    conn.commit()
    cur.close()
    conn.close()


# ---------- Sheets (original vs working copy) ----------

def save_sheet(file_id, sheet_name, records, columns, formula_columns=None, formula_cells=None,
               column_letters=None):
    """Dipanggil sekali saat upload: original == working di awal.

    Data disimpan sebagai grid mentah tanpa header: kolom = huruf Excel (A, B, ...), baris 1
    = baris 1 sheet asli. original_meta menyimpan snapshot metadata kolom saat upload supaya
    'Reset ke asli' ikut mengembalikan daftar kolom & info rumus (bukan hanya datanya)."""
    formula_columns = formula_columns or {}
    formula_cells = formula_cells or {}
    column_letters = column_letters or {}
    original_meta = {
        "columns": columns,
        "formula_columns": formula_columns,
        "formula_cells": formula_cells,
        "column_letters": column_letters,
    }
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO sheets (file_id, sheet_name, original_data, working_data, columns,
                            formula_columns, formula_cells, row_order_dirty,
                            column_letters, original_meta)
        VALUES (%s,%s,%s,%s,%s,%s,%s,false,%s,%s)
        ON CONFLICT (file_id, sheet_name) DO UPDATE
        SET original_data=EXCLUDED.original_data,
            working_data=EXCLUDED.working_data,
            columns=EXCLUDED.columns,
            formula_columns=EXCLUDED.formula_columns,
            formula_cells=EXCLUDED.formula_cells,
            row_order_dirty=false,
            column_letters=EXCLUDED.column_letters,
            original_meta=EXCLUDED.original_meta
        """,
        (
            file_id, sheet_name, json.dumps(records), json.dumps(records),
            json.dumps(columns), json.dumps(formula_columns), json.dumps(formula_cells),
            json.dumps(column_letters), json.dumps(original_meta),
        ),
    )
    conn.commit()
    cur.close()
    conn.close()


def get_formula_columns(file_id, sheet_name):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT formula_columns FROM sheets WHERE file_id=%s AND sheet_name=%s",
        (file_id, sheet_name),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row[0] if row else {}


def update_formula_columns(file_id, sheet_name, formula_columns):
    """Dipakai saat kolom di-rename/dihapus lewat manipulate, supaya info
    'kolom mana yang rumus' tetap sinkron dgn nama/kolom working_data terkini."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE sheets SET formula_columns=%s WHERE file_id=%s AND sheet_name=%s",
        (json.dumps(formula_columns), file_id, sheet_name),
    )
    conn.commit()
    cur.close()
    conn.close()


def get_formula_cells(file_id, sheet_name):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT formula_cells FROM sheets WHERE file_id=%s AND sheet_name=%s",
        (file_id, sheet_name),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return (row[0] if row else None) or {}


def update_formula_cells(file_id, sheet_name, formula_cells):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE sheets SET formula_cells=%s WHERE file_id=%s AND sheet_name=%s",
        (json.dumps(formula_cells), file_id, sheet_name),
    )
    conn.commit()
    cur.close()
    conn.close()


def set_row_order_dirty(file_id, sheet_name, dirty):
    """Tandai urutan/jumlah baris working_data sudah beda dari saat ingest
    (habis sort/filter/dedupe/drop_na) -> peta formula_cells per-sel tidak
    akurat lagi. Di-reset ke false lewat reset_working_data."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE sheets SET row_order_dirty=%s WHERE file_id=%s AND sheet_name=%s",
        (bool(dirty), file_id, sheet_name),
    )
    conn.commit()
    cur.close()
    conn.close()


def get_sheet_head(file_id, sheet_name, n=3):
    """n baris pertama working_data saja (murah, tanpa memuat seluruh sheet)."""
    conn = get_conn()
    cur = conn.cursor()
    exprs = ", ".join(f"working_data->{i}" for i in range(int(n)))
    cur.execute(
        f"SELECT {exprs} FROM sheets WHERE file_id=%s AND sheet_name=%s",
        (file_id, sheet_name),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return [r for r in (row or []) if r is not None]


def get_formula_info(file_id, sheet_name):
    """Satu query buat preview: (formula_columns, formula_cells, row_order_dirty, column_letters)."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT formula_columns, formula_cells, row_order_dirty, column_letters FROM sheets "
        "WHERE file_id=%s AND sheet_name=%s",
        (file_id, sheet_name),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    if not row:
        return {}, {}, False, {}
    return row[0] or {}, row[1] or {}, bool(row[2]), row[3] or {}


def get_column_letters(file_id, sheet_name):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT column_letters FROM sheets WHERE file_id=%s AND sheet_name=%s",
        (file_id, sheet_name),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return (row[0] if row else None) or {}


def update_column_letters(file_id, sheet_name, column_letters):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE sheets SET column_letters=%s WHERE file_id=%s AND sheet_name=%s",
        (json.dumps(column_letters), file_id, sheet_name),
    )
    conn.commit()
    cur.close()
    conn.close()


# ---- Cache pembacaan sheet (per proses server) ----
# Tiap pertanyaan chat / aksi menarik SELURUH isi sheet (JSON besar) dari Neon. Teks JSON-nya disimpan
# di memori, dan setiap pemakaian divalidasi dengan `xmin` baris itu (nomor transaksi terakhir yang
# mengubahnya; berganti pada UPDATE apa pun, dari instance server mana pun, termasuk SQL langsung).
# Jadi data tidak pernah basi, dan yang dikirim Neon hanya 1 nilai kecil, bukan seluruh sheet.
# Yang dicache adalah TEKS JSON dan setiap pemanggil mendapat hasil json.loads baru, sehingga
# pemanggil yang mengubah isi list tidak memengaruhi pemanggil lain. SHEET_CACHE_MB=0 mematikannya.
def _env_mb(name, default):
    try:
        return max(0, int(float(os.environ.get(name, default)) * 1024 * 1024))
    except ValueError:
        return int(default * 1024 * 1024)


_SHEET_CACHE_MAX_BYTES = _env_mb("SHEET_CACHE_MB", 48)
_SHEET_CACHE_MAX_ITEM = _env_mb("SHEET_CACHE_ITEM_MB", 8)
_sheet_cache = OrderedDict()  # (file_id, sheet, version) -> (xmin, json_text)
_sheet_cache_bytes = 0
_sheet_cache_lock = threading.Lock()


def _sheet_cache_get(key):
    with _sheet_cache_lock:
        entry = _sheet_cache.get(key)
        if entry is not None:
            _sheet_cache.move_to_end(key)
        return entry


def _sheet_cache_drop(key):
    global _sheet_cache_bytes
    with _sheet_cache_lock:
        old = _sheet_cache.pop(key, None)
        if old is not None:
            _sheet_cache_bytes -= len(old[1])


def _sheet_cache_put(key, xmin, text):
    global _sheet_cache_bytes
    if _SHEET_CACHE_MAX_BYTES <= 0 or len(text) > _SHEET_CACHE_MAX_ITEM:
        return
    with _sheet_cache_lock:
        old = _sheet_cache.pop(key, None)
        if old is not None:
            _sheet_cache_bytes -= len(old[1])
        _sheet_cache[key] = (xmin, text)
        _sheet_cache_bytes += len(text)
        while _sheet_cache_bytes > _SHEET_CACHE_MAX_BYTES and _sheet_cache:
            _, evicted = _sheet_cache.popitem(last=False)
            _sheet_cache_bytes -= len(evicted[1])


def get_sheet(file_id, sheet_name, version="working"):
    col = "working_data" if version == "working" else "original_data"
    key = (str(file_id), sheet_name, version)
    use_cache = _SHEET_CACHE_MAX_BYTES > 0
    conn = get_conn()
    cur = conn.cursor()
    try:
        cached = _sheet_cache_get(key) if use_cache else None
        if cached is not None:
            cur.execute("SELECT xmin::text FROM sheets WHERE file_id=%s AND sheet_name=%s", (file_id, sheet_name))
            row = cur.fetchone()
            if row and row[0] == cached[0]:
                return json.loads(cached[1])
        if use_cache:
            cur.execute(f"SELECT xmin::text, {col}::text FROM sheets WHERE file_id=%s AND sheet_name=%s", (file_id, sheet_name))
            row = cur.fetchone()
            if not row or row[1] is None:
                _sheet_cache_drop(key)
                return None
            _sheet_cache_put(key, row[0], row[1])
            return json.loads(row[1])
        cur.execute(f"SELECT {col} FROM sheets WHERE file_id=%s AND sheet_name=%s", (file_id, sheet_name))
        row = cur.fetchone()
        return row[0] if row else None
    finally:
        cur.close()
        conn.close()


def update_working_data(file_id, sheet_name, records, columns=None):
    conn = get_conn()
    cur = conn.cursor()
    if columns is not None:
        cur.execute(
            "UPDATE sheets SET working_data=%s, columns=%s, updated_at=now() "
            "WHERE file_id=%s AND sheet_name=%s",
            (json.dumps(records), json.dumps(columns), file_id, sheet_name),
        )
    else:
        cur.execute(
            "UPDATE sheets SET working_data=%s, updated_at=now() WHERE file_id=%s AND sheet_name=%s",
            (json.dumps(records), file_id, sheet_name),
        )
    conn.commit()
    cur.close()
    conn.close()


def reset_working_data(file_id):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE sheets SET
            working_data    = original_data,
            columns         = COALESCE(original_meta->'columns', columns),
            formula_columns = COALESCE(original_meta->'formula_columns', formula_columns),
            formula_cells   = COALESCE(original_meta->'formula_cells', formula_cells),
            column_letters  = COALESCE(original_meta->'column_letters', column_letters),
            row_order_dirty = false,
            updated_at      = now()
        WHERE file_id=%s
        """,
        (file_id,),
    )
    conn.commit()
    cur.close()
    conn.close()


def list_sheet_names(file_id):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT sheet_name FROM sheets WHERE file_id=%s", (file_id,))
    rows = [r[0] for r in cur.fetchall()]
    cur.close()
    conn.close()
    return rows


# ---------- Chat history ----------

def save_chat_message(session_id, file_id, role, content):
    """Simpan satu pesan chat; return id-nya (dipakai untuk rating jawaban)."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO chat_messages (session_id, file_id, role, content) VALUES (%s,%s,%s,%s) RETURNING id",
            (session_id, file_id, role, content),
        )
        message_id = cur.fetchone()[0]
        conn.commit()
        cur.close()
        return message_id
    finally:
        conn.close()


def get_chat_history(session_id, file_id, limit=50):
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        # ambil N pesan TERBARU, lalu urutkan lagi dari lama ke baru
        "SELECT id, role, content, rating, created_at FROM ("
        "  SELECT id, role, content, rating, created_at FROM chat_messages "
        "  WHERE session_id=%s AND file_id=%s ORDER BY created_at DESC, id DESC LIMIT %s"
        ") AS latest ORDER BY created_at ASC, id ASC",
        (session_id, file_id, limit),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [dict(r, created_at=r["created_at"].isoformat()) for r in rows]


def set_chat_rating(session_id, file_id, message_id, rating):
    """Beri bintang 1-5 pada jawaban asisten milik sesi ini; rating None/0 = hapus. Return True bila tersimpan."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE chat_messages SET rating=%s WHERE id=%s AND session_id=%s AND file_id=%s AND role='assistant'",
            (rating or None, message_id, session_id, file_id),
        )
        updated = cur.rowcount == 1
        conn.commit()
        cur.close()
        return updated
    finally:
        conn.close()


# ---------- Statistik pengguna (halaman admin /doktordum) ----------

ADMIN_TZ = "Asia/Makassar"  # hari dihitung menurut WITA, bukan UTC


def get_user_stats(days=30, recent=10):
    """Ringkasan jumlah pengguna untuk halaman admin. Hanya membaca, tidak mengubah apa pun.

    Return dict siap di-JSON-kan:
      totals  : total, google, manual, baru 24 jam/7 hari/30 hari, aktif 24 jam/7 hari/30 hari
      daily   : pendaftar per hari selama `days` hari terakhir (hari ini terakhir, nol tetap tampil)
      recent  : `recent` pendaftar terbaru (username, nama, email, provider, waktu daftar & login)

    "Aktif" = punya login terakhir (users.last_login_at) dalam rentang itu. Kolom ini diperbarui
    saat login, bukan tiap permintaan, jadi pengguna yang sesinya masih berlaku belum tentu terhitung.
    """
    days = max(1, min(int(days), 365))
    recent = max(0, min(int(recent), 50))
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        cur.execute(
            """
            SELECT
              COUNT(*)::int AS total,
              COUNT(*) FILTER (WHERE COALESCE(provider, 'google') = 'google')::int AS google,
              COUNT(*) FILTER (WHERE provider = 'manual')::int AS manual,
              COUNT(*) FILTER (WHERE created_at > now() - interval '24 hours')::int AS new_24h,
              COUNT(*) FILTER (WHERE created_at > now() - interval '7 days')::int AS new_7d,
              COUNT(*) FILTER (WHERE created_at > now() - interval '30 days')::int AS new_30d,
              COUNT(*) FILTER (WHERE last_login_at > now() - interval '24 hours')::int AS active_24h,
              COUNT(*) FILTER (WHERE last_login_at > now() - interval '7 days')::int AS active_7d,
              COUNT(*) FILTER (WHERE last_login_at > now() - interval '30 days')::int AS active_30d
            FROM users
            """
        )
        totals = dict(cur.fetchone())

        cur.execute(
            f"""
            WITH d AS (
              SELECT generate_series(
                       (now() AT TIME ZONE '{ADMIN_TZ}')::date - %s,
                       (now() AT TIME ZONE '{ADMIN_TZ}')::date,
                       interval '1 day')::date AS day
            )
            SELECT d.day, COUNT(u.id)::int AS signups
            FROM d
            LEFT JOIN users u ON (u.created_at AT TIME ZONE '{ADMIN_TZ}')::date = d.day
            GROUP BY d.day
            ORDER BY d.day
            """,
            (days - 1,),
        )
        daily = [{"date": r["day"].isoformat(), "signups": r["signups"]} for r in cur.fetchall()]

        latest = []
        if recent:
            cur.execute(
                "SELECT username, name, email, COALESCE(provider, 'google') AS provider, "
                "created_at, last_login_at FROM users ORDER BY created_at DESC LIMIT %s",
                (recent,),
            )
            latest = [
                dict(
                    r,
                    created_at=r["created_at"].isoformat(),
                    last_login_at=r["last_login_at"].isoformat() if r["last_login_at"] else None,
                )
                for r in cur.fetchall()
            ]
        cur.close()
        return {"totals": totals, "daily": daily, "recent": latest}
    finally:
        conn.close()
