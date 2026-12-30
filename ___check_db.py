import sqlite3
from config import DB_FILE

conn = sqlite3.connect(DB_FILE)
conn.row_factory = sqlite3.Row
cursor = conn.cursor()
cursor.execute("SELECT id, name, lat, lon, address FROM evaluated_items ORDER BY id DESC LIMIT 5")
for row in cursor.fetchall():
    print(f"ID: {row['id']} | Название: {row['name']} | Адрес: {row['address']} | Координаты: ({row['lat']}, {row['lon']})")
conn.close()