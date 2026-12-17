"""
Kirim email lewat SMTP (tanpa pustaka tambahan).

Environment variables (Vercel):
  SMTP_HOST      mis. mail.lontaras.com atau smtp.gmail.com
  SMTP_PORT      465 (SSL, default) atau 587 (STARTTLS)
  SMTP_USER      alamat email pengirim
  SMTP_PASSWORD  kata sandi email / App Password
  MAIL_FROM      opsional, mis. "Talkins <no-reply@lontaras.com>" (default: SMTP_USER)
"""
import logging
import os
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from html import escape

TIMEOUT_SECONDS = 15
LOGIN_ATTEMPTS = 3        # percobaan membuka koneksi + login bila server memutus koneksi di tengah jalan
RETRY_DELAY_SECONDS = 1.0

log = logging.getLogger(__name__)

# Server yang memutus koneksi secara mendadak (bukan menolak dengan kode 535). Hanya ini yang diulang;
# salah sandi (SMTPAuthenticationError) dan timeout sengaja TIDAK diulang supaya akun email tidak
# terkunci oleh percobaan beruntun dan fungsi tidak menggantung.
_DROPPED = (smtplib.SMTPServerDisconnected, ConnectionResetError, ConnectionAbortedError, ssl.SSLEOFError)


def _env(name, default=""):
    return os.environ.get(name, "").strip() or default


def is_configured():
    return all(_env(n) for n in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"))


def send(to, subject, text, html=None):
    """Kirim satu email. Raise bila gagal (pemanggil yang memutuskan pesan untuk user)."""
    if not is_configured():
        raise RuntimeError("SMTP belum dikonfigurasi")
    address = parseaddr(to)[1]
    if "@" not in address or any(c in to for c in "\r\n,;"):
        raise ValueError("Alamat email tidak valid")

    sender = _env("MAIL_FROM", _env("SMTP_USER"))
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = address
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=parseaddr(sender)[1].rpartition("@")[2] or None)
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")

    host, port = _env("SMTP_HOST"), int(_env("SMTP_PORT", "465"))
    server = _open_logged_in(host, port, _env("SMTP_USER"), _env("SMTP_PASSWORD"))
    try:
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:
            server.close()


def _open_logged_in(host, port, user, password):
    """Buka koneksi SMTP yang sudah login. Bila server memutus koneksi saat login, ulangi dengan
    koneksi baru; percobaan kedua memakai AUTH LOGIN klasik (tanpa initial response) karena sebagian
    server mail menutup koneksi saat menerima `AUTH PLAIN <kredensial>` dalam satu baris."""
    last = None
    for attempt in range(1, LOGIN_ATTEMPTS + 1):
        classic = attempt == 2
        server = None
        try:
            server = _connect(host, port)
            if classic:
                server.ehlo_or_helo_if_needed()
                steps = iter((user, password))
                server.auth("LOGIN", lambda challenge=None: next(steps), initial_response_ok=False)
            else:
                server.login(user, password)
            return server
        except _DROPPED as e:
            last = e
            log.warning(
                "SMTP diputus server saat login (percobaan %d/%d, host=%s, port=%s, mode=%s): %s",
                attempt, LOGIN_ATTEMPTS, host, port, "LOGIN" if classic else "default", type(e).__name__,
            )
            if server is not None:
                try:
                    server.close()
                except Exception:
                    pass
            if attempt < LOGIN_ATTEMPTS:
                time.sleep(RETRY_DELAY_SECONDS)
        except Exception:
            if server is not None:
                try:
                    server.close()
                except Exception:
                    pass
            raise
    raise last


def _connect(host, port):
    context = ssl.create_default_context()
    if port == 465:
        return smtplib.SMTP_SSL(host, port, timeout=TIMEOUT_SECONDS, context=context)
    server = smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS)
    try:
        server.starttls(context=context)
    except Exception:
        server.close()
        raise
    return server


def send_registration_verify(to, name, link, minutes, lang="id"):
    """Email verifikasi pendaftaran: akun baru dibuat setelah penerima mengklik tautannya."""
    if lang == "en":
        subject = "Verify your email to finish signing up for Talkins"
        hello, button = f"Hi {name},", "Verify my email"
        intro = "Thanks for signing up for Talkins. Click the button below to confirm you're a real person and finish creating your account."
        note = f"This link is valid for {minutes} minutes and can only be used once. If you didn't sign up, ignore this email and no account will be created."
    else:
        subject = "Verifikasi email untuk menyelesaikan pendaftaran Talkins"
        hello, button = f"Halo {name},", "Verifikasi email saya"
        intro = "Terima kasih sudah mendaftar di Talkins. Klik tombol di bawah untuk memastikan kamu adalah orang sungguhan dan menyelesaikan pembuatan akun."
        note = f"Tautan ini berlaku {minutes} menit dan hanya bisa dipakai sekali. Kalau bukan kamu yang mendaftar, abaikan email ini dan tidak ada akun yang dibuat."

    text = f"{hello}\n\n{intro}\n\n{button}: {link}\n\n{note}\n\nTalkins"
    html = (
        '<div style="font-family:Arial,sans-serif;max-width:480px;margin:auto;color:#1f1f1f;line-height:1.6">'
        f"<p>{escape(hello)}</p><p>{escape(intro)}</p>"
        f'<p><a href="{escape(link)}" style="display:inline-block;padding:12px 20px;background:#f2b705;'
        f'color:#111;text-decoration:none;border-radius:6px;font-weight:bold">{escape(button)}</a></p>'
        f'<p style="font-size:13px;color:#666">{escape(note)}</p>'
        f'<p style="font-size:12px;color:#666;word-break:break-all">{escape(link)}</p></div>'
    )
    send(to, subject, text, html)


def send_password_reset(to, name, link, minutes, lang="id"):
    if lang == "en":
        subject = "Reset your Talkins password"
        hello, button = f"Hi {name},", "Set a new password"
        intro = "We received a request to reset your Talkins password."
        note = f"This link is valid for {minutes} minutes and can only be used once. If you didn't ask for it, ignore this email."
    else:
        subject = "Atur ulang kata sandi Talkins"
        hello, button = f"Halo {name},", "Buat kata sandi baru"
        intro = "Kami menerima permintaan untuk mengatur ulang kata sandi akun Talkins-mu."
        note = f"Tautan ini berlaku {minutes} menit dan hanya bisa dipakai sekali. Kalau bukan kamu yang meminta, abaikan email ini."

    text = f"{hello}\n\n{intro}\n\n{button}: {link}\n\n{note}\n\nTalkins"
    html = (
        '<div style="font-family:Arial,sans-serif;max-width:480px;margin:auto;color:#1f1f1f;line-height:1.6">'
        f"<p>{escape(hello)}</p><p>{escape(intro)}</p>"
        f'<p><a href="{escape(link)}" style="display:inline-block;padding:12px 20px;background:#f2b705;'
        f'color:#111;text-decoration:none;border-radius:6px;font-weight:bold">{escape(button)}</a></p>'
        f'<p style="font-size:13px;color:#666">{escape(note)}</p>'
        f'<p style="font-size:12px;color:#666;word-break:break-all">{escape(link)}</p></div>'
    )
    send(to, subject, text, html)
