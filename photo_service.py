from concurrent.futures import ThreadPoolExecutor
import io
import json
import logging
import math
from pathlib import Path
import re
import urllib.parse
import urllib.request

try:
    from PIL import Image
    _HAS_PIL = True
except ImportError:
    _HAS_PIL = False

from scrapers.trip_scraper import iter_trip_card_photos

try:
    from settings_service import get_http_proxy_url
except ImportError:
    get_http_proxy_url = None

logger = logging.getLogger("photo_service")

_USER_AGENT = "TravelGuideAutomator/1.0 (personal trip planner)"

_PHOTO_EXT_RE = re.compile(r"\.(?:jpe?g|png|webp)(?:$|\?)", re.IGNORECASE)
_NOISE_IMG_RE = re.compile(
    r"(?:icon|logo|avatar|flag|badge|sprite|placeholder|loading|qr|qrcode|app-store|google-play|payment|visa|mastercard|1x1|blank|map-pin|star|commons-logo|wiki-?logo|ambox|padlock|edit-clear|question_book|stub|disambig|red_pog|blue_pog|locator_map|location_map|relief_map|administrative_map)",
    re.IGNORECASE,
)

_TRIP_REAL_PHOTO_PATH_RE = re.compile(
    r"https?://[^/]*(?:tripcdn\.com|c-ctrip\.com)/images/(?:fd/tg/|[0-9a-z]{2}/)?[0-9a-z]{12,}",
    re.IGNORECASE,
)


def normalize_image_url(url: str) -> str:
    if not url:
        return ""
    u = url.strip()
    if u.startswith("//"):
        u = "https:" + u
    if not u.startswith("http"):
        return ""
    low = u.lower()
    if "tripcdn.com" in low or "c-ctrip.com" in low:
        u = re.sub(
            r"_(?:C|R|W|Z|D)_\d+_\d+(?:_[A-Z0-9_]+)?(?=\.(?:jpe?g|png|webp))",
            "",
            u,
            flags=re.IGNORECASE,
        )
        u = re.sub(r"\.(jpe?g|png|webp)_\d+x\d+\.(?:jpe?g|png|webp)$", r".\1", u, flags=re.IGNORECASE)
    return u


def _extract_url_dedup_key(url: str) -> str:
    clean = url.split("?")[0].strip().lower()
    if "tripcdn.com" in clean or "c-ctrip.com" in clean:
        filename = clean.rsplit("/", 1)[-1]
        stem = re.sub(r"_(?:c|r|w|z|d)_\d+.*$", "", filename)
        stem = re.sub(r"\.(?:jpe?g|png|webp).*$", "", stem)
        if len(stem) >= 8:
            return f"trip:{stem}"
    if "wikimedia.org" in clean:
        m = re.search(r"/thumb/[^/]+/[^/]+/([^/]+)/\d+px-", clean)
        if m:
            return f"wiki:{urllib.parse.unquote(m.group(1))}"
        return f"wiki:{urllib.parse.unquote(clean.rsplit('/', 1)[-1])}"
    return clean


def _hamming_distance(h1: int, h2: int) -> int:
    return (h1 ^ h2).bit_count()


