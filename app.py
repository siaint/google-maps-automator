import sys
import io
import re
import sqlite3
import logging
import threading
import math
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from config import PLACES_FILE, SCRAPED_FILE
from maps_automator import MapsAutomator
from scrapers.trip_scraper import scrape_trip_attractions
from geo_service import haversine_distance, get_clean_admin_location, get_local_admin_location
from db import init_db, get_db, load_json_file, save_json_file
from scrapers.trip_scraper import scrape_trip_attractions, enrich_missing_trip_items
import ai_service


class EndpointFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return "/api/places" not in msg and "/api/ai/blitz_status" not in msg


logging.getLogger("uvicorn.access").addFilter(EndpointFilter())

init_db()

automator = MapsAutomator()
executor = ThreadPoolExecutor(max_workers=1)

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

trip_cancelled = False

# Глобальное состояние фонового блица
blitz_cancelled = False
blitz_status = {
    "is_running": False,
    "current": 0,
    "total": 0,
    "stage": "",
    "message": ""
}


class LogBuffer(io.TextIOBase):
    def __init__(self):
        self.log_lines = []

    def write(self, text):
        if text:
            self.log_lines.append(text)
            if len(self.log_lines) > 500:
                self.log_lines.pop(0)
        sys.__stdout__.write(text)

    def get_logs(self):
        return "".join(self.log_lines)

    def clear(self):
        self.log_lines = []


log_buffer = LogBuffer()


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    automator.stop()


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

scraped_cache = load_json_file(SCRAPED_FILE)
places_cache = load_json_file(PLACES_FILE)


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/api/ai/models")
def get_available_ai_models():
    enabled = ai_service.get_enabled_guide_models()
    default_id = ai_service.DEFAULT_GUIDE_MODEL
    if enabled and not any(m["id"] == default_id for m in enabled):
        default_id = enabled[0]["id"]
    return JSONResponse({
        "models": enabled,
        "default": default_id,
    })


@app.get("/api/scraped")
def get_scraped():
    global scraped_cache
    return JSONResponse(scraped_cache)


@app.post("/api/scrape/trip")
async def scrape_trip(region: str = Form(...), limit: int = Form(300), list_name: str = Form("Хочу посетить")):
    global trip_cancelled, scraped_cache

    if trip_cancelled is False and any(t.is_alive() for t in threading.enumerate() if "_run_trip_scraping" in t.name):
        return JSONResponse({"status": "error", "message": "Сбор уже выполняется"}, status_code=400)

    trip_cancelled = False
    log_buffer.clear()

    def is_cancelled():
        return trip_cancelled

    def _run_trip_scraping():
        global scraped_cache
        old_stdout = sys.stdout
        sys.stdout = log_buffer
        try:
            collected_data = scrape_trip_attractions(region, list_name=list_name, limit=limit, stop_callback=is_cancelled)
            scraped_cache = collected_data
            save_json_file(SCRAPED_FILE, scraped_cache)
            print(f"\nВсего успешно обработано: {len(scraped_cache)} объектов.")
        except Exception as e:
            print(f"\n[ERROR] {e}")
        finally:
            sys.stdout = old_stdout

    thread = threading.Thread(target=_run_trip_scraping, name="_run_trip_scraping")
    thread.start()

    return JSONResponse({
        "status": "started",
        "message": "Сбор запущен в фоне"
    })


