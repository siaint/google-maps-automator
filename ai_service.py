import contextvars
from datetime import datetime, timezone
import json
import logging
import re
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import config
from config import GUIDE_PROMPT_FILE, AUDIT_PROMPT_FILE
import ai_google
import ai_openai
import ai_deepseek
from geo_service import get_primary_lang_by_location
from photo_service import download_photo_bytes

try:
    from settings_service import get_settings
except ImportError:
    try:
        from services.settings_service import get_settings
    except ImportError:
        get_settings = None

logger = logging.getLogger("ai_service")

SCORE_PROMPT_FILE = getattr(config, "SCORE_PROMPT_FILE", GUIDE_PROMPT_FILE.parent / "score_prompt.md")
GUIDE_ONLY_PROMPT_FILE = getattr(config, "GUIDE_ONLY_PROMPT_FILE", GUIDE_PROMPT_FILE.parent / "guide_only_prompt.md")
MODELS_CATALOG_FILE = Path(
    getattr(config, "MODELS_CATALOG_FILE", Path(__file__).resolve().parent / "models_catalog.json")
)

SEARCH_CONTEXT_HEADER = (
    "=== WEB SEARCH DATA "
    "(use ONLY verifiable facts explicitly about the target place: "
    "dates, architecture, scale, protection status, history, and points of interest. "
    "Completely ignore unrelated places from sidebars/recommendations, "
    "ads, prices/tickets, booking tips, and hype) ==="
)

VISUAL_OBS_PROMPT = """Assess the visual interest of this POI from its photos objectively for a tourist deciding whether it is worth visiting.

Rules:
- Report what is genuinely notable, and keep descriptions plain if the site looks ordinary or modest. Do not force enthusiasm or artificial criticism.
- Avoid promotional adjectives (e.g., "striking", "dramatic", "stunning", "peaceful") unless clearly justified by scale, form, or setting.
- Ignore photo editing and camera polish (HDR, color grading, saturation, filters).
- If images lack clear site views, output strictly: No reliable visual data.
- Keep concise (fewer images = fewer words): up to 5 factual sentences (up to 100 words).

Output format:
[VISUAL OBSERVATIONS]
<text>"""

DEFAULT_GUIDE_MODEL = getattr(config, "DEFAULT_GUIDE_MODEL", "gemini-3.8-flash")
DEFAULT_SEARCH_PRICE_PER_QUERY = 0.00075
DEFAULT_OFFPEAK_UTC_WINDOW = ("16:30", "00:30")
ALLOWED_THINKING_EFFORTS = {"none", "low", "medium", "high", "max"}

_WEEKDAY_MAP = {
    "mon": 0, "monday": 0,
    "tue": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2,
    "thu": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}

_FALLBACK_CATALOG: dict = {
    "updated_at": "",
    "currency": "USD",
    "search_price_per_query": DEFAULT_SEARCH_PRICE_PER_QUERY,
    "search_engines": [
        {"id": "none", "label": "Без поиска", "key_attr": None, "price_per_query": 0.0},
        {"id": "deepseek-search", "label": "DeepSeek Web Search", "key_attr": "DEEPSEEK_API_KEY", "price_per_query": DEFAULT_SEARCH_PRICE_PER_QUERY},
    ],
    "models": [
        {
            "id": "gemini-3.8-flash",
            "label": "Gemini 3.8 Flash",
            "provider": "google",
            "base_url": None,
            "key_attr": "GEMINI_API_KEY",
            "pricing_per_1m": {"in": 0.75, "cached_in": 0.075, "out": 3.75},
        },
        {
            "id": "deepseek-v4-pro",
            "label": "DeepSeek V4 Pro",
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "key_attr": "DEEPSEEK_API_KEY",
            "thinking_effort": "low",
            "use_search": False,
            "pricing_per_1m": {"in": 1.32, "cached_in": 0.044, "out": 3.96},
            "pricing_offpeak_per_1m": {"in": 0.66, "cached_in": 0.022, "out": 1.98},
        },
    ],
    "extra_pricing_per_1m": {},
}

_CATALOG_LOCK = threading.Lock()
_CATALOG_CACHE: dict = dict(_FALLBACK_CATALOG)
_CATALOG_MTIME: float | None = None

AVAILABLE_GUIDE_MODELS: list[dict] = []

TOTAL_SEARCH_QUERIES = 0
TOTAL_SESSION_COST_USD = 0.0
_SESSION_STATS_LOCK = threading.Lock()

_DEEPSEEK_CONCURRENCY_SEM = threading.BoundedSemaphore(
    max(2, int(getattr(config, "DEEPSEEK_MAX_CONCURRENT_REQUESTS", 6)))
)


def _get_runtime_settings() -> dict:
    if callable(get_settings):
        try:
            data = get_settings()
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _resolve_deepseek_thinking_effort(catalog_effort: str, stage: str = "default") -> str:
    settings_map = _get_runtime_settings()
    stage_key = {
        "score": "deepseek_score_thinking_effort",
        "guide": "deepseek_guide_thinking_effort",
    }.get(stage)

    cfg_val = settings_map.get(stage_key) if stage_key else None
    if cfg_val is None or str(cfg_val).strip().lower() == "auto":
        cfg_val = settings_map.get("deepseek_thinking_effort")
    if cfg_val is None:
        cfg_val = getattr(config, "DEEPSEEK_THINKING_EFFORT", "auto")

    normalized = str(cfg_val or "auto").strip().lower()
    if normalized == "auto":
        return catalog_effort
    return normalized if normalized in ALLOWED_THINKING_EFFORTS else catalog_effort


def _resolve_openai_thinking_effort(catalog_effort: str, stage: str = "default") -> str:
    settings_map = _get_runtime_settings()
    stage_key = {
        "score": "openai_score_thinking_effort",
        "guide": "openai_guide_thinking_effort",
    }.get(stage)

    cfg_val = settings_map.get(stage_key) if stage_key else None
    if cfg_val is None or str(cfg_val).strip().lower() == "auto":
        cfg_val = settings_map.get("openai_thinking_effort")
    if cfg_val is None:
        cfg_val = getattr(config, "OPENAI_THINKING_EFFORT", "auto")

    normalized = str(cfg_val or "auto").strip().lower()
    if normalized == "auto":
        return catalog_effort
    return normalized if normalized in ALLOWED_THINKING_EFFORTS else catalog_effort


def _get_catalog(force: bool = False) -> dict:
    global _CATALOG_CACHE, _CATALOG_MTIME
    with _CATALOG_LOCK:
        try:
            if not MODELS_CATALOG_FILE.exists():
                if _CATALOG_MTIME is None:
                    logger.warning(
                        f"⚠️ [Models-Catalog] Файл {MODELS_CATALOG_FILE} не найден, используется встроенный fallback."
                    )
                    AVAILABLE_GUIDE_MODELS[:] = list(_CATALOG_CACHE.get("models", []))
                return _CATALOG_CACHE

            mtime = MODELS_CATALOG_FILE.stat().st_mtime
            if not force and _CATALOG_MTIME == mtime:
                return _CATALOG_CACHE

            raw = MODELS_CATALOG_FILE.read_text(encoding="utf-8")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("models"), list):
                raise ValueError("Ожидается JSON-объект с массивом 'models'")

            _CATALOG_CACHE = parsed
            _CATALOG_MTIME = mtime
            AVAILABLE_GUIDE_MODELS[:] = list(parsed.get("models", []))
            logger.info(
                f"🔄 [Models-Catalog] Загружен {MODELS_CATALOG_FILE.name} "
                f"(updated_at={parsed.get('updated_at', '-')}, моделей={len(AVAILABLE_GUIDE_MODELS)})"
            )
        except Exception as e:
            logger.warning(f"⚠️ [Models-Catalog] Ошибка чтения {MODELS_CATALOG_FILE.name}, остаёмся на предыдущем кэше: {e}")
            if not AVAILABLE_GUIDE_MODELS:
                AVAILABLE_GUIDE_MODELS[:] = list(_CATALOG_CACHE.get("models", []))
        return _CATALOG_CACHE


def _parse_hhmm(val: str) -> int:
    parts = str(val).strip().split(":")
    h = int(parts[0])
    m = int(parts[1]) if len(parts) > 1 else 0
    return h * 60 + m


def _in_time_window(cur_min: int, start_min: int, end_min: int) -> bool:
    if start_min <= end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def is_model_offpeak_now(model_entry: dict | None, now_utc: datetime | None = None) -> bool:
    if not model_entry or not isinstance(model_entry.get("pricing_offpeak_per_1m"), dict):
        return False

    dt = now_utc or datetime.now(timezone.utc)
    cur_min = dt.hour * 60 + dt.minute
    sched = model_entry.get("offpeak_schedule")

    if isinstance(sched, dict):
        weekday = dt.weekday()
        if weekday >= 5 and str(sched.get("weekends", "")).lower() == "offpeak":
            return True

        peak_days_raw = sched.get("peak_days")
        if isinstance(peak_days_raw, list) and peak_days_raw:
            peak_days = {_WEEKDAY_MAP[d.lower()] for d in peak_days_raw if str(d).lower() in _WEEKDAY_MAP}
            if weekday not in peak_days:
                return True

        peak_windows = sched.get("peak_windows") or []
        for win in peak_windows:
            if isinstance(win, str) and "-" in win:
                s_str, e_str = win.split("-", 1)
                try:
                    if _in_time_window(cur_min, _parse_hhmm(s_str), _parse_hhmm(e_str)):
                        return False
                except Exception:
                    continue
        return True

    catalog = _get_catalog()
    win = getattr(config, "DEEPSEEK_OFFPEAK_UTC_WINDOW", None) or catalog.get("offpeak_utc_window") or DEFAULT_OFFPEAK_UTC_WINDOW
    try:
        return _in_time_window(cur_min, _parse_hhmm(win[0]), _parse_hhmm(win[1]))
    except Exception:
        return False


def _resolve_cache_write_rate(cw_raw, now_utc: datetime | None = None) -> float | None:
    if cw_raw is None:
        return None
    if isinstance(cw_raw, (int, float)):
        return float(cw_raw)
    if isinstance(cw_raw, dict):
        eff_from = cw_raw.get("effective_from")
        if eff_from:
            try:
                dt_now = (now_utc or datetime.now(timezone.utc)).date()
                dt_from = datetime.strptime(str(eff_from)[:10], "%Y-%m-%d").date()
                if dt_now < dt_from:
                    return None
            except Exception:
                pass
        for key in ("global", "30m", "default", "12h"):
            if isinstance(cw_raw.get(key), (int, float)):
                return float(cw_raw[key])
        nums = [float(v) for v in cw_raw.values() if isinstance(v, (int, float))]
        return min(nums) if nums else None
    return None


