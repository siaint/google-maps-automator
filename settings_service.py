import json
import threading
from typing import Any
import config
from db import get_db

_LOCK = threading.Lock()
_CACHE: dict[str, Any] | None = None

DEFAULTS: dict[str, Any] = {
    # --- Прокси ---
    "proxy_enabled": bool(getattr(config, "PROXY_ENABLED", False)),
    "proxy_server": str(getattr(config, "PROXY_SERVER", "") or ""),
    "proxy_username": str(getattr(config, "PROXY_USERNAME", "") or ""),
    "proxy_password": str(getattr(config, "PROXY_PASSWORD", "") or ""),
    "proxy_apply_to_scrapers": bool(getattr(config, "PROXY_APPLY_TO_SCRAPERS", True)),
    "proxy_apply_to_maps": bool(getattr(config, "PROXY_APPLY_TO_MAPS", False)),
    "proxy_apply_to_http": bool(getattr(config, "PROXY_APPLY_TO_HTTP", False)),

    # --- Скрейпер и фото ---
    "trip_default_limit": int(getattr(config, "TRIP_DEFAULT_LIMIT", 300)),
    "trip_max_stuck": int(getattr(config, "TRIP_MAX_STUCK", 6)),
    "trip_photo_limit": int(getattr(config, "TRIP_PHOTO_LIMIT", 20)),

    # --- Фото-дескриптор ---
    "visual_obs_enabled": bool(getattr(config, "VISUAL_OBS_ENABLED", False)),
    "visual_obs_photo_count": int(getattr(config, "VISUAL_OBS_PHOTO_COUNT", 3)),
    "visual_obs_model": str(getattr(config, "VISUAL_OBS_MODEL", "") or ""),
    "visual_obs_dump_to_file": bool(getattr(config, "VISUAL_OBS_DUMP_TO_FILE", True)),
    "visual_obs_max_side": int(getattr(config, "VISUAL_OBS_MAX_SIDE", 768)),
    "visual_obs_jpeg_quality": int(getattr(config, "VISUAL_OBS_JPEG_QUALITY", 65)),

    # --- Гео-фильтры и автоматизация Google Maps ---
    "geo_max_distance_km": float(getattr(config, "GEO_MAX_DISTANCE_KM", 15.0)),
    "dedup_distance_meters": float(getattr(config, "DEDUP_DISTANCE_METERS", 50.0)),
    "nearby_default_radius_km": float(getattr(config, "NEARBY_DEFAULT_RADIUS_KM", 100.0)),
    "nearby_min_rating": float(getattr(config, "NEARBY_MIN_RATING", 5.0)),
    "world_must_see_min_rating": float(getattr(config, "WORLD_MUST_SEE_MIN_RATING", 9.0)),
    "nominatim_rate_limit_sec": float(getattr(config, "NOMINATIM_RATE_LIMIT_SEC", 1.0)),

    # --- Модели и кэширование ---
    "default_guide_model": str(getattr(config, "DEFAULT_GUIDE_MODEL", "gemini-3.8-flash")),
    "utility_model": str(getattr(config, "UTILITY_MODEL", "gemini-3.5-flash-lite")),
    "gemini_cache_ttl_sec": int(getattr(config, "GEMINI_CACHE_TTL_SEC", 2700)),
    "llm_request_timeout_sec": float(getattr(config, "LLM_REQUEST_TIMEOUT_SEC", 45.0)),

    # --- Оценка (Медиана) и генерация гайда ---
    "median_score_runs": int(getattr(config, "MEDIAN_SCORE_RUNS", 5)),
    "score_run_pause_sec": float(getattr(config, "SCORE_RUN_PAUSE_SEC", 1.5)),
    "score_max_workers": int(getattr(config, "SCORE_MAX_WORKERS", 4)),
    "guide_max_chars": int(getattr(config, "GUIDE_MAX_CHARS", 3990)),
    "compress_max_tokens": int(getattr(config, "COMPRESS_MAX_TOKENS", 1500)),

    # --- Лимиты токенов и Thinking ---
    "guide_max_tokens_high": int(getattr(config, "GUIDE_MAX_TOKENS_HIGH", 8192)),
    "guide_max_tokens_std": int(getattr(config, "GUIDE_MAX_TOKENS_STD", 4096)),
    "gemini_thinking_budget": int(getattr(config, "GEMINI_THINKING_BUDGET", 512)),
    "gemini_4_thinking_level": str(getattr(config, "GEMINI_4_THINKING_LEVEL", "LOW")),
    "deepseek_thinking_effort": str(getattr(config, "DEEPSEEK_THINKING_EFFORT", "auto")),
    "deepseek_score_thinking_effort": str(getattr(config, "DEEPSEEK_SCORE_THINKING_EFFORT", "auto")),
    "deepseek_guide_thinking_effort": str(getattr(config, "DEEPSEEK_GUIDE_THINKING_EFFORT", "auto")),
    "openai_thinking_effort": str(getattr(config, "OPENAI_THINKING_EFFORT", "auto")),
    "openai_score_thinking_effort": str(getattr(config, "OPENAI_SCORE_THINKING_EFFORT", "auto")),
    "openai_guide_thinking_effort": str(getattr(config, "OPENAI_GUIDE_THINKING_EFFORT", "auto")),
    "blitz_max_tokens": int(getattr(config, "BLITZ_MAX_TOKENS", 450)),
    "audit_max_tokens": int(getattr(config, "AUDIT_MAX_TOKENS", 240)),

    # --- Веб-поиск (DeepSeek Search) ---
    "search_api_count": int(getattr(config, "SEARCH_API_COUNT", 8)),
    "search_rerank_min_score": float(getattr(config, "SEARCH_RERANK_MIN_SCORE", 1.2)),
    "search_max_results": int(getattr(config, "SEARCH_MAX_RESULTS", 5)),
    "search_fallback_results": int(getattr(config, "SEARCH_FALLBACK_RESULTS", 4)),
    "search_max_total_chars": int(getattr(config, "SEARCH_MAX_TOTAL_CHARS", 7000)),
    "search_max_per_item_chars": int(getattr(config, "SEARCH_MAX_PER_ITEM_CHARS", 1500)),
    "search_dedup_threshold": float(getattr(config, "SEARCH_DEDUP_THRESHOLD", 0.8)),
    "search_timeout_sec": float(getattr(config, "SEARCH_TIMEOUT_SEC", 15.0)),
    "search_need_content": bool(getattr(config, "SEARCH_NEED_CONTENT", True)),
    "search_item_overflow_margin": int(getattr(config, "SEARCH_ITEM_OVERFLOW_MARGIN", 100)),
    "search_dump_to_file": bool(getattr(config, "SEARCH_DUMP_TO_FILE", True)),

    # --- Блиц-опрос, воркеры и БД ---
    "blitz_chunk_size": int(getattr(config, "BLITZ_CHUNK_SIZE", 15)),
    "ai_executor_workers": int(getattr(config, "AI_EXECUTOR_WORKERS", 4)),
    "ai_endpoint_timeout_sec": float(getattr(config, "AI_ENDPOINT_TIMEOUT_SEC", 240.0)),
    "db_timeout_sec": float(getattr(config, "DB_TIMEOUT_SEC", 30.0)),
}

