import os
import uuid
from functools import wraps
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template, request, send_from_directory, session, url_for
from werkzeug.utils import secure_filename
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db, init_db


BASE_DIR = Path(__file__).resolve().parent
AVATAR_FOLDER = BASE_DIR / "static" / "uploads" / "avatars"
ALLOWED_AVATAR_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "mabarbola-development-key")
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
AVATAR_FOLDER.mkdir(parents=True, exist_ok=True)
init_db()


@app.route("/")
def index():
    return render_template("index.html", current_user=session.get("user"))


def user_initials(name):
    words = name.strip().split()
    return "".join(word[0] for word in words[:2]).upper() or "U"


@app.context_processor
def inject_template_helpers():
    current_user = session.get("user")
    chat_events = []
    if current_user:
        connection = get_db()
        chat_events = [
            dict(event)
            for event in connection.execute(
                """
                SELECT DISTINCT events.id, events.nama_kegiatan, events.status
                FROM events
                JOIN event_participants ON event_participants.event_id = events.id
                WHERE event_participants.user_id = %s
                  AND event_participants.status = 'approved'
                  AND events.status IN ('open', 'closed', 'ongoing')
                ORDER BY events.tanggal DESC, events.jam_mulai DESC
                """,
                (current_user["id"],),
            ).fetchall()
        ]
        connection.close()
    return {"user_initials": user_initials, "chat_events": chat_events}


def logged_in_user():
    return session.get("user")


def login_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if not logged_in_user():
            return redirect(url_for("index"))
        return view(*args, **kwargs)

    return wrapped_view


@app.route("/events")
def events():
    current_user = logged_in_user()
    current_user_id = current_user["id"] if current_user else -1
    connection = get_db()
    event_rows = connection.execute(
        """
        SELECT events.*, COALESCE(venues.nama, events.lokasi) AS lokasi,
               users.nama AS creator_name, users.avatar_filename AS creator_avatar,
               SUM(CASE WHEN event_participants.status = 'approved' THEN 1 ELSE 0 END) AS participant_count,
               CASE WHEN events.creator_id = %s THEN 1 ELSE 0 END AS is_owner,
               CASE WHEN EXISTS (
                   SELECT 1 FROM event_participants viewer_join
                   WHERE viewer_join.event_id = events.id
                     AND viewer_join.user_id = %s AND viewer_join.status = 'approved'
               ) THEN 1 ELSE 0 END AS is_joined,
               CASE WHEN EXISTS (
                   SELECT 1 FROM event_participants viewer_pending
                   WHERE viewer_pending.event_id = events.id
                     AND viewer_pending.user_id = %s AND viewer_pending.status = 'pending'
               ) THEN 1 ELSE 0 END AS is_pending
        FROM events
        JOIN users ON users.id = events.creator_id
        LEFT JOIN venues ON venues.id = events.venue_id
        LEFT JOIN event_participants ON event_participants.event_id = events.id
        WHERE events.status NOT IN ('completed', 'cancelled')
        GROUP BY events.id
        ORDER BY is_owner DESC, is_joined DESC, is_pending DESC,
                 events.tanggal ASC, events.jam_mulai ASC
        """
        , (current_user_id, current_user_id, current_user_id)
    ).fetchall()
    event_data = []
    for row in event_rows:
        event = dict(row)
        event["participants"] = [
            dict(participant)
            for participant in connection.execute(
                """
                SELECT users.id, users.nama, users.avatar_filename
                FROM event_participants
                JOIN users ON users.id = event_participants.user_id
                WHERE event_participants.event_id = %s AND event_participants.status = 'approved'
                ORDER BY event_participants.joined_at ASC
                """,
                (row["id"],),
            ).fetchall()
        ]
        event_data.append(event)
    connection.close()
    return render_template("events.html", events=event_data, current_user=current_user)