def _resolve_effective_pricing(
    entry: dict,
    now_utc: datetime | None = None,
) -> tuple[dict[str, float] | None, bool, bool]:
    dt = now_utc or datetime.now(timezone.utc)
    dt_date = dt.date()

    base_pricing = entry.get("pricing_per_1m")
    offpeak_pricing = entry.get("pricing_offpeak_per_1m")
    upcoming_applied = False

    upcoming = entry.get("upcoming_pricing")
    if isinstance(upcoming, dict) and upcoming.get("effective_from"):
        try:
            dt_from = datetime.strptime(str(upcoming["effective_from"])[:10], "%Y-%m-%d").date()
            if dt_date >= dt_from:
                if isinstance(upcoming.get("pricing_per_1m"), dict):
                    base_pricing = upcoming["pricing_per_1m"]
                    upcoming_applied = True
                if isinstance(upcoming.get("pricing_offpeak_per_1m"), dict):
                    offpeak_pricing = upcoming["pricing_offpeak_per_1m"]
        except Exception:
            pass

    use_offpeak = isinstance(offpeak_pricing, dict) and is_model_offpeak_now(entry, dt)
    rates = offpeak_pricing if use_offpeak else base_pricing
    return (rates if isinstance(rates, dict) else None), use_offpeak, upcoming_applied


def get_available_guide_models() -> list[dict]:
    return list(_get_catalog().get("models", []))


def get_models_catalog_info(force_reload: bool = False) -> dict:
    catalog = _get_catalog(force=force_reload)
    now_utc = datetime.now(timezone.utc)

    models_out = []
    any_offpeak_now = False
    for m in catalog.get("models", []):
        if m.get("use_search"):
            continue
        key_attr = m.get("key_attr") or ""
        key_configured = (not key_attr) or bool(str(getattr(config, key_attr, "") or "").strip())
        has_offpeak = isinstance(m.get("pricing_offpeak_per_1m"), dict)
        active_pricing, offpeak_now, upcoming_applied = _resolve_effective_pricing(m, now_utc)
        if offpeak_now:
            any_offpeak_now = True

        models_out.append({
            "id": m.get("id", ""),
            "api_model": m.get("api_model", ""),
            "label": m.get("label", ""),
            "provider": m.get("provider", ""),
            "key_attr": key_attr,
            "key_configured": key_configured,
            "thinking_effort": m.get("thinking_effort", ""),
            "pricing_per_1m": m.get("pricing_per_1m") or {},
            "pricing_offpeak_per_1m": m.get("pricing_offpeak_per_1m") or None,
            "active_pricing_per_1m": active_pricing or {},
            "has_offpeak": has_offpeak,
            "is_offpeak_now": offpeak_now,
            "offpeak_schedule": m.get("offpeak_schedule") or None,
            "cache_write_per_1m": m.get("cache_write_per_1m"),
            "upcoming_pricing": m.get("upcoming_pricing") or None,
            "upcoming_applied": upcoming_applied,
            "status": m.get("status") or "active",
            "effective_until": m.get("effective_until") or "",
            "replacement_id": m.get("replacement_id") or "",
            "verified_at": m.get("verified_at") or "",
        })

    engines_out = []
    for eng in catalog.get("search_engines", []):
        key_attr = eng.get("key_attr") or ""
        key_configured = (not key_attr) or bool(str(getattr(config, key_attr, "") or "").strip())
        engines_out.append({
            "id": eng.get("id", ""),
            "label": eng.get("label", ""),
            "key_attr": key_attr,
            "key_configured": key_configured,
            "price_per_query": eng.get("price_per_query", 0.0),
        })

    return {
        "updated_at": catalog.get("updated_at", ""),
        "currency": catalog.get("currency", "USD"),
        "utc_now": now_utc.strftime("%Y-%m-%d %H:%M UTC"),
        "is_offpeak_now": any_offpeak_now,
        "catalog_file": str(MODELS_CATALOG_FILE.name),
        "models": models_out,
        "search_engines": engines_out,
    }


def _get_search_price_per_query(search_engine_id: str | None = None) -> float:
    cfg_override = getattr(config, "SEARCH_PRICE_PER_QUERY", None)
    if cfg_override is not None:
        return float(cfg_override)

    catalog = _get_catalog()
    if search_engine_id:
        for eng in catalog.get("search_engines", []):
            if eng.get("id") == search_engine_id and eng.get("price_per_query") is not None:
                return float(eng["price_per_query"])
    return float(catalog.get("search_price_per_query", DEFAULT_SEARCH_PRICE_PER_QUERY))


def _find_model_entry(model_id: str | None) -> dict | None:
    if not model_id:
        return None
    mid = model_id.strip()
    models = _get_catalog().get("models", [])
    for m in models:
        if m.get("id") == mid:
            return m
    for m in models:
        if m.get("api_model") == mid:
            return m
    return None


def _get_model_pricing(model_id: str | None) -> tuple[dict[str, float] | None, bool, float | None]:
    if not model_id:
        return None, False, None
    mid = model_id.strip()
    now_utc = datetime.now(timezone.utc)

    custom = getattr(config, "MODEL_PRICING_PER_1M", None)
    if isinstance(custom, dict) and mid in custom:
        c_rates = custom[mid]
        cw = _resolve_cache_write_rate(c_rates.get("cache_write"), now_utc) if isinstance(c_rates, dict) else None
        return c_rates, False, cw

    entry = _find_model_entry(mid)
    if entry:
        rates, use_offpeak, _ = _resolve_effective_pricing(entry, now_utc)
        if isinstance(rates, dict):
            cw_raw = entry.get("cache_write_per_1m")
            if cw_raw is None:
                cw_raw = rates.get("cache_write")
            return rates, use_offpeak, _resolve_cache_write_rate(cw_raw, now_utc)

    extra = _get_catalog().get("extra_pricing_per_1m")
    if isinstance(extra, dict) and mid in extra and isinstance(extra[mid], dict):
        cw = _resolve_cache_write_rate(extra[mid].get("cache_write"), now_utc)
        return extra[mid], False, cw

    return None, False, None


def _calculate_call_cost_usd(
    model_id: str | None,
    fresh_in_tok: int,
    cached_tok: int,
    out_tok: int,
    thoughts_tok: int,
    search_queries_count: int,
    cache_write_tok: int = 0,
) -> tuple[float, bool, bool]:
    search_price = _get_search_price_per_query(model_id)
    search_cost = max(0, search_queries_count) * search_price

    total_tok = fresh_in_tok + cached_tok + cache_write_tok + out_tok + thoughts_tok
    if total_tok == 0:
        return search_cost, True, False

    rates, is_offpeak, cache_write_rate = _get_model_pricing(model_id)
    if not rates:
        return search_cost, False, False

    in_rate = float(rates.get("in", 0.0))
    cached_rate = float(rates.get("cached_in", in_rate))
    out_rate = float(rates.get("out", 0.0))
    eff_cw_rate = cache_write_rate if cache_write_rate is not None else in_rate

    token_cost = (
        (fresh_in_tok * in_rate)
        + (cached_tok * cached_rate)
        + (cache_write_tok * eff_cw_rate)
        + ((out_tok + thoughts_tok) * out_rate)
    ) / 1_000_000.0
    return token_cost + search_cost, True, is_offpeak


def _format_money(cost_usd: float, known: bool = True, is_offpeak: bool = False) -> str:
    usd_str = f"${cost_usd:.5f}" if cost_usd < 0.01 else f"${cost_usd:.4f}"
    rub_rate = float(getattr(config, "USD_TO_RUB", 0.0) or 0.0)
    rub_part = f" (~{cost_usd * rub_rate:.2f} ₽)" if rub_rate > 0 else ""
    tags = []
    if is_offpeak:
        tags.append("off-peak")
    if not known:
        tags.append("тариф не задан")
    tag_part = f" [{', '.join(tags)}]" if tags else ""
    return f"{usd_str}{rub_part}{tag_part}"


class _UsageAccumulator:
    def __init__(self):
        self._lock = threading.Lock()
        self.fresh_in = 0
        self.cached = 0
        self.cache_write = 0
        self.out = 0
        self.thoughts = 0
        self.searches = 0
        self.calls = 0
        self.cost_usd = 0.0
        self.all_priced = True
        self.any_offpeak = False

    def add(
        self,
        fresh_in: int,
        cached: int,
        out: int,
        thoughts: int,
        searches: int,
        cache_write: int = 0,
        cost_usd: float = 0.0,
        known_price: bool = True,
        is_offpeak: bool = False,
    ):
        with self._lock:
            self.fresh_in += fresh_in
            self.cached += cached
            self.cache_write += cache_write
            self.out += out
            self.thoughts += thoughts
            self.searches += searches
            self.cost_usd += cost_usd
            if not known_price:
                self.all_priced = False
            if is_offpeak:
                self.any_offpeak = True
            if (fresh_in + cached + cache_write + out + thoughts) > 0:
                self.calls += 1

    @property
    def total_billed_tokens(self) -> int:
        return self.fresh_in + self.cache_write + self.thoughts + self.out

    def format_summary(self) -> str:
        thoughts_part = f", thoughts={self.thoughts}" if self.thoughts > 0 else ""
        cw_part = f", запись_кэша={self.cache_write}" if self.cache_write > 0 else ""
        cost_str = _format_money(self.cost_usd, self.all_priced, self.any_offpeak)
        return (
            f"Стоимость: {cost_str} | вызовов={self.calls} | "
            f"вход={self.fresh_in} (кэш={self.cached}{cw_part}){thoughts_part}, "
            f"выход={self.out}, всего={self.total_billed_tokens} | Search={self.searches}"
        )


_CURRENT_USAGE_ACC: contextvars.ContextVar[_UsageAccumulator | None] = contextvars.ContextVar(
    "_CURRENT_USAGE_ACC", default=None
)