_THINKING_EFFORT_KEYS = {
    "deepseek_thinking_effort",
    "deepseek_score_thinking_effort",
    "deepseek_guide_thinking_effort",
    "openai_thinking_effort",
    "openai_score_thinking_effort",
    "openai_guide_thinking_effort",
}
_ALLOWED_THINKING_EFFORTS = {"auto", "none", "low", "medium", "high", "max"}


def _ensure_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL
        )
        """
    )


def invalidate_settings_cache() -> None:
    global _CACHE
    with _LOCK:
        _CACHE = None


def get_settings(force_reload: bool = False) -> dict[str, Any]:
    global _CACHE
    with _LOCK:
        if _CACHE is not None and not force_reload:
            return dict(_CACHE)

        merged = dict(DEFAULTS)
        try:
            conn = get_db()
            _ensure_table(conn)
            rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
            conn.close()
            for r in rows:
                k = r["key"]
                if k in DEFAULTS:
                    merged[k] = json.loads(r["value_json"])
        except Exception:
            pass

        _CACHE = merged
        return dict(_CACHE)


def get_public_settings() -> dict[str, Any]:
    s = get_settings()
    has_pw = bool(s.get("proxy_password"))
    public = {k: v for k, v in s.items() if k != "proxy_password"}
    public["proxy_has_password"] = has_pw
    return public


def update_settings(payload: dict[str, Any]) -> dict[str, Any]:
    current = get_settings(force_reload=True)
    clear_pw = bool(payload.get("proxy_clear_password", False))

    conn = get_db()
    _ensure_table(conn)

    for key, default_val in DEFAULTS.items():
        if key == "proxy_password":
            if clear_pw:
                current["proxy_password"] = ""
                conn.execute(
                    "INSERT INTO app_settings(key, value_json) VALUES (?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
                    (key, json.dumps("", ensure_ascii=False)),
                )
            elif "proxy_password" in payload and str(payload["proxy_password"]) != "":
                val = str(payload["proxy_password"])
                current["proxy_password"] = val
                conn.execute(
                    "INSERT INTO app_settings(key, value_json) VALUES (?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
                    (key, json.dumps(val, ensure_ascii=False)),
                )
            continue

        if key not in payload:
            continue

        raw = payload[key]
        if isinstance(default_val, bool):
            val = bool(raw)
        elif isinstance(default_val, int):
            val = int(raw)
        elif isinstance(default_val, float):
            val = float(raw)
        else:
            val = str(raw).strip()

        if key == "visual_obs_photo_count":
            val = max(1, min(6, int(val)))

        if key in _THINKING_EFFORT_KEYS:
            low = val.lower()
            val = low if low in _ALLOWED_THINKING_EFFORTS else "auto"

        current[key] = val
        conn.execute(
            "INSERT INTO app_settings(key, value_json) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
            (key, json.dumps(val, ensure_ascii=False)),
        )

    conn.commit()
    conn.close()
    invalidate_settings_cache()
    return get_public_settings()


def get_http_proxy_url() -> str | None:
    s = get_settings()
    if not s.get("proxy_enabled") or not s.get("proxy_apply_to_http", False):
        return None
    server = (s.get("proxy_server") or "").strip()
    if not server:
        return None
    if "://" not in server:
        server = f"http://{server}"
    username = (s.get("proxy_username") or "").strip()
    password = s.get("proxy_password") or ""
    if username and "@" not in server:
        scheme, rest = server.split("://", 1)
        auth = f"{username}:{password}" if password else username
        return f"{scheme}://{auth}@{rest}"
    return server


def get_playwright_proxy(scope: str = "scrapers") -> dict[str, str] | None:
    s = get_settings()
    if not s.get("proxy_enabled"):
        return None
    if scope == "scrapers" and not s.get("proxy_apply_to_scrapers", True):
        return None
    if scope == "maps" and not s.get("proxy_apply_to_maps", False):
        return None

    server = (s.get("proxy_server") or "").strip()
    if not server:
        return None

    proxy: dict[str, str] = {"server": server}
    username = (s.get("proxy_username") or "").strip()
    password = s.get("proxy_password") or ""
    if username:
        proxy["username"] = username
    if password:
        proxy["password"] = password
    return proxy