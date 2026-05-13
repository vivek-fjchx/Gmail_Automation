import sqlite3
from datetime import datetime

DB_NAME = "app.db"

def get_db_connection():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db_connection()
    cur = conn.cursor()

    # Users table (already exists)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            access_token TEXT,
            refresh_token TEXT,
            token_uri TEXT,
            client_id TEXT,
            client_secret TEXT,
            scopes TEXT,
            whatsapp_number TEXT,
            created_at TEXT,
            updated_at TEXT
        )
    """)

    # New table: resumes
    # in init_db()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS resumes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        file_name TEXT,
        file_path TEXT,
        resume_text TEXT,
        embedding TEXT,         -- NEW: store BERT vector as JSON
        upload_date TEXT,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)


    # New table: user_profile (parsed from resume later)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS user_profile (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            skills TEXT,       -- can store as comma-separated or JSON string
            job_roles TEXT,    -- same as above
            resume_text TEXT,  -- optional: keep cleaned resume text here
            updated_at TEXT,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    """)

    conn.commit()
    conn.close()
    print("Database initialized.")
