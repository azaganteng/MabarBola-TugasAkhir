import csv
import os
from pathlib import Path

import pymysql
from pymysql.cursors import DictCursor


BASE_DIR = Path(__file__).resolve().parent
DATASET_PATH = BASE_DIR / "Dataset" / "dataset_futsal_sepakbola_jogja_sleman.csv"

DB_HOST = os.environ.get("MARIADB_HOST", "127.0.0.1")
DB_PORT = int(os.environ.get("MARIADB_PORT", "3306"))
DB_USER = os.environ.get("MARIADB_USER", "root")
DB_PASSWORD = os.environ.get("MARIADB_PASSWORD", "")
DB_NAME = os.environ.get("MARIADB_DATABASE", "mabarbola")


class DatabaseConnection:
    """Adapter agar pemanggilan connection.execute() lama tetap kompatibel."""

    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, parameters=None):
        cursor = self.connection.cursor()
        cursor.execute(query, parameters or ())
        return cursor

    def executemany(self, query, parameters):
        cursor = self.connection.cursor()
        cursor.executemany(query, parameters)
        return cursor

    def commit(self):
        self.connection.commit()

    def rollback(self):
        self.connection.rollback()

    def close(self):
        self.connection.close()


def _connect_server():
    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=True,
    )


def get_db():
    return DatabaseConnection(pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=False,
    ))


def init_db():
    try:
        server = _connect_server()
        server.cursor().execute(
            f"CREATE DATABASE IF NOT EXISTS `{DB_NAME}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
        server.close()
    except Exception:
        pass  # di hosting, database sudah dibuat lewat cPanel

    connection = get_db()
    ...
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INT PRIMARY KEY AUTO_INCREMENT,
            nama VARCHAR(255) NOT NULL,
            email VARCHAR(255) NOT NULL UNIQUE,
            password_hash VARCHAR(255) NOT NULL,
            avatar_filename VARCHAR(255),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        ) ENGINE=InnoDB
        """
    )
    columns = [row["Field"] for row in connection.execute("SHOW COLUMNS FROM users").fetchall()]
    if "avatar_filename" not in columns:
        connection.execute("ALTER TABLE users ADD COLUMN avatar_filename VARCHAR(255)")

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS venues (
            id VARCHAR(100) PRIMARY KEY,
            nama VARCHAR(255) NOT NULL,
            alamat TEXT NOT NULL,
            kota VARCHAR(100) NOT NULL,
            jenis VARCHAR(100) NOT NULL,
            latitude DOUBLE NOT NULL,
            longitude DOUBLE NOT NULL,
            jam_buka VARCHAR(5) NOT NULL DEFAULT '07:00',
            jam_tutup VARCHAR(5) NOT NULL DEFAULT '24:00'
        ) ENGINE=InnoDB
        """
    )
    if connection.execute("SELECT COUNT(*) AS total FROM venues").fetchone()["total"] == 0:
        with DATASET_PATH.open(encoding="utf-8-sig", newline="") as file:
            connection.executemany(
                """
                INSERT INTO venues
                (id, nama, alamat, kota, jenis, latitude, longitude)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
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
            id INT PRIMARY KEY AUTO_INCREMENT,
            creator_id INT NOT NULL,
            venue_id VARCHAR(100),
            nama_kegiatan VARCHAR(255) NOT NULL,
            jenis_olahraga VARCHAR(100) NOT NULL,
            tanggal VARCHAR(20) NOT NULL,
            jam_mulai VARCHAR(5) NOT NULL,
            jam_selesai VARCHAR(5) NOT NULL,
            lokasi TEXT NOT NULL,
            maksimal_peserta INT NOT NULL,
            deskripsi TEXT,
            status VARCHAR(20) NOT NULL DEFAULT 'open',
            cancel_reason TEXT,
            started_at DATETIME NULL,
            completed_at DATETIME NULL,
            cancelled_at DATETIME NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (creator_id) REFERENCES users (id) ON DELETE CASCADE,
            FOREIGN KEY (venue_id) REFERENCES venues (id) ON DELETE SET NULL
        ) ENGINE=InnoDB
        """
    )
    event_columns = [row["Field"] for row in connection.execute("SHOW COLUMNS FROM events").fetchall()]
    if "venue_id" not in event_columns:
        connection.execute("ALTER TABLE events ADD COLUMN venue_id VARCHAR(100)")
        connection.execute(
            """UPDATE events e JOIN venues v ON v.nama = e.lokasi
               SET e.venue_id = v.id WHERE e.venue_id IS NULL"""
        )
    if "status" not in event_columns:
        connection.execute("ALTER TABLE events ADD COLUMN status VARCHAR(20) NOT NULL DEFAULT 'open'")
    if "cancel_reason" not in event_columns:
        connection.execute("ALTER TABLE events ADD COLUMN cancel_reason TEXT NULL")
    if "started_at" not in event_columns:
        connection.execute("ALTER TABLE events ADD COLUMN started_at DATETIME NULL")
    if "completed_at" not in event_columns:
        connection.execute("ALTER TABLE events ADD COLUMN completed_at DATETIME NULL")
    if "cancelled_at" not in event_columns:
        connection.execute("ALTER TABLE events ADD COLUMN cancelled_at DATETIME NULL")

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS event_participants (
            id INT PRIMARY KEY AUTO_INCREMENT,
            event_id INT NOT NULL,
            user_id INT NOT NULL,
            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            status VARCHAR(20) NOT NULL DEFAULT 'approved',
            approved_at TIMESTAMP NULL,
            UNIQUE KEY unique_event_user (event_id, user_id),
            FOREIGN KEY (event_id) REFERENCES events (id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        ) ENGINE=InnoDB
        """
    )
    participant_columns = [row["Field"] for row in connection.execute("SHOW COLUMNS FROM event_participants").fetchall()]
    if "status" not in participant_columns:
        connection.execute("ALTER TABLE event_participants ADD COLUMN status VARCHAR(20) NOT NULL DEFAULT 'approved'")
    if "approved_at" not in participant_columns:
        connection.execute("ALTER TABLE event_participants ADD COLUMN approved_at TIMESTAMP NULL")
    connection.execute(
        """
        INSERT IGNORE INTO event_participants (event_id, user_id, status, approved_at)
        SELECT id, creator_id, 'approved', CURRENT_TIMESTAMP FROM events
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS participant_ratings (
            id INT PRIMARY KEY AUTO_INCREMENT,
            event_id INT NOT NULL,
            reviewer_id INT NOT NULL,
            reviewed_id INT NOT NULL,
            rating TINYINT NOT NULL,
            comment TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            UNIQUE KEY unique_participant_rating (event_id, reviewer_id, reviewed_id),
            FOREIGN KEY (event_id) REFERENCES events (id) ON DELETE CASCADE,
            FOREIGN KEY (reviewer_id) REFERENCES users (id) ON DELETE CASCADE,
            FOREIGN KEY (reviewed_id) REFERENCES users (id) ON DELETE CASCADE
        ) ENGINE=InnoDB
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS event_messages (
            id INT PRIMARY KEY AUTO_INCREMENT,
            event_id INT NOT NULL,
            user_id INT NOT NULL,
            message TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (event_id) REFERENCES events (id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
            INDEX event_messages_event_id (event_id, id)
        ) ENGINE=InnoDB
        """
    )
    connection.commit()
    connection.close()