def _make_log_cb(model_id: str):
    def _cb(*args, **kwargs):
        kwargs.setdefault("model_id", model_id)
        return log_usage_metrics(*args, **kwargs)
    return _cb


def _compact_audit_for_guide(audit_text: str) -> str:
    if not audit_text:
        return ""

    lines: list[str] = []
    for raw_line in audit_text.splitlines():
        s = raw_line.strip()
        if not s:
            continue
        if re.match(r"^(?:={2,}\s*(?:AUDIT|АУДИТ)\s*={0,}|#{1,3}\s*\**\s*(?:AUDIT|АУДИТ)\s*\**|\*{2}\s*(?:AUDIT|АУДИТ)\s*\*{2})$", s, re.IGNORECASE):
            continue
        if re.match(r"^[-*•]?\s*\**\s*Base\s*:?\s*\**$", s, re.IGNORECASE):
            continue
        s = re.sub(r"^([-*•]?\s*\**)\s*SCORE\s*(\**\s*[:\-–—])", r"\1FIXED_SCORE\2", s, flags=re.IGNORECASE)
        lines.append(s)

    return "\n".join(lines)


_EXCLUDED_WORK_STATUSES = {"deprecated", "retired", "disabled", "sunset", "removed"}


def get_enabled_guide_models() -> list[dict]:
    enabled = []
    for m in get_available_guide_models():
        if m.get("use_search"):
            continue
        status = str(m.get("status") or "active").strip().lower()
        if status in _EXCLUDED_WORK_STATUSES:
            continue
        key_attr = m.get("key_attr", "")
        if not key_attr or str(getattr(config, key_attr, "") or "").strip():
            enabled.append({
                "id": m["id"],
                "label": m["label"],
                "provider": m["provider"],
                "use_search": False,
                "status": status,
            })
    return enabled


def get_enabled_search_models() -> list[dict]:
    catalog = _get_catalog()
    engines = catalog.get("search_engines") or _FALLBACK_CATALOG["search_engines"]
    enabled = []
    for eng in engines:
        key_attr = eng.get("key_attr")
        if not key_attr or str(getattr(config, key_attr, "") or "").strip():
            enabled.append({
                "id": eng["id"],
                "label": eng["label"],
            })
    return enabled


def log_usage_metrics(
    operation_name: str,
    elapsed: float,
    raw_in_tok: int = 0,
    cached_tok: int = 0,
    out_tok: int = 0,
    thoughts_tok: int = 0,
    search_queries_count: int = 0,
    model_id: str | None = None,
    cache_write_tok: int = 0,
):
    global TOTAL_SEARCH_QUERIES, TOTAL_SESSION_COST_USD

    fresh_in_tok = max(0, raw_in_tok - cached_tok - cache_write_tok)
    real_total_tok = fresh_in_tok + cache_write_tok + thoughts_tok + out_tok
    call_cost, known_price, is_offpeak = _calculate_call_cost_usd(
        model_id=model_id,
        fresh_in_tok=fresh_in_tok,
        cached_tok=cached_tok,
        out_tok=out_tok,
        thoughts_tok=thoughts_tok,
        search_queries_count=search_queries_count,
        cache_write_tok=cache_write_tok,
    )

    with _SESSION_STATS_LOCK:
        TOTAL_SEARCH_QUERIES += search_queries_count
        TOTAL_SESSION_COST_USD += call_cost
        sess_searches = TOTAL_SEARCH_QUERIES
        sess_cost = TOTAL_SESSION_COST_USD

    acc = _CURRENT_USAGE_ACC.get()
    if acc is not None:
        acc.add(
            fresh_in=fresh_in_tok,
            cached=cached_tok,
            cache_write=cache_write_tok,
            out=out_tok,
            thoughts=thoughts_tok,
            searches=search_queries_count,
            cost_usd=call_cost,
            known_price=known_price,
            is_offpeak=is_offpeak,
        )

    cw_part = f", запись={cache_write_tok}" if cache_write_tok > 0 else ""
    cache_info = f" (кэш={cached_tok}{cw_part})" if (cached_tok > 0 or cache_write_tok > 0) else " (кэш=0)"
    thoughts_part = f"thoughts={thoughts_tok}, " if thoughts_tok > 0 else ""
    cost_str = _format_money(call_cost, known_price, is_offpeak)

    logger.info(
        f"⚡ [{operation_name}] {elapsed:.2f}s | "
        f"Цена: {cost_str} (сессия: ${sess_cost:.4f}) | "
        f"Токены: вход={fresh_in_tok}{cache_info}, {thoughts_part}выход={out_tok}, всего={real_total_tok} | "
        f"Search: {search_queries_count} (сессия: {sess_searches})"
    )


def _safe_parse_json(raw_text: str):
    if not raw_text:
        return []

    text = raw_text.strip()
    if "```" in text:
        match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', text)
        if match:
            text = match.group(1).strip()

    start_bracket = text.find('[')
    end_bracket = text.rfind(']')
    if start_bracket != -1 and end_bracket != -1 and end_bracket > start_bracket:
        text = text[start_bracket:end_bracket + 1]

    for parser in (
        lambda s: json.loads(s),
        lambda s: json.loads(s, strict=False),
        lambda s: json.loads(re.sub(r'(?<!\\)"(?=(?:[^"]*"[^"]*")*[^"]*$)', r'\"', s), strict=False),
    ):
        try:
            return parser(text)
        except Exception:
            continue

    logger.error(f"Сырой сломанный ответ модели (первые 400 символов): {text[:400]}")
    raise ValueError("Не удалось распарсить JSON из ответа модели")


def _extract_score_from_text(text: str) -> float:
    if not text:
        return 0.0

    patterns = [
        r'(?:SCORE|Final\s*Score|Личный\s*рейтинг|Personal\s*Rating)\s*\**\s*[:\-–—]\s*\**\s*(\d+(?:[.,]\d+)?)\s*\**',
        r'(?:^|\n)\s*\**Рейтинг\**\s*:\s*\**\s*(\d+(?:[.,]\d+)?)\s*\**',
    ]
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            try:
                val = float(m.group(1).replace(",", "."))
                if val >= 1.0:
                    return round(min(10.0, val), 1)
            except ValueError:
                pass
    return 0.0


def _extract_audit_block(raw_text: str) -> str:
    if not raw_text:
        return ""
    split_match = re.search(
        r'(?:^|\n)\s*(?:={2,}\s*(?:AUDIT|АУДИТ)\s*={0,}|-{3,}\s*\**\s*(?:AUDIT|АУДИТ)\s*\**-{0,}|#{1,3}\s*\**\s*(?:AUDIT|АУДИТ)\s*\**|\*{2}\s*(?:AUDIT|АУДИТ)\s*\*{2})',
        raw_text,
        re.IGNORECASE,
    )
    block = raw_text[split_match.start():].strip() if split_match else raw_text.strip()
    block = re.sub(
        r'(?:\n\s*(?:={2,}\s*(?:AUDIT|АУДИТ|END|КОНЕЦ)\s*={0,}|-{3,}\s*\**\s*(?:AUDIT|АУДИТ)\s*\**-{0,})\s*)+$',
        '',
        block,
        flags=re.IGNORECASE,
    ).strip()
    return block


