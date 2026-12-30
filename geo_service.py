import json
import math
import re
import threading
import time
import urllib.parse
import urllib.request
import config

try:
    from babel import Locale, core as babel_core
except ImportError:
    Locale = None
    babel_core = None

try:
    import reverse_geocoder as rg
except ImportError:
    rg = None

_GEO_CACHE = {}
_LOCAL_GEO_CACHE = {}
_LAST_NOMINATIM_TIME = 0.0
_NOMINATIM_LOCK = threading.Lock()


def _wait_nominatim_slot():
    """Потокобезопасно выдерживает минимальную паузу между запросами к Nominatim."""
    global _LAST_NOMINATIM_TIME
    rate_limit_sec = float(getattr(config, "NOMINATIM_RATE_LIMIT_SEC", 1.0))
    with _NOMINATIM_LOCK:
        now = time.time()
        elapsed = now - _LAST_NOMINATIM_TIME
        if elapsed < rate_limit_sec:
            time.sleep(rate_limit_sec - elapsed)
        _LAST_NOMINATIM_TIME = time.time()


def _transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _is_mainland_china(lat: float, lon: float) -> bool:
    if not (72.004 <= lon <= 137.8347 and 0.8293 <= lat <= 55.8271):
        return False
    if rg is not None:
        try:
            res = rg.search((lat, lon), mode=1)
            if res and res[0].get("cc") != "CN":
                return False
        except Exception:
            pass
    return True


