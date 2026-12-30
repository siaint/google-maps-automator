import json
import sqlite3
from pathlib import Path
import config
from config import DB_FILE, PLACES_FILE


def get_db() -> sqlite3.Connection:
    """Возвращает соединение с SQLite с доступом к полям по именам колонок."""
    timeout_sec = float(getattr(config, "DB_TIMEOUT_SEC", 30.0))
    conn = sqlite3.connect(DB_FILE, timeout=timeout_sec)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=DELETE;")
    conn.execute("PRAGMA synchronous=FULL;")
    conn.execute("PRAGMA foreign_keys=ON;")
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
    """Сохраняет список объектов в JSON-файл с обновлением сквозного id."""
    for idx, item in enumerate(data):
        item["id"] = idx + 1
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _migrate_places_json_to_db(cursor: sqlite3.Cursor):
    """Однократно переносит существующую очередь из places.json в таблицу import_queue."""
    if not PLACES_FILE.exists():
        return
    cursor.execute("SELECT COUNT(*) FROM import_queue")
    if cursor.fetchone()[0] > 0:
        return

    legacy_items = load_json_file(PLACES_FILE)
    if not legacy_items:
        return

    for item in legacy_items:
        eval_id = item.get("evaluated_id")
        if not eval_id:
            orig_name = (item.get("original_name") or "").strip()
            r_name = (item.get("name") or "").strip()
            if orig_name:
                cursor.execute(
                    "SELECT id FROM evaluated_items WHERE LOWER(TRIM(original_name)) = LOWER(?) LIMIT 1",
                    (orig_name,),
                )
                row = cursor.fetchone()
                if row:
                    eval_id = row[0]
            if not eval_id and r_name:
                cursor.execute(
                    "SELECT id FROM evaluated_items WHERE LOWER(TRIM(name)) = LOWER(?) LIMIT 1",
                    (r_name,),
                )
                row = cursor.fetchone()
                if row:
                    eval_id = row[0]

        if not eval_id:
            continue

        list_name = (item.get("list_name") or "Хочу посетить").strip()
        search_query = (item.get("search_query") or "").strip()
        status = (item.get("status") or "В очереди").strip()
        if status not in ("В очереди", "Готово", "Уже есть", "Ошибка", "Отменено"):
            status = "В очереди"
        error = (item.get("error") or "").strip()

        cursor.execute(
            """
            INSERT OR IGNORE INTO import_queue (evaluated_id, list_name, search_query, status, error)
            VALUES (?, ?, ?, ?, ?)
            """,
            (eval_id, list_name, search_query, status, error),
        )


def init_db():
    """Создаёт таблицы и индексы в SQLite, выполняя авто-миграцию при необходимости."""
    timeout_sec = float(getattr(config, "DB_TIMEOUT_SEC", 30.0))
    conn = sqlite3.connect(DB_FILE, timeout=timeout_sec)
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
                    images_json TEXT DEFAULT '[]',
                    lat REAL DEFAULT 0.0,
                    lon REAL DEFAULT 0.0,
                    address TEXT DEFAULT '',
                    rating TEXT DEFAULT '-',
                    personal_rating REAL DEFAULT 0.0,
                    global_rating REAL DEFAULT 0.0,
                    rating_comment TEXT DEFAULT '',
                    score_log TEXT DEFAULT '',
                    list_name TEXT DEFAULT 'Хочу посетить',
                    imported_list TEXT DEFAULT '',
                    hidden INTEGER DEFAULT 0,
                    validated_url TEXT DEFAULT '',
                    last_search_query TEXT DEFAULT '',
                    osm_location TEXT DEFAULT '',
                    local_location TEXT DEFAULT ''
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
            if "local_location" not in columns:
                try:
                    cursor.execute("ALTER TABLE evaluated_items ADD COLUMN local_location TEXT DEFAULT ''")
                except Exception:
                    pass
            if "score_log" not in columns:
                try:
                    cursor.execute("ALTER TABLE evaluated_items ADD COLUMN score_log TEXT DEFAULT ''")
                except Exception:
                    pass
            if "images_json" not in columns:
                try:
                    cursor.execute("ALTER TABLE evaluated_items ADD COLUMN images_json TEXT DEFAULT '[]'")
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
                images_json TEXT DEFAULT '[]',
                lat REAL DEFAULT 0.0,
                lon REAL DEFAULT 0.0,
                address TEXT DEFAULT '',
                rating TEXT DEFAULT '-',
                personal_rating REAL DEFAULT 0.0,
                global_rating REAL DEFAULT 0.0,
                rating_comment TEXT DEFAULT '',
                score_log TEXT DEFAULT '',
                list_name TEXT DEFAULT 'Хочу посетить',
                imported_list TEXT DEFAULT '',
                hidden INTEGER DEFAULT 0,
                validated_url TEXT DEFAULT '',
                last_search_query TEXT DEFAULT '',
                osm_location TEXT DEFAULT '',
                local_location TEXT DEFAULT ''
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

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS import_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            evaluated_id INTEGER NOT NULL UNIQUE,
            list_name TEXT NOT NULL DEFAULT 'Хочу посетить',
            search_query TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'В очереди',
            error TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (evaluated_id) REFERENCES evaluated_items(id) ON DELETE CASCADE
        )
    ''')
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_import_queue_status ON import_queue (status)")

    _migrate_places_json_to_db(cursor)

    conn.commit()
    conn.close()