import csv
import os
import uuid
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template, request, send_from_directory, session, url_for
from werkzeug.utils import secure_filename
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db, init_db


BASE_DIR = Path(__file__).resolve().parent
DATASET_PATH = BASE_DIR / "Dataset" / "dataset_futsal_sepakbola_jogja_sleman.csv"
AVATAR_FOLDER = BASE_DIR / "static" / "uploads" / "avatars"
ALLOWED_AVATAR_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "mabarbola-development-key")
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
AVATAR_FOLDER.mkdir(parents=True, exist_ok=True)
init_db()


def load_fields():
    """Load venue data from the project CSV dataset."""
    with DATASET_PATH.open(encoding="utf-8-sig", newline="") as file:
        return [
            {
                **row,
                "latitude": float(row["latitude"]),
                "longitude": float(row["longitude"]),
            }
            for row in csv.DictReader(file)
        ]


@app.route("/")
def index():
    return render_template("index.html", current_user=session.get("user"))


def user_initials(name):
    words = name.strip().split()
    return "".join(word[0] for word in words[:2]).upper() or "U"


@app.context_processor
def inject_template_helpers():
    return {"user_initials": user_initials}


def logged_in_user():
    return session.get("user")


@app.route("/profile", methods=["GET", "POST"])
def profile():
    current_user = logged_in_user()
    if not current_user:
        return redirect(url_for("index"))

    message = None
    error = None
    if request.method == "POST":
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
                    "SELECT avatar_filename FROM users WHERE id = ?", (current_user["id"],)
                ).fetchone()["avatar_filename"]
                connection.execute(
                    "UPDATE users SET avatar_filename = ? WHERE id = ?",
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

    return render_template("profile.html", current_user=current_user, message=message, error=error)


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
            "INSERT INTO users (nama, email, password_hash) VALUES (?, ?, ?)",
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
        "SELECT id, nama, email, password_hash, avatar_filename FROM users WHERE email = ?",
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
    fields = load_fields()
    jenis = request.args.get("jenis", "Semua").strip().lower()
    query = request.args.get("q", "").strip().lower()

    if jenis and jenis != "semua":
        fields = [
            field
            for field in fields
            if field["jenis"].lower() == jenis or field["jenis"].lower() == "keduanya"
        ]

    if query:
        fields = [
            field
            for field in fields
            if query in field["nama"].lower() or query in field["alamat"].lower()
        ]

    return jsonify(fields)


@app.errorhandler(FileNotFoundError)
def dataset_not_found(error):
    return jsonify(error="Dataset lapangan tidak ditemukan."), 500


if __name__ == "__main__":
    app.run(debug=True)