def _normalize_and_compute_audit(raw_text: str) -> tuple[float, str]:
    if not raw_text:
        return 0.0, ""

    audit_raw = _extract_audit_block(raw_text)

    plus_items: list[tuple[str, float]] = []
    minus_items: list[tuple[str, float]] = []
    comp_a: tuple[str, str, float] | None = None
    comp_b: tuple[str, float] | None = None
    comp_c: tuple[str, float] | None = None
    extra_lines: list[str] = []

    def _parse_grouped_mods(body: str, is_plus: bool):
        body_clean = re.sub(r"\s*(?:->|→)\s*[+\-–—]?\s*\d+(?:[.,]\d+)?\s*$", "", body).strip()
        for part in body_clean.split(";"):
            p = part.strip()
            if not p:
                continue
            m1 = re.match(r"^[+\-–—]?\s*(\d+(?:[.,]\d+)?)\s*(\[[^\]]+\]\s*:?\s*.+)$", p)
            if m1:
                val = round(float(m1.group(1).replace(",", ".")), 1)
                desc = m1.group(2).strip().rstrip(":").strip()
                if val > 0.0:
                    (plus_items if is_plus else minus_items).append((desc, val))
                continue
            m2 = re.match(r"^(.+?)\s*(?:->|→|\()\s*[+\-–—]?\s*(\d+(?:[.,]\d+)?)\s*\)?\s*$", p)
            if m2:
                desc = m2.group(1).strip().lstrip("[").rstrip("]").rstrip(":").strip()
                val = round(float(m2.group(2).replace(",", ".")), 1)
                if val > 0.0:
                    (plus_items if is_plus else minus_items).append((desc, val))

    for raw_line in audit_raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.match(
            r"^(?:={2,}\s*(?:AUDIT|АУДИТ|END|КОНЕЦ)\s*={0,}|#{1,3}\s*\**\s*(?:AUDIT|АУДИТ)\s*\**|\*{2}\s*(?:AUDIT|АУДИТ)\s*\*{2})$",
            line,
            re.IGNORECASE,
        ):
            continue
        if re.match(r"^={2,}.*={2,}$", line):
            continue
        if re.match(r"^[-*•]?\s*\**\s*(?:MODS|BASE|SCORE|Final\s*Score)\s*\**\s*[:\-–—]", line, re.IGNORECASE):
            continue

        m_grp_plus = re.match(r"^[-*•]?\s*\**\s*(?:Modifiers|Bonuses|Плюсы|Бонусы)\s*\**\s*[:\-–—]\s*(.+)$", line, re.IGNORECASE)
        if m_grp_plus:
            _parse_grouped_mods(m_grp_plus.group(1), is_plus=True)
            continue

        m_grp_minus = re.match(r"^[-*•]?\s*\**\s*(?:Penalties|Deductions|Минусы|Штрафы)\s*\**\s*[:\-–—]\s*(.+)$", line, re.IGNORECASE)
        if m_grp_minus:
            _parse_grouped_mods(m_grp_minus.group(1), is_plus=False)
            continue

        line = re.sub(r"^[-*•]\s+(?=[+-]\s*(?::|\d|\[))", "", line)

        m_plus_front = re.match(r"^\+\s*:?\s*(\d+(?:[.,]\d+)?)\s*(\[[^\]]+\]\s*:?\s*.+)$", line)
        if m_plus_front:
            val = round(float(m_plus_front.group(1).replace(",", ".")), 1)
            plus_items.append((m_plus_front.group(2).strip().rstrip(":").strip(), val))
            continue

        m_plus = re.match(r"^\+\s*:?\s*\[?(.+?)\]?\s*(?:->|→)\s*\+?\s*(\d+(?:[.,]\d+)?)\s*\]?\s*$", line)
        if m_plus:
            desc = m_plus.group(1).strip().rstrip(":").strip()
            val = round(float(m_plus.group(2).replace(",", ".")), 1)
            plus_items.append((desc, val))
            continue

        m_minus_front = re.match(r"^-\s*:?\s*(\d+(?:[.,]\d+)?)\s*(\[[^\]]+\]\s*:?\s*.+)$", line)
        if m_minus_front:
            val = round(float(m_minus_front.group(1).replace(",", ".")), 1)
            minus_items.append((m_minus_front.group(2).strip().rstrip(":").strip(), val))
            continue

        m_minus = re.match(r"^-\s*:?\s*\[?(.+?)\]?\s*(?:->|→)\s*[-–—+]?\s*(\d+(?:[.,]\d+)?)\s*\]?\s*$", line)
        if m_minus:
            desc = m_minus.group(1).strip().rstrip(":").strip()
            val = round(float(m_minus.group(2).replace(",", ".")), 1)
            minus_items.append((desc, val))
            continue

        m_a = re.match(
            r"^[-*•]?\s*\**\s*A(?:\s*\[([^\]]+)\]|\s+([^:\-–—]+?))?\s*\**\s*[:\-–—]\s*\[?(.+?)\]?\s*(?:->|→)\s*(\d+(?:[.,]\d+)?)\s*\]?\s*\.?\s*$",
            line,
            re.IGNORECASE,
        )
        if m_a:
            scale = (m_a.group(1) or m_a.group(2) or "").strip()
            fact = m_a.group(3).strip().rstrip("]").strip()
            val = round(float(m_a.group(4).replace(",", ".")), 1)
            comp_a = (scale, fact, val)
            continue

        m_b = re.match(
            r"^[-*•]?\s*\**\s*B(?:\s*\[([^\]]+)\]|\s+([^:\-–—]+?))?\s*\**\s*[:\-–—]\s*\[?(.+?)\]?\s*(?:->|→)\s*(\d+(?:[.,]\d+)?)\s*\]?\s*\.?\s*$",
            line,
            re.IGNORECASE,
        )
        if m_b:
            fact = m_b.group(3).strip().rstrip("]").strip()
            val = round(float(m_b.group(4).replace(",", ".")), 1)
            comp_b = (fact, val)
            continue

        m_c = re.match(
            r"^[-*•]?\s*\**\s*C(?:\s*\[([^\]]+)\]|\s+([^:\-–—]+?))?\s*\**\s*[:\-–—]\s*\[?(.+?)\]?\s*(?:->|→)\s*(\d+(?:[.,]\d+)?)\s*\]?\s*\.?\s*$",
            line,
            re.IGNORECASE,
        )
        if m_c:
            fact = m_c.group(3).strip().rstrip("]").strip()
            val = round(float(m_c.group(4).replace(",", ".")), 1)
            comp_c = (fact, val)
            continue

        if re.match(r"^[+-]\s*:?\s*(?:none|n/a|нет|0(?:\.0)?|[^->→]+:\s*(?:no|none|n/a|нет))\s*$", line, re.IGNORECASE):
            continue

        extra_lines.append(line)

    if comp_a is not None and comp_b is not None and comp_c is not None:
        val_a, val_b, val_c = comp_a[2], comp_b[1], comp_c[1]
        sum_abc = round(val_a + val_b + val_c, 1)
        sum_plus = round(sum(v for _, v in plus_items), 1)
        sum_minus = round(sum(v for _, v in minus_items), 1)
        net_mods = round(sum_plus - sum_minus, 1)

        raw_final = round(sum_abc + net_mods, 1)
        final_score = round(min(10.0, max(1.0, raw_final)), 1)

        formatted_lines = ["===AUDIT==="]
        formatted_lines.extend(extra_lines)
        for desc, val in plus_items:
            formatted_lines.append(f"+: [{desc} -> +{val:.1f}]")
        for desc, val in minus_items:
            formatted_lines.append(f"-: [{desc} -> -{val:.1f}]")

        net_sign = "+" if net_mods > 0 else ""
        formatted_lines.append(f"- MODS: {sum_plus:.1f} - {sum_minus:.1f} = {net_sign}{net_mods:.1f}")

        scale_part = f" [{comp_a[0]}]" if comp_a[0] else ""
        formatted_lines.append(f"- A{scale_part}: {comp_a[1]} -> {val_a:.1f}")
        formatted_lines.append(f"- B: {comp_b[0]} -> {val_b:.1f}")
        formatted_lines.append(f"- C: {comp_c[0]} -> {val_c:.1f}")
        formatted_lines.append(f"- BASE: {val_a:.1f} + {val_b:.1f} + {val_c:.1f} = {sum_abc:.1f}")
        formatted_lines.append(f"- SCORE: **{final_score:.1f}**")

        return final_score, "\n".join(formatted_lines)

    fallback_score = _extract_score_from_text(raw_text)
    return fallback_score, audit_raw


def _parse_and_assemble_guide(
    raw_text: str,
    place_name: str = "",
    forced_score: float | None = None,
    include_audit_in_comment: bool = False,
) -> tuple[str, str, float]:
    split_match = re.search(
        r'\n\s*(?:={2,}\s*(?:AUDIT|АУДИТ)\s*={0,}|-{3,}\s*\**\s*(?:AUDIT|АУДИТ)\s*\**-{0,}|#{1,3}\s*\**\s*(?:AUDIT|АУДИТ)\s*\**|\*{2}\s*(?:AUDIT|АУДИТ)\s*\*{2})',
        raw_text,
        re.IGNORECASE,
    )
    if split_match:
        guide_part = raw_text[:split_match.start()].strip()
        audit_part = raw_text[split_match.end():].strip()
    else:
        guide_part = raw_text.strip()
        audit_part = ""

    if audit_part:
        def _extract_field(key: str) -> str:
            escaped = key.replace("_", r"\_?")
            m = re.search(
                rf'(?m)^[ \t]*[-*•]?[ \t]*\**\s*{escaped}\s*\**\s*[:\-–—]\s*\**\s*(.+)$',
                audit_part,
                re.IGNORECASE,
            )
            if not m:
                return ""
            val = m.group(1).strip().strip('*_')
            if val.startswith('[') and val.endswith(']'):
                return ""
            if (val.startswith('«') and val.endswith('»')) or (val.startswith('"') and val.endswith('"')):
                val = val[1:-1].strip()
            return val

        t_orig = _extract_field("TITLE_ORIG")
        t_translit = _extract_field("TITLE_TRANSLIT")
        t_ru = _extract_field("TITLE_RU") or place_name.strip()

        if t_ru:
            parens = []
            for item in (t_orig, t_translit):
                if item and item.lower() != t_ru.lower() and all(item.lower() != x.lower() for x in parens):
                    parens.append(item)
            assembled_title = f"{t_ru} ({' / '.join(parens)})" if parens else t_ru
            first_line = guide_part.splitlines()[0].strip() if guide_part.splitlines() else ""
            if first_line.lower() != assembled_title.lower():
                guide_part = f"{assembled_title}\n\n{guide_part}"

    personal_rating = round(min(10.0, float(forced_score)), 1) if (forced_score is not None and forced_score > 0.0) else 0.0
    if personal_rating == 0.0:
        for src in (audit_part, guide_part):
            val = _extract_score_from_text(src)
            if val > 0.0:
                personal_rating = val
                break

    verdict_text = ""
    if audit_part:
        matches = list(
            re.finditer(
                r'(?:^|\n)[ \t]*[-*•]?[ \t]*\**\s*(?:VERDICT|Verdict|Вердикт)\s*\**\s*[:\-–—]\s*\**\s*(.+)',
                audit_part,
                re.IGNORECASE,
            )
        )
        if matches:
            verdict_text = matches[-1].group(1).strip().rstrip("*")

    if personal_rating > 0.0:
        existing = re.search(r'(?:^|\n)\s*\**Рейтинг\**\s*:\s*\**\s*(\d+(?:[.,]\d+)?)', guide_part, re.IGNORECASE)
        if not existing:
            rating_line = f"**Рейтинг:** {personal_rating:.1f}"
            lines = guide_part.split("\n", 1)
            guide_part = f"{lines[0].strip()}\n{rating_line}\n\n{lines[1].lstrip()}" if len(lines) == 2 else f"{guide_part}\n{rating_line}"
        elif forced_score is not None and forced_score > 0.0:
            guide_part = re.sub(
                r'((?:^|\n)\s*\**Рейтинг\**\s*:\s*\**\s*)\d+(?:[.,]\d+)?',
                rf'\g<1>{personal_rating:.1f}',
                guide_part,
                count=1,
                flags=re.IGNORECASE,
            )

    if verdict_text and not re.search(r'(?:Вердикт|Verdict)\s*\**\s*:', guide_part, re.IGNORECASE):
        guide_part = f"{guide_part.rstrip()}\n- **Вердикт:** {verdict_text}"

    return guide_part.strip(), (audit_part if include_audit_in_comment else ""), personal_rating


