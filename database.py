import csv
import sqlite3
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "mabarbola.db"
DATASET_PATH = BASE_DIR / "Dataset" / "dataset_futsal_sepakbola_jogja_sleman.csv"


def get_db():
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    connection = get_db()
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nama TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            avatar_filename TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    columns = [row[1] for row in connection.execute("PRAGMA table_info(users)").fetchall()]
    if "avatar_filename" not in columns:
        connection.execute("ALTER TABLE users ADD COLUMN avatar_filename TEXT")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS venues (
            id TEXT PRIMARY KEY,
            nama TEXT NOT NULL,
            alamat TEXT NOT NULL,
            kota TEXT NOT NULL,
            jenis TEXT NOT NULL,
            latitude REAL NOT NULL,
            longitude REAL NOT NULL,
            jam_buka TEXT NOT NULL DEFAULT '07:00',
            jam_tutup TEXT NOT NULL DEFAULT '24:00'
        )
        """
    )
    if connection.execute("SELECT COUNT(*) FROM venues").fetchone()[0] == 0:
        with DATASET_PATH.open(encoding="utf-8-sig", newline="") as file:
            connection.executemany(
                """
                INSERT INTO venues
                (id, nama, alamat, kota, jenis, latitude, longitude)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        row["id"], row["nama"], row["alamat"], row["kota"], row["jenis"],
                        float(row["latitude"]), float(row["longitude"]),
                    )
                    for row in csv.DictReader(file)
                ],
            )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            creator_id INTEGER NOT NULL,
            venue_id TEXT,
            nama_kegiatan TEXT NOT NULL,
            jenis_olahraga TEXT NOT NULL,
            tanggal TEXT NOT NULL,
            jam_mulai TEXT NOT NULL,
            jam_selesai TEXT NOT NULL,
            lokasi TEXT NOT NULL,
            maksimal_peserta INTEGER NOT NULL,
            deskripsi TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (creator_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """
    )
    event_columns = [row[1] for row in connection.execute("PRAGMA table_info(events)").fetchall()]
    if "venue_id" not in event_columns:
        connection.execute("ALTER TABLE events ADD COLUMN venue_id TEXT")
    connection.execute(
        """
        UPDATE events
        SET venue_id = (SELECT venues.id FROM venues WHERE venues.nama = events.lokasi)
        WHERE venue_id IS NULL
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS event_participants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            status TEXT NOT NULL DEFAULT 'approved',
            approved_at TIMESTAMP,
            UNIQUE (event_id, user_id),
            FOREIGN KEY (event_id) REFERENCES events (id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """
    )
    participant_columns = [row[1] for row in connection.execute("PRAGMA table_info(event_participants)").fetchall()]
    if "status" not in participant_columns:
        connection.execute("ALTER TABLE event_participants ADD COLUMN status TEXT NOT NULL DEFAULT 'approved'")
    if "approved_at" not in participant_columns:
        connection.execute("ALTER TABLE event_participants ADD COLUMN approved_at TIMESTAMP")
    connection.execute(
        """
        INSERT OR IGNORE INTO event_participants (event_id, user_id, status, approved_at)
        SELECT id, creator_id, 'approved', CURRENT_TIMESTAMP FROM events
        """
    )
    connection.commit()
    connection.close()