@app.post("/api/evaluated/repair_trip")
async def repair_evaluated_trip():
    global trip_cancelled

    if trip_cancelled is False and any(t.is_alive() for t in threading.enumerate() if "_run_trip_" in t.name):
        return JSONResponse({"status": "error", "message": "Сбор или дозагрузка уже выполняется"}, status_code=400)

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, name, original_name, url, image, lat, lon, address
        FROM evaluated_items
        WHERE hidden = 0
          AND (lat = 0.0 OR lon = 0.0 OR lat IS NULL OR lon IS NULL OR address IS NULL OR TRIM(address) = '')
          AND url LIKE '%trip.com%'
    """)
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()

    if not rows:
        return JSONResponse({"status": "success", "message": "Нет неполных объектов с ссылкой на Trip.com"})

    trip_cancelled = False
    log_buffer.clear()

    def is_cancelled():
        return trip_cancelled

    def _run_trip_repair():
        old_stdout = sys.stdout
        sys.stdout = log_buffer
        try:
            updated_rows, count = enrich_missing_trip_items(rows, stop_callback=is_cancelled)
            if updated_rows:
                db_conn = get_db()
                cur = db_conn.cursor()
                for u in updated_rows:
                    cur.execute("""
                        UPDATE evaluated_items
                        SET lat = CASE WHEN ? != 0.0 THEN ? ELSE lat END,
                            lon = CASE WHEN ? != 0.0 THEN ? ELSE lon END,
                            original_name = COALESCE(NULLIF(?, ''), original_name),
                            image = COALESCE(NULLIF(?, ''), image),
                            address = COALESCE(NULLIF(?, ''), address)
                        WHERE id = ?
                    """, (
                        u["lat"], u["lat"],
                        u["lon"], u["lon"],
                        u.get("original_name") or "",
                        u.get("image") or "",
                        u.get("address") or "",
                        u["id"]
                    ))
                db_conn.commit()
                db_conn.close()
                print(f"\nВ базе данных обновлено записей: {count}")
        except Exception as e:
            print(f"\n[ERROR] {e}")
        finally:
            sys.stdout = old_stdout

    thread = threading.Thread(target=_run_trip_repair, name="_run_trip_repair")
    thread.start()

    return JSONResponse({
        "status": "started",
        "total": len(rows),
        "message": f"Запущена дозагрузка для {len(rows)} объектов"
    })


@app.post("/api/scrape/trip/stop")
async def stop_trip_scrape():
    global trip_cancelled
    trip_cancelled = True
    return JSONResponse({"status": "stopping"})


@app.get("/api/scraper/logs")
def get_scraper_logs():
    return JSONResponse({"logs": log_buffer.get_logs()})


@app.delete("/api/scraped/{item_id}")
def delete_scraped_item(item_id: int):
    global scraped_cache
    scraped_cache = [x for x in scraped_cache if x["id"] != item_id]
    save_json_file(SCRAPED_FILE, scraped_cache)
    return JSONResponse({"status": "deleted", "id": item_id})


@app.delete("/api/scraped")
def clear_scraped():
    global scraped_cache
    scraped_cache = []
    save_json_file(SCRAPED_FILE, scraped_cache)
    return JSONResponse({"status": "cleared"})


@app.post("/api/scraped/transfer_to_evaluated")
async def transfer_to_evaluated(request: Request):
    try:
        body = await request.json()
        if isinstance(body, dict):
            items = body.get("items", [])
            clear_existing = body.get("clear", False)
        else:
            items = body
            clear_existing = False
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    conn = get_db()
    cursor = conn.cursor()

    if clear_existing:
        cursor.execute("UPDATE evaluated_items SET hidden = 1 WHERE hidden = 0")

    added_count = 0
    duplicate_count = 0
    skipped_empty = 0
    db_conflicts = 0

    for item in items:
        raw_name = (item.get("name") or "").strip()
        orig_name = (item.get("original_name") or "").strip()
        item_url = (item.get("url") or "").strip()
        item_img = (item.get("image") or "").strip()
        item_lat = float(item.get("lat") or 0.0)
        item_lon = float(item.get("lon") or 0.0)
        item_addr = (item.get("address") or "").strip()
        search_reg = (item.get("search_region") or "").strip()
        raw_list = (item.get("list_name") or "Хочу посетить").strip()

        if not raw_name and not orig_name:
            skipped_empty += 1
            continue

        candidates = []
        query_candidates = """
            SELECT id, search_region, lat, lon, address, imported_list, hidden 
            FROM evaluated_items 
            WHERE LOWER(TRIM(original_name)) = LOWER(?)
            ORDER BY (imported_list != '' AND imported_list IS NOT NULL) DESC, 
                     (lat != 0.0 AND lon != 0.0) DESC, 
                     id DESC
        """
        if orig_name:
            cursor.execute(query_candidates, (orig_name,))
            candidates = cursor.fetchall()

        if not candidates and raw_name:
            query_candidates_name = """
                SELECT id, search_region, lat, lon, address, imported_list, hidden 
                FROM evaluated_items 
                WHERE LOWER(TRIM(name)) = LOWER(?)
                ORDER BY (imported_list != '' AND imported_list IS NOT NULL) DESC, 
                         (lat != 0.0 AND lon != 0.0) DESC, 
                         id DESC
            """
            cursor.execute(query_candidates_name, (raw_name,))
            candidates = cursor.fetchall()

        if not candidates and raw_name and item_addr:
            query_by_addr = """
                SELECT id, search_region, lat, lon, address, imported_list, hidden 
                FROM evaluated_items 
                WHERE LOWER(TRIM(name)) = LOWER(?) AND LOWER(TRIM(address)) = LOWER(?)
                ORDER BY (imported_list != '' AND imported_list IS NOT NULL) DESC, id DESC
            """
            cursor.execute(query_by_addr, (raw_name, item_addr))
            candidates = cursor.fetchall()

        matched_existing = None
        for cand in candidates:
            c_lat = float(cand["lat"] or 0.0)
            c_lon = float(cand["lon"] or 0.0)

            has_item_coords = bool(item_lat and item_lon)
            has_cand_coords = bool(c_lat and c_lon)

            if has_item_coords and has_cand_coords:
                dist = haversine_distance(item_lat, item_lon, c_lat, c_lon)
                if dist <= 45.0:
                    matched_existing = cand
                    break
            elif cand["imported_list"]:
                matched_existing = cand
                break
            elif not has_item_coords and not has_cand_coords:
                matched_existing = cand
                break
            elif item_addr and cand["address"] and item_addr.lower() == cand["address"].lower():
                matched_existing = cand
                break

        if not matched_existing:
            try:
                cursor.execute('''
                    INSERT OR IGNORE INTO evaluated_items (name, original_name, search_region, url, image, lat, lon, address, list_name, hidden, osm_location)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '')
                ''', (raw_name, orig_name, search_reg, item_url, item_img, item_lat, item_lon, item_addr, raw_list))
                if cursor.rowcount > 0:
                    added_count += 1
                else:
                    duplicate_count += 1
            except sqlite3.IntegrityError:
                db_conflicts += 1
                duplicate_count += 1
        else:
            raw_reg_str = matched_existing["search_region"] or ""
            existing_regions = [r.strip() for r in raw_reg_str.split(';') if r.strip()]
            if search_reg and search_reg not in existing_regions:
                existing_regions.append(search_reg)
            merged_regions = "; ".join(existing_regions) if existing_regions else search_reg

            try:
                cursor.execute('''
                    UPDATE evaluated_items 
                    SET url = COALESCE(NULLIF(?, ''), url), 
                        image = COALESCE(NULLIF(?, ''), image),
                        original_name = COALESCE(NULLIF(?, ''), original_name),
                        lat = CASE WHEN lat = 0.0 THEN ? ELSE lat END,
                        lon = CASE WHEN lon = 0.0 THEN ? ELSE lon END,
                        address = CASE WHEN address IS NULL OR address = '' THEN ? ELSE address END,
                        search_region = ?,
                        list_name = ?,
                        hidden = 0
                    WHERE id = ?
                ''', (item_url, item_img, orig_name, item_lat, item_lon, item_addr, merged_regions, raw_list, matched_existing["id"]))
                duplicate_count += 1
            except sqlite3.IntegrityError:
                cursor.execute('''
                    UPDATE evaluated_items 
                    SET url = COALESCE(NULLIF(?, ''), url), 
                        image = COALESCE(NULLIF(?, ''), image),
                        original_name = COALESCE(NULLIF(?, ''), original_name),
                        lat = CASE WHEN lat = 0.0 THEN ? ELSE lat END,
                        lon = CASE WHEN lon = 0.0 THEN ? ELSE lon END,
                        search_region = ?,
                        list_name = ?,
                        hidden = 0
                    WHERE id = ?
                ''', (item_url, item_img, orig_name, item_lat, item_lon, merged_regions, raw_list, matched_existing["id"]))
                duplicate_count += 1

    conn.commit()
    cursor.execute("SELECT COUNT(*) FROM evaluated_items WHERE hidden = 0")
    total_count = cursor.fetchone()[0]
    conn.close()

    return JSONResponse({
        "status": "success",
        "added_count": added_count,
        "duplicate_count": duplicate_count,
        "skipped_empty": skipped_empty,
        "db_conflicts": db_conflicts,
        "total_count": total_count
    })


@app.get("/api/evaluated")
def get_evaluated():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, name, original_name, search_region, url, image, lat, lon, address,
               rating, personal_rating, global_rating, list_name, imported_list, hidden, rating_comment,
               osm_location 
        FROM evaluated_items WHERE hidden = 0 ORDER BY id ASC
    """)
    rows = [dict(row) for row in cursor.fetchall()]
    conn.close()

    places = load_json_file(PLACES_FILE)
    queued_keys = set()
    for p in places:
        oname = (p.get("original_name") or "").strip().lower()
        rname = (p.get("name") or "").strip().lower()
        if oname:
            queued_keys.add(oname)
        if rname:
            queued_keys.add(rname)

    for item in rows:
        oname = (item.get("original_name") or "").strip().lower()
        rname = (item.get("name") or "").strip().lower()
        is_q = False
        if oname and oname in queued_keys:
            is_q = True
        elif rname and rname in queued_keys:
            is_q = True
        item["is_queued"] = is_q

    return JSONResponse(rows)