def _resolve_model_runtime(
    model_name: str,
    loc_val: str = "",
    original_name: str = "",
    place_name: str = "",
    local_location: str = "",
    thinking_stage: str = "default",
) -> dict:
    selected_model = (model_name or getattr(config, "DEFAULT_GUIDE_MODEL", DEFAULT_GUIDE_MODEL)).strip()
    meta = _find_model_entry(selected_model)
    provider = meta["provider"] if meta else "google"
    key_attr = meta.get("key_attr", "") if meta else ""
    api_key = str(getattr(config, key_attr, "") or "").strip() if key_attr else ""

    catalog_effort = ((meta.get("thinking_effort") if meta else None) or "low")
    if provider == "deepseek":
        thinking_effort = _resolve_deepseek_thinking_effort(catalog_effort, stage=thinking_stage)
    elif provider == "openai":
        thinking_effort = _resolve_openai_thinking_effort(catalog_effort, stage=thinking_stage)
    else:
        thinking_effort = catalog_effort

    loc_parts = []
    if loc_val:
        for p in loc_val.split(","):
            cp = p.strip()
            if cp and cp.lower() not in [x.lower() for x in loc_parts]:
                loc_parts.append(cp)
    admin_parts = loc_parts[1:4] if len(loc_parts) > 1 else loc_parts
    clean_geo = " ".join(admin_parts)
    geo_for_search = local_location.strip() if local_location.strip() else clean_geo

    if original_name:
        search_q = f"{geo_for_search} {original_name}".strip()
        fallback_q = f"{place_name} {clean_geo}".strip()
    else:
        search_q = f"{place_name} {clean_geo}".strip()
        fallback_q = place_name.strip()

    return {
        "selected_model": selected_model,
        "provider": provider,
        "api_key": api_key,
        "api_model": (meta.get("api_model", selected_model) if meta else selected_model),
        "base_url": ((meta.get("base_url") if meta else None) or "[https://api.deepseek.com](https://api.deepseek.com)"),
        "thinking_effort": thinking_effort,
        "use_search": bool(meta.get("use_search", False)) if meta else False,
        "search_q": search_q,
        "fallback_q": fallback_q,
        "search_lang": get_primary_lang_by_location(loc_val),
    }


def _generate_utility_by_model(
    model_name: str,
    operation_name: str,
    prompt: str,
    system_instruction: str | None = None,
    temperature: float = 0.0,
    max_output_tokens: int | None = None,
    thinking_budget: int | None = None,
    response_mime_type: str | None = None,
) -> str:
    selected_model = (model_name or getattr(config, "UTILITY_MODEL", "gemini-3.5-flash-lite")).strip()
    meta = _find_model_entry(selected_model)
    provider = (meta.get("provider") if meta else None) or "google"
    log_cb = _make_log_cb(selected_model)

    if provider == "google":
        return ai_google.generate_utility_text(
            operation_name=operation_name,
            prompt=prompt,
            log_cb=log_cb,
            system_instruction=system_instruction,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            thinking_budget=thinking_budget,
            response_mime_type=response_mime_type,
            model_name=selected_model,
        )

    key_attr = (meta.get("key_attr") if meta else None) or (
        "OPENAI_API_KEY" if provider == "openai" else "DEEPSEEK_API_KEY"
    )
    api_key = str(getattr(config, key_attr, "") or "").strip()
    api_model = (meta.get("api_model") if meta else None) or selected_model
    sys_prompt = (system_instruction or "You are a concise, accurate assistant. Follow formatting instructions strictly.").strip()

    if provider == "openai":
        openai_base_url = (meta.get("base_url") if meta else None) or None
        text_resp, err = ai_openai.generate_guide(
            model_name=selected_model,
            system_prompt=sys_prompt,
            user_query=prompt,
            place_name=operation_name,
            api_key=api_key,
            log_cb=log_cb,
            base_url=openai_base_url,
            thinking_effort="none",
        )
        if not text_resp:
            raise RuntimeError(err or f"Пустой ответ от {selected_model}")
        return text_resp.strip()

    base_url = (meta.get("base_url") if meta else None) or "[https://api.deepseek.com](https://api.deepseek.com)"
    with _DEEPSEEK_CONCURRENCY_SEM:
        text_resp, err = ai_deepseek.generate_guide(
            model_name=api_model,
            system_prompt=sys_prompt,
            user_query=prompt,
            place_name=operation_name,
            api_key=api_key,
            log_cb=log_cb,
            base_url=base_url,
            thinking_effort="none",
            use_search=False,
        )
    if not text_resp:
        raise RuntimeError(err or f"Пустой ответ от {selected_model}")
    return text_resp.strip()


def _extract_visual_observations(
    place_name: str,
    photo_urls: list[str] | None,
    model_name: str | None = None,
    photo_count: int | None = None,
    status_cb=None,
) -> str:
    urls = [str(u).strip() for u in (photo_urls or []) if str(u).strip()]
    if not urls:
        return ""

    runtime_cfg = _get_runtime_settings()
    effective_model = (
        (model_name or "").strip()
        or str(runtime_cfg.get("visual_obs_model") or "").strip()
        or str(getattr(config, "VISUAL_OBS_MODEL", "") or "").strip()
    )
    if not effective_model:
        logger.warning(f"⚠️ [Visual-Obs: {place_name}] Модель фото-дескриптора не задана, шаг пропущен.")
        return ""

    meta = _find_model_entry(effective_model) or {}
    provider = (meta.get("provider") or ("google" if effective_model.lower().startswith("gemini") else "openai")).strip().lower()
    api_model = (meta.get("api_model") or effective_model).strip()
    base_url = (meta.get("base_url") or "").strip() or None
    key_attr = (meta.get("key_attr") or ("GEMINI_API_KEY" if provider == "google" else "OPENAI_API_KEY")).strip()
    api_key = str(getattr(config, key_attr, "") or "").strip() if key_attr else ""

    raw_limit = photo_count if photo_count is not None else runtime_cfg.get("visual_obs_photo_count", getattr(config, "VISUAL_OBS_PHOTO_COUNT", 3))
    limit = max(1, min(6, int(raw_limit)))

    raw_max_side = runtime_cfg.get("visual_obs_max_side", getattr(config, "VISUAL_OBS_MAX_SIDE", None))
    raw_quality = runtime_cfg.get("visual_obs_jpeg_quality", getattr(config, "VISUAL_OBS_JPEG_QUALITY", None))
    vision_max_side = int(raw_max_side) if raw_max_side is not None and str(raw_max_side).strip() != "" else None
    vision_jpeg_quality = int(raw_quality) if raw_quality is not None and str(raw_quality).strip() != "" else None

    if status_cb:
        resize_info = f", {vision_max_side}px" if vision_max_side is not None else ""
        q_info = f"/q{vision_jpeg_quality}" if vision_jpeg_quality is not None else ""
        status_cb(f"Фото-дескриптор ({effective_model}, до {limit} фото{resize_info}{q_info})...")

    images_bytes = download_photo_bytes(
        urls,
        limit=limit,
        vision_max_side=vision_max_side,
        vision_jpeg_quality=vision_jpeg_quality,
    )
    if not images_bytes:
        logger.info(f"📷 [Visual-Obs: {place_name}] Не удалось скачать фото для дескриптора.")
        return ""

    raw_obs = ""
    err_text = ""
    log_cb = _make_log_cb(effective_model)

    try:
        if provider == "google":
            raw_obs = ai_google.generate_visual_observations(
                images_bytes=images_bytes,
                prompt=VISUAL_OBS_PROMPT,
                place_name=place_name,
                log_cb=log_cb,
                model_name=api_model,
            )
        elif provider == "deepseek":
            with _DEEPSEEK_CONCURRENCY_SEM:
                raw_obs = ai_deepseek.generate_visual_observations(
                    images_bytes=images_bytes,
                    prompt=VISUAL_OBS_PROMPT,
                    place_name=place_name,
                    log_cb=log_cb,
                    model_name=api_model,
                    api_key=api_key,
                    base_url=base_url or "[https://api.deepseek.com](https://api.deepseek.com)",
                )
        else:
            raw_obs = ai_openai.generate_visual_observations(
                images_bytes=images_bytes,
                prompt=VISUAL_OBS_PROMPT,
                place_name=place_name,
                log_cb=log_cb,
                model_name=api_model,
                api_key=api_key,
                base_url=base_url,
            )
    except Exception as e:
        err_text = str(e)
        logger.warning(f"⚠️ [Visual-Obs: {place_name}] Ошибка вызова {effective_model} ({provider}): {e}")

    cleaned = (raw_obs or "").strip()
    dump_enabled = bool(runtime_cfg.get("visual_obs_dump_to_file", getattr(config, "VISUAL_OBS_DUMP_TO_FILE", False)))
    if dump_enabled:
        try:
            logs_dir = Path(__file__).resolve().parent / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            dump_path = logs_dir / "visual_obs_dump.log"
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            total_kb = sum(len(b) for b, _ in images_bytes) / 1024.0
            with open(dump_path, "w", encoding="utf-8") as f:
                f.write("=" * 80 + "\n")
                f.write(f"TIME: {ts} | PLACE: {place_name}\n")
                f.write(
                    f"MODEL: {effective_model} (api={api_model}, provider={provider}, base_url={base_url or '-'}) | "
                    f"PHOTOS_SENT: {len(images_bytes)}/{limit} | PAYLOAD: {total_kb:.1f} KB "
                    f"(max_side={vision_max_side if vision_max_side is not None else 'orig'}, "
                    f"q={vision_jpeg_quality if vision_jpeg_quality is not None else 'orig'})\n"
                )
                f.write("URLS:\n")
                for i, u in enumerate(urls[:limit], 1):
                    f.write(f"  [{i}] {u}\n")
                f.write("\n--- RESULT ---\n")
                if err_text:
                    f.write(f"ERROR: {err_text}\n")
                else:
                    f.write((cleaned or "(пустой ответ)") + "\n")
        except Exception as dump_err:
            logger.warning(f"⚠️ Не удалось записать logs/visual_obs_dump.log: {dump_err}")

    if err_text or not cleaned or "no reliable visual data" in cleaned.lower():
        logger.info(f"📷 [Visual-Obs: {place_name}] Нет надёжных визуальных данных, блок пропущен.")
        return ""

    if not cleaned.startswith("[VISUAL OBSERVATIONS]"):
        cleaned = f"[VISUAL OBSERVATIONS]\n{cleaned}"
    return cleaned