@app.get("/history")
@login_required
def history():
    current_user = logged_in_user()
    connection = get_db()
    event_rows = connection.execute(
        """
        SELECT events.*, COALESCE(venues.nama, events.lokasi) AS lokasi,
               users.nama AS creator_name, users.avatar_filename AS creator_avatar,
               SUM(CASE WHEN event_participants.status = 'approved' THEN 1 ELSE 0 END) AS participant_count,
               CASE WHEN events.creator_id = %s THEN 1 ELSE 0 END AS is_owner
        FROM events
        JOIN users ON users.id = events.creator_id
        LEFT JOIN venues ON venues.id = events.venue_id
        LEFT JOIN event_participants ON event_participants.event_id = events.id
        WHERE events.status IN ('completed', 'cancelled')
          AND (events.creator_id = %s OR EXISTS (
              SELECT 1 FROM event_participants history_participant
              WHERE history_participant.event_id = events.id
                AND history_participant.user_id = %s
                AND history_participant.status = 'approved'
          ))
        GROUP BY events.id
        ORDER BY events.tanggal DESC, events.jam_mulai DESC
        """,
        (current_user["id"], current_user["id"], current_user["id"]),
    ).fetchall()
    event_data = []
    for row in event_rows:
        event = dict(row)
        event["participants"] = [
            dict(participant)
            for participant in connection.execute(
                """
                SELECT users.id, users.nama, users.avatar_filename
                FROM event_participants
                JOIN users ON users.id = event_participants.user_id
                WHERE event_participants.event_id = %s AND event_participants.status = 'approved'
                ORDER BY event_participants.joined_at ASC
                """,
                (row["id"],),
            ).fetchall()
        ]
        rating_rows = connection.execute(
            """
            SELECT reviewed_id, rating, comment
            FROM participant_ratings
            WHERE event_id = %s AND reviewer_id = %s
            """,
            (row["id"], current_user["id"]),
        ).fetchall()
        ratings_by_user = {rating["reviewed_id"]: dict(rating) for rating in rating_rows}
        for participant in event["participants"]:
            participant["my_rating"] = ratings_by_user.get(participant["id"])
        event_data.append(event)
    connection.close()
    return render_template("history.html", events=event_data, current_user=current_user)


@app.post("/events/<int:event_id>/rate/<int:reviewed_id>")
@login_required
def rate_participant(event_id, reviewed_id):
    reviewer_id = logged_in_user()["id"]
    comment = request.form.get("comment", "").strip()
    try:
        rating = int(request.form.get("rating", "0"))
    except ValueError:
        rating = 0

    connection = get_db()
    event = connection.execute(
        """
        SELECT status,
               EXISTS (SELECT 1 FROM event_participants WHERE event_id = events.id AND user_id = %s AND status = 'approved') AS reviewer_joined,
               EXISTS (SELECT 1 FROM event_participants WHERE event_id = events.id AND user_id = %s AND status = 'approved') AS reviewed_joined
        FROM events WHERE id = %s
        """,
        (reviewer_id, reviewed_id, event_id),
    ).fetchone()
    if event is None:
        connection.close()
        return "Event tidak ditemukan.", 404
    if reviewed_id == reviewer_id or event["status"] != "completed" or not event["reviewer_joined"] or not event["reviewed_joined"]:
        connection.close()
        return "Rating tidak dapat diberikan untuk peserta ini.", 403
    if rating < 1 or rating > 5:
        connection.close()
        return redirect(url_for("history"))
    if len(comment) > 1000:
        connection.close()
        return redirect(url_for("history"))

    connection.execute(
        """
        INSERT INTO participant_ratings (event_id, reviewer_id, reviewed_id, rating, comment)
        VALUES (%s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE rating = VALUES(rating), comment = VALUES(comment), updated_at = CURRENT_TIMESTAMP
        """,
        (event_id, reviewer_id, reviewed_id, rating, comment or None),
    )
    connection.commit()
    connection.close()
    return redirect(url_for("history"))


def approved_event_member(event_id, user_id):
    connection = get_db()
    event = connection.execute(
        """
        SELECT events.id, events.nama_kegiatan, events.status
        FROM events
        JOIN event_participants ON event_participants.event_id = events.id
        WHERE events.id = %s AND event_participants.user_id = %s
          AND event_participants.status = 'approved'
        """,
        (event_id, user_id),
    ).fetchone()
    connection.close()
    if event and event["status"] not in {"open", "closed", "ongoing"}:
        return None
    return event


