import json
import math
import re
import time
import urllib.parse
import urllib.request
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


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Вычисляет расстояние между двумя гео-точками в километрах."""
    if not lat1 or not lon1 or not lat2 or not lon2:
        return 0.0
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2)
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return r * c


def strip_list_names(text: str) -> str:
    """Удаляет пользовательские названия списков и служебные теги из строки."""
    if not text:
        return ""
    stop_markers = [
        "хочу посетить", "want to go", "starred", "избранное",
        "китай -", "china -", "unesco", "список", "list"
    ]
    parts = re.split(r'[,;]+', text)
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
        r'\s*[-–—]?\s*(?:'
        r'province|autonomous region|state|prefecture|city district|city|'
        r'district|subdistrict|county|banner|borough|suburb|municipality|'
        r'marz|rayon|oblast|kray|okrug|voivodeship|canton|si|gu|gun'
        r')\s*$'
    )
    cleaned = re.sub(pattern, '', text.strip(), flags=re.IGNORECASE).strip()
    return cleaned or text.strip()


def get_clean_admin_location(lat: float, lon: float, fallback_text: str = "", bypass_cache: bool = False) -> str:
    """
    Универсальный международный обратный геокодер на базе полигонов OpenStreetMap (Nominatim).
    Формирует иерархическую цепочку до 4 уровней: Страна, Регион, Округ/Префектура, Город/Уезд/Район.
    """
    global _LAST_NOMINATIM_TIME

    clean_fallback = strip_list_names(fallback_text)

    if not lat or not lon or (abs(lat) < 0.001 and abs(lon) < 0.001):
        return clean_fallback or "Unknown"

    cache_key = (round(lat, 4), round(lon, 4))
    if not bypass_cache and cache_key in _GEO_CACHE:
        return _GEO_CACHE[cache_key]

    country = ""
    level_region = ""      # Уровень 1: Область, штат, провинция, марз
    level_county = ""      # Уровень 2: Городской округ, префектура, уезд, район области
    level_city = ""        # Уровень 3: Город, муниципалитет, уездный центр
    level_district = ""    # Уровень 4: Район внутри города, поселок, община

    # 1. Онлайн-запрос к Nominatim с международным охватом
    try:
        now = time.time()
        elapsed = now - _LAST_NOMINATIM_TIME
        if elapsed < 1.0:
            time.sleep(1.0 - elapsed)

        # zoom=14 идеально сбалансирован: охватывает и города, и уезды/районы
        url = f"https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat={lat}&lon={lon}&zoom=14&accept-language=en"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "TravelPlannerKazan/2.5 (global_gis_automation_project)",
                "Accept": "application/json"
            }
        )
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            _LAST_NOMINATIM_TIME = time.time()
            addr = data.get("address", {})

            print(f"\n[OSM RAW] ({lat:.4f}, {lon:.4f}) -> {json.dumps(addr, ensure_ascii=False)}", flush=True)

            country = addr.get("country") or ""

            # Уровень 1: Регион / Провинция
            raw_reg = addr.get("state") or addr.get("province") or addr.get("canton") or addr.get("region") or ""

            # Уровень 2: Префектура / Округ / Муниципальный округ
            # (Если region уже взят как state, не дублируем)
            raw_county_candidate = addr.get("state_district") or addr.get("prefecture") or addr.get("county") or ""
            if not raw_county_candidate and addr.get("region") and addr.get("region") != raw_reg:
                raw_county_candidate = addr.get("region")

            # Уровень 3: Город / Городское поселение
            raw_city = addr.get("city") or addr.get("municipality") or addr.get("town") or ""

            # Уровень 4: Внутригородской район / Уездный поселок / Деревня
            raw_dist = addr.get("city_district") or addr.get("district") or addr.get("borough") or addr.get("suburb") or addr.get("village") or ""

            # Если city и county_candidate совпали, распределяем по приоритету
            if raw_city and raw_city == raw_county_candidate:
                raw_county_candidate = ""

            level_region = _clean_admin_suffix(raw_reg)
            level_county = _clean_admin_suffix(raw_county_candidate)
            level_city = _clean_admin_suffix(raw_city)
            level_district = _clean_admin_suffix(raw_dist)

    except Exception as e:
        print(f"\n[OSM ERROR] Ошибка запроса ({lat}, {lon}): {e}", flush=True)
        _LAST_NOMINATIM_TIME = time.time()

    # 2. Оффлайн-фоллбэк через reverse_geocoder (если сеть недоступна)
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

    # 3. Универсальная иерархическая сборка цепочки без дублей и подстрок
    parts = []
    if country:
        parts.append(country)

    candidates = [level_region, level_county, level_city, level_district]
    for cand in candidates:
        if not cand:
            continue
        cand_lower = cand.lower()
        # Проверяем, чтобы элемент не дублировал уже добавленные и не являлся их частью
        already_present = any(cand_lower == p.lower() or (cand_lower in p.lower() and len(cand_lower) > 3) for p in parts)
        if not already_present:
            parts.append(cand)

    # Ограничиваем разумной глубиной (страна + до 3 уровней)
    res_str = ", ".join(parts[:4])
    _GEO_CACHE[cache_key] = res_str
    print(f"[OSM RESULT] Сформирована цепочка -> {res_str}\n", flush=True)
    return res_str


def get_local_admin_location(lat: float, lon: float) -> str:
    """
    Возвращает макро-административную цепочку на локальном языке страны (без accept-language=en):
    например, '辽宁省 铁岭市' или '東京都 台東区'.
    Исключает микрорайоны/уличные комитеты, чтобы не засорять веб-поиск административными справочниками.
    """
    global _LAST_NOMINATIM_TIME

    if not lat or not lon or (abs(lat) < 0.001 and abs(lon) < 0.001):
        return ""

    cache_key = (round(lat, 4), round(lon, 4))
    if cache_key in _LOCAL_GEO_CACHE:
        return _LOCAL_GEO_CACHE[cache_key]

    try:
        now = time.time()
        elapsed = now - _LAST_NOMINATIM_TIME
        if elapsed < 1.0:
            time.sleep(1.0 - elapsed)

        # Без accept-language=en Nominatim возвращает адрес на официальном локальном языке точки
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
            _LAST_NOMINATIM_TIME = time.time()
            addr = data.get("address", {})

            raw_reg = addr.get("state") or addr.get("province") or addr.get("canton") or addr.get("region") or ""
            raw_county = addr.get("state_district") or addr.get("prefecture") or addr.get("county") or ""
            raw_city = addr.get("city") or addr.get("municipality") or addr.get("town") or ""

            parts = []
            for cand in (raw_reg, raw_county, raw_city):
                c = cand.strip()
                if c and not any(c in existing or existing in c for existing in parts):
                    parts.append(c)

            # Микрорайон/деревню добавляем ТОЛЬКО если не нашлось ни округа, ни города (глухая местность)
            if len(parts) < 2:
                raw_dist = addr.get("village") or addr.get("city_district") or addr.get("district") or addr.get("suburb") or ""
                c = raw_dist.strip()
                if c and not any(c in existing or existing in c for existing in parts):
                    parts.append(c)

            res_str = " ".join(parts[:3])
            _LOCAL_GEO_CACHE[cache_key] = res_str
            return res_str
    except Exception as e:
        print(f"\n[OSM LOCAL ERROR] ({lat}, {lon}): {e}", flush=True)
        _LAST_NOMINATIM_TIME = time.time()
        return ""

_COUNTRY_NAME_TO_CODE: dict[str, str] = {}
if Locale is not None:
    for _loc_lang in ("en", "ru"):
        _loc = Locale.parse(_loc_lang)
        for _code, _name in _loc.territories.items():
            if len(_code) == 2 and _code.isalpha():
                _COUNTRY_NAME_TO_CODE[_name.lower()] = _code.upper()
    # Частые сокращения/варианты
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

    parts = [p.strip().lower() for p in re.split(r'[,;]+', location_str) if p.strip()]
    if not parts:
        return "en"

    # В get_clean_admin_location страна всегда первая, в ручном вводе может быть последней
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