def _probe_image_dhash(url: str) -> tuple[int | None, bool]:
    probe_url = url
    low = url.lower()
    is_wiki = "wikimedia.org" in low
    if is_wiki:
        probe_url = re.sub(r"/\d+px-([^/]+)$", r"/320px-\1", url)
    try:
        req = urllib.request.Request(
            probe_url,
            headers={"User-Agent": _USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            raw_bytes = resp.read(2_500_000)
        if not _HAS_PIL:
            return None, True
        with Image.open(io.BytesIO(raw_bytes)) as img:
            w, h = img.size
            if w <= 0 or h <= 0:
                return None, False
            aspect = w / h
            if aspect < 0.55 or aspect > 2.4:
                return None, False
            if is_wiki:
                if w < 300 or h < 190:
                    return None, False
            else:
                if w < 360 or h < 240:
                    return None, False
                if w == h and w <= 650:
                    return None, False
            gray = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            pixels = list(gray.getdata())
        bits = 0
        for row in range(8):
            row_start = row * 9
            for col in range(8):
                if pixels[row_start + col] > pixels[row_start + col + 1]:
                    bits |= 1 << (row * 8 + col)
        return bits, True
    except Exception:
        return None, False


def _is_valid_candidate_url(raw: str) -> str:
    u = normalize_image_url(raw)
    if not u:
        return ""
    low = u.lower()
    if ("tripcdn.com" in low or "c-ctrip.com" in low) and not _TRIP_REAL_PHOTO_PATH_RE.match(u):
        return ""
    if _NOISE_IMG_RE.search(low):
        return ""
    if not _PHOTO_EXT_RE.search(low) and "tripcdn.com" not in low and "c-ctrip.com" not in low and "wikimedia.org" not in low:
        return ""
    return u


def dedup_photo_urls(urls: list[str], limit: int = 20, check_visual: bool = True) -> list[str]:
    seen_keys: set[str] = set()
    url_filtered: list[str] = []

    for raw in urls:
        if isinstance(raw, str) and raw.strip().startswith("/static/"):
            clean_local = raw.strip()
            if clean_local not in url_filtered:
                url_filtered.append(clean_local)
            continue
        u = _is_valid_candidate_url(raw)
        if not u:
            continue
        key = _extract_url_dedup_key(u)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        url_filtered.append(u)

    if not check_visual or not _HAS_PIL or len(url_filtered) <= 1:
        return url_filtered[:limit]

    candidates = url_filtered[: max(limit * 2, 35)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        probes = list(pool.map(_probe_image_dhash, candidates))

    accepted_hashes: list[int] = []
    final_urls: list[str] = []

    for u, (h, is_valid) in zip(candidates, probes):
        if u.startswith("/static/"):
            final_urls.append(u)
            if len(final_urls) >= limit:
                break
            continue
        if not is_valid:
            continue
        if h is not None:
            if any(_hamming_distance(h, prev_h) <= 3 for prev_h in accepted_hashes):
                continue
            accepted_hashes.append(h)
        final_urls.append(u)
        if len(final_urls) >= limit:
            break

    return final_urls


def _http_get_json(url: str, timeout: float = 6.0, data: bytes | None = None) -> dict:
    headers = {"User-Agent": _USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _approx_dist_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _name_tokens(text: str) -> set[str]:
    clean = re.sub(r"[^\w\s]", " ", (text or "").lower())
    stop = {"the", "of", "and", "in", "at", "temple", "park", "museum", "scenic", "area", "mountain", "mount"}
    return {t for t in clean.split() if len(t) >= 2 and t not in stop}


def _find_wikidata_entity_from_osm(
    lat: float,
    lon: float,
    place_name: str = "",
    original_name: str = "",
    radius_m: int = 110,
) -> tuple[str, str]:
    if not lat or not lon or (lat == 0.0 and lon == 0.0):
        return "", ""

    query = (
        f"[out:json][timeout:6];"
        f"(nwr(around:{radius_m},{lat:.6f},{lon:.6f})[\"wikidata\"];"
        f"nwr(around:{radius_m},{lat:.6f},{lon:.6f})[\"wikipedia\"];);"
        f"out center tags 12;"
    )
    try:
        payload = urllib.parse.urlencode({"data": query}).encode("utf-8")
        data = _http_get_json("[https://overpass-api.de/api/interpreter](https://overpass-api.de/api/interpreter)", timeout=6.5, data=payload)
        elements = data.get("elements") or []
    except Exception:
        return "", ""

    if not elements:
        return "", ""

    target_tokens = _name_tokens(place_name) | _name_tokens(original_name)
    orig_clean = (original_name or "").strip().lower()

    best_score = -1e9
    best_qid = ""
    best_wiki = ""

    for el in elements:
        tags = el.get("tags") or {}
        qid = (tags.get("wikidata") or "").strip()
        wiki_tag = (tags.get("wikipedia") or "").strip()
        if not qid and not wiki_tag:
            continue

        el_lat = el.get("lat") or (el.get("center") or {}).get("lat")
        el_lon = el.get("lon") or (el.get("center") or {}).get("lon")
        dist = _approx_dist_meters(lat, lon, float(el_lat), float(el_lon)) if (el_lat and el_lon) else float(radius_m)

        cand_names = [
            tags.get("name", ""),
            tags.get("name:en", ""),
            tags.get("name:zh", ""),
            tags.get("name:ru", ""),
            tags.get("int_name", ""),
            tags.get("alt_name", ""),
        ]
        cand_joined = " ".join(cand_names).lower()
        cand_tokens = _name_tokens(cand_joined)

        score = -dist
        if orig_clean and len(orig_clean) >= 2 and orig_clean in cand_joined:
            score += 500.0
        if target_tokens and cand_tokens:
            overlap = len(target_tokens & cand_tokens)
            score += overlap * 120.0
        if qid:
            score += 20.0

        if score > best_score:
            best_score = score
            best_qid = qid
            best_wiki = wiki_tag

    return best_qid, best_wiki


def _resolve_wikidata_qid(
    lat: float = 0.0,
    lon: float = 0.0,
    place_name: str = "",
    original_name: str = "",
) -> tuple[str, str]:
    qid, osm_wiki_tag = _find_wikidata_entity_from_osm(lat, lon, place_name=place_name, original_name=original_name)
    if qid or osm_wiki_tag:
        return qid, osm_wiki_tag

    has_coords = bool(lat and lon and not (lat == 0.0 and lon == 0.0))
    orig_clean = (original_name or "").strip()
    place_clean = (place_name or "").strip()

    terms: list[tuple[str, str]] = []
    if len(orig_clean) >= 2:
        terms.append((orig_clean, "zh"))
        terms.append((orig_clean, "en"))
    elif len(place_clean) >= 3 and has_coords:
        terms.append((place_clean, "en"))

    for clean_term, lang in terms:
        try:
            search_data = _http_get_json(
                "[https://www.wikidata.org/w/api.php](https://www.wikidata.org/w/api.php)?" + urllib.parse.urlencode({
                    "action": "wbsearchentities",
                    "search": clean_term,
                    "language": lang,
                    "uselang": lang,
                    "format": "json",
                    "limit": 5,
                }),
                timeout=5.0,
            )
            hits = search_data.get("search") or []
            if not hits:
                continue

            hit_ids = [h["id"] for h in hits if h.get("id")]
            if not hit_ids:
                continue

            if not has_coords:
                for h in hits:
                    lbl = (h.get("label") or "").strip().lower()
                    aliases = [a.strip().lower() for a in (h.get("aliases") or [])]
                    if clean_term.lower() == lbl or clean_term.lower() in aliases:
                        return h["id"], ""
                continue

            ent_data = _http_get_json(
                "[https://www.wikidata.org/w/api.php](https://www.wikidata.org/w/api.php)?" + urllib.parse.urlencode({
                    "action": "wbgetentities",
                    "ids": "|".join(hit_ids),
                    "props": "claims",
                    "format": "json",
                }),
                timeout=5.0,
            )
            entities = ent_data.get("entities") or {}
            for cand_id in hit_ids:
                claims = (entities.get(cand_id) or {}).get("claims") or {}
                p625 = claims.get("P625") or []
                for st in p625:
                    val = ((st.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}
                    e_lat = val.get("latitude")
                    e_lon = val.get("longitude")
                    if e_lat is not None and e_lon is not None:
                        if _approx_dist_meters(lat, lon, float(e_lat), float(e_lon)) <= 2500.0:
                            return cand_id, ""
        except Exception:
            continue

    return "", ""


def _query_mediawiki_imageinfo(
    api_base: str,
    params_dict: dict,
    ref_lat: float = 0.0,
    ref_lon: float = 0.0,
    max_dist_m: float = 3000.0,
) -> list[str]:
    try:
        data = _http_get_json(f"{api_base}?{urllib.parse.urlencode(params_dict)}", timeout=6.0)
    except Exception:
        return []

    has_ref_coords = bool(ref_lat and ref_lon and not (ref_lat == 0.0 and ref_lon == 0.0))
    pages = (data.get("query") or {}).get("pages") or {}
    found: list[str] = []

    for page_obj in pages.values():
        if has_ref_coords:
            coords_list = page_obj.get("coordinates") or []
            if coords_list:
                c0 = coords_list[0]
                f_lat = c0.get("lat")
                f_lon = c0.get("lon")
                if f_lat is not None and f_lon is not None:
                    if _approx_dist_meters(ref_lat, ref_lon, float(f_lat), float(f_lon)) > max_dist_m:
                        continue

        infos = page_obj.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        mime = (info.get("mime") or "").lower()
        if mime not in ("image/jpeg", "image/png", "image/webp"):
            continue
        width = int(info.get("width") or 0)
        height = int(info.get("height") or 0)
        if width < 500 or height < 350:
            continue
        thumb = info.get("thumburl") or info.get("url") or ""
        if thumb:
            found.append(thumb)
    return found


def fetch_wikidata_entity_photos(
    lat: float = 0.0,
    lon: float = 0.0,
    place_name: str = "",
    original_name: str = "",
    limit: int = 20,
) -> list[str]:
    qid, osm_wiki_tag = _resolve_wikidata_qid(
        lat=lat,
        lon=lon,
        place_name=place_name,
        original_name=original_name,
    )
    if not qid and not osm_wiki_tag:
        return []

    commons_api = "[https://commons.wikimedia.org/w/api.php](https://commons.wikimedia.org/w/api.php)"
    collected: list[str] = []
    commons_category = ""
    wiki_articles: list[tuple[str, str]] = []

    if osm_wiki_tag and ":" in osm_wiki_tag:
        w_lang, w_title = osm_wiki_tag.split(":", 1)
        if w_lang.strip() and w_title.strip():
            wiki_articles.append((w_lang.strip(), w_title.strip()))

    if qid:
        try:
            ent_data = _http_get_json(
                "[https://www.wikidata.org/w/api.php](https://www.wikidata.org/w/api.php)?" + urllib.parse.urlencode({
                    "action": "wbgetentities",
                    "ids": qid,
                    "props": "claims|sitelinks",
                    "format": "json",
                }),
                timeout=6.0,
            )
            entity = (ent_data.get("entities") or {}).get(qid) or {}
            claims = entity.get("claims") or {}

            p18_files: list[str] = []
            for st in (claims.get("P18") or [])[:3]:
                fname = ((st.get("mainsnak") or {}).get("datavalue") or {}).get("value")
                if isinstance(fname, str) and fname.strip():
                    p18_files.append(f"File:{fname.strip()}")
            if p18_files:
                collected.extend(_query_mediawiki_imageinfo(commons_api, {
                    "action": "query",
                    "format": "json",
                    "titles": "|".join(p18_files),
                    "prop": "imageinfo",
                    "iiprop": "url|size|mime",
                    "iiurlwidth": 1024,
                }))

            for st in (claims.get("P373") or [])[:1]:
                cat_val = ((st.get("mainsnak") or {}).get("datavalue") or {}).get("value")
                if isinstance(cat_val, str) and cat_val.strip():
                    commons_category = cat_val.strip()
                    if not commons_category.lower().startswith("category:"):
                        commons_category = f"Category:{commons_category}"

            sitelinks = entity.get("sitelinks") or {}
            preferred_keys = ["zhwiki", "enwiki", "ruwiki", "uzwiki", "hywiki", "kawiki", "eswiki", "dewiki", "frwiki", "jawiki"]
            ordered_keys = [k for k in preferred_keys if k in sitelinks] + [
                k for k in sitelinks.keys() if k.endswith("wiki") and k not in preferred_keys and k != "commonswiki"
            ]
            for sk in ordered_keys[:4]:
                lang_code = sk[:-4].replace("_", "-")
                title = (sitelinks[sk] or {}).get("title") or ""
                if lang_code and title and (lang_code, title) not in wiki_articles:
                    wiki_articles.append((lang_code, title))
        except Exception:
            pass

    if commons_category and len(collected) < limit:
        collected.extend(_query_mediawiki_imageinfo(commons_api, {
            "action": "query",
            "format": "json",
            "generator": "categorymembers",
            "gcmtitle": commons_category,
            "gcmtype": "file",
            "gcmlimit": max(1, min(int(limit) * 2, 30)),
            "prop": "imageinfo",
            "iiprop": "url|size|mime",
            "iiurlwidth": 1024,
        }))

    for lang_code, title in wiki_articles:
        if len(collected) >= limit:
            break
        wiki_api = f"https://{lang_code}.wikipedia.org/w/api.php"
        collected.extend(_query_mediawiki_imageinfo(wiki_api, {
            "action": "query",
            "format": "json",
            "generator": "images",
            "titles": title,
            "gimlimit": 20,
            "prop": "imageinfo",
            "iiprop": "url|size|mime",
            "iiurlwidth": 1024,
        }))

    return dedup_photo_urls(collected, limit=limit, check_visual=False)


def fetch_wikimedia_photos(
    lat: float = 0.0,
    lon: float = 0.0,
    place_name: str = "",
    original_name: str = "",
    limit: int = 12,
    radius_m: int = 120,
) -> list[str]:
    commons_api = "[https://commons.wikimedia.org/w/api.php](https://commons.wikimedia.org/w/api.php)"
    candidates: list[str] = []
    has_coords = bool(lat and lon and not (lat == 0.0 and lon == 0.0))

    orig_clean = (original_name or "").strip()
    place_clean = (place_name or "").strip()

    search_terms: list[str] = []
    if len(orig_clean) >= 2:
        search_terms.append(orig_clean)
    elif len(place_clean) >= 3 and has_coords:
        search_terms.append(place_clean)

    for term in search_terms:
        found = _query_mediawiki_imageinfo(
            commons_api,
            {
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrsearch": f'filetype:bitmap "{term}"',
                "gsrnamespace": 6,
                "gsrlimit": max(1, min(int(limit) * 2, 20)),
                "prop": "imageinfo|coordinates",
                "iiprop": "url|size|mime",
                "iiurlwidth": 1024,
            },
            ref_lat=lat,
            ref_lon=lon,
            max_dist_m=3000.0,
        )
        candidates.extend(found)
        if len(candidates) >= limit:
            break

    if len(candidates) < limit and has_coords:
        found = _query_mediawiki_imageinfo(
            commons_api,
            {
                "action": "query",
                "format": "json",
                "generator": "geosearch",
                "ggscoord": f"{lat:.6f}|{lon:.6f}",
                "ggsradius": max(50, min(int(radius_m), 500)),
                "ggslimit": max(1, min(int(limit) * 2, 20)),
                "ggsnamespace": 6,
                "prop": "imageinfo",
                "iiprop": "url|size|mime",
                "iiurlwidth": 1024,
            },
        )
        candidates.extend(found)

    return dedup_photo_urls(candidates, limit=limit, check_visual=False)


def iter_attraction_gallery(
    url: str = "",
    lat: float = 0.0,
    lon: float = 0.0,
    place_name: str = "",
    original_name: str = "",
    use_trip_browser: bool = True,
    limit: int = 20,
    existing_urls: list[str] | None = None,
):
    seen_keys: set[str] = set()
    accepted_hashes: list[int] = []
    emitted_count = 0

    for raw_ex in (existing_urls or []):
        if isinstance(raw_ex, str) and raw_ex.strip().startswith("/static/"):
            clean_local = raw_ex.strip()
            if clean_local not in seen_keys:
                seen_keys.add(clean_local)
                emitted_count += 1
            continue
        u_ex = _is_valid_candidate_url(raw_ex)
        if not u_ex:
            continue
        k_ex = _extract_url_dedup_key(u_ex)
        if k_ex in seen_keys:
            continue
        seen_keys.add(k_ex)
        emitted_count += 1
        if _HAS_PIL:
            h_ex, ok_ex = _probe_image_dhash(u_ex)
            if ok_ex and h_ex is not None:
                accepted_hashes.append(h_ex)

    def _try_accept(raw_url: str) -> str | None:
        nonlocal emitted_count
        if emitted_count >= limit:
            return None
        u = _is_valid_candidate_url(raw_url)
        if not u:
            return None
        key = _extract_url_dedup_key(u)
        if key in seen_keys:
            return None
        seen_keys.add(key)

        if _HAS_PIL:
            h, is_valid = _probe_image_dhash(u)
            if not is_valid:
                return None
            if h is not None:
                if any(_hamming_distance(h, prev_h) <= 3 for prev_h in accepted_hashes):
                    return None
                accepted_hashes.append(h)

        emitted_count += 1
        return u

    if use_trip_browser and url and "trip.com" in url.lower():
        for raw_u in iter_trip_card_photos(url=url, place_name=place_name, limit=limit):
            if emitted_count >= limit:
                return
            accepted = _try_accept(raw_u)
            if accepted:
                yield accepted

    if emitted_count < limit:
        wd_urls = fetch_wikidata_entity_photos(
            lat=lat,
            lon=lon,
            place_name=place_name,
            original_name=original_name,
            limit=limit - emitted_count,
        )
        for raw_u in wd_urls:
            if emitted_count >= limit:
                return
            accepted = _try_accept(raw_u)
            if accepted:
                yield accepted

    if emitted_count < limit:
        wiki_urls = fetch_wikimedia_photos(
            lat=lat,
            lon=lon,
            place_name=place_name,
            original_name=original_name,
            limit=min(12, limit - emitted_count),
            radius_m=120,
        )
        for raw_u in wiki_urls:
            if emitted_count >= limit:
                return
            accepted = _try_accept(raw_u)
            if accepted:
                yield accepted


def fetch_attraction_gallery(
    url: str = "",
    lat: float = 0.0,
    lon: float = 0.0,
    place_name: str = "",
    original_name: str = "",
    use_trip_browser: bool = True,
    limit: int = 20,
) -> list[str]:
    return list(
        iter_attraction_gallery(
            url=url,
            lat=lat,
            lon=lon,
            place_name=place_name,
            original_name=original_name,
            use_trip_browser=use_trip_browser,
            limit=limit,
        )
    )


def prepare_photos_for_vision(
    images_bytes: list[tuple[bytes, str]],
    max_side: int | None = None,
    jpeg_quality: int | None = None,
) -> list[tuple[bytes, str]]:
    if not images_bytes or not _HAS_PIL:
        return images_bytes

    eff_max_side = max(256, min(2048, int(max_side))) if max_side is not None else None
    eff_quality = max(35, min(92, int(jpeg_quality))) if jpeg_quality is not None else None

    prepared: list[tuple[bytes, str]] = []
    for raw_bytes, mime in images_bytes:
        raw_len = len(raw_bytes)
        raw_mime = mime if mime in ("image/jpeg", "image/png", "image/webp") else "image/jpeg"
        try:
            with Image.open(io.BytesIO(raw_bytes)) as img:
                orig_w, orig_h = img.size
                if orig_w <= 0 or orig_h <= 0:
                    continue
                was_resized = False
                work_img = img
                if eff_max_side is not None and max(orig_w, orig_h) > eff_max_side:
                    scale = eff_max_side / float(max(orig_w, orig_h))
                    new_w = max(1, int(round(orig_w * scale)))
                    new_h = max(1, int(round(orig_h * scale)))
                    if work_img.mode in ("RGBA", "LA", "P"):
                        bg = Image.new("RGB", work_img.size, (255, 255, 255))
                        rgba = work_img.convert("RGBA")
                        bg.paste(rgba, mask=rgba.split()[-1])
                        work_img = bg
                    else:
                        work_img = work_img.convert("RGB")
                    work_img = work_img.resize((new_w, new_h), Image.Resampling.LANCZOS)
                    was_resized = True

                if eff_quality is not None:
                    if work_img.mode in ("RGBA", "LA", "P"):
                        bg = Image.new("RGB", work_img.size, (255, 255, 255))
                        rgba = work_img.convert("RGBA")
                        bg.paste(rgba, mask=rgba.split()[-1])
                        rgb_img = bg
                    else:
                        rgb_img = work_img.convert("RGB")
                    buf = io.BytesIO()
                    rgb_img.save(buf, format="JPEG", quality=eff_quality, optimize=True, subsampling=2)
                    data = buf.getvalue()
                    if data and len(data) < raw_len:
                        prepared.append((data, "image/jpeg"))
                    else:
                        prepared.append((raw_bytes, raw_mime))
                elif was_resized:
                    fmt = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}[raw_mime]
                    buf = io.BytesIO()
                    work_img.save(buf, format=fmt, optimize=True)
                    data = buf.getvalue()
                    prepared.append((data, raw_mime) if (data and len(data) < raw_len) else (raw_bytes, raw_mime))
                else:
                    prepared.append((raw_bytes, raw_mime))
        except Exception as e:
            logger.warning(f"Vision-Prep error ({raw_len} B): {e}")
            continue

    return prepared


def download_photo_bytes(
    urls: list[str],
    limit: int = 3,
    timeout: float = 6.0,
    vision_max_side: int | None = None,
    vision_jpeg_quality: int | None = None,
) -> list[tuple[bytes, str]]:
    if not urls or limit <= 0:
        return []

    proxy_url = get_http_proxy_url() if callable(get_http_proxy_url) else None
    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
        if proxy_url
        else urllib.request.build_opener()
    )

    raw_items: list[tuple[bytes, str]] = []
    seen_keys: set[str] = set()
    static_root = (Path(__file__).resolve().parent / "static").resolve()

    for raw in urls:
        if len(raw_items) >= limit:
            break
        raw_str = (raw or "").strip()
        if not raw_str:
            continue

        if raw_str.startswith("/static/"):
            if raw_str in seen_keys:
                continue
            seen_keys.add(raw_str)
            rel = raw_str[len("/static/"):].lstrip("/\\")
            local_path = (static_root / rel).resolve()
            if static_root in local_path.parents and local_path.is_file():
                try:
                    raw_bytes = local_path.read_bytes()
                    if not raw_bytes or len(raw_bytes) < 512:
                        continue
                    ext = local_path.suffix.lower()
                    mime = {
                        ".jpg": "image/jpeg",
                        ".jpeg": "image/jpeg",
                        ".png": "image/png",
                        ".webp": "image/webp",
                    }.get(ext, "image/jpeg")
                    raw_items.append((raw_bytes, mime))
                except Exception:
                    continue
            continue

        u = normalize_image_url(raw_str)
        if not u:
            continue
        key = _extract_url_dedup_key(u)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        try:
            req = urllib.request.Request(u, headers={"User-Agent": _USER_AGENT})
            with opener.open(req, timeout=timeout) as resp:
                raw_bytes = resp.read(3_500_000)
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not raw_bytes or len(raw_bytes) < 2048:
                continue
            mime = ctype if ctype in ("image/jpeg", "image/png", "image/webp") else ""
            if _HAS_PIL:
                with Image.open(io.BytesIO(raw_bytes)) as img:
                    w, h = img.size
                    if w < 240 or h < 160:
                        continue
                    fmt = (img.format or "").upper()
                    if not mime:
                        mime = {
                            "JPEG": "image/jpeg",
                            "JPG": "image/jpeg",
                            "PNG": "image/png",
                            "WEBP": "image/webp",
                        }.get(fmt, "image/jpeg")
            elif not mime:
                mime = "image/jpeg"
            raw_items.append((raw_bytes, mime))
        except Exception:
            continue

    if vision_max_side is None and vision_jpeg_quality is None:
        return raw_items

    return prepare_photos_for_vision(
        raw_items,
        max_side=vision_max_side,
        jpeg_quality=vision_jpeg_quality,
    )