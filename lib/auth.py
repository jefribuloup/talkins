"""
Login & daftar: manual (username/email + kata sandi) ATAU Google One Tap (Google Identity Services, ID token / JWT).
Cadangan: alur pengalihan OAuth 2.0 (/auth/google) bila One Tap tidak bisa dimuat.

"Daftar" dan "Masuk" memakai alur yang sama: kalau akun Google belum pernah dipakai,
akun Meja Data otomatis dibuat; kalau sudah ada, langsung masuk.

Tanpa dependensi baru: cukup `requests` yang sudah ada.

Cara kerja identitas:
- Pengunjung anonim punya session["session_id"] = uuid acak (perilaku lama).
- Setelah login, session["session_id"] diganti menjadi "user:<id>" yang STABIL di semua
  perangkat. Karena seluruh kode lain hanya memakai session["session_id"], file & riwayat chat
  otomatis terikat ke akun tanpa mengubah modul lain.
- File yang diunggah saat masih anonim dipindahkan (diadopsi) ke akun saat pertama login.

Environment variable:
  GOOGLE_CLIENT_ID   (wajib, dari Google Cloud Console; daftarkan domain di "Authorized JavaScript origins")
  GOOGLE_CLIENT_SECRET (hanya untuk alur cadangan /auth/google)
  APP_BASE_URL       (satu alamat saja, mis. https://talkins.lontaras.com; dasar redirect URI dan tautan di email.
                      WAJIB untuk pendaftaran manual & lupa sandi, bersama SMTP_* di lib/mailer.py)
  GOOGLE_REDIRECT_URI(opsional, menimpa APP_BASE_URL + /auth/google/callback)
  REQUIRE_LOGIN=0    (opsional, mematikan wajib login; default AKTIF: semua halaman kecuali beranda & /login butuh login)
"""
import os
import hashlib
import logging
import re
from datetime import datetime, timezone
import secrets
import sys
import traceback
import uuid
from urllib.parse import urlencode, urlparse

import requests
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token
from flask import redirect, request, session, jsonify, render_template
from werkzeug.security import generate_password_hash, check_password_hash

from lib import db
from lib import guard
from lib import mailer

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
DEFAULT_SECRET = "dev-secret-change-me"

