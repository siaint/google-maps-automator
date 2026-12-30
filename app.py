import asyncio
import sys
import io
import json
import re
import sqlite3
import logging
import threading
import math
import queue
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import config
from config import SCRAPED_FILE
from maps_automator import MapsAutomator
from geo_service import haversine_distance, get_clean_admin_location, get_local_admin_location
from db import init_db, get_db, load_json_file, save_json_file
from scrapers.trip_scraper import scrape_trip_attractions, enrich_missing_trip_items
from photo_service import iter_attraction_gallery, dedup_photo_urls
import ai_service


try:
    from settings_service import get_settings, get_public_settings, update_settings
except ImportError:
    from services.settings_service import get_settings, get_public_settings, update_settings

logger = logging.getLogger("app")


class EndpointFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return "/api/places" not in msg and "/api/ai/blitz_status" not in msg


logging.getLogger("uvicorn.access").addFilter(EndpointFilter())

init_db()

automator = MapsAutomator()
executor = ThreadPoolExecutor(max_workers=1)
photo_executor = ThreadPoolExecutor(max_workers=2)
ai_executor = ThreadPoolExecutor(
    max_workers=max(1, int(getattr(config, "AI_EXECUTOR_WORKERS", 4)))
)

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

trip_cancelled = False

blitz_cancelled = False
blitz_status = {
    "is_running": False,
    "current": 0,
    "total": 0,
    "stage": "",
    "message": ""
}


def _parse_images_list(raw_json: str | None, primary_image: str | None = "") -> list[str]:
    urls: list[str] = []
    if primary_image and primary_image.strip():
        urls.append(primary_image.strip())
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, list):
                urls.extend(str(x).strip() for x in parsed if x)
        except Exception:
            pass
    return dedup_photo_urls(urls, limit=20, check_visual=False)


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


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/api/settings")
def api_get_settings():
    return JSONResponse(get_public_settings())


@app.put("/api/settings")
async def api_update_settings(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)
    updated = update_settings(payload if isinstance(payload, dict) else {})
    return JSONResponse({"status": "success", "settings": updated})


@app.get("/api/ai/models")
def get_available_ai_models():
    enabled = ai_service.get_enabled_guide_models()
    search_models = ai_service.get_enabled_search_models()
    runtime_cfg = get_settings()

    base_models = [m for m in enabled if not m.get("use_search")]
    llm_list = base_models if base_models else enabled

    default_id = ai_service.DEFAULT_GUIDE_MODEL
    if llm_list and not any(m["id"] == default_id for m in llm_list):
        default_id = llm_list[0]["id"]

    default_search = (
        "deepseek-search"
        if any(m["id"] == "deepseek-search" for m in search_models)
        else "none"
    )
    default_score = (
        "gemini-3.8-flash"
        if any(m["id"] == "gemini-3.8-flash" for m in llm_list)
        else default_id
    )
    default_guide = (
        "deepseek-v4-pro"
        if any(m["id"] == "deepseek-v4-pro" for m in llm_list)
        else default_id
    )
    default_visual_obs_model = str(runtime_cfg.get("visual_obs_model") or "").strip()

    return JSONResponse({
        "models": llm_list,
        "all_models": enabled,
        "search_models": search_models,
        "default": default_id,
        "default_search": default_search,
        "default_score": default_score,
        "default_guide": default_guide,
        "default_visual_obs_model": default_visual_obs_model,
    })


@app.get("/api/ai/models/catalog")
def get_ai_models_catalog(reload: bool = False):
    return JSONResponse(ai_service.get_models_catalog_info(force_reload=reload))


@app.get("/api/scraped")
def get_scraped():
    global scraped_cache
    return JSONResponse(scraped_cache)


