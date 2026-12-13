"""Form masukan pengguna: halaman /masukan dan POST /api/feedback (wajib login lewat gate auth)."""
import secrets

from flask import jsonify, render_template, request, session

from lib import db, guard

KINDS = ("bug", "keamanan", "fitur", "lainnya")


def register_routes(app):
    @app.route("/masukan")
    def feedback_page():
        token = session.setdefault("feedback_token", secrets.token_urlsafe(16))
        return render_template("feedback.html", feedback_token=token)

    @app.route("/api/feedback", methods=["POST"])
    def feedback_submit():
        data = request.get_json(silent=True) or {}
        given = str(data.get("token") or "").encode()
        if not secrets.compare_digest(given, session.get("feedback_token", "-").encode()):
            return jsonify({"error": "Sesi kedaluwarsa. Muat ulang halaman."}), 403
        blocked = guard.guard("feedback")
        if blocked:
            return blocked
        kind = data.get("kind")
        message = str(data.get("message") or "").strip()
        steps = str(data.get("steps") or "").strip()[:2000]
        try:
            rating = int(data.get("rating"))
        except (TypeError, ValueError):
            rating = 0
        if kind not in KINDS or not 10 <= len(message) <= 4000 or not 1 <= rating <= 5:
            return jsonify({"error": "Lengkapi jenis, cerita (minimal 10 karakter), dan penilaian."}), 400
        conn = db.get_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO feedback (user_id, kind, message, steps, rating) VALUES (%s, %s, %s, %s, %s)",
                (session.get("user_id"), kind, message, steps, rating),
            )
            conn.commit()
            cur.close()
        finally:
            conn.close()
        return jsonify({"ok": True})
