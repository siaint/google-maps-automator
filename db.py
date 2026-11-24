import json
import sqlite3
from pathlib import Path
from config import DB_FILE


def get_db() -> sqlite3.Connection:
    """Возвращает соединение с SQLite с доступом к полям по именам колонок."""
    conn = sqlite3.connect(DB_FILE, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=DELETE;")
    conn.execute("PRAGMA synchronous=FULL;")
    return conn


def load_json_file(file_path: Path) -> list:
    """Загружает список объектов из JSON-файла с гарантией наличия id."""
    if not file_path.exists():
        return []
    with open(file_path, "r", encoding="utf-8") as f:
        try:
            data = json.load(f)
            for idx, item in enumerate(data):
                if "id" not in item:
                    item["id"] = idx + 1
            return data
        except Exception:
            return []


def save_json_file(file_path: Path, data: list):
    """Сохраняет список объектов в JSON-файайл с обновлением сквозного id."""
    for idx, item in enumerate(data):
        item["id"] = idx + 1
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def init_db():
    """Создаёт таблицы и индексы в SQLite, выполняя авто-миграцию при необходимости."""
    conn = sqlite3.connect(DB_FILE, timeout=30.0)
    cursor = conn.cursor()

    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='evaluated_items'")
    table_exists = cursor.fetchone()

    if table_exists:
        cursor.execute("PRAGMA table_info(evaluated_items)")
        columns = [col[1] for col in cursor.fetchall()]

        if "hidden" not in columns or "address" not in columns or "validated_url" not in columns or "last_search_query" not in columns:
            cursor.execute("ALTER TABLE evaluated_items RENAME TO evaluated_items_old")

            cursor.execute('''
                CREATE TABLE evaluated_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    original_name TEXT,
                    search_region TEXT,
                    url TEXT,
                    image TEXT,
                    lat REAL DEFAULT 0.0,
                    lon REAL DEFAULT 0.0,
                    address TEXT DEFAULT '',
                    rating TEXT DEFAULT '-',
                    personal_rating REAL DEFAULT 0.0,
                    global_rating REAL DEFAULT 0.0,
                    rating_comment TEXT DEFAULT '',
                    list_name TEXT DEFAULT 'Хочу посетить',
                    imported_list TEXT DEFAULT '',
                    hidden INTEGER DEFAULT 0,
                    validated_url TEXT DEFAULT '',
                    last_search_query TEXT DEFAULT '',
                    osm_location TEXT DEFAULT ''
                )
            ''')

            cursor.execute('''
                INSERT INTO evaluated_items (id, name, original_name, search_region, url, image, rating, personal_rating, global_rating, rating_comment, list_name, imported_list, hidden)
                SELECT id, name, original_name, search_region, url, image, rating, personal_rating, global_rating, rating_comment, list_name, imported_list, hidden 
                FROM evaluated_items_old
            ''')
            cursor.execute("DROP TABLE evaluated_items_old")
        else:
            if "osm_location" not in columns:
                try:
                    cursor.execute("ALTER TABLE evaluated_items ADD COLUMN osm_location TEXT DEFAULT ''")
                except Exception:
                    pass
    else:
        cursor.execute('''
            CREATE TABLE evaluated_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                original_name TEXT,
                search_region TEXT,
                url TEXT,
                image TEXT,
                lat REAL DEFAULT 0.0,
                lon REAL DEFAULT 0.0,
                address TEXT DEFAULT '',
                rating TEXT DEFAULT '-',
                personal_rating REAL DEFAULT 0.0,
                global_rating REAL DEFAULT 0.0,
                rating_comment TEXT DEFAULT '',
                list_name TEXT DEFAULT 'Хочу посетить',
                imported_list TEXT DEFAULT '',
                hidden INTEGER DEFAULT 0,
                validated_url TEXT DEFAULT '',
                last_search_query TEXT DEFAULT '',
                osm_location TEXT DEFAULT ''
            )
        ''')

    cursor.execute("DROP INDEX IF EXISTS idx_evaluated_orig_name")
    cursor.execute("DROP INDEX IF EXISTS idx_evaluated_name_region")
    cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_evaluated_name_address ON evaluated_items (name, address) WHERE address != ''")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_evaluated_lat_lon ON evaluated_items (lat, lon)")

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS rating_anchors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            original_name TEXT DEFAULT '',
            location TEXT DEFAULT '',
            category TEXT DEFAULT '',
            target_score REAL NOT NULL,
            rationale TEXT NOT NULL,
            is_active INTEGER DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    conn.commit()
    conn.close()