def fetch_place_search_context(
    place_name: str,
    region: str = "",
    original_name: str = "",
    address: str = "",
    model_name: str | None = None,
    local_location: str = "",
    snippets_only: bool = False,
) -> str:
    requested = (model_name or "").strip()
    if requested.lower() == "none":
        return ""

    runtime = _resolve_model_runtime(
        model_name=requested or getattr(config, "DEFAULT_GUIDE_MODEL", DEFAULT_GUIDE_MODEL),
        loc_val=(address or region),
        original_name=original_name,
        place_name=place_name,
        local_location=local_location,
    )

    if requested == "deepseek-search":
        api_key = str(getattr(config, "DEEPSEEK_API_KEY", "") or "").strip()
        if not api_key:
            return ""
        search_label = "deepseek-search"
    else:
        if runtime["provider"] != "deepseek" or not runtime["use_search"]:
            return ""
        api_key = runtime["api_key"]
        if not api_key or "api.deepseek.com" not in runtime["base_url"]:
            return ""
        search_label = runtime["selected_model"]

    q_main = (runtime["search_q"] or place_name).strip()
    q_fallback = (runtime["fallback_q"] or "").strip()
    search_lang = runtime["search_lang"]
    intent_prompt = ai_deepseek._build_search_intent(q_main, search_lang)

    mode_tag = "snippets" if snippets_only else "full"
    t0 = time.perf_counter()
    logger.info(
        f"🔎 [Search-Pre:{mode_tag} START: {place_name}] engine={search_label} | "
        f"primary={q_main!r} | fallback={q_fallback!r} | lang={search_lang}"
    )
    try:
        web_context, search_count = ai_deepseek._fetch_web_context(
            api_key=api_key,
            primary_query=q_main,
            fallback_query="" if snippets_only else q_fallback,
            user_prompt=intent_prompt,
            search_lang=search_lang,
            snippets_only=snippets_only,
        )
        elapsed = time.perf_counter() - t0
        context_str = (web_context or "").strip()
        log_usage_metrics(
            operation_name=f"Search-Pre:{mode_tag} ({search_label}): {place_name}",
            elapsed=elapsed,
            search_queries_count=search_count,
            model_id=search_label,
        )
        logger.info(
            f"✅ [Search-Pre:{mode_tag} DONE: {place_name}] {elapsed:.2f}s | "
            f"searches={search_count} | chars={len(context_str)}"
        )
        return context_str
    except Exception as e:
        elapsed = time.perf_counter() - t0
        logger.warning(f"⚠️ [Search-Pre:{mode_tag} FAILED: {place_name}] {elapsed:.2f}s | err={e}")
        return ""


def _invoke_model_call(
    runtime: dict,
    system_prompt: str,
    user_query: str,
    place_name: str,
    operation_label: str,
    use_search_override: bool | None = None,
) -> tuple[str | None, str | None]:
    provider = runtime["provider"]
    effective_search = runtime["use_search"] if use_search_override is None else bool(use_search_override)
    log_cb = _make_log_cb(runtime["selected_model"])

    if provider == "google":
        return ai_google.generate_guide(
            model_name=runtime["selected_model"],
            system_prompt=system_prompt,
            user_query=user_query,
            place_name=place_name,
            log_cb=log_cb,
        )
    if provider == "openai":
        meta = _find_model_entry(runtime["selected_model"])
        openai_base_url = (meta.get("base_url") if meta else None) or None
        return ai_openai.generate_guide(
            model_name=runtime["selected_model"],
            system_prompt=system_prompt,
            user_query=user_query,
            place_name=place_name,
            api_key=runtime["api_key"],
            log_cb=log_cb,
            base_url=openai_base_url,
            thinking_effort=runtime["thinking_effort"],
        )
    if provider == "deepseek":
        with _DEEPSEEK_CONCURRENCY_SEM:
            return ai_deepseek.generate_guide(
                model_name=runtime["api_model"],
                system_prompt=system_prompt,
                user_query=user_query,
                place_name=place_name,
                api_key=runtime["api_key"],
                log_cb=log_cb,
                base_url=runtime["base_url"],
                thinking_effort=runtime["thinking_effort"],
                use_search=effective_search,
                search_query=runtime["search_q"],
                fallback_search_query=runtime["fallback_q"],
                search_lang=runtime["search_lang"],
            )

    err = f"Неизвестный провайдер '{provider}'"
    logger.error(f"❌ [{operation_label}] {err}")
    return None, err


def _pick_prompt_file(preferred: Path | None, fallback: Path) -> Path:
    if preferred is not None and preferred.exists():
        return preferred
    if fallback != GUIDE_PROMPT_FILE and fallback.exists():
        return fallback
    return GUIDE_PROMPT_FILE


def evaluate_median_score(
    place_name: str,
    region: str = "",
    original_name: str = "",
    address: str = "",
    model_name: str | None = None,
    local_location: str = "",
    runs: int | None = None,
    score_prompt_file: Path | None = None,
    status_cb=None,
    search_context: str = "",
    item_id: int | None = None,
    disable_search: bool = False,
) -> tuple[float, str, list[float], str]:
    def report(msg):
        if status_cb:
            status_cb(msg)
        logger.info(f"  [AI-Score] {msg}")

    default_runs = getattr(config, "MEDIAN_SCORE_RUNS", 5)
    runs = max(1, min(int(runs if runs is not None else default_runs), 9))
    prompt_path = _pick_prompt_file(score_prompt_file, SCORE_PROMPT_FILE)
    if not prompt_path.exists():
        logger.error(f"❌ [Score-Median] Файл оценочного промпта не найден: {prompt_path}")
        return 0.0, "", [], ""

    score_system_prompt = prompt_path.read_text(encoding="utf-8").strip()
    loc_val = address if address else region
    runtime = _resolve_model_runtime(
        model_name=model_name or getattr(config, "DEFAULT_GUIDE_MODEL", DEFAULT_GUIDE_MODEL),
        loc_val=loc_val,
        original_name=original_name,
        place_name=place_name,
        local_location=local_location,
        thinking_stage="score",
    )

    has_pre_search = bool((search_context or "").strip())
    run_use_search = False if (has_pre_search or disable_search) else runtime["use_search"]
    search_clause = f"\n\n{SEARCH_CONTEXT_HEADER}\n{search_context.strip()}" if has_pre_search else ""

    loc_display = f"{loc_val} ({local_location})" if (local_location and loc_val) else (loc_val or local_location)
    loc_prefix = f'Location: "{loc_display}". ' if loc_display else ""
    orig_part = f' (original name: "{original_name}")' if original_name else ""
    base_query = (
        f'{loc_prefix}Target place: "{place_name}"{orig_part}. '
        f'SCORE-ONLY PASS: output ONLY the evaluation/AUDIT breakdown. '
        f'Do NOT write a travel guide article or prose sections.{search_clause}'
    )
    combined_system_prompt = f"{score_system_prompt}\n\n{base_query}"

    logger.info(
        f"📤 [Score-Median START: {place_name}] runs={runs} | model={runtime['selected_model']} | "
        f"effort={runtime['thinking_effort']} | pre_search={has_pre_search} ({len(search_context or '')} chars) | prompt={prompt_path.name}"
    )
    report(f"Оценка ({runs} прогона, {runtime['selected_model']}, effort={runtime['thinking_effort']})...")

    samples: list[dict] = []
    failed_runs: list[dict] = []

    def _one_run(run_idx: int) -> dict:
        txt, err = _invoke_model_call(
            runtime=runtime,
            system_prompt=combined_system_prompt,
            user_query=f"[Pass {run_idx}]",
            place_name=place_name,
            operation_label=f"Score-Run {run_idx}/{runs}: {place_name}",
            use_search_override=run_use_search,
        )
        if not txt:
            return {"run": run_idx, "ok": False, "error": err or "empty response", "raw": ""}
        score, audit = _normalize_and_compute_audit(txt)
        if score <= 0.0:
            logger.warning(f"⚠️ [Score-Run {run_idx}/{runs}: {place_name}] RAW={txt!r}")
            return {"run": run_idx, "ok": False, "error": "failed to parse valid A/B/C or SCORE", "raw": txt, "audit": audit}
        return {"run": run_idx, "ok": True, "score": score, "audit": audit, "raw": txt}

    def _record(run_idx: int, res: dict):
        if res.get("ok"):
            samples.append(res)
            logger.info(
                f"  🔹 [Score-Run {res['run']}/{runs}: {place_name}] SCORE={res['score']:.1f} | "
                f"out_chars={len(res['raw'])} | audit_chars={len(res['audit'])}"
            )
        else:
            failed_runs.append(res)
            logger.warning(f"  ⚠️ [Score-Run {run_idx}/{runs}: {place_name}] Ошибка: {res.get('error')}")

    try:
        _record(1, _one_run(1))
    except Exception as exc:
        logger.exception(f"❌ [Score-Run 1/{runs}: {place_name}] Исключение: {exc}")
        failed_runs.append({"run": 1, "error": str(exc)})

    if runs > 1:
        time.sleep(getattr(config, "SCORE_RUN_PAUSE_SEC", 1.5))
        max_workers = min(runs - 1, getattr(config, "SCORE_MAX_WORKERS", 4))
        batch_timeout = float(getattr(config, "LLM_REQUEST_TIMEOUT_SEC", 90.0)) * 2.0
        pool = ThreadPoolExecutor(max_workers=max(1, max_workers))
        futures = {pool.submit(contextvars.copy_context().run, _one_run, i): i for i in range(2, runs + 1)}
        try:
            for fut in as_completed(futures, timeout=batch_timeout):
                run_idx = futures[fut]
                try:
                    _record(run_idx, fut.result())
                except Exception as exc:
                    logger.exception(f"❌ [Score-Run {run_idx}/{runs}: {place_name}] Исключение: {exc}")
                    failed_runs.append({"run": run_idx, "error": str(exc)})
        except BaseException as exc:
            if "TimeoutError" in type(exc).__name__:
                for fut, run_idx in futures.items():
                    if not fut.done():
                        fut.cancel()
                        logger.warning(f"⏱️ [Score-Run {run_idx}/{runs}: {place_name}] Таймаут ожидания ({batch_timeout:.0f}s), прогон пропущен")
                        failed_runs.append({"run": run_idx, "error": f"timeout ({batch_timeout:.0f}s)"})
            else:
                raise
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    samples.sort(key=lambda x: x["run"])
    failed_runs.sort(key=lambda x: x["run"])
    scores = [s["score"] for s in samples]

    if not scores:
        err_lines = [
            f"Place: {place_name}" + (f" ({original_name})" if original_name else ""),
            f"Score Model: {runtime['selected_model']}",
            f"Status: FAILED (0/{runs} valid)",
            "",
        ]
        for f_item in failed_runs:
            err_lines.append(f"=== Pass {f_item['run']}/{runs} (ERROR: {f_item.get('error')}) ===")
            if f_item.get("raw"):
                err_lines.append(str(f_item["raw"]).strip())
            err_lines.append("")
        err_log_text = "\n".join(err_lines).strip()
        logger.error(f"❌ [Score-Median FAILED: {place_name}] 0/{runs} валидных прогонов.")
        return 0.0, "", [], err_log_text

    med_score = round(float(statistics.median(scores)), 1)
    closest = min(samples, key=lambda item: (abs(item["score"] - med_score), item["run"]))

    summary_lines = [
        f"Place: {place_name}" + (f" ({original_name})" if original_name else ""),
        f"Score Model: {runtime['selected_model']} (effort={runtime['thinking_effort']})",
        f"Scores: {scores}",
        f"Median: {med_score:.1f}",
        f"Closest run: #{closest['run']} (SCORE={closest['score']:.1f})",
        "",
    ]
    for item in sorted(samples + failed_runs, key=lambda x: x["run"]):
        if item.get("ok"):
            mark = " <-- SELECTED FOR GUIDE" if item["run"] == closest["run"] else ""
            summary_lines.append(f"=== Pass {item['run']}/{runs} (SCORE={item['score']:.1f}){mark} ===")
            summary_lines.append((item.get("audit") or item["raw"]).strip())
        else:
            summary_lines.append(f"=== Pass {item['run']}/{runs} (FAILED: {item.get('error')}) ===")
            if item.get("raw"):
                summary_lines.append(str(item["raw"]).strip())
        summary_lines.append("")

    summary_text = "\n".join(summary_lines).strip()

    logger.info(
        f"📊 [Score-Median DONE: {place_name}] valid={len(scores)}/{runs} | "
        f"scores={scores} | median={med_score:.1f} | closest_run=#{closest['run']} (score={closest['score']:.1f})"
    )
    return med_score, closest["audit"], scores, summary_text


