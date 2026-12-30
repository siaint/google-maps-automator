import sqlite3
from config import DB_FILE


def drop_rating_anchors():
    conn = sqlite3.connect(DB_FILE, timeout=30.0)
    try:
        cursor = conn.cursor()
        cursor.execute("DROP TABLE IF EXISTS rating_anchors;")
        conn.commit()
        conn.execute("VACUUM;")
        print(f"Таблица rating_anchors удалена из {DB_FILE}.")
    finally:
        conn.close()


if __name__ == "__main__":
    drop_rating_anchors()