@app.post("/api/scrape/trip")
async def scrape_trip(region: str = Form(...), limit: int | None = Form(None), list_name: str = Form("Хочу посетить")):
    global trip_cancelled, scraped_cache

    if trip_cancelled is False and any(t.is_alive() for t in threading.enumerate() if "_run_trip_scraping" in t.name):
        return JSONResponse({"status": "error", "message": "Сбор уже выполняется"}, status_code=400)

    runtime_cfg = get_settings()
    eff_limit = int(limit) if limit is not None else int(runtime_cfg.get("trip_default_limit", 300))

    trip_cancelled = False
    log_buffer.clear()

    def is_cancelled():
        return trip_cancelled

    def _run_trip_scraping():
        global scraped_cache
        old_stdout = sys.stdout
        sys.stdout = log_buffer
        try:
            collected_data = scrape_trip_attractions(region, list_name=list_name, limit=eff_limit, stop_callback=is_cancelled)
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
        SELECT id, name, original_name, url, image, images_json, lat, lon, address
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
                    merged_imgs = _parse_images_list(u.get("images_json"), u.get("image"))
                    if u.get("images"):
                        merged_imgs = dedup_photo_urls(merged_imgs + u["images"], limit=20)
                    imgs_json_str = json.dumps(merged_imgs, ensure_ascii=False)
                    cur.execute("""
                        UPDATE evaluated_items
                        SET lat = CASE WHEN ? != 0.0 THEN ? ELSE lat END,
                            lon = CASE WHEN ? != 0.0 THEN ? ELSE lon END,
                            original_name = COALESCE(NULLIF(?, ''), original_name),
                            image = COALESCE(NULLIF(?, ''), image),
                            images_json = ?,
                            address = COALESCE(NULLIF(?, ''), address)
                        WHERE id = ?
                    """, (
                        u["lat"], u["lat"],
                        u["lon"], u["lon"],
                        u.get("original_name") or "",
                        u.get("image") or "",
                        imgs_json_str,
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

    runtime_cfg = get_settings()
    dedup_dist_m = float(runtime_cfg.get("dedup_distance_meters", getattr(config, "DEDUP_DISTANCE_METERS", 45.0)))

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
        item_images = dedup_photo_urls(([item_img] if item_img else []) + (item.get("images") or []), limit=20)
        item_images_json = json.dumps(item_images, ensure_ascii=False)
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
            SELECT id, search_region, lat, lon, address, imported_list, hidden, image, images_json 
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
                SELECT id, search_region, lat, lon, address, imported_list, hidden, image, images_json 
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
                SELECT id, search_region, lat, lon, address, imported_list, hidden, image, images_json 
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
                if dist <= dedup_dist_m:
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
                    INSERT OR IGNORE INTO evaluated_items (name, original_name, search_region, url, image, images_json, lat, lon, address, list_name, hidden, osm_location)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '')
                ''', (raw_name, orig_name, search_reg, item_url, item_img, item_images_json, item_lat, item_lon, item_addr, raw_list))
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

            existing_gallery = _parse_images_list(matched_existing["images_json"], matched_existing["image"])
            merged_gallery = dedup_photo_urls(existing_gallery + item_images, limit=20)
            merged_gallery_json = json.dumps(merged_gallery, ensure_ascii=False)

            try:
                cursor.execute('''
                    UPDATE evaluated_items 
                    SET url = COALESCE(NULLIF(?, ''), url), 
                        image = COALESCE(NULLIF(?, ''), image),
                        images_json = ?,
                        original_name = COALESCE(NULLIF(?, ''), original_name),
                        lat = CASE WHEN lat = 0.0 THEN ? ELSE lat END,
                        lon = CASE WHEN lon = 0.0 THEN ? ELSE lon END,
                        address = CASE WHEN address IS NULL OR address = '' THEN ? ELSE address END,
                        search_region = ?,
                        list_name = ?,
                        hidden = 0
                    WHERE id = ?
                ''', (item_url, item_img, merged_gallery_json, orig_name, item_lat, item_lon, item_addr, merged_regions, raw_list, matched_existing["id"]))
                duplicate_count += 1
            except sqlite3.IntegrityError:
                cursor.execute('''
                    UPDATE evaluated_items 
                    SET url = COALESCE(NULLIF(?, ''), url), 
                        image = COALESCE(NULLIF(?, ''), image),
                        images_json = ?,
                        original_name = COALESCE(NULLIF(?, ''), original_name),
                        lat = CASE WHEN lat = 0.0 THEN ? ELSE lat END,
                        lon = CASE WHEN lon = 0.0 THEN ? ELSE lon END,
                        search_region = ?,
                        list_name = ?,
                        hidden = 0
                    WHERE id = ?
                ''', (item_url, item_img, merged_gallery_json, orig_name, item_lat, item_lon, merged_regions, raw_list, matched_existing["id"]))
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
               rating, personal_rating, list_name, imported_list, hidden, rating_comment,
               osm_location,
               CASE WHEN score_log IS NOT NULL AND score_log != '' THEN 1 ELSE 0 END AS has_score_log
        FROM evaluated_items WHERE hidden = 0 ORDER BY id ASC
    """)
    rows = [dict(row) for row in cursor.fetchall()]

    cursor.execute("SELECT evaluated_id FROM import_queue")
    queued_ids = {int(r[0]) for r in cursor.fetchall()}
    conn.close()

    for item in rows:
        item["is_queued"] = int(item["id"]) in queued_ids
        item["has_score_log"] = bool(item.get("has_score_log"))

    return JSONResponse(rows)


@app.get("/api/archive")
def get_archive_items():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, name, original_name, search_region, url, image, lat, lon, address,
               rating, personal_rating, list_name, imported_list, hidden,
               rating_comment, osm_location,
               CASE WHEN score_log IS NOT NULL AND score_log != '' THEN 1 ELSE 0 END AS has_score_log
        FROM evaluated_items
        ORDER BY id DESC
    """)
    rows = [dict(row) for row in cursor.fetchall()]
    conn.close()
    for item in rows:
        item["has_score_log"] = bool(item.get("has_score_log"))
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
    if not row:
        conn.close()
        return JSONResponse({"status": "error", "message": "Объект не найден"}, status_code=404)

    cursor.execute("SELECT 1 FROM import_queue WHERE evaluated_id = ? LIMIT 1", (item_id,))
    is_q = cursor.fetchone() is not None
    conn.close()

    item = dict(row)
    item["is_queued"] = is_q
    item["has_score_log"] = bool((item.get("score_log") or "").strip())
    item["images"] = _parse_images_list(item.get("images_json"), item.get("image"))

    return JSONResponse(item)


@app.post("/api/evaluated/{item_id}/fetch_photos")
async def fetch_item_photos_endpoint(item_id: int, request: Request):
    try:
        body = await request.json()
        mode = (body.get("mode") or "full").strip().lower()
    except Exception:
        mode = "full"

    runtime_cfg = get_settings()
    photo_limit = max(1, int(runtime_cfg.get("trip_photo_limit", 20)))

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, name, original_name, url, image, images_json, lat, lon FROM evaluated_items WHERE id = ?", (item_id,))
    row = cursor.fetchone()
    conn.close()

    if not row:
        return JSONResponse({"status": "error", "message": "Объект не найден"}, status_code=404)

    item = dict(row)
    existing_images = _parse_images_list(item.get("images_json"), item.get("image"))
    use_trip = mode != "wiki"
    primary_img = (item.get("image") or "").strip()
    seed_images = ([primary_img] if primary_img else []) if use_trip else list(existing_images)

    loop = asyncio.get_running_loop()
    async_q: asyncio.Queue = asyncio.Queue()
    pool = photo_executor if use_trip else ai_executor

    def _producer():
        try:
            for new_url in iter_attraction_gallery(
                url=item.get("url") or "",
                lat=float(item.get("lat") or 0.0),
                lon=float(item.get("lon") or 0.0),
                place_name=item.get("name") or "",
                original_name=item.get("original_name") or "",
                use_trip_browser=use_trip,
                limit=photo_limit,
                existing_urls=seed_images,
            ):
                loop.call_soon_threadsafe(async_q.put_nowait, ("photo", new_url))
        except Exception as e:
            loop.call_soon_threadsafe(async_q.put_nowait, ("error", str(e)))
        finally:
            loop.call_soon_threadsafe(async_q.put_nowait, ("done", None))

    loop.run_in_executor(pool, _producer)

    async def _event_stream():
        current_gallery = list(seed_images)
        current_cover = primary_img or (current_gallery[0] if current_gallery else "")

        db_c = get_db()
        db_c.execute(
            "UPDATE evaluated_items SET image = ?, images_json = ? WHERE id = ?",
            (current_cover, json.dumps(current_gallery, ensure_ascii=False), item_id),
        )
        db_c.commit()
        db_c.close()

        yield f"data: {json.dumps({'type': 'init', 'image': current_cover, 'images': current_gallery}, ensure_ascii=False)}\n\n"

        while True:
            kind, payload = await async_q.get()
            if kind == "photo":
                if payload not in current_gallery:
                    current_gallery.append(payload)
                    if not current_cover:
                        current_cover = payload
                    db_c = get_db()
                    db_c.execute(
                        "UPDATE evaluated_items SET image = ?, images_json = ? WHERE id = ?",
                        (current_cover, json.dumps(current_gallery, ensure_ascii=False), item_id),
                    )
                    db_c.commit()
                    db_c.close()
                yield f"data: {json.dumps({'type': 'photo', 'added': payload, 'image': current_cover, 'images': current_gallery}, ensure_ascii=False)}\n\n"
            elif kind == "error":
                yield f"data: {json.dumps({'type': 'error', 'message': payload}, ensure_ascii=False)}\n\n"
            elif kind == "done":
                yield f"data: {json.dumps({'type': 'done', 'image': current_cover, 'images': current_gallery}, ensure_ascii=False)}\n\n"
                break

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/evaluated/{item_id}/set_cover")
async def set_item_cover_endpoint(item_id: int, request: Request):
    try:
        body = await request.json()
        cover_url = (body.get("image") or "").strip()
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    if not cover_url:
        return JSONResponse({"status": "error", "message": "Не передан URL изображения"}, status_code=400)

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, images_json FROM evaluated_items WHERE id = ?", (item_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return JSONResponse({"status": "error", "message": "Объект не найден"}, status_code=404)

    existing = _parse_images_list(row["images_json"], cover_url)
    reordered = [cover_url] + [u for u in existing if u != cover_url]
    cursor.execute(
        "UPDATE evaluated_items SET image = ?, images_json = ? WHERE id = ?",
        (cover_url, json.dumps(reordered, ensure_ascii=False), item_id),
    )
    conn.commit()
    conn.close()

    return JSONResponse({"status": "success", "image": cover_url, "images": reordered})


@app.post("/api/evaluated/{item_id}/delete_photo")
async def delete_item_photo_endpoint(item_id: int, request: Request):
    try:
        body = await request.json()
        target_url = (body.get("image") or "").strip()
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    if not target_url:
        return JSONResponse({"status": "error", "message": "Не передан URL изображения"}, status_code=400)

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, image, images_json FROM evaluated_items WHERE id = ?", (item_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return JSONResponse({"status": "error", "message": "Объект не найден"}, status_code=404)

    primary_img = (row["image"] or "").strip()
    existing = _parse_images_list(row["images_json"], primary_img)
    remaining = [u for u in existing if u != target_url]
    new_cover = remaining[0] if remaining else ""

    cursor.execute(
        "UPDATE evaluated_items SET image = ?, images_json = ? WHERE id = ?",
        (new_cover, json.dumps(remaining, ensure_ascii=False), item_id),
    )
    conn.commit()
    conn.close()

    return JSONResponse({"status": "success", "image": new_cover, "images": remaining})


@app.get("/api/evaluated/{item_id}/nearby")
def get_nearby_evaluated_items(
    item_id: int,
    radius_km: float | None = None,
    limit: int = 5,
    min_rating: float | None = None,
):
    runtime_cfg = get_settings()
    eff_radius = float(radius_km if radius_km is not None else runtime_cfg.get("nearby_default_radius_km", 100.0))
    eff_min_rating = float(min_rating if min_rating is not None else runtime_cfg.get("nearby_min_rating", 5.0))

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

    delta_lat = eff_radius / 111.0
    cos_lat = max(0.1, abs(math.cos(math.radians(t_lat))))
    delta_lon = eff_radius / (111.0 * cos_lat)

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

    cursor.execute("SELECT evaluated_id FROM import_queue")
    queued_ids = {int(r[0]) for r in cursor.fetchall()}
    conn.close()

    nearby = []
    for c in candidates:
        raw_rating = str(c["rating"] or "-").strip()
        try:
            r_val = float(raw_rating)
        except ValueError:
            r_val = 0.0

        if r_val > 0.0 and r_val < eff_min_rating:
            continue

        c_lat = float(c["lat"] or 0.0)
        c_lon = float(c["lon"] or 0.0)
        dist_km = haversine_distance(t_lat, t_lon, c_lat, c_lon)
        if dist_km <= eff_radius:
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
                "is_queued": int(c["id"]) in queued_ids,
            })

    nearby.sort(key=lambda x: x["distance_km"])
    return JSONResponse(nearby[:limit])


@app.post("/api/evaluated/{item_id}/update")
async def update_evaluated_item(item_id: int, request: Request):
    try:
        body = await request.json()
        list_name = body.get("list_name")
        rating_comment = body.get("rating_comment")
        imported_list = body.get("imported_list")
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    conn = get_db()
    cursor = conn.cursor()

    cursor.execute("SELECT id FROM evaluated_items WHERE id = ?", (item_id,))
    if not cursor.fetchone():
        conn.close()
        return JSONResponse({"status": "error", "message": "Объект не найден"}, status_code=404)

    updates = []
    params = []
    if list_name is not None:
        updates.append("list_name = ?")
        params.append(list_name.strip())
    if rating_comment is not None:
        updates.append("rating_comment = ?")
        params.append(rating_comment.strip())
    if imported_list is not None:
        updates.append("imported_list = ?")
        params.append(imported_list.strip())

    if updates:
        params.append(item_id)
        cursor.execute(f"UPDATE evaluated_items SET {', '.join(updates)} WHERE id = ?", params)
        if list_name is not None:
            cursor.execute("UPDATE import_queue SET list_name = ? WHERE evaluated_id = ?", (list_name.strip(), item_id))
        conn.commit()

    conn.close()
    return JSONResponse({"status": "success", "id": item_id})


@app.post("/api/places/{item_id}/update")
async def update_place_item(item_id: int, request: Request):
    try:
        body = await request.json()
        list_name = body.get("list_name")
        search_query = body.get("search_query")
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, evaluated_id, search_query FROM import_queue WHERE id = ?", (item_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return JSONResponse({"status": "error", "message": "Объект в очереди не найден"}, status_code=404)

    eval_id = row["evaluated_id"]
    current_sq = row["search_query"] or ""

    if list_name is not None:
        clean_list = list_name.strip()
        cursor.execute("UPDATE import_queue SET list_name = ? WHERE id = ?", (clean_list, item_id))
        cursor.execute("UPDATE evaluated_items SET list_name = ? WHERE id = ?", (clean_list, eval_id))

    if search_query is not None:
        current_sq = search_query.strip()
        cursor.execute("UPDATE import_queue SET search_query = ? WHERE id = ?", (current_sq, item_id))
        cursor.execute(
            "UPDATE evaluated_items SET validated_url = '', last_search_query = '' WHERE id = ?",
            (eval_id,),
        )

    conn.commit()
    conn.close()
    return JSONResponse({"status": "success", "id": item_id, "search_query": current_sq})


@app.post("/api/ai/rate_place")
async def rate_place_endpoint(request: Request):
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
        search_model = (body.get("search_model") or "").strip() or None
        score_model = (body.get("score_model") or "").strip() or None
        guide_model = (body.get("guide_model") or "").strip() or None
        visual_obs_enabled = body.get("visual_obs_enabled")
        visual_obs_model = (body.get("visual_obs_model") or "").strip() or None

        raw_median_runs = body.get("median_runs")
        median_runs = None
        if raw_median_runs is not None and str(raw_median_runs).strip().lower() not in ("", "auto"):
            try:
                median_runs = max(1, min(9, int(raw_median_runs)))
            except (TypeError, ValueError):
                median_runs = None
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    if not place_name and not original_name:
        return JSONResponse({"status": "error", "message": "Не указано имя объекта"}, status_code=400)

    item_lat = body_lat
    item_lon = body_lon
    raw_addr = address
    raw_reg = ""
    saved_osm_loc = ""
    saved_local_loc = ""
    saved_image = ""
    saved_images_json = ""
    resolved_item_id = item_id

    conn = get_db()
    cur = conn.cursor()
    row = None
    if item_id:
        cur.execute("SELECT id, lat, lon, address, search_region, osm_location, local_location, image, images_json FROM evaluated_items WHERE id = ?", (item_id,))
        row = cur.fetchone()
    if not row and original_name:
        cur.execute("SELECT id, lat, lon, address, search_region, osm_location, local_location, image, images_json FROM evaluated_items WHERE LOWER(TRIM(original_name)) = LOWER(?)", (original_name,))
        row = cur.fetchone()
    if not row and place_name:
        cur.execute("SELECT id, lat, lon, address, search_region, osm_location, local_location, image, images_json FROM evaluated_items WHERE LOWER(TRIM(name)) = LOWER(?)", (place_name,))
        row = cur.fetchone()

    if row:
        resolved_item_id = row["id"]
        if not item_lat and not item_lon:
            item_lat = float(row["lat"] or 0.0)
            item_lon = float(row["lon"] or 0.0)
        if not raw_addr:
            raw_addr = (row["address"] or "").strip()
        raw_reg = (row["search_region"] or "").strip()
        saved_osm_loc = (row["osm_location"] or "").strip()
        saved_local_loc = (row["local_location"] or "").strip()
        saved_image = (row["image"] or "").strip()
        saved_images_json = (row["images_json"] or "").strip()
    conn.close()

    loop = asyncio.get_running_loop()
    runtime_cfg = get_settings()
    endpoint_timeout = float(runtime_cfg.get("ai_endpoint_timeout_sec", getattr(config, "AI_ENDPOINT_TIMEOUT_SEC", 240.0)))

    def _run_ai_task():
        clean_loc = saved_osm_loc if saved_osm_loc else get_clean_admin_location(item_lat, item_lon, fallback_text=raw_addr or raw_reg)

        if full_desc:
            local_loc = saved_local_loc if saved_local_loc else get_local_admin_location(item_lat, item_lon)
            eff_search = search_model or "auto"
            eff_score = score_model or model_name
            eff_guide = guide_model or model_name
            runs_label = str(median_runs) if median_runs is not None else "auto"
            item_photo_urls = _parse_images_list(saved_images_json, saved_image)
            print(
                f"\n[AI DEBUG] Отправка в ИИ -> Объект: {place_name} ({original_name}), "
                f"Локация: {clean_loc} [Local: {local_loc}], "
                f"Пайплайн: search={eff_search} | score={eff_score} (runs={runs_label}) | guide={eff_guide}"
            )
            result = ai_service.rate_attraction(
                place_name=place_name,
                region=clean_loc,
                original_name=original_name,
                full_description=True,
                address=clean_loc,
                status_cb=None,
                model_name=model_name,
                local_location=local_loc,
                median_runs=median_runs,
                item_id=resolved_item_id,
                search_model_name=search_model,
                score_model_name=score_model,
                guide_model_name=guide_model,
                photo_urls=item_photo_urls,
                visual_obs_enabled=bool(visual_obs_enabled) if visual_obs_enabled is not None else None,
                visual_obs_model=visual_obs_model,
            )
        else:
            local_loc = saved_local_loc
            effective_model = get_settings().get("utility_model", getattr(config, "UTILITY_MODEL", "utility"))
            use_snippets = bool(runtime_cfg.get("quick_audit_use_search", True))
            print(
                f"\n[AI DEBUG] Отправка в ИИ -> Объект: {place_name} ({original_name}), "
                f"Локация: {clean_loc}, Модель: {effective_model}, snippets={use_snippets}"
            )
            result = ai_service.quick_audit_attraction(
                place_name,
                clean_loc,
                original_name,
                clean_loc,
                use_search_snippets=use_snippets,
            )
        return result, clean_loc, local_loc

    try:
        res, clean_location, local_location = await asyncio.wait_for(
            loop.run_in_executor(ai_executor, _run_ai_task),
            timeout=endpoint_timeout,
        )
    except asyncio.TimeoutError:
        logger.error(f"⏱️ [Rate-Endpoint] Таймаут ({endpoint_timeout:.0f}s) для '{place_name}' (id={resolved_item_id})")
        return JSONResponse(
            {"status": "error", "message": "Превышено время ожидания ответа от ИИ. Попробуйте повторить."},
            status_code=504,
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
    new_score_log = (res.get("score_log") or "").strip()

    conn = get_db()
    cursor = conn.cursor()
    if resolved_item_id:
        cursor.execute('''
            UPDATE evaluated_items 
            SET rating = ?, personal_rating = ?, rating_comment = ?,
                score_log = CASE WHEN ? != '' THEN ? ELSE score_log END,
                osm_location = CASE WHEN osm_location IS NULL OR osm_location = '' THEN ? ELSE osm_location END,
                local_location = CASE WHEN local_location IS NULL OR local_location = '' THEN ? ELSE local_location END
            WHERE id = ?
        ''', (new_rating, res.get("personal_rating", 0.0), new_comment, new_score_log, new_score_log, clean_location, local_location, resolved_item_id))
    else:
        cursor.execute('''
            UPDATE evaluated_items 
            SET rating = ?, personal_rating = ?, rating_comment = ?,
                score_log = CASE WHEN ? != '' THEN ? ELSE score_log END,
                osm_location = CASE WHEN osm_location IS NULL OR osm_location = '' THEN ? ELSE osm_location END,
                local_location = CASE WHEN local_location IS NULL OR local_location = '' THEN ? ELSE local_location END
            WHERE LOWER(name) = LOWER(?)
        ''', (new_rating, res.get("personal_rating", 0.0), new_comment, new_score_log, new_score_log, clean_location, local_location, place_name))
    conn.commit()
    conn.close()

    return JSONResponse({"status": "success", "result": res})


def _run_blitz_worker(rows: list[dict]):
    global blitz_status, blitz_cancelled
    total_items = len(rows)
    runtime_cfg = get_settings()
    chunk_size = max(1, int(runtime_cfg.get("blitz_chunk_size", getattr(config, "BLITZ_CHUNK_SIZE", 15))))
    total_batches = (total_items + chunk_size - 1) // chunk_size

    q = queue.Queue()
    status_lock = threading.Lock()
    state = {
        "geo_done": 0,
        "ai_done": 0,
        "geo_finished": False,
        "error": None,
    }

    def _refresh_status(stage: str = None):
        with status_lock:
            if stage:
                blitz_status["stage"] = stage
            g = state["geo_done"]
            a = state["ai_done"]
            blitz_status["current"] = a
            if blitz_cancelled:
                blitz_status["message"] = "Прервано пользователем"
            elif state["error"]:
                blitz_status["message"] = f"Ошибка: {state['error']}"
            elif not state["geo_finished"]:
                blitz_status["message"] = f"Координаты: {g}/{total_items} | Оценено ИИ: {a}/{total_items}"
            else:
                blitz_status["message"] = f"Оценка ИИ: {a}/{total_items}"

    def _geo_producer():
        try:
            print(f"\n[BLITZ] Старт конвейерной гео-подготовки для {total_items} объектов...", flush=True)
            for idx, row in enumerate(rows, 1):
                if blitz_cancelled:
                    break

                clean_loc = (row.get("osm_location") or "").strip()
                if not clean_loc:
                    r_lat = float(row.get("lat") or 0.0)
                    r_lon = float(row.get("lon") or 0.0)
                    fallback = (row.get("address") or "").strip() or (row.get("search_region") or "").strip()
                    disp_name = row.get("name") or row.get("original_name") or f"ID {row.get('id')}"

                    print(f"[BLITZ GEO {idx}/{total_items}] '{disp_name}' ({r_lat:.4f}, {r_lon:.4f})...", end="", flush=True)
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

                with status_lock:
                    state["geo_done"] = idx
                _refresh_status("pipeline")
                q.put(row)
        except Exception as e:
            with status_lock:
                state["error"] = str(e)
            print(f"\n[BLITZ GEO ERROR] {e}", flush=True)
        finally:
            with status_lock:
                state["geo_finished"] = True
            q.put(None)

    def _ai_consumer():
        batch_num = 0
        buffer = []

        def _flush_batch(chunk: list[dict], b_num: int):
            if not chunk or blitz_cancelled:
                return
            print(f"[BLITZ AI] Запрос к модели: пачка {b_num}/{total_batches} ({len(chunk)} шт.)...", flush=True)
            results = ai_service.rate_attractions_batch(chunk)

            if results and isinstance(results, list):
                lookup = {}
                for item in chunk:
                    n_key = (item.get("name") or "").strip().lower()
                    o_key = (item.get("original_name") or "").strip().lower()
                    if n_key:
                        lookup.setdefault(n_key, []).append(item["id"])
                    if o_key and o_key != n_key:
                        lookup.setdefault(o_key, []).append(item["id"])

                conn = get_db()
                cursor = conn.cursor()
                updated = 0
                for res in results:
                    r_name = res.get("name", "").strip()
                    r_score = res.get("rating", 0.0)
                    r_reason = res.get("reason", "")
                    ids_list = lookup.get(r_name.lower())
                    target_id = ids_list.pop(0) if ids_list else None

                    if target_id:
                        cursor.execute('''
                            UPDATE evaluated_items 
                            SET rating = ?, personal_rating = ?, rating_comment = ?
                            WHERE id = ?
                        ''', (str(r_score), float(r_score), f"Блиц-оценка: {r_reason}", target_id))
                    else:
                        cursor.execute('''
                            UPDATE evaluated_items 
                            SET rating = ?, personal_rating = ?, rating_comment = ?
                            WHERE (LOWER(name) = LOWER(?) OR LOWER(original_name) = LOWER(?)) AND hidden = 0
                        ''', (str(r_score), float(r_score), f"Блиц-оценка: {r_reason}", r_name, r_name))
                    updated += 1
                conn.commit()
                conn.close()

                with status_lock:
                    state["ai_done"] += updated
                _refresh_status()

        try:
            while not blitz_cancelled:
                try:
                    item = q.get(timeout=0.5)
                except queue.Empty:
                    continue

                if item is None:
                    break
                buffer.append(item)
                if len(buffer) >= chunk_size:
                    batch_num += 1
                    _flush_batch(buffer, batch_num)
                    buffer = []

            if buffer and not blitz_cancelled:
                batch_num += 1
                _flush_batch(buffer, batch_num)
        except Exception as e:
            with status_lock:
                state["error"] = str(e)
            print(f"\n[BLITZ AI ERROR] {e}", flush=True)

    try:
        blitz_status["total"] = total_items
        _refresh_status("pipeline")

        prod_thread = threading.Thread(target=_geo_producer, name="_blitz_geo_producer")
        cons_thread = threading.Thread(target=_ai_consumer, name="_blitz_ai_consumer")
        prod_thread.start()
        cons_thread.start()
        prod_thread.join()
        cons_thread.join()

        if not blitz_cancelled and not state["error"]:
            print(f"[BLITZ] Готово! Успешно оценено: {state['ai_done']} объектов.\n", flush=True)
            blitz_status["message"] = f"Завершено. Оценено: {state['ai_done']}"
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
    try:
        items = await request.json()
    except Exception:
        return JSONResponse({"status": "error", "message": "Некорректный JSON"}, status_code=400)

    conn = get_db()
    cursor = conn.cursor()

    added_count = 0
    for item in items:
        eval_id = item.get("id")
        if not eval_id:
            continue

        raw_name = (item.get("name") or "").strip()
        orig_name = (item.get("original_name") or "").strip()
        raw_list = (item.get("list_name") or "Хочу посетить").strip()

        q_parts = []
        if orig_name:
            q_parts.append(orig_name)
        if raw_name and raw_name != orig_name:
            q_parts.append(raw_name)
        initial_search_query = " ".join(q_parts)

        cursor.execute(
            """
            INSERT INTO import_queue (evaluated_id, list_name, search_query, status, error)
            VALUES (?, ?, ?, 'В очереди', '')
            ON CONFLICT(evaluated_id) DO UPDATE SET
                list_name = excluded.list_name,
                status = CASE
                    WHEN import_queue.status IN ('Ошибка', 'Отменено') THEN 'В очереди'
                    ELSE import_queue.status
                END,
                error = ''
            """,
            (eval_id, raw_list, initial_search_query),
        )
        if cursor.rowcount > 0:
            added_count += 1

    conn.commit()
    cursor.execute("SELECT COUNT(*) FROM import_queue")
    total_count = cursor.fetchone()[0]
    conn.close()

    return JSONResponse({"status": "success", "added_count": added_count, "total_count": total_count})


def _fetch_queue_item(cursor: sqlite3.Cursor, queue_id: int) -> dict | None:
    cursor.execute("""
        SELECT
            q.id AS id,
            q.evaluated_id AS evaluated_id,
            q.list_name AS list_name,
            q.search_query AS search_query,
            q.status AS status,
            q.error AS error,
            e.name AS name,
            e.original_name AS original_name,
            e.url AS url,
            e.image AS image,
            e.images_json AS images_json,
            e.lat AS lat,
            e.lon AS lon,
            e.address AS address,
            COALESCE(NULLIF(e.osm_location, ''), e.search_region, '') AS search_region,
            COALESCE(e.rating, '-') AS rating,
            COALESCE(e.rating_comment, '') AS rating_comment,
            COALESCE(e.imported_list, '') AS imported_list,
            COALESCE(e.validated_url, '') AS validated_url,
            COALESCE(e.last_search_query, '') AS last_search_query
        FROM import_queue q
        JOIN evaluated_items e ON e.id = q.evaluated_id
        WHERE q.id = ?
    """, (queue_id,))
    row = cursor.fetchone()
    if not row:
        return None
    d = dict(row)
    d["images"] = _parse_images_list(d.pop("images_json", ""), d.get("image") or "")
    return d


@app.get("/api/places")
def get_places(reload: bool = False):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT
            q.id AS id,
            q.evaluated_id AS evaluated_id,
            q.list_name AS list_name,
            q.search_query AS search_query,
            q.status AS status,
            q.error AS error,
            e.name AS name,
            e.original_name AS original_name,
            e.url AS url,
            e.image AS image,
            e.images_json AS images_json,
            e.lat AS lat,
            e.lon AS lon,
            e.address AS address,
            COALESCE(NULLIF(e.osm_location, ''), e.search_region, '') AS search_region,
            COALESCE(e.rating, '-') AS rating,
            COALESCE(e.rating_comment, '') AS rating_comment,
            COALESCE(e.imported_list, '') AS imported_list,
            COALESCE(e.validated_url, '') AS validated_url,
            COALESCE(e.last_search_query, '') AS last_search_query
        FROM import_queue q
        JOIN evaluated_items e ON e.id = q.evaluated_id
        ORDER BY q.id ASC
    """)
    rows = []
    for r in cursor.fetchall():
        d = dict(r)
        d["images"] = _parse_images_list(d.pop("images_json", ""), d.get("image") or "")
        rows.append(d)
    conn.close()
    return JSONResponse(rows)


def _sync_process(item_id: int):
    conn = get_db()
    cursor = conn.cursor()
    target = _fetch_queue_item(cursor, item_id)
    conn.close()

    if not target:
        return

    def update_step(step_name: str):
        if automator.is_cancelled:
            return
        target["status"] = step_name
        target["error"] = ""
        try:
            u_conn = get_db()
            u_conn.execute(
                "UPDATE import_queue SET status = ?, error = '' WHERE id = ?",
                (step_name, item_id),
            )
            u_conn.commit()
            u_conn.close()
        except Exception as e:
            print(f"[DB ERROR] Ошибка обновления промежуточного статуса: {e}")

    list_name = (target.get("list_name") or "Хочу посетить").strip()
    eval_id = target.get("evaluated_id")

    current_db_lists = [l.strip() for l in (target.get("imported_list") or "").split(",") if l.strip()]
    if list_name and list_name not in current_db_lists:
        current_db_lists.append(list_name)
    target["imported_list"] = ", ".join(current_db_lists)

    success, message = automator.process_item(target, status_cb=update_step)
    print(f"\n[MAPS DEBUG] Передача в MapsAutomator -> Название: {target.get('name')}, Поисковый запрос: {target.get('search_query')}, Адрес: {target.get('address')}, Координаты: ({target.get('lat')}, {target.get('lon')})")

    if success:
        if "уже есть" in message.lower() or "уже в" in message.lower():
            final_status = "Уже есть"
        else:
            final_status = "Готово"
        final_error = message if "⚠" in message else ""
    else:
        if automator.is_cancelled or message == "Прервано пользователем":
            final_status = "Отменено"
            final_error = "Прервано пользователем"
        else:
            final_status = "Ошибка"
            final_error = message

    try:
        conn = get_db()
        cursor = conn.cursor()

        cursor.execute(
            "UPDATE import_queue SET status = ?, error = ? WHERE id = ?",
            (final_status, final_error, item_id),
        )

        v_url = target.get("validated_url", "")
        l_query = target.get("last_search_query", "")

        if eval_id:
            cursor.execute("""
                UPDATE evaluated_items 
                SET imported_list = ?,
                    validated_url = COALESCE(NULLIF(?, ''), validated_url),
                    last_search_query = COALESCE(NULLIF(?, ''), last_search_query) 
                WHERE id = ?
            """, (target["imported_list"], v_url, l_query, eval_id))

        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[DB ERROR] Ошибка обновления БД: {e}")


@app.post("/api/process/{item_id}")
async def process_one(item_id: int):
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(executor, _sync_process, item_id)

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT status, error FROM import_queue WHERE id = ?", (item_id,))
    row = cursor.fetchone()
    conn.close()

    if not row:
        return JSONResponse({"status": "not_found", "id": item_id})
    return JSONResponse({
        "status": "success" if row["status"] in ["Готово", "Уже есть"] else "failed",
        "message": row["error"] or "",
        "id": item_id,
    })


@app.post("/api/stop")
async def stop_process():
    automator.cancel()
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE import_queue
        SET status = 'Отменено', error = 'Прервано пользователем'
        WHERE status NOT IN ('В очереди', 'Готово', 'Уже есть', 'Ошибка', 'Отменено')
    """)
    conn.commit()
    conn.close()
    return JSONResponse({"status": "stopped"})


@app.delete("/api/places/{item_id}")
def delete_place(item_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM import_queue WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()
    return JSONResponse({"status": "deleted", "id": item_id})


@app.delete("/api/places")
def clear_all_places():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM import_queue WHERE status NOT IN ('В очереди', 'Ошибка')")
    conn.commit()
    conn.close()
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


server_log_buffer = deque(maxlen=500)


class MemoryLogHandler(logging.Handler):
    def emit(self, record):
        server_log_buffer.append(self.format(record))


mem_handler = MemoryLogHandler()
mem_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))

for logger_name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
    l = logging.getLogger(logger_name)
    l.setLevel(logging.INFO)
    if mem_handler not in l.handlers:
        l.addHandler(mem_handler)


@app.get("/api/log")
async def get_server_log(lines: int = 120):
    return PlainTextResponse("\n".join(list(server_log_buffer)[-lines:]) or "Лог пока пуст")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=False, timeout_keep_alive=120)