def _normalize_median_runs(median_runs) -> int:
    default_runs = int(getattr(config, "MEDIAN_SCORE_RUNS", 5) or 5)
    if median_runs is None:
        return max(1, min(9, default_runs))
    raw = str(median_runs).strip().lower()
    if not raw or raw == "auto":
        return max(1, min(9, default_runs))
    try:
        return max(1, min(9, int(raw)))
    except ValueError:
        return max(1, min(9, default_runs))


def rate_attraction(
    place_name: str,
    region: str = "",
    original_name: str = "",
    full_description: bool = False,
    address: str = "",
    status_cb=None,
    model_name: str | None = None,
    local_location: str = "",
    median_runs: int | None = None,
    score_prompt_file: Path | None = None,
    guide_prompt_file: Path | None = None,
    search_context: str | None = None,
    item_id: int | None = None,
    search_model_name: str | None = None,
    score_model_name: str | None = None,
    guide_model_name: str | None = None,
    photo_urls: list[str] | None = None,
    visual_obs_enabled: bool | None = None,
    visual_obs_model: str | None = None,
) -> dict:
    def report(msg):
        if status_cb:
            status_cb(msg)
        logger.info(f"  [AI-Guide] {msg}")

    usage_acc = _UsageAccumulator()
    ctx_token = _CURRENT_USAGE_ACC.set(usage_acc)
    t_start = time.perf_counter()

    try:
        runtime_cfg = _get_runtime_settings()
        effective_runs = _normalize_median_runs(median_runs)
        loc_val = address if address else region

        fallback_model = (model_name or getattr(config, "DEFAULT_GUIDE_MODEL", DEFAULT_GUIDE_MODEL)).strip()
        effective_guide_model = (guide_model_name or fallback_model).strip()
        effective_score_model = (score_model_name or fallback_model).strip()
        effective_search_model = (search_model_name or "").strip()

        score_runtime = _resolve_model_runtime(
            model_name=effective_score_model,
            loc_val=loc_val,
            original_name=original_name,
            place_name=place_name,
            local_location=local_location,
            thinking_stage="score",
        )
        guide_runtime = _resolve_model_runtime(
            model_name=effective_guide_model,
            loc_val=loc_val,
            original_name=original_name,
            place_name=place_name,
            local_location=local_location,
            thinking_stage="guide",
        )

        effective_search_context = (search_context or "").strip() if search_context is not None else ""
        explicit_no_search = effective_search_model.lower() == "none"

        if search_context is None and not explicit_no_search:
            if effective_search_model:
                report(f"Этап 1/3: веб-поиск ({effective_search_model})...")
                effective_search_context = fetch_place_search_context(
                    place_name=place_name,
                    region=region,
                    original_name=original_name,
                    address=address,
                    model_name=effective_search_model,
                    local_location=local_location,
                )
            elif guide_runtime["provider"] == "deepseek" and guide_runtime["use_search"]:
                report("Этап 1/3: веб-поиск (1 запрос)...")
                effective_search_context = fetch_place_search_context(
                    place_name=place_name,
                    region=region,
                    original_name=original_name,
                    address=address,
                    model_name=guide_runtime["selected_model"],
                    local_location=local_location,
                )

        obs_enabled = (
            bool(runtime_cfg.get("visual_obs_enabled", getattr(config, "VISUAL_OBS_ENABLED", False)))
            if visual_obs_enabled is None
            else bool(visual_obs_enabled)
        )
        obs_model = (
            (visual_obs_model or "").strip()
            or str(runtime_cfg.get("visual_obs_model") or "").strip()
            or str(getattr(config, "VISUAL_OBS_MODEL", "") or "").strip()
        )
        raw_obs_count = runtime_cfg.get("visual_obs_photo_count", getattr(config, "VISUAL_OBS_PHOTO_COUNT", None))
        obs_count = int(raw_obs_count) if raw_obs_count is not None and str(raw_obs_count).strip() != "" else None

        if obs_enabled and photo_urls:
            obs_block = _extract_visual_observations(
                place_name=place_name,
                photo_urls=photo_urls,
                model_name=obs_model,
                photo_count=obs_count,
                status_cb=status_cb,
            )
            if obs_block:
                effective_search_context = (
                    f"{effective_search_context}\n\n{obs_block}".strip()
                    if effective_search_context
                    else obs_block
                )

        has_pre_search = bool(effective_search_context)
        disable_downstream_search = bool(explicit_no_search or has_pre_search or bool(effective_search_model))
        gen_use_search = False if disable_downstream_search else guide_runtime["use_search"]

        loc_display = f"{loc_val} ({local_location})" if (local_location and loc_val) else (loc_val or local_location)
        loc_prefix = f'Location: "{loc_display}". ' if loc_display else ""
        orig_part = f' (original name: "{original_name}")' if original_name else ""

        report(f"Этап 2/3: оценка медианы ({effective_runs} прогона, {effective_score_model}, effort={score_runtime['thinking_effort']})...")
        med_score, selected_audit, median_scores, score_log_text = evaluate_median_score(
            place_name=place_name,
            region=region,
            original_name=original_name,
            address=address,
            model_name=effective_score_model,
            local_location=local_location,
            runs=effective_runs,
            score_prompt_file=score_prompt_file,
            status_cb=status_cb,
            search_context=effective_search_context,
            item_id=item_id,
            disable_search=disable_downstream_search,
        )

        pipeline_header = (
            f"Pipeline: search={effective_search_model or ('auto' if has_pre_search else 'none')} "
            f"| visual_obs={obs_model if obs_enabled else 'off'} "
            f"| score={effective_score_model} (runs={effective_runs}, effort={score_runtime['thinking_effort']}) "
            f"| guide={guide_runtime['selected_model']} (effort={guide_runtime['thinking_effort']})"
        )

        def _finalize_score_log(base_log: str) -> str:
            header = f"{pipeline_header}\n{usage_acc.format_summary()}"
            return f"{header}\n{base_log}" if base_log else header

        if med_score <= 0.0:
            err_msg = f"Не удалось получить медианный балл для '{place_name}' ({median_scores})"
            logger.error(err_msg)
            logger.info(f"🧾 [AI-Guide TOKENS TOTAL: {place_name}] {time.perf_counter() - t_start:.2f}s | {usage_acc.format_summary()}")
            return {
                "personal_rating": 0.0,
                "comment": err_msg,
                "score_log": _finalize_score_log(score_log_text),
                "cost_usd": round(usage_acc.cost_usd, 6),
            }

        active_guide_prompt = _pick_prompt_file(guide_prompt_file, GUIDE_ONLY_PROMPT_FILE)
        if not active_guide_prompt.exists():
            err_msg = f"Ошибка: файл гайда {active_guide_prompt.name} не найден"
            logger.error(err_msg)
            return {
                "personal_rating": med_score,
                "comment": err_msg,
                "score_log": _finalize_score_log(score_log_text),
                "cost_usd": round(usage_acc.cost_usd, 6),
            }

        skill_instruction = active_guide_prompt.read_text(encoding="utf-8").strip()
        compact_audit = _compact_audit_for_guide(selected_audit)
        audit_clause = f"\n\nEvaluation drivers:\n{compact_audit}" if compact_audit else ""
        search_clause = f"\n\n{SEARCH_CONTEXT_HEADER}\n{effective_search_context}" if has_pre_search else ""
        user_query = (
            f'{loc_prefix}Target place: "{place_name}"{orig_part}.\n'
            f'GUIDE-ONLY PASS for FIXED_SCORE={med_score:.1f}.\n'
            f'Write ONLY the travel guide aligned with FIXED_SCORE={med_score:.1f}; '
            f'do NOT recalculate the score or output an ===AUDIT=== block.{audit_clause}{search_clause}'
        )

        report(f"Этап 3/3: генерация описания ({guide_runtime['selected_model']}, effort={guide_runtime['thinking_effort']})...")

        text_resp, last_err = _invoke_model_call(
            runtime=guide_runtime,
            system_prompt=skill_instruction,
            user_query=user_query,
            place_name=place_name,
            operation_label=f"Guide-Gen: {place_name}",
            use_search_override=gen_use_search,
        )
        if not text_resp:
            logger.error(f"Ошибка генерации для '{place_name}': {last_err}")
            logger.info(f"🧾 [AI-Guide TOKENS TOTAL: {place_name}] {time.perf_counter() - t_start:.2f}s | {usage_acc.format_summary()}")
            return {
                "personal_rating": med_score,
                "comment": f"Ошибка AI: {last_err}",
                "score_log": _finalize_score_log(score_log_text),
                "cost_usd": round(usage_acc.cost_usd, 6),
            }

        clean_guide, _, personal_rating = _parse_and_assemble_guide(
            text_resp,
            place_name=place_name,
            forced_score=med_score,
            include_audit_in_comment=False,
        )

        guide_max_chars = int(getattr(config, "GUIDE_MAX_CHARS", 3990))
        utility_model = (
            _get_runtime_settings().get("utility_model")
            or getattr(config, "UTILITY_MODEL", "gemini-3.5-flash-lite")
        )
        if full_description and len(clean_guide) > guide_max_chars and (personal_rating == 0.0 or personal_rating >= 5.0):
            stalled_once = False
            for attempt in range(1, 4):
                if len(clean_guide) <= guide_max_chars:
                    break
                cur_len = len(clean_guide)
                target_chars = max(3200, guide_max_chars - 150 * attempt)
                cut_pct = min(40, max(8, round((1.0 - target_chars / cur_len) * 100)))
                report(
                    f"Текст превысил лимит ({cur_len} > {guide_max_chars} зн.). "
                    f"Сжатие #{attempt} ({utility_model}) до ~{target_chars} зн. (-{cut_pct}%)..."
                )

                if attempt == 1:
                    strategy = (
                        f"Shorten the text by about {cut_pct}% (aim for ~{target_chars} characters, "
                        f"strictly under {guide_max_chars}). Keep all sections, title, rating, key facts, "
                        f"and practical info, removing filler words, repetitive phrasing, and excess adjectives."
                    )
                else:
                    strategy = (
                        f"Previous text is STILL too long ({cur_len} chars). You MUST cut at least {cut_pct}% "
                        f"of the text so the result is strictly under {guide_max_chars} characters (aim for ~{target_chars}). "
                        f"Do NOT return the text unchanged. Actively tighten sentences, merge overlapping bullets, "
                        f"and drop secondary details while keeping the template structure, title, rating, and core facts."
                    )

                compress_prompt = f"""
Compress the following Russian travel guide about "{place_name}".
Current length: {cur_len} characters.
Hard limit: STRICTLY under {guide_max_chars} characters (target: ~{target_chars} characters).
{strategy}

CRITICAL: Output ONLY the final Markdown text. No preamble, commentary, or closing remarks. Start immediately with the site name.

Text:
{clean_guide}
"""
                try:
                    comp_text = _generate_utility_by_model(
                        model_name=utility_model,
                        operation_name=f"Сжатие текста #{attempt}: {place_name}",
                        prompt=compress_prompt,
                        temperature=0.2 if attempt == 1 else 0.4,
                        max_output_tokens=getattr(config, "COMPRESS_MAX_TOKENS", 1500),
                    )
                    comp_clean = (comp_text or "").strip()
                    if comp_clean and len(comp_clean) < cur_len:
                        clean_guide = comp_clean
                        stalled_once = False
                        logger.info(f"✂️ [Сжатие #{attempt}: {place_name}] {cur_len} -> {len(clean_guide)} зн.")
                    else:
                        new_len = len(comp_clean) if comp_clean else 0
                        logger.warning(
                            f"⚠️ [Сжатие #{attempt}: {place_name}] Нет сокращения ({cur_len} -> {new_len} зн.)."
                        )
                        if stalled_once or attempt >= 2:
                            break
                        stalled_once = True
                except Exception as e:
                    logger.error(f"Ошибка при сжатии текста (попытка {attempt}): {e}")
                    break

        elapsed = time.perf_counter() - t_start
        logger.info(
            f"🏁 [AI-Guide DONE: {place_name}] {elapsed:.2f}s | {pipeline_header} | "
            f"final_score={personal_rating:.1f} | len={len(clean_guide)} | "
            f"cost={_format_money(usage_acc.cost_usd, usage_acc.all_priced, usage_acc.any_offpeak)}"
        )
        logger.info(f"🧾 [AI-Guide TOKENS TOTAL: {place_name}] {elapsed:.2f}s | {usage_acc.format_summary()}")

        return {
            "personal_rating": personal_rating,
            "comment": clean_guide,
            "score_log": _finalize_score_log(score_log_text),
            "cost_usd": round(usage_acc.cost_usd, 6),
        }
    finally:
        _CURRENT_USAGE_ACC.reset(ctx_token)