@app.get("/api/archive")
def get_archive_items():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, name, original_name, search_region, url, image, lat, lon, address,
               rating, personal_rating, global_rating, list_name, imported_list, hidden,
               rating_comment, osm_location
        FROM evaluated_items
        WHERE hidden = 1
        ORDER BY id DESC
    """)
    rows = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return JSONResponse(rows)


@app.post("/api/evaluated/{item_id}/restore")
def restore_evaluated_item(item_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE evaluated_items SET hidden = 0 WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()
    return JSONResponse({"status": "restored", "id": item_id})


@app.post("/api/evaluated/{item_id}/toggle_hide")
def toggle_hide_evaluated_item(item_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT hidden FROM evaluated_items WHERE id = ?", (item_id,))
    row = cursor.fetchone()
    if row:
        new_val = 0 if row[0] else 1
        cursor.execute("UPDATE evaluated_items SET hidden = ? WHERE id = ?", (new_val, item_id))
        conn.commit()
        conn.close()
        return JSONResponse({"status": "success", "hidden": new_val})
    conn.close()
    return JSONResponse({"status": "error", "message": "Объект не найден"}, status_code=404)


@app.get("/api/evaluated/{item_id}")
def get_evaluated_item(item_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM evaluated_items WHERE id = ?", (item_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        return JSONResponse({"status": "error", "message": "Объект не найден"}, status_code=404)

    item = dict(row)
    places = load_json_file(PLACES_FILE)
    queued_keys = set()
    for p in places:
        oname = (p.get("original_name") or "").strip().lower()
        rname = (p.get("name") or "").strip().lower()
        if oname:
            queued_keys.add(oname)
        if rname:
            queued_keys.add(rname)

    oname = (item.get("original_name") or "").strip().lower()
    rname = (item.get("name") or "").strip().lower()
    is_q = False
    if oname and oname in queued_keys:
        is_q = True
    elif rname and rname in queued_keys:
        is_q = True
    item["is_queued"] = is_q

    return JSONResponse(item)


@app.get("/api/evaluated/{item_id}/nearby")
def get_nearby_evaluated_items(item_id: int, radius_km: float = 100.0, limit: int = 5, min_rating: float = 5.0):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, lat, lon FROM evaluated_items WHERE id = ?", (item_id,))
    target = cursor.fetchone()
    if not target:
        conn.close()
        return JSONResponse([], status_code=404)

    t_lat = float(target["lat"] or 0.0)
    t_lon = float(target["lon"] or 0.0)
    if t_lat == 0.0 and t_lon == 0.0:
        conn.close()
        return JSONResponse([])

    # Быстрый Bounding Box по индексу idx_evaluated_lat_lon
    delta_lat = radius_km / 111.0
    cos_lat = max(0.1, abs(math.cos(math.radians(t_lat))))
    delta_lon = radius_km / (111.0 * cos_lat)

    cursor.execute("""
        SELECT id, name, original_name, lat, lon, rating, imported_list, hidden, rating_comment
        FROM evaluated_items
        WHERE id != ?
          AND (lat != 0.0 OR lon != 0.0)
          AND lat BETWEEN ? AND ?
          AND lon BETWEEN ? AND ?
    """, (
        item_id,
        t_lat - delta_lat, t_lat + delta_lat,
        t_lon - delta_lon, t_lon + delta_lon,
    ))
    candidates = cursor.fetchall()
    conn.close()

    nearby = []
    for c in candidates:
        raw_rating = str(c["rating"] or "-").strip()
        try:
            r_val = float(raw_rating)
        except ValueError:
            r_val = 0.0

        # Отсекаем оценённые объекты с рейтингом < 5.0 (неоценённые '-' с r_val == 0.0 оставляем)
        if r_val > 0.0 and r_val < min_rating:
            continue

        c_lat = float(c["lat"] or 0.0)
        c_lon = float(c["lon"] or 0.0)
        dist_km = haversine_distance(t_lat, t_lon, c_lat, c_lon)
        if dist_km <= radius_km:
            comment = (c["rating_comment"] or "").strip()
            clean_comment = comment.split("===AUDIT===")[0].strip()
            snippet = clean_comment[:400] + ("..." if len(clean_comment) > 400 else "")

            nearby.append({
                "id": c["id"],
                "name": c["name"],
                "original_name": c["original_name"] or "",
                "rating": raw_rating,
                "imported_list": c["imported_list"] or "",
                "hidden": int(c["hidden"] or 0),
                "is_rejected": comment.startswith("Отклонено:"),
                "distance_km": round(dist_km, 2),
                "distance_m": round(dist_km * 1000.0),
                "snippet": snippet,
            })

    nearby.sort(key=lambda x: x["distance_km"])
    top_nearby = nearby[:limit]

    places = load_json_file(PLACES_FILE)
    queued_keys = set()
    for p in places:
        oname = (p.get("original_name") or "").strip().lower()
        rname = (p.get("name") or "").strip().lower()
        if oname:
            queued_keys.add(oname)
        if rname:
            queued_keys.add(rname)

    for item in top_nearby:
        oname = (item.get("original_name") or "").strip().lower()
        rname = (item.get("name") or "").strip().lower()
        item["is_queued"] = bool((oname and oname in queued_keys) or (rname and rname in queued_keys))

    return JSONResponse(top_nearby)


@app.post("/api/evaluated/{item_id}/update")
async def update_evaluated_item(item_id: int, request: Request):
    global places_cache
    try:
        body = await request.json()
        list_name = body.get("list_name")
        rating_comment = body.get("rating_comment")
        imported_list = body.get("imported_list")
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    conn = get_db()
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM evaluated_items WHERE id = ?", (item_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return JSONResponse({"status": "error", "message": "Объект не найден"}, status_code=404)

    item = dict(row)
    orig_name = (item.get("original_name") or "").strip().lower()
    r_name = (item.get("name") or "").strip().lower()

    updates = []
    params = []
    if list_name is not None:
        updates.append("list_name = ?")
        params.append(list_name.strip())
        item["list_name"] = list_name.strip()
    if rating_comment is not None:
        updates.append("rating_comment = ?")
        params.append(rating_comment.strip())
        item["rating_comment"] = rating_comment.strip()
    if imported_list is not None:
        updates.append("imported_list = ?")
        params.append(imported_list.strip())
        item["imported_list"] = imported_list.strip()

    if updates:
        params.append(item_id)
        cursor.execute(f"UPDATE evaluated_items SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()

    conn.close()

    updated_in_places = False
    for p in places_cache:
        p_oname = (p.get("original_name") or "").strip().lower()
        p_rname = (p.get("name") or "").strip().lower()

        match = False
        if orig_name and p_oname and orig_name == p_oname:
            match = True
        elif r_name and p_rname and r_name == p_rname:
            match = True

        if match:
            if list_name is not None:
                p["list_name"] = item["list_name"]
            if rating_comment is not None:
                p["rating_comment"] = item["rating_comment"]
            if item.get("rating"):
                p["rating"] = item["rating"]
            updated_in_places = True

    if updated_in_places:
        save_json_file(PLACES_FILE, places_cache)

    return JSONResponse({"status": "success", "id": item_id})


@app.post("/api/places/{item_id}/update")
async def update_place_item(item_id: int, request: Request):
    global places_cache
    try:
        body = await request.json()
        list_name = body.get("list_name")
        search_query = body.get("search_query")
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    target = next((x for x in places_cache if x["id"] == item_id), None)
    if not target:
        return JSONResponse({"status": "error", "message": "Объект в очереди не найден"}, status_code=404)

    if list_name is not None:
        target["list_name"] = list_name.strip()

    if search_query is not None:
        clean_q = search_query.strip()
        target["search_query"] = clean_q
        target["validated_url"] = ""
        target["last_search_query"] = ""

        try:
            conn = get_db()
            cursor = conn.cursor()
            eval_id = target.get("evaluated_id")
            if eval_id:
                cursor.execute(
                    "UPDATE evaluated_items SET validated_url = '', last_search_query = '' WHERE id = ?",
                    (eval_id,),
                )
            else:
                orig_name = (target.get("original_name") or "").strip()
                r_name = (target.get("name") or "").strip()
                if orig_name:
                    cursor.execute(
                        "UPDATE evaluated_items SET validated_url = '', last_search_query = '' WHERE LOWER(TRIM(original_name)) = LOWER(?)",
                        (orig_name,),
                    )
                elif r_name:
                    cursor.execute(
                        "UPDATE evaluated_items SET validated_url = '', last_search_query = '' WHERE LOWER(TRIM(name)) = LOWER(?)",
                        (r_name,),
                    )
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"[DB ERROR] Ошибка сброса кэша URL: {e}")

    save_json_file(PLACES_FILE, places_cache)
    return JSONResponse({"status": "success", "id": item_id, "search_query": target.get("search_query", "")})


@app.post("/api/ai/rate_place")
async def rate_place_endpoint(request: Request):
    import asyncio
    global places_cache
    try:
        body = await request.json()
        item_id = body.get("id")
        place_name = body.get("name", "").strip()
        original_name = body.get("original_name", "").strip()
        address = body.get("address", "").strip()
        body_lat = float(body.get("lat") or 0.0)
        body_lon = float(body.get("lon") or 0.0)
        full_desc = body.get("full_description", False)
        model_name = (body.get("model_name") or ai_service.DEFAULT_GUIDE_MODEL).strip()
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    if not place_name and not original_name:
        return JSONResponse({"status": "error", "message": "Не указано имя объекта"}, status_code=400)

    item_lat = body_lat
    item_lon = body_lon
    raw_addr = address
    raw_reg = ""
    saved_osm_loc = ""

    conn = get_db()
    cur = conn.cursor()
    row = None
    if item_id:
        cur.execute("SELECT lat, lon, address, search_region, osm_location FROM evaluated_items WHERE id = ?", (item_id,))
        row = cur.fetchone()
    if not row and original_name:
        cur.execute("SELECT lat, lon, address, search_region, osm_location FROM evaluated_items WHERE LOWER(TRIM(original_name)) = LOWER(?)", (original_name,))
        row = cur.fetchone()
    if not row and place_name:
        cur.execute("SELECT lat, lon, address, search_region, osm_location FROM evaluated_items WHERE LOWER(TRIM(name)) = LOWER(?)", (place_name,))
        row = cur.fetchone()

    if row:
        if not item_lat and not item_lon:
            item_lat = float(row["lat"] or 0.0)
            item_lon = float(row["lon"] or 0.0)
        if not raw_addr:
            raw_addr = (row["address"] or "").strip()
        raw_reg = (row["search_region"] or "").strip()
        saved_osm_loc = (row["osm_location"] or "").strip()
    conn.close()

    if saved_osm_loc:
        clean_location = saved_osm_loc
    else:
        clean_location = get_clean_admin_location(item_lat, item_lon, fallback_text=raw_addr or raw_reg)

    local_location = get_local_admin_location(item_lat, item_lon)

    loop = asyncio.get_running_loop()
    print(f"\n[AI DEBUG] Отправка в ИИ -> Объект: {place_name} ({original_name}), Локация: {clean_location} [Local: {local_location}], Модель: {model_name}")
    if full_desc:
        res = await loop.run_in_executor(
            executor,
            lambda: ai_service.rate_attraction(
                place_name=place_name,
                region=clean_location,
                original_name=original_name,
                full_description=True,
                address=clean_location,
                status_cb=None,
                model_name=model_name,
                local_location=local_location,
            ),
        )
    else:
        res = await loop.run_in_executor(
            executor,
            ai_service.quick_audit_attraction,
            place_name,
            clean_location,
            original_name,
            clean_location,
        )

    rating_val = res.get("personal_rating")
    if not rating_val or rating_val == 0.0:
        comment_text = res.get("comment", "")
        match = re.search(r'\*\*Рейтинг:\s*([\d.]+)\*\*', comment_text, re.IGNORECASE)
        if match:
            try:
                rating_val = float(match.group(1))
            except ValueError:
                pass

    new_rating = str(rating_val if rating_val else "-")
    new_comment = res.get("comment", "")

    conn = get_db()
    cursor = conn.cursor()
    if item_id:
        cursor.execute('''
            UPDATE evaluated_items 
            SET rating = ?, personal_rating = ?, global_rating = ?, rating_comment = ?,
                osm_location = CASE WHEN osm_location IS NULL OR osm_location = '' THEN ? ELSE osm_location END
            WHERE id = ?
        ''', (new_rating, res.get("personal_rating", 0.0), res.get("global_rating", 0.0), new_comment, clean_location, item_id))
    else:
        cursor.execute('''
            UPDATE evaluated_items 
            SET rating = ?, personal_rating = ?, global_rating = ?, rating_comment = ?,
                osm_location = CASE WHEN osm_location IS NULL OR osm_location = '' THEN ? ELSE osm_location END
            WHERE LOWER(name) = LOWER(?)
        ''', (new_rating, res.get("personal_rating", 0.0), res.get("global_rating", 0.0), new_comment, clean_location, place_name))
    conn.commit()
    conn.close()

    updated_in_places = False
    for p in places_cache:
        p_oname = (p.get("original_name") or "").strip().lower()
        p_rname = (p.get("name") or "").strip().lower()

        match = False
        if original_name and p_oname and original_name.lower() == p_oname:
            match = True
        elif place_name and p_rname and place_name.lower() == p_rname:
            match = True

        if match:
            p["rating"] = new_rating
            p["rating_comment"] = new_comment
            updated_in_places = True

    if updated_in_places:
        save_json_file(PLACES_FILE, places_cache)

    return JSONResponse({"status": "success", "result": res})


def _run_blitz_worker(rows: list[dict]):
    global blitz_status, blitz_cancelled
    total_items = len(rows)
    processed_count = 0

    try:
        blitz_status["stage"] = "geo"
        blitz_status["total"] = total_items
        print(f"\n[BLITZ] Старт фоновой гео-подготовки для {total_items} объектов...", flush=True)

        for idx, row in enumerate(rows, 1):
            if blitz_cancelled:
                print("\n[BLITZ] Прервано пользователем во время гео-подготовки.", flush=True)
                blitz_status["message"] = "Прервано пользователем"
                return

            blitz_status["current"] = idx
            blitz_status["message"] = f"Определение координат ({idx}/{total_items})"

            r_lat = float(row.get("lat") or 0.0)
            r_lon = float(row.get("lon") or 0.0)
            fallback = (row.get("address") or "").strip() or (row.get("search_region") or "").strip()
            disp_name = row.get("name") or row.get("original_name") or f"ID {row.get('id')}"

            print(f"[BLITZ GEO {idx}/{total_items}] Определение локации: '{disp_name}' ({r_lat:.4f}, {r_lon:.4f})...", end="", flush=True)

            clean_loc = get_clean_admin_location(r_lat, r_lon, fallback_text=fallback)
            row["osm_location"] = clean_loc
            print(f" -> {clean_loc}", flush=True)

            try:
                conn = get_db()
                cursor = conn.cursor()
                cursor.execute("UPDATE evaluated_items SET osm_location = ? WHERE id = ?", (clean_loc, row["id"]))
                conn.commit()
                conn.close()
            except Exception as e:
                print(f" [DB ERROR] {e}", flush=True)

        blitz_status["stage"] = "ai"
        print(f"[BLITZ] Гео-подготовка завершена! Отправка пачек в Gemini...", flush=True)

        chunk_size = 15
        total_batches = (len(rows) + chunk_size - 1) // chunk_size

        for i in range(0, len(rows), chunk_size):
            if blitz_cancelled:
                print("\n[BLITZ] Прервано пользователем во время запросов к ИИ.", flush=True)
                blitz_status["message"] = "Прервано пользователем"
                return

            chunk = rows[i:i + chunk_size]
            batch_num = (i // chunk_size) + 1
            blitz_status["message"] = f"Запрос к ИИ: пачка {batch_num}/{total_batches}"
            print(f"[BLITZ AI] Запрос к модели: пачка {batch_num}/{total_batches} ({len(chunk)} шт.)...", flush=True)

            results = ai_service.rate_attractions_batch(chunk)

            if results and isinstance(results, list):
                conn = get_db()
                cursor = conn.cursor()
                for res in results:
                    r_name = res.get("name", "").strip()
                    r_score = res.get("rating", 0.0)
                    r_reason = res.get("reason", "")

                    cursor.execute('''
                        UPDATE evaluated_items 
                        SET rating = ?, personal_rating = ?, global_rating = ?, rating_comment = ?
                        WHERE LOWER(name) = LOWER(?) AND hidden = 0
                    ''', (str(r_score), float(r_score), float(r_score), f"Блиц-оценка: {r_reason}", r_name))
                    processed_count += 1
                conn.commit()
                conn.close()

        print(f"[BLITZ] Готово! Успешно оценено: {processed_count} объектов.\n", flush=True)
        blitz_status["message"] = f"Завершено. Оценено: {processed_count}"

    except Exception as e:
        print(f"\n[BLITZ ERROR] {e}", flush=True)
        blitz_status["message"] = f"Ошибка: {e}"
    finally:
        blitz_status["is_running"] = False


@app.post("/api/ai/batch_rate_blitz")
async def batch_rate_blitz(request: Request):
    global blitz_cancelled, blitz_status

    if blitz_status["is_running"]:
        return JSONResponse({"status": "error", "message": "Блиц-опрос уже выполняется в фоне"}, status_code=400)

    try:
        body = await request.json()
        item_ids = body.get("item_ids", [])
    except Exception:
        item_ids = []

    conn = get_db()
    cursor = conn.cursor()

    if item_ids:
        placeholders = ','.join(['?'] * len(item_ids))
        cursor.execute(f"SELECT id, name, original_name, search_region, address, lat, lon, osm_location FROM evaluated_items WHERE id IN ({placeholders}) AND (rating = '-' OR rating IS NULL) AND hidden = 0", item_ids)
    else:
        cursor.execute("SELECT id, name, original_name, search_region, address, lat, lon, osm_location FROM evaluated_items WHERE (rating = '-' OR rating IS NULL) AND hidden = 0")

    rows = [dict(row) for row in cursor.fetchall()]
    conn.close()

    if not rows:
        return JSONResponse({"status": "success", "processed_count": 0, "message": "Нет неоцененных объектов"})

    blitz_cancelled = False
    blitz_status = {
        "is_running": True,
        "current": 0,
        "total": len(rows),
        "stage": "geo",
        "message": "Запуск гео-подготовки..."
    }

    t = threading.Thread(target=_run_blitz_worker, args=(rows,), name="_run_blitz_thread")
    t.start()

    return JSONResponse({
        "status": "started",
        "total_items": len(rows),
        "message": "Блиц-оценка запущена в фоновом режиме"
    })


@app.get("/api/ai/blitz_status")
def get_blitz_status():
    return JSONResponse(blitz_status)


@app.post("/api/ai/blitz_stop")
def stop_blitz():
    global blitz_cancelled
    blitz_cancelled = True
    return JSONResponse({"status": "stopping"})


@app.delete("/api/evaluated/{item_id}")
def delete_evaluated_item(item_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE evaluated_items SET hidden = 1 WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()
    return JSONResponse({"status": "hidden", "id": item_id})


@app.delete("/api/evaluated")
def clear_evaluated():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE evaluated_items SET hidden = 1 WHERE imported_list != '' AND imported_list IS NOT NULL")
    conn.commit()
    conn.close()
    return JSONResponse({"status": "screen_cleared"})


@app.post("/api/evaluated/transfer_to_places")
async def transfer_to_places(request: Request):
    global places_cache
    try:
        items = await request.json()
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    existing_keys = set()
    for x in places_cache:
        oname = (x.get("original_name") or "").strip().lower()
        rname = (x.get("name") or "").strip().lower()
        base_name = oname if oname else rname
        x_lat = float(x.get("lat") or 0.0)
        k = f"{base_name}_{x_lat:.2f}" if x_lat else f"{base_name}_nocoords"
        if k:
            existing_keys.add(k)

    conn = get_db()
    cursor = conn.cursor()

    added_count = 0
    for item in items:
        eval_id = item.get("id")
        raw_name = (item.get("name") or "").strip()
        orig_name = (item.get("original_name") or "").strip()
        item_url = (item.get("url") or "").strip()
        item_img = (item.get("image") or "").strip()
        item_lat = float(item.get("lat") or 0.0)
        item_lon = float(item.get("lon") or 0.0)
        item_addr = (item.get("address") or "").strip()
        search_reg = (item.get("search_region") or "").strip()
        osm_loc = (item.get("osm_location") or "").strip()
        raw_list = (item.get("list_name") or "Хочу посетить").strip()
        imported_list = (item.get("imported_list") or "").strip()
        guide_text = (item.get("rating_comment") or "").strip()

        if not raw_name and not orig_name:
            continue

        q_parts = []
        if orig_name:
            q_parts.append(orig_name)
        if raw_name and raw_name != orig_name:
            q_parts.append(raw_name)
        initial_search_query = " ".join(q_parts)

        base_n = orig_name.lower() if orig_name else raw_name.lower()
        item_key = f"{base_n}_{item_lat:.2f}" if item_lat else f"{base_n}_nocoords"

        if item_key not in existing_keys:
            places_cache.append({
                "id": len(places_cache) + 1,
                "evaluated_id": eval_id,
                "name": raw_name,
                "original_name": orig_name,
                "url": item_url,
                "image": item_img,
                "lat": item_lat,
                "lon": item_lon,
                "address": item_addr,
                "search_region": osm_loc or search_reg,
                "rating": item.get("rating", "-"),
                "rating_comment": guide_text,
                "imported_list": imported_list,
                "list_name": raw_list,
                "search_query": initial_search_query,
                "status": "В очереди",
                "error": ""
            })
            existing_keys.add(item_key)
            added_count += 1

    conn.commit()
    conn.close()

    save_json_file(PLACES_FILE, places_cache)
    return JSONResponse({"status": "success", "added_count": added_count, "total_count": len(places_cache)})


@app.get("/api/places")
def get_places(reload: bool = False):
    global places_cache
    if reload:
        places_cache = load_json_file(PLACES_FILE)
    return JSONResponse(places_cache)


def _sync_process(item_id: int):
    global places_cache
    target = next((x for x in places_cache if x["id"] == item_id), None)
    if not target:
        return

    def update_step(step_name: str):
        if automator.is_cancelled:
            return
        target["status"] = step_name
        target["error"] = ""

    list_name = (target.get("list_name") or "Хочу посетить").strip()

    eval_id = target.get("evaluated_id")
    current_db_lists = []
    validated_url = ""
    last_search_query = ""

    try:
        conn = get_db()
        cursor = conn.cursor()
        if eval_id:
            cursor.execute("SELECT imported_list, validated_url, last_search_query FROM evaluated_items WHERE id = ?", (eval_id,))
        else:
            orig_name = target.get("original_name", "").strip()
            r_name = target.get("name", "").strip()
            if orig_name:
                cursor.execute("SELECT imported_list, validated_url, last_search_query FROM evaluated_items WHERE LOWER(TRIM(original_name)) = LOWER(?)", (orig_name,))
            elif r_name:
                cursor.execute("SELECT imported_list, validated_url, last_search_query FROM evaluated_items WHERE LOWER(TRIM(name)) = LOWER(?)", (r_name,))
        row = cursor.fetchone()
        if row:
            if row["imported_list"]:
                current_db_lists = [l.strip() for l in row["imported_list"].split(",") if l.strip()]
            validated_url = row["validated_url"] or ""
            last_search_query = row["last_search_query"] or ""
        conn.close()
    except Exception as e:
        print(f"[DB ERROR] Ошибка чтения данных из БД: {e}")

    target["validated_url"] = validated_url
    target["last_search_query"] = last_search_query

    for l in (target.get("imported_list") or "").split(","):
        clean_l = l.strip()
        if clean_l and clean_l not in current_db_lists:
            current_db_lists.append(clean_l)

    if list_name and list_name not in current_db_lists:
        current_db_lists.append(list_name)

    target["imported_list"] = ", ".join(current_db_lists)

    success, message = automator.process_item(target, status_cb=update_step)
    print(f"\n[MAPS DEBUG] Передача в MapsAutomator -> Название: {target.get('name')}, Поисковый запрос: {target.get('search_query')}, Адрес: {target.get('address')}, Координаты: ({target.get('lat')}, {target.get('lon')})")

    if success:
        if "уже есть" in message.lower():
            target["status"] = "Уже есть"
        else:
            target["status"] = "Готово"
        target["error"] = ""
    else:
        if automator.is_cancelled or message == "Прервано пользователем":
            target["status"] = "Отменено"
            target["error"] = "Прервано пользователем"
        else:
            target["status"] = "Ошибка"
            target["error"] = message

    try:
        conn = get_db()
        cursor = conn.cursor()

        v_url = target.get("validated_url", "")
        l_query = target.get("last_search_query", "")

        if eval_id:
            cursor.execute("""
                UPDATE evaluated_items 
                SET imported_list = ?, validated_url = COALESCE(NULLIF(?, ''), validated_url), last_search_query = COALESCE(NULLIF(?, ''), last_search_query) 
                WHERE id = ?
            """, (target["imported_list"], v_url, l_query, eval_id))
        else:
            orig_name = target.get("original_name", "").strip()
            r_name = target.get("name", "").strip()
            if orig_name:
                cursor.execute("""
                    UPDATE evaluated_items 
                    SET imported_list = ?, validated_url = COALESCE(NULLIF(?, ''), validated_url), last_search_query = COALESCE(NULLIF(?, ''), last_search_query) 
                    WHERE LOWER(TRIM(original_name)) = LOWER(?)
                """, (target["imported_list"], v_url, l_query, orig_name))
            elif r_name:
                cursor.execute("""
                    UPDATE evaluated_items 
                    SET imported_list = ?, validated_url = COALESCE(NULLIF(?, ''), validated_url), last_search_query = COALESCE(NULLIF(?, ''), last_search_query) 
                    WHERE LOWER(TRIM(name)) = LOWER(?)
                """, (target["imported_list"], v_url, l_query, r_name))

        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[DB ERROR] Ошибка обновления БД: {e}")

    save_json_file(PLACES_FILE, places_cache)


@app.post("/api/process/{item_id}")
async def process_one(item_id: int):
    import asyncio
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(executor, _sync_process, item_id)

    target = next((x for x in places_cache if x["id"] == item_id), None)
    if not target:
        return JSONResponse({"status": "not_found", "id": item_id})
    return JSONResponse({"status": "success" if target.get("status") in ["Готово", "Уже есть"] else "failed", "message": target.get("error", ""), "id": item_id})


@app.post("/api/stop")
async def stop_process():
    global places_cache
    automator.cancel()
    for item in places_cache:
        if item.get("status") not in ["В очереди", "Готово", "Уже есть", "Ошибка", "Отменено"]:
            item["status"] = "Отменено"
            item["error"] = "Прервано пользователем"
    save_json_file(PLACES_FILE, places_cache)
    return JSONResponse({"status": "stopped"})


@app.delete("/api/places/{item_id}")
def delete_place(item_id: int):
    global places_cache
    places_cache = [x for x in places_cache if x["id"] != item_id]
    save_json_file(PLACES_FILE, places_cache)
    return JSONResponse({"status": "deleted", "id": item_id})


@app.delete("/api/places")
def clear_all_places():
    global places_cache
    places_cache = [x for x in places_cache if x.get("status") in ["В очереди", "Ошибка"]]
    save_json_file(PLACES_FILE, places_cache)
    return JSONResponse({"status": "cleared_completed"})


@app.post("/api/evaluated/{item_id}/reject")
def reject_evaluated_item(item_id: int):
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute("SELECT rating_comment FROM evaluated_items WHERE id = ?", (item_id,))
    row = cursor.fetchone()

    if row:
        current_comment = (row["rating_comment"] or "").strip()

        if not current_comment.startswith("Отклонено: Не интересно"):
            if current_comment and current_comment != "-":
                new_comment = f"Отклонено: Не интересно\n\n{current_comment}"
            else:
                new_comment = "Отклонено: Не интересно"

            cursor.execute("""
                UPDATE evaluated_items 
                SET rating_comment = ? 
                WHERE id = ?
            """, (new_comment, item_id))
            conn.commit()

    conn.close()
    return JSONResponse({"status": "rejected", "id": item_id})


# --- API калибровочных эталонов оценки (rating_anchors) ---

@app.get("/api/anchors")
def get_anchors():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, name, original_name, location, category, target_score, rationale, is_active
        FROM rating_anchors
        ORDER BY target_score DESC, id DESC
    """)
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return JSONResponse(rows)