# Validasi username/kata sandi (dipakai halaman Pengaturan)
USERNAME_RE = re.compile(r"^[a-z0-9_.]{3,30}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
PASSWORD_MIN, PASSWORD_MAX = 8, 128
MAX_FAILED_ATTEMPTS, LOCK_MINUTES = 5, 15
# Hash palsu: dipakai agar waktu respons sama saat username tidak ada (cegah user enumeration)
_DUMMY_HASH = generate_password_hash("dummy-password-for-timing")
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")

# Halaman/endpoint yang boleh diakses tanpa login saat REQUIRE_LOGIN aktif
_PUBLIC_PREFIXES = ("/static/", "/lupa-password", "/reset-password", "/verifikasi-email", "/auth/", "/login", "/daftar", "/cara-kerja", "/privasi", "/syarat", "/api/me", "/api/admin/usage", "/api/cron/", "/favicon.ico")


# ---------- Lupa kata sandi ----------
RESET_MINUTES = 30
# batas (per menit, per hari): per IP, dan per alamat email supaya kotak masuk orang tidak dibanjiri
guard._DEFAULTS.setdefault("auth_forgot", {"ip": (5, 30)})
guard._DEFAULTS.setdefault("auth_forgot_mail", {"ip": (2, 8)})

# ---------- Verifikasi email saat daftar manual ----------
VERIFY_MINUTES = 60
guard._DEFAULTS.setdefault("auth_register_mail", {"ip": (2, 8)})   # per alamat email (cegah banjir kotak masuk)
guard._DEFAULTS.setdefault("auth_verify", {"ip": (10, 100)})


def _sha256(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _reset_base_url():
    # HANYA dari env: header Host bisa dipalsukan untuk mengarahkan tautan reset ke domain penyerang
    return os.environ.get("APP_BASE_URL", "").strip().rstrip("/")


def _client_id():
    return os.environ.get("GOOGLE_CLIENT_ID", "").strip()


def _client_secret():
    return os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()


def _require_login():
    """Wajib login secara bawaan. Matikan dengan REQUIRE_LOGIN=0 (tamu boleh memakai aplikasi)."""
    return os.environ.get("REQUIRE_LOGIN", "1").strip().lower() not in ("0", "false", "no", "off")


def _redirect_uri():
    explicit = os.environ.get("GOOGLE_REDIRECT_URI", "").strip()
    if explicit:
        return explicit
    base = os.environ.get("APP_BASE_URL", "").strip().rstrip("/") or request.host_url.rstrip("/")
    host = urlparse(base).hostname or ""
    if base.startswith("http://") and host not in ("localhost", "127.0.0.1"):
        base = "https://" + base[len("http://"):]  # di balik proxy Vercel request tampak http
    return base + "/auth/google/callback"


def _safe_next(value):
    """Cegah open-redirect: hanya path internal yang diterima."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/dashboard"
    return value


def _user_session_id(user_id):
    return f"user:{user_id}"


def current_user():
    """User yang sedang login (dict) atau None."""
    uid = session.get("user_id")
    if not uid:
        return None
    user = getattr(request, "_meja_user", None)
    if user is None:
        try:
            user = db.get_user(uid) or False
        except Exception:
            user = False
        request._meja_user = user
    return user or None


def _login(user, adopt_from, notice=None):
    """Tandai sesi sebagai login. Dipanggil hanya setelah identitas terverifikasi.
    `notice` ("registered" | "login") ditampilkan sebagai notifikasi sekali pakai di halaman tujuan.
    Keluar (logout) sengaja tanpa notifikasi."""
    sid = _user_session_id(user["id"])
    if adopt_from and not str(adopt_from).startswith("user:"):
        try:
            db.adopt_session(adopt_from, sid)  # file & chat tamu -> akun
        except Exception:
            # memindahkan data tamu tidak boleh menggagalkan login; data tamu tetap aman di sesinya
            logging.getLogger(__name__).exception("Gagal memindahkan data tamu ke akun")
    session.clear()  # buang state lama (cegah session fixation)
    session.permanent = True
    session["user_id"] = user["id"]
    session["session_id"] = sid
    if notice:
        session["notice"] = notice


def _csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def _csrf_ok():
    expected = session.get("csrf", "")
    given = request.headers.get("X-CSRF-Token", "")
    return bool(expected) and secrets.compare_digest(expected, given)


def _json_error(code, status, **extra):
    return jsonify(dict(error=code, **extra)), status


def _report(message):
    """Catat galat + traceback langsung ke stderr (tampil di Vercel Logs) dan simpan nama galatnya
    di request supaya ikut dikirim ke browser sebagai `detail` (hanya nama kelas, tanpa data)."""
    exc = sys.exc_info()[1]
    request._login_detail = type(exc).__name__ if exc else None
    print("[auth] " + message + "\n" + traceback.format_exc(), file=sys.stderr, flush=True)


def _google_finish(profile, mode="register"):
    """Selesaikan masuk/daftar dari profil Google yang sudah terverifikasi (userinfo).
    Akun dibuat bila belum ada. Mengembalikan (kode_error | None, is_new)."""
    sub, email = profile.get("sub"), (profile.get("email") or "").lower()
    if not sub or not email:
        request._login_detail = "profile_incomplete"
        print("[auth] profil Google tanpa sub/email; field yang ada: " + ",".join(sorted(map(str, profile.keys()))),
              file=sys.stderr, flush=True)
        return "failed", False
    if not profile.get("email_verified"):
        return "email_unverified", False
    try:
        if not db.find_user_by_google_sub(sub):
            # Email ini sudah dipakai akun daftar-manual: jangan buat akun Google kedua (data dobel).
            # Pemiliknya masuk lewat username/email + kata sandi (kebalikannya sudah dijaga: email_google).
            if db.find_manual_account_by_email(email):
                return "email_manual", False
            # /login hanya untuk akun yang sudah ada; /daftar membuat akun baru (atau langsung masuk bila sudah ada)
            if mode == "login":
                return "not_registered", False
        if not db.find_user_by_google_sub(sub):
            # Pendaftar Google baru juga wajib klik tautan di emailnya sebelum akun dibuat
            return _google_pending(sub, email, profile), False
        user = db.upsert_user(
            google_sub=sub,
            email=email,
            name=profile.get("name") or email.split("@")[0],
            picture=profile.get("picture"),
        )
        # upsert_user sudah membuat akun bila belum ada; is_new=True berarti baru saja didaftarkan
        is_new = bool(user.get("is_new"))
        _login(user, adopt_from=session.get("session_id"), notice="registered" if is_new else "login")
    except Exception:
        # tanpa log ini penyebab login gagal tidak terlihat di Vercel (hanya "500")
        _report("Login Google gagal")
        return "failed", False
    return None, is_new


def email_of(profile):
    return (profile.get("email") or "").lower()


def _google_pending(sub, email, profile):
    """Simpan pendaftaran Google yang menunggu verifikasi dan kirim tautannya.
    Return kode error, atau "verify" bila email sudah terkirim (belum ada akun, belum login)."""
    if guard.check("auth_register_mail", ip="mail:" + _sha256(email)[:32]):
        return "rate_limited"
    base = _reset_base_url()
    if not base or not mailer.is_configured():
        return "mail_not_configured"
    name = profile.get("name") or email.split("@")[0]
    token = secrets.token_urlsafe(32)
    db.create_pending_registration(
        _sha256(token), None, name, email, None, VERIFY_MINUTES,
        google_sub=sub, picture=profile.get("picture"),
    )
    try:
        mailer.send_registration_verify(
            email, name, f"{base}/verifikasi-email?token={token}", VERIFY_MINUTES,
            "en" if request.accept_languages.best_match(["id", "en"]) == "en" else "id",
        )
    except Exception:
        _report("Gagal mengirim email verifikasi (Google)")
        try:
            db.delete_pending_registration(_sha256(token))
        except Exception:
            pass
        return "email_failed"
    request._verify_email = email
    return "verify"


def _mode(value):
    return "register" if value == "register" else "login"


def _auth_path(mode):
    return "/daftar" if mode == "register" else "/login"


def _fail(code, mode="login"):
    return redirect(_auth_path(mode) + "?" + urlencode({"error": code}))


def register_routes(app):
    secure_cookie = bool(os.environ.get("VERCEL")) or bool(os.environ.get("COOKIE_SECURE"))
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",  # juga melindungi POST /auth/logout dari CSRF lintas situs
        SESSION_COOKIE_SECURE=secure_cookie,
        PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30,
    )

    @app.context_processor
    def inject_user():
        return {
            "current_user": current_user(),
            "require_login": _require_login(),
            "current_year": datetime.now(timezone.utc).year,
            # Notifikasi sekali pakai (registered/login): diambil lalu dihapus dari sesi
            "flash_notice": session.pop("notice", None),
        }

    @app.before_request
    def gate():
        # Wajib login (opsional). Dipasang sebagai before_request tambahan.
        if not _require_login() or current_user():
            return None
        path = request.path
        if path == "/" or path.startswith(_PUBLIC_PREFIXES):
            return None
        if path.startswith("/api/"):
            return jsonify({"error": "Silakan masuk dulu.", "login_required": True}), 401
        return redirect("/login?" + urlencode({"next": request.full_path.rstrip("?")}))

    def _auth_page(mode):
        nxt = _safe_next(request.args.get("next"))
        if current_user():
            return redirect(nxt)
        return render_template(
            "login.html",
            mode=mode,
            next_url=nxt,
            csrf_token=_csrf_token(),
            google_client_id=_client_id(),
        )

    @app.route("/login")
    def login_page():
        if request.args.get("mode") == "register":  # tautan lama -> URL baru
            q = {"next": request.args["next"]} if request.args.get("next") else {}
            return redirect("/daftar" + ("?" + urlencode(q) if q else ""))
        return _auth_page("login")

    @app.route("/daftar")
    def register_page():
        return _auth_page("register")

    # ---------- Pengaturan akun: ganti username & kata sandi ----------

    @app.route("/settings")
    def settings_page():
        if not current_user():
            return redirect("/login?" + urlencode({"next": "/settings"}))
        return render_template("settings.html", csrf_token=_csrf_token())

    def _settings_guard():
        """Wajib login + token CSRF. Mengembalikan (user, error_response)."""
        user = current_user()
        if not user:
            return None, _json_error("login_required", 401, login_required=True)
        if not _csrf_ok():
            return None, _json_error("csrf", 403)
        return user, None

    @app.route("/api/settings/username", methods=["POST"])
    def api_settings_username():
        user, err = _settings_guard()
        if err:
            return err
        data = request.get_json(silent=True) or {}
        username = str(data.get("username", "")).strip().lower()
        if not USERNAME_RE.match(username):
            return _json_error("username_invalid", 400)
        if username == (user.get("username") or ""):
            return jsonify({"ok": True, "username": username, "unchanged": True})
        try:
            saved = db.update_username(user["id"], username)
        except Exception:
            return _json_error("failed", 500)
        if not saved:
            return _json_error("username_taken", 409)
        return jsonify({"ok": True, "username": username})

    @app.route("/api/settings/delete-account", methods=["POST"])
    def api_settings_delete_account():
        """Hapus akun + semua file/chat. Wajib login + CSRF + confirm=true; akun ber-kata-sandi juga
        wajib memasukkan kata sandi (tebakan salah dihitung seperti di ganti-kata-sandi)."""
        user, err = _settings_guard()
        if err:
            return err
        data = request.get_json(silent=True) or {}
        if data.get("confirm") is not True:
            return _json_error("confirm_required", 400)
        try:
            info = db.get_user_auth(user["id"]) or {}
        except Exception:
            return _json_error("failed", 500)
        stored = info.get("password_hash") or ""
        if stored and not stored.startswith("!"):
            if info.get("is_locked"):
                return _json_error("locked", 429, minutes=max(int(info.get("lock_minutes") or 1), 1))
            current = str(data.get("current_password", ""))
            if not current or not check_password_hash(stored, current[:PASSWORD_MAX]):
                try:
                    db.record_login_failure(user["id"], MAX_FAILED_ATTEMPTS, LOCK_MINUTES)
                except Exception:
                    pass
                return _json_error("current_wrong", 401)
        try:
            deleted = db.delete_user_account(user["id"])
        except Exception:
            return _json_error("failed", 500)
        session.clear()
        session["session_id"] = str(uuid.uuid4())  # kembali jadi tamu baru
        return jsonify({"ok": True, "deleted_files": deleted, "redirect": "/"})

    @app.route("/api/settings/password", methods=["POST"])
    def api_settings_password():
        user, err = _settings_guard()
        if err:
            return err
        data = request.get_json(silent=True) or {}
        current = str(data.get("current_password", ""))
        new = str(data.get("new_password", ""))

        try:
            info = db.get_user_auth(user["id"]) or {}
        except Exception:
            return _json_error("failed", 500)
        stored = info.get("password_hash") or ""
        has_password = bool(stored) and not stored.startswith("!")  # "!..." = akun Google tanpa kata sandi

        # Validasi kata sandi baru dulu (murah), supaya salah ketik tidak dihitung sebagai percobaan gagal
        if len(new) < PASSWORD_MIN:
            return _json_error("password_short", 400)
        if len(new) > PASSWORD_MAX:
            return _json_error("password_long", 400)
        if new.lower() in ((info.get("username") or "").lower(), (info.get("email") or "").lower()):
            return _json_error("password_weak", 400)

        if has_password:
            # Ganti kata sandi wajib menyertakan kata sandi lama; tebakan salah ikut dihitung (kunci akun)
            if info.get("is_locked"):
                return _json_error("locked", 429, minutes=max(int(info.get("lock_minutes") or 1), 1))
            if not current or not check_password_hash(stored, current[:PASSWORD_MAX]):
                try:
                    db.record_login_failure(user["id"], MAX_FAILED_ATTEMPTS, LOCK_MINUTES)
                except Exception:
                    pass
                return _json_error("current_wrong", 401)
            if new == current:
                return _json_error("password_same", 400)

        try:
            db.set_password(user["id"], generate_password_hash(new))
        except Exception:
            return _json_error("failed", 500)
        return jsonify({"ok": True, "created": not has_password})

    @app.route("/auth/register", methods=["POST"])
    def auth_register():
        if not _csrf_ok():
            return _json_error("csrf", 403)
        blocked = guard.check("auth_register", ip=guard.client_ip())
        if blocked:
            return _json_error("rate_limited", 429, minutes=max(1, round(blocked["retry_after"] / 60)))
        data = request.get_json(silent=True) or {}
        name = " ".join(str(data.get("name", "")).split())[:80]
        email = str(data.get("email", "")).strip().lower()
        username = str(data.get("username", "")).strip().lower()
        password = str(data.get("password", ""))

        if not name:
            return _json_error("name_required", 400)
        if len(email) > 254 or not EMAIL_RE.match(email):
            return _json_error("email_invalid", 400)
        if not USERNAME_RE.match(username):
            return _json_error("username_invalid", 400)
        if len(password) < PASSWORD_MIN:
            return _json_error("password_short", 400)
        if len(password) > PASSWORD_MAX:
            return _json_error("password_long", 400)
        if password.lower() in (username, email):
            return _json_error("password_weak", 400)

        blocked = guard.check("auth_register_mail", ip="mail:" + _sha256(email)[:32])
        if blocked:
            return _json_error("rate_limited", 429, minutes=max(1, round(blocked["retry_after"] / 60)))
        base = _reset_base_url()
        if not base or not mailer.is_configured():
            return _json_error("mail_not_configured", 503)

        # Akun BELUM dibuat di sini. Data disimpan sementara; akun baru jadi setelah email diverifikasi.
        token = secrets.token_urlsafe(32)
        try:
            conflict = db.find_register_conflict(username, email)
            if conflict:
                return _json_error(conflict, 409)
            db.create_pending_registration(
                _sha256(token), username, name, email, generate_password_hash(password), VERIFY_MINUTES
            )
        except Exception:
            logging.getLogger(__name__).exception("Gagal menyimpan pendaftaran")
            return _json_error("failed", 500)
        try:
            mailer.send_registration_verify(
                email, name, f"{base}/verifikasi-email?token={token}", VERIFY_MINUTES,
                "en" if data.get("lang") == "en" else "id",
            )
        except Exception:
            logging.getLogger(__name__).exception("Gagal mengirim email verifikasi pendaftaran")
            try:
                db.delete_pending_registration(_sha256(token))
            except Exception:
                pass
            return _json_error("email_failed", 502)
        return jsonify({"ok": True, "verify": True, "email": email})

    @app.route("/verifikasi-email")
    def verify_email_page():
        token = request.args.get("token", "")[:200]
        try:
            pending = db.get_pending_registration(_sha256(token)) if token else None
        except Exception:
            pending = None
        # Halaman hanya menampilkan tombol; akun dibuat lewat POST (pemindai link email tidak ikut memverifikasi)
        return _reset_page("verify" if pending else "verify_invalid", token if pending else "", pending)

    @app.route("/auth/verify-email", methods=["POST"])
    def auth_verify_email():
        if not _csrf_ok():
            return _json_error("csrf", 403)
        blocked = guard.check("auth_verify", ip=guard.client_ip())
        if blocked:
            return _json_error("rate_limited", 429, minutes=max(1, round(blocked["retry_after"] / 60)))
        data = request.get_json(silent=True) or {}
        token = str(data.get("token", ""))[:200]
        if not token:
            return _json_error("token_invalid", 400)
        try:
            user, code = db.complete_pending_registration(_sha256(token))
        except Exception:
            logging.getLogger(__name__).exception("Gagal menyelesaikan pendaftaran")
            return _json_error("failed", 500)
        if not user:
            return _json_error(code, 400 if code == "token_invalid" else 409)
        _login(user, adopt_from=session.get("session_id"), notice="registered")
        return jsonify({"ok": True, "redirect": "/dashboard"})  # akun valid -> langsung ke dashboard

    @app.route("/auth/login", methods=["POST"])
    def auth_login():
        if not _csrf_ok():
            return _json_error("csrf", 403)
        blocked = guard.check("auth_login", ip=guard.client_ip())
        if blocked:
            return _json_error("rate_limited", 429, minutes=max(1, round(blocked["retry_after"] / 60)))
        data = request.get_json(silent=True) or {}
        # Boleh diisi username ATAU email ("identifier"; "username" tetap diterima agar kompatibel)
        identifier = str(data.get("identifier") or data.get("username") or "").strip().lower()
        password = str(data.get("password", ""))
        valid_id = bool(EMAIL_RE.match(identifier)) if "@" in identifier else bool(USERNAME_RE.match(identifier))

        try:
            user = db.get_user_for_login(identifier) if valid_id else None
        except Exception:
            return _json_error("failed", 500)

        # Akun terkunci: tolak sebelum memeriksa kata sandi, supaya tebakan tidak bisa dilanjutkan
        if user and user.get("is_locked"):
            return _json_error("locked", 429, minutes=max(int(user.get("lock_minutes") or 1), 1))

        stored = user.get("password_hash") if user else None
        if stored and stored.startswith("!"):
            stored = None  # penanda "tanpa kata sandi" (akun Google), bukan hash asli
        ok = check_password_hash(stored or _DUMMY_HASH, password[:PASSWORD_MAX]) and bool(stored)
        if not ok:
            if user and stored:
                try:
                    db.record_login_failure(user["id"], MAX_FAILED_ATTEMPTS, LOCK_MINUTES)
                except Exception:
                    pass
            return _json_error("invalid_credentials", 401)  # pesan sama untuk semua kasus gagal

        try:
            db.reset_login_failures(user["id"])
        except Exception:
            pass
        _login(user, adopt_from=session.get("session_id"), notice="login")
        return jsonify({"ok": True, "redirect": _safe_next(data.get("next"))})

    def _reset_page(mode, token="", info=None):
        resp = app.make_response(render_template(
            "reset.html", mode=mode, token=token, info=info or {}, csrf_token=_csrf_token()
        ))
        resp.headers["Referrer-Policy"] = "no-referrer"  # token di URL tidak bocor ke situs lain
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/lupa-password")
    def forgot_page():
        return _reset_page("forgot")

    @app.route("/reset-password")
    def reset_page():
        token = request.args.get("token", "")[:200]
        try:
            valid = bool(token) and bool(db.get_password_reset_user(_sha256(token)))
        except Exception:
            valid = False
        return _reset_page("reset" if valid else "invalid", token if valid else "")

    @app.route("/auth/forgot", methods=["POST"])
    def auth_forgot():
        """Balasan selalu sama, ada maupun tidak akunnya (cegah penebakan email terdaftar)."""
        if not _csrf_ok():
            return _json_error("csrf", 403)
        data = request.get_json(silent=True) or {}
        email = str(data.get("email", "")).strip().lower()
        if len(email) > 254 or not EMAIL_RE.match(email):
            return _json_error("email_invalid", 400)
        blocked = guard.check("auth_forgot", ip=guard.client_ip()) or guard.check(
            "auth_forgot_mail", ip="mail:" + _sha256(email)[:32]
        )
        if blocked:
            return _json_error("rate_limited", 429, minutes=max(1, round(blocked["retry_after"] / 60)))
        base = _reset_base_url()
        if not base or not mailer.is_configured():
            return _json_error("not_configured", 503)

        try:
            users = db.find_users_by_email(email)
            if users:
                user = users[0]  # akun manual didahulukan
                token = secrets.token_urlsafe(32)
                db.create_password_reset(user["id"], _sha256(token), RESET_MINUTES)
                mailer.send_password_reset(
                    user["email"],
                    user.get("name") or user.get("username") or "",
                    f"{base}/reset-password?token={token}",
                    RESET_MINUTES,
                    "en" if data.get("lang") == "en" else "id",
                )
        except Exception:
            logging.getLogger(__name__).exception("Gagal mengirim email reset")
        return jsonify({"ok": True})

    @app.route("/auth/reset", methods=["POST"])
    def auth_reset():
        if not _csrf_ok():
            return _json_error("csrf", 403)
        blocked = guard.check("auth_forgot", ip=guard.client_ip())
        if blocked:
            return _json_error("rate_limited", 429, minutes=max(1, round(blocked["retry_after"] / 60)))
        data = request.get_json(silent=True) or {}
        token = str(data.get("token", ""))[:200]
        password = str(data.get("password", ""))
        if len(password) < PASSWORD_MIN:
            return _json_error("password_short", 400)
        if len(password) > PASSWORD_MAX:
            return _json_error("password_long", 400)
        if password != str(data.get("confirm", "")):
            return _json_error("password_mismatch", 400)
        try:
            done = token and db.reset_password_with_token(_sha256(token), generate_password_hash(password))
        except Exception:
            return _json_error("failed", 500)
        if not done:
            return _json_error("token_invalid", 400)
        session.clear()
        return jsonify({"ok": True, "redirect": "/login?reset=1"})

    @app.route("/auth/google")
    def auth_google():
        if not _client_id() or not _client_secret():
            return _fail("not_configured", _mode(request.args.get("mode")))
        if app.secret_key == DEFAULT_SECRET and os.environ.get("VERCEL"):
            return _fail("not_configured", _mode(request.args.get("mode")))  # SECRET_KEY default = sesi bisa dipalsukan

        state = secrets.token_urlsafe(32)
        session["oauth_state"] = state
        session["oauth_next"] = _safe_next(request.args.get("next"))
        session["oauth_mode"] = _mode(request.args.get("mode"))
        params = {
            "client_id": _client_id(),
            "redirect_uri": _redirect_uri(),
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "prompt": "select_account",
            "access_type": "online",
        }
        return redirect(GOOGLE_AUTH_URL + "?" + urlencode(params))

    @app.route("/auth/google/onetap", methods=["POST"])
    def auth_google_onetap():
        """Masuk/daftar lewat Google One Tap (atau tombol GIS). Browser mengirim ID token (JWT) di
        field `credential`. Server memverifikasi tanda tangan, `aud` (harus client ID aplikasi ini),
        `iss`, dan masa berlaku lewat google-auth, lalu memakai alur yang sama dengan callback:
        akun dibuat otomatis bila belum ada, langsung masuk bila sudah ada."""
        if not _csrf_ok():
            return _json_error("csrf", 403)
        if not _client_id():
            return _json_error("not_configured", 503)
        if app.secret_key == DEFAULT_SECRET and os.environ.get("VERCEL"):
            return _json_error("not_configured", 503)

        data = request.get_json(silent=True) or {}
        credential = str(data.get("credential", "")).strip()
        if not credential or len(credential) > 8192:
            return _json_error("failed", 400)

        try:
            profile = google_id_token.verify_oauth2_token(
                credential, google_requests.Request(), _client_id(), clock_skew_in_seconds=10
            )
        except ValueError:
            return _json_error("failed", 401)  # token palsu / kedaluwarsa / milik aplikasi lain
        except Exception:
            return _json_error("failed", 502)  # gagal mengambil kunci publik Google
        if profile.get("iss") not in GOOGLE_ISSUERS:
            return _json_error("failed", 401)

        try:
            code_err, is_new = _google_finish(profile, _mode(data.get("mode")))
        except Exception:  # jaring pengaman: apa pun yang lolos tetap tercatat dan dijawab JSON
            _report("One Tap: galat tak terduga")
            return _json_error("failed", 500, detail=getattr(request, "_login_detail", None))
        if code_err == "verify":
            return jsonify({"ok": True, "verify": True, "email": getattr(request, "_verify_email", email_of(profile))})
        if code_err:
            status = (403 if code_err in ("email_unverified", "not_registered") else 409 if code_err == "email_manual"
                      else 429 if code_err == "rate_limited" else 503 if code_err == "mail_not_configured"
                      else 502 if code_err == "email_failed" else 500)
            extra = {"detail": getattr(request, "_login_detail", None)} if status == 500 else {}
            return _json_error(code_err, status, **extra)
        return jsonify({
            "ok": True,
            "is_new": is_new,
            "redirect": "/dashboard" if is_new else _safe_next(data.get("next")),
        })

    @app.route("/auth/google/callback")
    def auth_google_callback():
        mode = _mode(session.pop("oauth_mode", None))
        if request.args.get("error"):
            return _fail("access_denied" if request.args["error"] == "access_denied" else "failed", mode)

        expected = session.pop("oauth_state", None)
        given = request.args.get("state", "")
        if not expected or not secrets.compare_digest(expected, given):
            return _fail("state", mode)
        code = request.args.get("code")
        if not code:
            return _fail("failed", mode)
        next_url = _safe_next(session.pop("oauth_next", None))

        try:
            tok = requests.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": _client_id(),
                    "client_secret": _client_secret(),
                    "redirect_uri": _redirect_uri(),
                    "grant_type": "authorization_code",
                },
                timeout=10,
            )
            tok.raise_for_status()
            access_token = tok.json().get("access_token")
            if not access_token:
                return _fail("failed", mode)
            info = requests.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=10,
            )
            info.raise_for_status()
            profile = info.json()
        except Exception:
            return _fail("failed", mode)

        code_err, is_new = _google_finish(profile, mode)
        if code_err == "verify":
            return redirect("/daftar?" + urlencode({"verify": "1", "email": getattr(request, "_verify_email", "")}))
        if code_err:
            return _fail(code_err, mode)
        return redirect("/dashboard" if is_new else next_url)

    @app.route("/auth/logout", methods=["POST"])
    def auth_logout():
        session.clear()
        session["session_id"] = str(uuid.uuid4())  # kembali jadi tamu baru
        # Dipanggil lewat fetch (tanpa reload) -> JSON; form biasa (tanpa JS) -> pengalihan seperti dulu
        if "application/json" in request.headers.get("Accept", ""):
            return jsonify({"ok": True, "redirect": "/"})
        return redirect("/")

    @app.route("/api/me")
    def api_me():
        user = current_user()
        if not user:
            return jsonify({"authenticated": False})
        return jsonify({
            "authenticated": True,
            "user": {k: user.get(k) for k in ("id", "username", "email", "name", "picture")},
        })
