"""
Kirim email lewat SMTP (tanpa pustaka tambahan).

Environment variables (Vercel):
  SMTP_HOST      mis. mail.lontaras.com atau smtp.gmail.com
  SMTP_PORT      465 (SSL, default) atau 587 (STARTTLS)
  SMTP_USER      alamat email pengirim
  SMTP_PASSWORD  kata sandi email / App Password
  MAIL_FROM      opsional, mis. "Talkins <no-reply@lontaras.com>" (default: SMTP_USER)
"""
import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from html import escape

TIMEOUT_SECONDS = 15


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
    context = ssl.create_default_context()
    if port == 465:
        server = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT_SECONDS, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS)
    with server:
        if port != 465:
            server.starttls(context=context)
        server.login(_env("SMTP_USER"), _env("SMTP_PASSWORD"))
        server.send_message(msg)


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