@app.get("/events/<int:event_id>/chat")
@login_required
def event_chat(event_id):
    event = approved_event_member(event_id, logged_in_user()["id"])
    if event is None:
        return "Kamu belum disetujui sebagai peserta event ini.", 403
    connection = get_db()
    messages = connection.execute(
        """
        SELECT event_messages.id, event_messages.message, event_messages.created_at,
               users.id AS user_id, users.nama, users.avatar_filename
        FROM event_messages
        JOIN users ON users.id = event_messages.user_id
        WHERE event_messages.event_id = %s
        ORDER BY event_messages.id ASC
        LIMIT 200
        """,
        (event_id,),
    ).fetchall()
    connection.close()
    return render_template(
        "event_chat.html",
        event=event,
        messages=messages,
        current_user=logged_in_user(),
    )


@app.get("/api/events/<int:event_id>/messages")
@login_required
def event_messages(event_id):
    event = approved_event_member(event_id, logged_in_user()["id"])
    if event is None:
        return jsonify(success=False, message="Akses chat ditolak."), 403
    try:
        after_id = int(request.args.get("after", "0"))
    except ValueError:
        after_id = 0
    connection = get_db()
    messages = [
        dict(message)
        for message in connection.execute(
            """
            SELECT event_messages.id, event_messages.message,
                   DATE_FORMAT(event_messages.created_at, '%%Y-%%m-%%dT%%H:%%i:%%s') AS created_at,
                   users.id AS user_id, users.nama, users.avatar_filename
            FROM event_messages
            JOIN users ON users.id = event_messages.user_id
            WHERE event_messages.event_id = %s AND event_messages.id > %s
            ORDER BY event_messages.id ASC
            LIMIT 100
            """,
            (event_id, after_id),
        ).fetchall()
    ]
    connection.close()
    return jsonify(messages=messages)


@app.post("/api/events/<int:event_id>/messages")
@login_required
def send_event_message(event_id):
    if approved_event_member(event_id, logged_in_user()["id"]) is None:
        return jsonify(success=False, message="Akses chat ditolak."), 403
    data = request_data()
    message = data.get("message", "").strip()
    if not message:
        return jsonify(success=False, message="Pesan tidak boleh kosong."), 400
    if len(message) > 1000:
        return jsonify(success=False, message="Pesan maksimal 1.000 karakter."), 400
    connection = get_db()
    connection.execute(
        "INSERT INTO event_messages (event_id, user_id, message) VALUES (%s, %s, %s)",
        (event_id, logged_in_user()["id"], message),
    )
    connection.commit()
    connection.close()
    return jsonify(success=True)