def quick_audit_attraction(
    place_name: str,
    region: str = "",
    original_name: str = "",
    address: str = "",
    use_search_snippets: bool = False,
) -> dict:
    if not AUDIT_PROMPT_FILE.exists():
        return {"personal_rating": 0.0, "comment": f"Ошибка: файл промпта аудита {AUDIT_PROMPT_FILE.name} не найден"}

    audit_instruction = AUDIT_PROMPT_FILE.read_text(encoding="utf-8").strip()
    orig_part = f' (original name: "{original_name}")' if original_name else ""
    addr_part = f', address: "{address}"' if address else f', region: "{region}"'
    user_query = f'Target place: "{place_name}"{orig_part}{addr_part}. Provide quick screening audit.'

    if use_search_snippets:
        snippets = fetch_place_search_context(
            place_name=place_name,
            region=region,
            original_name=original_name,
            address=address,
            model_name="deepseek-search",
            snippets_only=True,
        )
        if snippets:
            user_query = f"{user_query}\n\n{SEARCH_CONTEXT_HEADER}\n{snippets}"

    utility_model = (
        _get_runtime_settings().get("utility_model")
        or getattr(config, "UTILITY_MODEL", "gemini-3.5-flash-lite")
    )

    try:
        text_resp = _generate_utility_by_model(
            model_name=utility_model,
            operation_name=f"Экспресс-аудит: {place_name}",
            prompt=user_query,
            system_instruction=audit_instruction,
            temperature=0.0,
            max_output_tokens=getattr(config, "AUDIT_MAX_TOKENS", 240),
        )
    except Exception as e:
        logger.error(f"Ошибка экспресс-аудита для '{place_name}': {e}")
        return {"personal_rating": 0.0, "comment": f"Ошибка AI: {e}"}

    personal_rating = 0.0
    m_pr = re.search(r'(?:оценка|личный\s+рейтинг|personal\s+rating)[:\s*]*(\d+(?:[.,]\d+)?)', text_resp, re.IGNORECASE)
    if m_pr:
        val = float(m_pr.group(1).replace(",", "."))
        if val >= 1.0:
            personal_rating = round(min(10.0, val), 1)

    return {"personal_rating": personal_rating, "comment": text_resp}


def verify_place_match(place_name: str, original_name: str, geo_context: str, card_title: str) -> tuple[bool, str]:
    names_str = f'"{place_name}"'
    if original_name and original_name != place_name:
        names_str += f' (orig. "{original_name}")'
    clean_geo = [r.strip() for r in geo_context.split(";") if r.strip()][-1] if geo_context else "not specified"

    prompt = f"""Validate if Maps card matches target attraction.
Target: {names_str}, Area: "{clean_geo}".
Card: "{card_title}".

Rules:
- Accept official entrances, visitor centers, scenic parks.
- Reject unrelated hotels, restaurants, shops, or completely wrong places. Do NOT reject because of street name or house number differences if the place is the same or near.

JSON only:
{{"is_match": true/false, "reason": "under 6 words in English"}}"""

    utility_model = (
        _get_runtime_settings().get("utility_model")
        or getattr(config, "UTILITY_MODEL", "gemini-3.5-flash-lite")
    )
    for attempt in range(1, 3):
        try:
            raw_reply = _generate_utility_by_model(
                model_name=utility_model,
                operation_name=f"Валидация карточки: {place_name}",
                prompt=prompt,
                temperature=0.0,
                max_output_tokens=40,
                response_mime_type="application/json",
            )
            data = _safe_parse_json(raw_reply) if raw_reply else {}
            is_matched = bool(data.get("is_match", False))
            reason = data.get("reason", "OK" if is_matched else "Rejected by AI")
            logger.info(f"🔎 [AI-Validation: {place_name}] Результат: match={is_matched} | Причина: '{reason}'")
            return is_matched, reason
        except Exception as e:
            if attempt == 1:
                time.sleep(1)
                continue
            return False, f"Ошибка валидации: {e}"
    return False, "Превышен лимит попыток"


def rate_attractions_batch(places: list[dict]) -> list[dict]:
    if not places:
        return []

    lines = []
    for idx, p in enumerate(places, 1):
        name = p.get("name", "")
        orig = p.get("original_name", "")
        addr = p.get("address", "") or p.get("search_region", "")
        orig_str = f" ({orig})" if orig and orig != name else ""
        addr_str = f" [{addr}]" if addr else ""
        lines.append(f"{idx}. {name}{orig_str}{addr_str}")

    blitz_system_instruction = (
        "Strict road-trip auditor. Rate 1-10 based on universal tourism significance, with interests in history and grand views: "
        "(9-10: world masterpiece, 8-8.9: major national landmark worth a dedicated journey, "
        "6-7.9: solid stop or day trip, 4-5.9: minor local spot, <4: skip).\n\n"
        "Output ONLY lines in format: ID|RATING|SHORT_REASON_UNDER_10_WORDS"
    )

    utility_model = (
        _get_runtime_settings().get("utility_model")
        or getattr(config, "UTILITY_MODEL", "gemini-3.5-flash-lite")
    )
    try:
        raw_text = _generate_utility_by_model(
            model_name=utility_model,
            operation_name="Блиц-оценка пачки",
            prompt="\n".join(lines),
            system_instruction=blitz_system_instruction,
            temperature=0.0,
            max_output_tokens=getattr(config, "BLITZ_MAX_TOKENS", 450),
        )
        results_by_id = {}
        for line in raw_text.splitlines():
            parts = [x.strip() for x in line.split("|", 2)]
            if len(parts) >= 2 and parts[0].isdigit():
                try:
                    raw_val = float(parts[1].replace(",", "."))
                    clamped_val = round(min(10.0, raw_val), 1) if raw_val >= 1.0 else 0.0
                    results_by_id[int(parts[0])] = (clamped_val, parts[2] if len(parts) > 2 else "")
                except ValueError:
                    continue

        return [
            {
                "name": p.get("name", ""),
                "rating": results_by_id.get(idx, (0.0, ""))[0],
                "reason": results_by_id.get(idx, (0.0, ""))[1],
            }
            for idx, p in enumerate(places, 1)
        ]
    except Exception as e:
        logger.error(f"Ошибка пакетной блиц-оценки: {e}")
        return []


_get_catalog(force=True)