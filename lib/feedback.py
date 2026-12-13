"""Form masukan pengguna: halaman /masukan dan POST /api/feedback (wajib login lewat gate auth)."""
import base64
import os
import secrets

from flask import Response, jsonify, render_template, request, session
from markupsafe import escape

from lib import db, guard

KINDS = ("bug", "keamanan", "fitur", "lainnya")
MAX_IMAGES = 3
MAX_IMAGE_BYTES = 1_200_000  # sesudah dikompres di browser


def guard_admin():
    """Batasi tebakan password admin (hanya percobaan gagal yang dihitung)."""
    return guard.guard("feedback_admin") is None


def register_routes(app):
    @app.route("/masukan")
    def feedback_page():
        token = session.setdefault("feedback_token", secrets.token_urlsafe(16))
        return render_template("feedback.html", feedback_token=token)

    @app.route("/api/feedback", methods=["POST"])
    def feedback_submit():
        data = request.form
        given = str(data.get("token") or "").encode()
        if not secrets.compare_digest(given, session.get("feedback_token", "-").encode()):
            return jsonify({"error": "Sesi kedaluwarsa. Muat ulang halaman."}), 403
        blocked = guard.guard("feedback")
        if blocked:
            return blocked
        kind = data.get("kind")
        # form mengirim baris baru sebagai CRLF; samakan dengan hitungan maxlength di browser
        message = str(data.get("message") or "").replace("\r\n", "\n").strip()
        steps = str(data.get("steps") or "").replace("\r\n", "\n").strip()[:1000]
        try:
            rating = int(data.get("rating"))
        except (TypeError, ValueError):
            rating = 0
        if kind not in KINDS or not 10 <= len(message) <= 2000 or not 1 <= rating <= 5:
            return jsonify({"error": "Lengkapi jenis, cerita (minimal 10 karakter), dan penilaian."}), 400
        files = request.files.getlist("images")
        images = [f.read(MAX_IMAGE_BYTES + 1) for f in files[:MAX_IMAGES]]
        if len(files) > MAX_IMAGES or any(
            len(b) > MAX_IMAGE_BYTES or not b.startswith(b"\xff\xd8\xff") for b in images
        ):
            return jsonify({"error": "Gambar tidak valid (maksimal 3)."}), 400
        conn = db.get_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO feedback (user_id, kind, message, steps, rating) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (session.get("user_id"), kind, message, steps, rating),
            )
            feedback_id = cur.fetchone()[0]
            for blob in images:
                cur.execute("INSERT INTO feedback_images (feedback_id, data) VALUES (%s, %s)",
                            (feedback_id, base64.b64encode(blob).decode()))
            conn.commit()
            cur.close()
        finally:
            conn.close()
        return jsonify({"ok": True})

    @app.route("/admin/masukan")
    def feedback_admin():
        """Daftar masukan + gambar. Sudah login, lalu password = env ADMIN_TOKEN (username bebas)."""
        expected = os.environ.get("ADMIN_TOKEN", "").strip()
        given = (request.authorization.password or "") if request.authorization else ""
        if not expected:
            return "Not found", 404
        if not secrets.compare_digest(expected.encode(), given.encode()):
            if not guard_admin():
                return "Terlalu banyak percobaan.", 429
            return Response("Butuh password admin.", 401, {"WWW-Authenticate": 'Basic realm="Admin"'})
        conn = db.get_conn()
        try:
            cur = conn.cursor()
            cur.execute("SELECT id, kind, rating, message, steps, created_at, user_id FROM feedback ORDER BY id DESC LIMIT 30")
            rows = cur.fetchall()
            cur.execute("SELECT feedback_id, data FROM feedback_images WHERE feedback_id = ANY(%s)", ([r[0] for r in rows],))
            pics = cur.fetchall()
            cur.close()
        finally:
            conn.close()
        out = ['<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
               '<title>Masukan</title><body style="font-family:sans-serif;max-width:720px;margin:auto;padding:16px">']
        for fid, kind, rating, message, steps, created, user_id in rows:
            out.append(f"<h3>#{fid} · {escape(kind)} · {rating}/5</h3><small>{created:%Y-%m-%d %H:%M} UTC · user {escape(user_id or '-')}</small>"
                       f'<p style="white-space:pre-wrap">{escape(message)}</p><p style="white-space:pre-wrap">{escape(steps or "")}</p>')
            out += [f'<img style="max-width:100%" src="data:image/jpeg;base64,{escape(d)}">' for i, d in pics if i == fid]
        return Response("".join(out), headers={"Cache-Control": "no-store"})