@app.post("/api/anchors")
async def create_anchor(request: Request):
    try:
        body = await request.json()
        name = (body.get("name") or "").strip()
        original_name = (body.get("original_name") or "").strip()
        location = (body.get("location") or "").strip()
        category = (body.get("category") or "").strip()
        target_score = float(body.get("target_score"))
        rationale = (body.get("rationale") or "").strip()
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректные данные эталона"}, status_code=400)

    if not name or not rationale or not (1.0 <= target_score <= 10.0):
        return JSONResponse({"status": "error", "message": "Заполните название, оценку (1-10) и обоснование"}, status_code=400)

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO rating_anchors (name, original_name, location, category, target_score, rationale, is_active)
        VALUES (?, ?, ?, ?, ?, ?, 1)
    """, (name, original_name, location, category, round(target_score, 1), rationale))
    new_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return JSONResponse({"status": "success", "id": new_id})


@app.post("/api/anchors/{anchor_id}/update")
async def update_anchor(anchor_id: int, request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM rating_anchors WHERE id = ?", (anchor_id,))
    if not cursor.fetchone():
        conn.close()
        return JSONResponse({"status": "error", "message": "Эталон не найден"}, status_code=404)

    updates, params = [], []
    if "target_score" in body:
        updates.append("target_score = ?")
        params.append(round(float(body["target_score"]), 1))
    if "rationale" in body:
        updates.append("rationale = ?")
        params.append(str(body["rationale"]).strip())
    if "category" in body:
        updates.append("category = ?")
        params.append(str(body["category"]).strip())
    if "is_active" in body:
        updates.append("is_active = ?")
        params.append(1 if body["is_active"] else 0)

    if updates:
        params.append(anchor_id)
        cursor.execute(f"UPDATE rating_anchors SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()
    conn.close()
    return JSONResponse({"status": "success", "id": anchor_id})


@app.delete("/api/anchors/{anchor_id}")
def delete_anchor(anchor_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM rating_anchors WHERE id = ?", (anchor_id,))
    conn.commit()
    conn.close()
    return JSONResponse({"status": "deleted", "id": anchor_id})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=False, timeout_keep_alive=120)