def _transform_lon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def gcj02_to_wgs84(lat: float, lon: float) -> tuple[float, float]:
    """Конвертирует китайские координаты GCJ-02 (Trip.com/Gaode) в WGS-84 (OSM/Google)."""
    if not lat or not lon or not _is_mainland_china(lat, lon):
        return lat, lon
    a = 6378245.0
    ee = 0.00669342162296594323
    dlat = _transform_lat(lon - 105.0, lat - 35.0)
    dlon = _transform_lon(lon - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1 - ee * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((a * (1 - ee)) / (magic * sqrtmagic) * math.pi)
    dlon = (dlon * 180.0) / (a / sqrtmagic * math.cos(radlat) * math.pi)
    return lat - dlat, lon - dlon


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Вычисляет расстояние между двумя гео-точками в километрах."""
    if not lat1 or not lon1 or not lat2 or not lon2:
        return 0.0
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return r * c


def strip_list_names(text: str) -> str:
    """Удаляет пользовательские названия списков и служебные теги из строки."""
    if not text:
        return ""
    stop_markers = [
        "хочу посетить", "want to go", "starred", "избранное",
        "китай -", "china -", "unesco", "список", "list",
    ]
    parts = re.split(r"[,;]+", text)
    cleaned = []
    for p in parts:
        p_clean = p.strip()
        if not p_clean:
            continue
        p_lower = p_clean.lower()
        if any(sm in p_lower for sm in stop_markers):
            continue
        cleaned.append(p_clean)
    return ", ".join(dict.fromkeys(cleaned))


def _clean_admin_suffix(text: str) -> str:
    """
    Универсально очищает служебные административные суффиксы на разных языках:
    City, Province, District, Prefecture, County, Region, Rayon, Marz, Oblast, Si, Gu, Gun.
    """
    if not text:
        return ""
    pattern = (
        r"\s*[-–—]?\s*(?:"
        r"province|autonomous region|state|prefecture|city district|city|"
        r"district|subdistrict|county|banner|borough|suburb|municipality|"
        r"marz|rayon|oblast|kray|okrug|voivodeship|canton|si|gu|gun"
        r")\s*$"
    )
    cleaned = re.sub(pattern, "", text.strip(), flags=re.IGNORECASE).strip()
    return cleaned or text.strip()


def _dominant_script(text: str) -> str:
    """Определяет доминирующую письменность строки без привязки к конкретной стране."""
    if not text:
        return ""
    counts = {
        "cjk": len(re.findall(r"[\u4e00-\u9fff]", text)),
        "cyrillic": len(re.findall(r"[\u0400-\u04ff]", text)),
        "latin": len(re.findall(r"[A-Za-z]", text)),
        "arabic": len(re.findall(r"[\u0600-\u06ff]", text)),
        "greek": len(re.findall(r"[\u0370-\u03ff]", text)),
        "armenian": len(re.findall(r"[\u0530-\u058f]", text)),
        "georgian": len(re.findall(r"[\u10a0-\u10ff]", text)),
        "tibetan": len(re.findall(r"[\u0f00-\u0fff]", text)),
    }
    best_script, best_cnt = max(counts.items(), key=lambda kv: kv[1])
    return best_script if best_cnt > 0 else ""


def _normalize_local_part(part: str, anchor_script: str) -> str:
    """
    Если элемент локального адреса содержит смешанную письменность и у нас уже есть
    основной скрипт (например, CJK/кириллица/латиница), отбрасывает чужие вставки
    внутри токена, но сохраняет сам элемент, если в нём остаётся осмысленный текст.
    """
    s = (part or "").strip()
    if not s:
        return ""
    if not anchor_script:
        return s

    part_script = _dominant_script(s)
    if part_script and part_script != anchor_script:
        if anchor_script == "cjk":
            kept = " ".join(re.findall(r"[\u4e00-\u9fff]+", s))
            return kept
        if anchor_script == "cyrillic":
            kept = " ".join(re.findall(r"[А-Яа-яЁё-]+", s))
            return kept
        if anchor_script == "latin":
            kept = " ".join(re.findall(r"[A-Za-z-]+", s))
            return kept
        return ""
    return s


def get_clean_admin_location(lat: float, lon: float, fallback_text: str = "", bypass_cache: bool = False) -> str:
    """
    Универсальный международный обратный геокодер на базе полигонов OpenStreetMap (Nominatim).
    Формирует иерархическую цепочку до 4 уровней: Страна, Регион, Округ/Префектура, Город/Уезд/Район.
    """
    clean_fallback = strip_list_names(fallback_text)

    if not lat or not lon or (abs(lat) < 0.001 and abs(lon) < 0.001):
        return clean_fallback or "Unknown"

    cache_key = (round(lat, 4), round(lon, 4))
    if not bypass_cache and cache_key in _GEO_CACHE:
        return _GEO_CACHE[cache_key]

    country = ""
    level_region = ""
    level_county = ""
    level_city = ""
    level_district = ""

    try:
        _wait_nominatim_slot()

        url = f"https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat={lat}&lon={lon}&zoom=14&accept-language=en"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "TravelPlannerKazan/2.5 (global_gis_automation_project)",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            addr = data.get("address", {})

            print(f"\n[OSM RAW] ({lat:.4f}, {lon:.4f}) -> {json.dumps(addr, ensure_ascii=False)}", flush=True)

            country = addr.get("country") or ""
            raw_reg = addr.get("state") or addr.get("province") or addr.get("canton") or addr.get("region") or ""
            raw_county_candidate = addr.get("state_district") or addr.get("prefecture") or addr.get("county") or ""
            if not raw_county_candidate and addr.get("region") and addr.get("region") != raw_reg:
                raw_county_candidate = addr.get("region")

            raw_city = addr.get("city") or addr.get("municipality") or addr.get("town") or ""
            raw_dist = (
                addr.get("city_district")
                or addr.get("district")
                or addr.get("borough")
                or addr.get("suburb")
                or addr.get("village")
                or ""
            )

            if raw_city and raw_city == raw_county_candidate:
                raw_county_candidate = ""

            level_region = _clean_admin_suffix(raw_reg)
            level_county = _clean_admin_suffix(raw_county_candidate)
            level_city = _clean_admin_suffix(raw_city)
            level_district = _clean_admin_suffix(raw_dist)

    except Exception as e:
        print(f"\n[OSM ERROR] Ошибка запроса ({lat}, {lon}): {e}", flush=True)

    if not country or (not level_region and not level_city and not level_county):
        if rg:
            try:
                results = rg.search((lat, lon), mode=1)
                if results:
                    rg_res = results[0]
                    if not country:
                        country = rg_res.get("cc", "")
                    if not level_region:
                        level_region = _clean_admin_suffix(rg_res.get("admin1", ""))
                    if not level_county and not level_city:
                        level_city = _clean_admin_suffix(rg_res.get("admin2", "") or rg_res.get("name", ""))
            except Exception:
                pass

        if not level_region and not level_city and clean_fallback:
            res_str = clean_fallback
            _GEO_CACHE[cache_key] = res_str
            return res_str

    parts = []
    if country:
        parts.append(country)

    for cand in (level_region, level_county, level_city, level_district):
        if not cand:
            continue
        cand_lower = cand.lower()
        already_present = any(
            cand_lower == p.lower() or (cand_lower in p.lower() and len(cand_lower) > 3)
            for p in parts
        )
        if not already_present:
            parts.append(cand)

    res_str = ", ".join(parts[:4])
    _GEO_CACHE[cache_key] = res_str
    print(f"[OSM RESULT] Сформирована цепочка -> {res_str}\n", flush=True)
    return res_str


def get_local_admin_location(lat: float, lon: float) -> str:
    """
    Возвращает макро-административную цепочку на локальном языке страны (без accept-language=en),
    очищая чужие скрипт-вставки внутри отдельных уровней, чтобы не сужать поисковую выдачу.
    """
    if not lat or not lon or (abs(lat) < 0.001 and abs(lon) < 0.001):
        return ""

    cache_key = (round(lat, 4), round(lon, 4))
    if cache_key in _LOCAL_GEO_CACHE:
        return _LOCAL_GEO_CACHE[cache_key]

    try:
        _wait_nominatim_slot()

        url = f"https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat={lat}&lon={lon}&zoom=14"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "TravelPlannerKazan/2.5 (global_gis_automation_project)",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            addr = data.get("address", {})

            raw_reg = addr.get("state") or addr.get("province") or addr.get("canton") or addr.get("region") or ""
            raw_county = addr.get("state_district") or addr.get("prefecture") or addr.get("county") or ""
            raw_city = addr.get("city") or addr.get("municipality") or addr.get("town") or ""

            anchor_script = _dominant_script(raw_reg) or _dominant_script(raw_city) or _dominant_script(raw_county)

            parts = []
            for cand in (raw_reg, raw_county, raw_city):
                c = _normalize_local_part(cand, anchor_script)
                if c and not any(c in existing or existing in c for existing in parts):
                    parts.append(c)

            if len(parts) < 2:
                raw_dist = (
                    addr.get("village")
                    or addr.get("city_district")
                    or addr.get("district")
                    or addr.get("suburb")
                    or ""
                )
                c = _normalize_local_part(raw_dist, anchor_script)
                if c and not any(c in existing or existing in c for existing in parts):
                    parts.append(c)

            res_str = " ".join(parts[:3])
            _LOCAL_GEO_CACHE[cache_key] = res_str
            return res_str
    except Exception as e:
        print(f"\n[OSM LOCAL ERROR] ({lat}, {lon}): {e}", flush=True)
        return ""


_COUNTRY_NAME_TO_CODE: dict[str, str] = {}
if Locale is not None:
    for _loc_lang in ("en", "ru"):
        _loc = Locale.parse(_loc_lang)
        for _code, _name in _loc.territories.items():
            if len(_code) == 2 and _code.isalpha():
                _COUNTRY_NAME_TO_CODE[_name.lower()] = _code.upper()
    _COUNTRY_NAME_TO_CODE.update({
        "рф": "RU",
        "кнр": "CN",
        "сша": "US",
        "usa": "US",
        "uk": "GB",
        "великобритания": "GB",
        "южная корея": "KR",
        "south korea": "KR",
    })


def get_primary_lang_by_location(location_str: str) -> str:
    """
    По строке вида 'Spain, Andalusia, Seville' или 'Китай, Ляонин'
    возвращает ISO-код основного официального языка страны ('es', 'zh', 'el', 'ru' и т.д.).
    """
    if not location_str or Locale is None or babel_core is None:
        return "en"

    parts = [p.strip().lower() for p in re.split(r"[,;]+", location_str) if p.strip()]
    if not parts:
        return "en"

    candidates = [parts[0], parts[-1]] + parts
    for part in candidates:
        cc = _COUNTRY_NAME_TO_CODE.get(part)
        if cc:
            langs = babel_core.get_global("territory_languages").get(cc, {})
            if langs:
                best_lang = max(
                    langs.items(),
                    key=lambda x: x[1].get("population_percent", 0),
                )[0]
                return best_lang.split("_")[0].lower()
    return "en"