@app.route("/events/create", methods=["GET", "POST"])
@login_required
def create_event():
    error = None
    connection = get_db()
    venues = connection.execute("SELECT * FROM venues ORDER BY nama").fetchall()
    connection.close()
    if request.method == "POST":
        data = request.form
        nama_kegiatan = data.get("nama_kegiatan", "").strip()
        jenis_olahraga = data.get("jenis_olahraga", "").strip()
        tanggal = data.get("tanggal", "").strip()
        jam_mulai = data.get("jam_mulai", "").strip()
        jam_selesai = data.get("jam_selesai", "").strip()
        venue_id = data.get("venue_id", "").strip()
        deskripsi = data.get("deskripsi", "").strip()

        try:
            maksimal_peserta = int(data.get("maksimal_peserta", "0"))
        except ValueError:
            maksimal_peserta = 0

        selected_venue = next((venue for venue in venues if venue["id"] == venue_id), None)
        if not all([nama_kegiatan, jenis_olahraga, tanggal, jam_mulai, jam_selesai, venue_id]):
            error = "Semua kolom wajib diisi kecuali deskripsi."
        elif selected_venue is None:
            error = "Lapangan yang dipilih tidak tersedia."
        elif selected_venue["jenis"].lower() != jenis_olahraga.lower():
            error = "Jenis olahraga tidak sesuai dengan lapangan yang dipilih."
        elif maksimal_peserta < 2:
            error = "Maksimal peserta minimal 2 orang."
        elif jam_selesai <= jam_mulai:
            error = "Jam selesai harus setelah jam mulai."
        elif jam_mulai < selected_venue["jam_buka"] or jam_selesai > selected_venue["jam_tutup"]:
            error = f"Jam operasional lapangan adalah {selected_venue['jam_buka']}–{selected_venue['jam_tutup']}."
        else:
            connection = get_db()
            conflict = connection.execute(
                """
                SELECT 1 FROM events
                WHERE venue_id = %s AND tanggal = %s
                  AND jam_mulai < %s AND jam_selesai > %s
                LIMIT 1
                """,
                (venue_id, tanggal, jam_selesai, jam_mulai),
            ).fetchone()
            if conflict:
                error = "Jadwal lapangan tersebut sudah digunakan pada jam yang dipilih."
                connection.close()
            else:
                cursor = connection.execute(
                    """
                    INSERT INTO events
                    (creator_id, venue_id, nama_kegiatan, jenis_olahraga, tanggal,
                     jam_mulai, jam_selesai, lokasi, maksimal_peserta, deskripsi)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        logged_in_user()["id"], venue_id, nama_kegiatan, jenis_olahraga,
                        tanggal, jam_mulai, jam_selesai, selected_venue["nama"],
                        maksimal_peserta, deskripsi,
                    ),
                )
                event_id = cursor.lastrowid
                connection.execute(
                    """
                    INSERT INTO event_participants (event_id, user_id, status, approved_at)
                    VALUES (%s, %s, 'approved', CURRENT_TIMESTAMP)
                    """,
                    (event_id, logged_in_user()["id"]),
                )
                connection.commit()
                connection.close()
                return redirect(url_for("event_detail", event_id=event_id))

    return render_template("event_form.html", error=error, venues=venues, current_user=logged_in_user())


@app.route("/events/<int:event_id>")
def event_detail(event_id):
    connection = get_db()
    event = connection.execute(
        """
        SELECT events.*, COALESCE(venues.nama, events.lokasi) AS lokasi,
               venues.alamat AS venue_address, venues.latitude, venues.longitude,
               users.nama AS creator_name,
               SUM(CASE WHEN event_participants.status = 'approved' THEN 1 ELSE 0 END) AS participant_count
        FROM events
        JOIN users ON users.id = events.creator_id
        LEFT JOIN venues ON venues.id = events.venue_id
        LEFT JOIN event_participants ON event_participants.event_id = events.id
        WHERE events.id = %s
        GROUP BY events.id
        """,
        (event_id,),
    ).fetchone()
    if event is None:
        connection.close()
        return "Event tidak ditemukan.", 404

    participants = connection.execute(
        """
        SELECT users.id, users.nama, users.avatar_filename
        FROM event_participants
        JOIN users ON users.id = event_participants.user_id
        WHERE event_participants.event_id = %s AND event_participants.status = 'approved'
        ORDER BY CASE WHEN event_participants.user_id = (SELECT creator_id FROM events WHERE id = %s) THEN 0 ELSE 1 END,
                 event_participants.joined_at ASC
        """,
        (event_id, event_id),
    ).fetchall()
    pending_applicants = connection.execute(
        """
        SELECT users.id, users.nama, users.email, users.avatar_filename, event_participants.joined_at
        FROM event_participants
        JOIN users ON users.id = event_participants.user_id
        WHERE event_participants.event_id = %s AND event_participants.status = 'pending'
        ORDER BY event_participants.joined_at ASC
        """,
        (event_id,),
    ).fetchall()
    current_user = logged_in_user()
    has_joined = False
    participation_status = None
    if current_user:
        participation = connection.execute(
            "SELECT status FROM event_participants WHERE event_id = %s AND user_id = %s",
            (event_id, current_user["id"]),
        ).fetchone()
        participation_status = participation["status"] if participation else None
        has_joined = participation_status == "approved"
    if current_user and event["status"] == "completed" and participation_status == "approved":
        rating_rows = connection.execute(
            """
            SELECT reviewed_id, rating, comment
            FROM participant_ratings
            WHERE event_id = %s AND reviewer_id = %s
            """,
            (event_id, current_user["id"]),
        ).fetchall()
        ratings_by_user = {rating["reviewed_id"]: dict(rating) for rating in rating_rows}
        for participant in participants:
            participant["my_rating"] = ratings_by_user.get(participant["id"])
    connection.close()
    return render_template(
        "event_detail.html",
        event=event,
        participants=participants,
        pending_applicants=pending_applicants,
        has_joined=has_joined,
        participation_status=participation_status,
        current_user=current_user,
        action_error=request.args.get("error"),
    )


@app.post("/events/<int:event_id>/join")
@login_required
def join_event(event_id):
    connection = get_db()
    event = connection.execute(
        "SELECT creator_id, maksimal_peserta, status FROM events WHERE id = %s", (event_id,)
    ).fetchone()
    if event is None:
        connection.close()
        return "Event tidak ditemukan.", 404
    if event["creator_id"] == logged_in_user()["id"] or event["status"] != "open":
        connection.close()
        return redirect(url_for("event_detail", event_id=event_id))
    count = connection.execute(
        "SELECT COUNT(*) AS total FROM event_participants WHERE event_id = %s AND status = 'approved'", (event_id,)
    ).fetchone()["total"]
    if count < event["maksimal_peserta"]:
        connection.execute(
            """
            INSERT INTO event_participants (event_id, user_id, status)
            VALUES (%s, %s, 'pending')
            ON DUPLICATE KEY UPDATE
                status = VALUES(status), approved_at = NULL, joined_at = CURRENT_TIMESTAMP
            """,
            (event_id, logged_in_user()["id"]),
        )
        connection.commit()
    connection.close()
    return redirect(url_for("event_detail", event_id=event_id))


@app.post("/events/<int:event_id>/leave")
@login_required
def leave_event(event_id):
    connection = get_db()
    event = connection.execute("SELECT status FROM events WHERE id = %s", (event_id,)).fetchone()
    if event is None or event["status"] not in {"open", "closed"}:
        connection.close()
        return redirect(url_for("event_detail", event_id=event_id))
    connection.execute(
        "DELETE FROM event_participants WHERE event_id = %s AND user_id = %s",
        (event_id, logged_in_user()["id"]),
    )
    connection.commit()
    connection.close()
    return redirect(url_for("event_detail", event_id=event_id))


def event_owner(event_id, user_id):
    connection = get_db()
    event = connection.execute("SELECT creator_id FROM events WHERE id = %s", (event_id,)).fetchone()
    connection.close()
    return event is not None and event["creator_id"] == user_id


def change_event_status(event_id, user_id, new_status, allowed_statuses, extra_values=None):
    connection = get_db()
    values = [new_status]
    assignments = ["status = %s"]
    if extra_values:
        for column, value in extra_values.items():
            if value == "CURRENT_TIMESTAMP":
                assignments.append(f"{column} = CURRENT_TIMESTAMP")
            else:
                assignments.append(f"{column} = %s")
                values.append(value)
    values.extend([event_id, user_id, *allowed_statuses])
    placeholders = ", ".join(["%s"] * len(allowed_statuses))
    cursor = connection.execute(
        f"UPDATE events SET {', '.join(assignments)} "
        f"WHERE id = %s AND creator_id = %s AND status IN ({placeholders})",
        tuple(values),
    )
    connection.commit()
    connection.close()
    return cursor.rowcount > 0


@app.post("/events/<int:event_id>/close")
@login_required
def close_event(event_id):
    change_event_status(event_id, logged_in_user()["id"], "closed", ["open"])
    return redirect(url_for("event_detail", event_id=event_id))


@app.post("/events/<int:event_id>/reopen")
@login_required
def reopen_event(event_id):
    change_event_status(event_id, logged_in_user()["id"], "open", ["closed"])
    return redirect(url_for("event_detail", event_id=event_id))


@app.post("/events/<int:event_id>/start")
@login_required
def start_event(event_id):
    change_event_status(
        event_id, logged_in_user()["id"], "ongoing", ["closed"],
        {"started_at": "CURRENT_TIMESTAMP"},
    )
    return redirect(url_for("event_detail", event_id=event_id))


@app.post("/events/<int:event_id>/complete")
@login_required
def complete_event(event_id):
    change_event_status(
        event_id, logged_in_user()["id"], "completed", ["ongoing"],
        {"completed_at": "CURRENT_TIMESTAMP"},
    )
    return redirect(url_for("event_detail", event_id=event_id))


@app.post("/events/<int:event_id>/cancel")
@login_required
def cancel_event(event_id):
    reason = request.form.get("reason", "").strip()
    if not reason:
        return redirect(url_for("event_detail", event_id=event_id, error="Alasan pembatalan wajib diisi."))
    change_event_status(
        event_id, logged_in_user()["id"], "cancelled", ["open", "closed", "ongoing"],
        {"cancel_reason": reason, "cancelled_at": "CURRENT_TIMESTAMP"},
    )
    return redirect(url_for("event_detail", event_id=event_id))


@app.post("/events/<int:event_id>/applicants/<int:user_id>/approve")
@login_required
def approve_applicant(event_id, user_id):
    if not event_owner(event_id, logged_in_user()["id"]):
        return "Akses ditolak.", 403
    connection = get_db()
    event = connection.execute("SELECT maksimal_peserta, status FROM events WHERE id = %s", (event_id,)).fetchone()
    approved_count = connection.execute(
        "SELECT COUNT(*) AS total FROM event_participants WHERE event_id = %s AND status = 'approved'", (event_id,)
    ).fetchone()["total"]
    if event["status"] == "open" and approved_count < event["maksimal_peserta"]:
        connection.execute(
            """
            UPDATE event_participants
            SET status = 'approved', approved_at = CURRENT_TIMESTAMP
            WHERE event_id = %s AND user_id = %s AND status = 'pending'
            """,
            (event_id, user_id),
        )
        connection.commit()
    connection.close()
    return redirect(url_for("event_detail", event_id=event_id))


@app.post("/events/<int:event_id>/applicants/<int:user_id>/reject")
@login_required
def reject_applicant(event_id, user_id):
    if not event_owner(event_id, logged_in_user()["id"]):
        return "Akses ditolak.", 403
    connection = get_db()
    connection.execute(
        "UPDATE event_participants SET status = 'rejected' WHERE event_id = %s AND user_id = %s AND status = 'pending'",
        (event_id, user_id),
    )
    connection.commit()
    connection.close()
    return redirect(url_for("event_detail", event_id=event_id))


@app.get("/users/<int:user_id>")
def public_profile(user_id):
    connection = get_db()
    user = connection.execute(
        "SELECT id, nama, email, avatar_filename, created_at FROM users WHERE id = %s", (user_id,)
    ).fetchone()
    if user is None:
        connection.close()
        return "Profil tidak ditemukan.", 404
    event_count = connection.execute(
        "SELECT COUNT(*) AS total FROM event_participants WHERE user_id = %s AND status = 'approved'", (user_id,)
    ).fetchone()["total"]
    rating_summary = connection.execute(
        """
        SELECT COALESCE(AVG(rating), 0) AS average_rating, COUNT(*) AS rating_count
        FROM participant_ratings
        WHERE reviewed_id = %s
        """,
        (user_id,),
    ).fetchone()
    recent_reviews = connection.execute(
        """
        SELECT participant_ratings.rating, participant_ratings.comment,
               users.nama AS reviewer_name
        FROM participant_ratings
        JOIN users ON users.id = participant_ratings.reviewer_id
        WHERE participant_ratings.reviewed_id = %s AND participant_ratings.comment IS NOT NULL
        ORDER BY participant_ratings.created_at DESC
        LIMIT 5
        """,
        (user_id,),
    ).fetchall()
    connection.close()
    return render_template(
        "public_profile.html",
        user=user,
        event_count=event_count,
        rating_summary=rating_summary,
        recent_reviews=recent_reviews,
        current_user=logged_in_user(),
    )


@app.route("/profile", methods=["GET", "POST"])
def profile():
    current_user = logged_in_user()
    if not current_user:
        return redirect(url_for("index"))

    message = None
    error = None
    if request.method == "POST":
        action = request.form.get("action", "avatar")
        if action == "details":
            nama = request.form.get("nama", "").strip()
            email = request.form.get("email", "").strip().lower()
            current_password = request.form.get("current_password", "")
            new_password = request.form.get("new_password", "")
            confirm_password = request.form.get("confirm_password", "")

            if not nama or not email:
                error = "Nama dan email wajib diisi."
            elif new_password and len(new_password) < 6:
                error = "Password baru minimal 6 karakter."
            elif new_password and new_password != confirm_password:
                error = "Konfirmasi password baru tidak sesuai."
            else:
                connection = get_db()
                existing_user = connection.execute(
                    "SELECT password_hash FROM users WHERE id = %s", (current_user["id"],)
                ).fetchone()
                email_exists = connection.execute(
                    "SELECT id FROM users WHERE email = %s AND id <> %s", (email, current_user["id"])
                ).fetchone()
                if email_exists:
                    error = "Email tersebut sudah digunakan akun lain."
                elif new_password and (not current_password or not check_password_hash(existing_user["password_hash"], current_password)):
                    error = "Password saat ini tidak sesuai."
                else:
                    if new_password:
                        connection.execute(
                            "UPDATE users SET nama = %s, email = %s, password_hash = %s WHERE id = %s",
                            (nama, email, generate_password_hash(new_password), current_user["id"]),
                        )
                    else:
                        connection.execute(
                            "UPDATE users SET nama = %s, email = %s WHERE id = %s",
                            (nama, email, current_user["id"]),
                        )
                    connection.commit()
                    message = "Profil berhasil diperbarui."
                    session["user"]["nama"] = nama
                    session["user"]["email"] = email
                    current_user = session["user"]
                connection.close()
        else:
            avatar = request.files.get("avatar")
            if not avatar or not avatar.filename:
                error = "Pilih foto terlebih dahulu."
            else:
                original_name = secure_filename(avatar.filename)
                extension = Path(original_name).suffix.lower().lstrip(".")
                if extension not in ALLOWED_AVATAR_EXTENSIONS:
                    error = "Format foto harus JPG, PNG, atau WEBP."
                else:
                    filename = f"{uuid.uuid4().hex}.{extension}"
                    avatar.save(AVATAR_FOLDER / filename)
                    connection = get_db()
                    old_avatar = connection.execute(
                        "SELECT avatar_filename FROM users WHERE id = %s", (current_user["id"],)
                    ).fetchone()["avatar_filename"]
                    connection.execute(
                        "UPDATE users SET avatar_filename = %s WHERE id = %s",
                        (filename, current_user["id"]),
                    )
                    connection.commit()
                    connection.close()
                    if old_avatar:
                        old_path = AVATAR_FOLDER / old_avatar
                        if old_path.exists():
                            old_path.unlink()
                    session["user"]["avatar_filename"] = filename
                    current_user = session["user"]
                    message = "Foto profil berhasil diperbarui."

    connection = get_db()
    rating_summary = connection.execute(
        """
        SELECT COALESCE(AVG(rating), 0) AS average_rating, COUNT(*) AS rating_count
        FROM participant_ratings
        WHERE reviewed_id = %s
        """,
        (current_user["id"],),
    ).fetchone()
    recent_reviews = connection.execute(
        """
        SELECT participant_ratings.rating, participant_ratings.comment,
               users.nama AS reviewer_name
        FROM participant_ratings
        JOIN users ON users.id = participant_ratings.reviewer_id
        WHERE participant_ratings.reviewed_id = %s AND participant_ratings.comment IS NOT NULL
        ORDER BY participant_ratings.created_at DESC
        LIMIT 5
        """,
        (current_user["id"],),
    ).fetchall()
    connection.close()
    return render_template(
        "profile.html",
        current_user=current_user,
        message=message,
        error=error,
        rating_summary=rating_summary,
        recent_reviews=recent_reviews,
    )


@app.get("/uploads/avatars/<filename>")
def avatar_file(filename):
    return send_from_directory(AVATAR_FOLDER, filename)


def request_data():
    return request.get_json(silent=True) or request.form


@app.post("/api/register")
def register():
    data = request_data()
    nama = data.get("nama", "").strip()
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")
    konfirmasi_password = data.get("konfirmasi_password", "")

    if not nama or not email or not password:
        return jsonify(success=False, message="Semua kolom wajib diisi."), 400
    if len(password) < 6:
        return jsonify(success=False, message="Password minimal 6 karakter."), 400
    if password != konfirmasi_password:
        return jsonify(success=False, message="Konfirmasi password tidak sesuai."), 400

    connection = get_db()
    try:
        cursor = connection.execute(
            "INSERT INTO users (nama, email, password_hash) VALUES (%s, %s, %s)",
            (nama, email, generate_password_hash(password)),
        )
        connection.commit()
    except Exception as error:
        connection.rollback()
        if "UNIQUE constraint failed" in str(error):
            return jsonify(success=False, message="Email tersebut sudah terdaftar."), 409
        raise
    finally:
        connection.close()

    return jsonify(success=True, message="Pendaftaran berhasil. Silakan masuk."), 201


@app.post("/api/login")
def login():
    data = request_data()
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")

    connection = get_db()
    user = connection.execute(
        "SELECT id, nama, email, password_hash, avatar_filename FROM users WHERE email = %s",
        (email,),
    ).fetchone()
    connection.close()

    if user is None or not check_password_hash(user["password_hash"], password):
        return jsonify(success=False, message="Email atau password salah."), 401

    session["user"] = {
        "id": user["id"],
        "nama": user["nama"],
        "email": user["email"],
        "avatar_filename": user["avatar_filename"],
    }
    return jsonify(success=True, message=f"Selamat datang, {user['nama']}.")


@app.post("/api/logout")
def logout():
    session.pop("user", None)
    return jsonify(success=True)


@app.post("/logout")
def logout_page():
    session.pop("user", None)
    return redirect(url_for("index"))


@app.route("/api/lapangan")
def fields_api():
    """Return fields, optionally filtered by type or search query."""
    connection = get_db()
    fields = [dict(field) for field in connection.execute("SELECT * FROM venues ORDER BY nama").fetchall()]
    connection.close()
    jenis = request.args.get("jenis", "Semua").strip().lower()
    query = request.args.get("q", "").strip().lower()

    if jenis and jenis != "semua":
        fields = [
            field
            for field in fields
            if field["jenis"].lower() == jenis
        ]

    if query:
        fields = [
            field
            for field in fields
            if query in field["nama"].lower() or query in field["alamat"].lower()
        ]

    return jsonify(fields)


@app.get("/api/venues/<venue_id>/availability")
def venue_availability(venue_id):
    tanggal = request.args.get("date", "").strip()
    connection = get_db()
    venue = connection.execute("SELECT * FROM venues WHERE id = %s", (venue_id,)).fetchone()
    if venue is None:
        connection.close()
        return jsonify(error="Lapangan tidak ditemukan."), 404
    booked_events = connection.execute(
        """
        SELECT jam_mulai, jam_selesai FROM events
        WHERE venue_id = %s AND tanggal = %s
        ORDER BY jam_mulai
        """,
        (venue_id, tanggal),
    ).fetchall()
    connection.close()
    booked = []
    for event in booked_events:
        start = int(event["jam_mulai"][:2])
        end = int(event["jam_selesai"][:2])
        booked.extend(f"{hour:02d}:00" for hour in range(start, end))
    return jsonify(jam_buka=venue["jam_buka"], jam_tutup=venue["jam_tutup"], booked=booked)


@app.errorhandler(FileNotFoundError)
def dataset_not_found(error):
    return jsonify(error="Dataset lapangan tidak ditemukan."), 500


if __name__ == "__main__":
    app.run(debug=True)
