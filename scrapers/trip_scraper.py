import sys
from pathlib import Path
from datetime import datetime
import re
import random
import shutil
import threading
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import sync_playwright
from config import TRIP_PROFILE_DIR, TRIP_PHOTOS_PROFILE_DIR

try:
    from geo_service import gcj02_to_wgs84
except ImportError:
    from services.geo_service import gcj02_to_wgs84

try:
    from settings_service import get_playwright_proxy, get_settings
except ImportError:
    from services.settings_service import get_playwright_proxy, get_settings

_PHOTO_EXT_RE = re.compile(r"\.(?:jpe?g|png|webp)(?:$|\?)", re.IGNORECASE)
_NOISE_IMG_RE = re.compile(
    r"(?:icon|logo|avatar|flag|badge|sprite|placeholder|loading|qr|qrcode|app-store|google-play|payment|visa|mastercard|1x1|blank|map-pin|star|tripadvisor|ta-rating|owl)",
    re.IGNORECASE,
)

_TRIP_REAL_PHOTO_PATH_RE = re.compile(
    r"https?://[^/]*(?:tripcdn\.com|c-ctrip\.com)/images/(?:fd/tg/|[0-9a-z]{2}/)?[0-9a-z]{12,}",
    re.IGNORECASE,
)

_PHOTO_BROWSER_LOCK = threading.Lock()


def _build_launch_kwargs(profile_dir: Path, extra_args: list[str] | None = None) -> dict:
    args = [
        "--disable-blink-features=AutomationControlled",
        "--lang=en-GB",
    ]
    if extra_args:
        args.extend(extra_args)

    kwargs = {
        "user_data_dir": str(profile_dir.resolve()),
        "channel": "chrome",
        "headless": False,
        "chromium_sandbox": True,
        "viewport": {"width": 1366, "height": 900},
        "args": args,
    }
    proxy_cfg = get_playwright_proxy(scope="scrapers")
    if proxy_cfg:
        kwargs["proxy"] = proxy_cfg
    return kwargs


def _ensure_photos_profile_dir() -> Path:
    target = TRIP_PHOTOS_PROFILE_DIR.resolve()
    if not target.exists():
        src = TRIP_PROFILE_DIR.resolve()
        if src.exists():
            try:
                shutil.copytree(
                    src,
                    target,
                    ignore=shutil.ignore_patterns("Singleton*", "lockfile", "*.lock", "Cache*", "Code Cache*"),
                )
            except Exception:
                target.mkdir(parents=True, exist_ok=True)
        else:
            target.mkdir(parents=True, exist_ok=True)
    return target


def _clean_trip_photo_urls(urls: list[str], limit: int = 20) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in urls:
        if not raw:
            continue
        u = raw.strip()
        if u.startswith("//"):
            u = "https:" + u
        if not u.startswith("http"):
            continue
        if "tripcdn.com" in u.lower() or "c-ctrip.com" in u.lower():
            u = re.sub(
                r"_(?:C|R|W|Z|D)_\d+_\d+(?:_[A-Z0-9_]+)?(?=\.(?:jpe?g|png|webp))",
                "",
                u,
                flags=re.IGNORECASE,
            )
            if not _TRIP_REAL_PHOTO_PATH_RE.match(u):
                continue
        low = u.lower()
        if _NOISE_IMG_RE.search(low):
            continue
        if not _PHOTO_EXT_RE.search(low) and "tripcdn.com" not in low:
            continue
        base_key = re.sub(r"_(?:C|R|W|Z|D)_\d+_\d+[^.]*", "", u.split("?")[0]).lower()
        if base_key in seen:
            continue
        seen.add(base_key)
        out.append(u)
        if len(out) >= limit:
            break
    return out


def _find_modal_opened(page) -> bool:
    return bool(page.evaluate(r"""() => {
        if (document.querySelector('.image-gallery, .gl-cpt_imagallery, button.change-button-right, button.image-thumbnails-right-nav')) {
            return true;
        }
        const txt = document.body?.innerText || '';
        return txt.includes('Official photos')
            || txt.includes('Traveler photos')
            || /Pictures\s*\(\d+\)/i.test(txt);
    }"""))


def iter_trip_card_photos(url: str, place_name: str = "", limit: int = 20):
    if not url or "trip.com" not in url.lower():
        return

    with _PHOTO_BROWSER_LOCK:
        profile_dir = _ensure_photos_profile_dir()
        yielded_keys: set[str] = set()
        yielded_count = 0

        def _filter_new(raw_list: list[str]) -> list[str]:
            nonlocal yielded_count
            cleaned = _clean_trip_photo_urls(raw_list, limit=limit * 3)
            fresh: list[str] = []
            for u in cleaned:
                if yielded_count >= limit:
                    break
                bkey = re.sub(r"_(?:C|R|W|Z|D)_\d+_\d+[^.]*", "", u.split("?")[0]).lower()
                if bkey in yielded_keys:
                    continue
                yielded_keys.add(bkey)
                yielded_count += 1
                fresh.append(u)
            return fresh

        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(**_build_launch_kwargs(profile_dir))
            page = context.pages[0] if context.pages else context.new_page()

            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(2500)
                if _wait_for_captcha_resolution(page, context_label=place_name):
                    page.goto(url, wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(2500)

                base_urls = _extract_trip_page_photos(page, limit=limit)
                for u in _filter_new(base_urls):
                    yield u

                if yielded_count >= limit:
                    return

                modal_opened = False
                clicked_sel = ""
                open_selectors = [
                    '.see-more',
                    '.see-more .carousel-text',
                    'text="Show all"',
                    '.swiper-slide-active img',
                    '.swiper-slide:not(.swiper-slide-duplicate) img',
                    '[class*="TopPhotosStyle"]',
                ]
                for sel in open_selectors:
                    try:
                        el = page.locator(sel).first
                        if el.count() > 0 and el.is_visible(timeout=1000):
                            el.scroll_into_view_if_needed(timeout=1000)
                            el.click(timeout=2000, force=True)
                            page.wait_for_timeout(1600)
                            if _find_modal_opened(page):
                                modal_opened = True
                                clicked_sel = sel
                                break
                    except Exception:
                        continue

                steps_done = 0
                if modal_opened:
                    # Сначала забираем все превью и слайды, которые уже есть в .image-gallery
                    for u in _filter_new(_extract_trip_page_photos(page, limit=limit * 3)):
                        yield u

                    stagnant = 0
                    for _ in range(max(limit + 10, 35)):
                        if yielded_count >= limit:
                            break
                        steps_done += 1
                        before_cnt = yielded_count

                        acted = False
                        # 1. Прокручиваем нижнюю ленту превью вправо
                        try:
                            thumb_next = page.locator('button.image-thumbnails-right-nav').first
                            if thumb_next.count() > 0 and thumb_next.is_visible(timeout=300) and thumb_next.is_enabled():
                                thumb_next.click(timeout=1000, force=True)
                                acted = True
                        except Exception:
                            pass

                        # 2. Листаем главный слайд вперёд (кнопка "Next Slide")
                        try:
                            slide_next = page.locator('button.change-button-right').first
                            if slide_next.count() > 0 and slide_next.is_visible(timeout=300) and slide_next.is_enabled():
                                slide_next.click(timeout=1000, force=True)
                                acted = True
                        except Exception:
                            pass

                        if not acted:
                            break

                        page.wait_for_timeout(350)
                        for u in _filter_new(_extract_trip_page_photos(page, limit=limit * 3)):
                            yield u

                        if yielded_count == before_cnt:
                            stagnant += 1
                            if stagnant >= 12:
                                break
                        else:
                            stagnant = 0

                print(f"[TRIP-PHOTOS] '{place_name}': modal={modal_opened} ({clicked_sel}), steps={steps_done}, итого передано={yielded_count}")
            except Exception as e:
                print(f"[TRIP-PHOTOS] Ошибка загрузки фото с Trip.com для '{place_name}': {e}")
            finally:
                context.close()


def _extract_trip_page_photos(page, limit: int = 30) -> list[str]:
    try:
        raw_urls = page.evaluate(r"""() => {
            const found = [];
            const pushUrl = (u) => {
                if (typeof u === 'string' && u.length > 15) found.push(u);
            };

            const galleryRoot = document.querySelector('.image-gallery, .gl-cpt_imagallery');
            if (galleryRoot) {
                // Сначала берём все превью из нижней ленты (там сразу лежат все кадры текущей пачки), затем слайды
                galleryRoot.querySelectorAll('.image-gallery-thumbnails-container img, .image-gallery-slide img, img').forEach(img => {
                    pushUrl(img.getAttribute('src') || '');
                    pushUrl(img.getAttribute('data-src') || '');
                });
                if (found.length > 0) return found;
            }

            try {
                const nextEl = document.getElementById('__NEXT_DATA__');
                if (nextEl) {
                    const data = JSON.parse(nextEl.innerText);
                    const appData = data?.props?.pageProps?.initialState?.appData || {};
                    const imgInfo = appData.overviewData?.imageInfo || {};
                    const poiData = appData.poiData || {};

                    const lists = [
                        imgInfo.slideShowImages,
                        imgInfo.imageList,
                        poiData.poiImage,
                    ];
                    for (const arr of lists) {
                        if (!Array.isArray(arr)) continue;
                        for (const item of arr) {
                            if (typeof item === 'string') pushUrl(item);
                            else if (item && typeof item === 'object') {
                                pushUrl(item.imageUrl || item.url || item.originUrl || item.src || '');
                            }
                        }
                    }
                }
            } catch (e) {}

            document.querySelectorAll('.swiper-slide:not(.swiper-slide-duplicate) img').forEach(img => {
                const r = img.getBoundingClientRect();
                if (r.top < 650 && r.width >= 300) {
                    pushUrl(img.getAttribute('src') || '');
                    pushUrl(img.getAttribute('data-src') || '');
                }
            });

            return found;
        }""")
        return _clean_trip_photo_urls(raw_urls or [], limit=limit)
    except Exception:
        return []


def fetch_trip_card_photos(url: str, place_name: str = "", limit: int = 20) -> list[str]:
    return list(iter_trip_card_photos(url=url, place_name=place_name, limit=limit))


def _is_captcha_present(page) -> bool:
    try:
        url_lower = (page.url or "").lower()
        if "verification" in url_lower or "verify" in url_lower:
            return True
        if page.locator('iframe[src*="captcha"], div[class*="captcha"], #nc_1_n1z').count() > 0:
            return True
    except Exception:
        pass
    return False


def _wait_for_captcha_resolution(page, context_label: str = "", stop_callback=None) -> bool:
    if not _is_captcha_present(page):
        return False

    label_part = f" ({context_label})" if context_label else ""
    print(f"\n[!] ВНИМАНИЕ: Обнаружена капча/проверка Trip.com{label_part}.")
    print("    Окно браузера выведено на экран. Пройдите проверку вручную — сбор продолжится автоматически...")

    try:
        page.evaluate("window.moveTo(100, 100); window.resizeTo(1280, 900);")
        page.bring_to_front()
    except Exception:
        pass

    while _is_captcha_present(page):
        if stop_callback and stop_callback():
            print("\n[!] Сбор остановлен пользователем во время ожидания капчи.")
            return False
        page.wait_for_timeout(2000)

    print("[+] Проверка пройдена! Продолжаем сбор...")
    page.wait_for_timeout(2000)
    return True


def _smooth_wheel_down(page, total_delta: int = 1200, steps: int = 3, step_pause_ms: int = 450, stop_callback=None):
    per_step = max(120, total_delta // max(1, steps))
    for _ in range(steps):
        if stop_callback and stop_callback():
            break
        page.mouse.wheel(0, per_step)
        page.wait_for_timeout(step_pause_ms)


def _collect_visible_list_cards(page) -> tuple[list[dict], int]:
    try:
        payload = page.evaluate(r"""() => {
            const selector = 'div.PoiCell_outerV2_pc__ZOyTY, div[class*="PoiCell"], div[class*="poilist-item"]';
            const cards = Array.from(document.querySelectorAll(selector));
            const items = [];
            for (const card of cards) {
                const linkEl = card.querySelector('a[href*="/travel-guide/attraction/"], a[href]');
                if (!linkEl) continue;
                const href = linkEl.getAttribute('href') || '';
                const cleanHref = href.split('?')[0].trim();
                if (!cleanHref) continue;

                const titleEl = card.querySelector('h2.Title_titleText_pc__rCDPs, h2');
                let txt = '';
                if (titleEl) {
                    txt = (titleEl.innerText || titleEl.textContent || '').trim();
                } else {
                    txt = (linkEl.getAttribute('title') || '').trim();
                }
                if (txt) {
                    txt = txt.split('\n')[0].trim();
                }
                if (txt && txt.length > 2) {
                    items.push({ name: txt, href: cleanHref });
                }
            }
            return { items, domCount: cards.length };
        }""")
        return (payload or {}).get("items") or [], int((payload or {}).get("domCount") or 0)
    except Exception:
        return [], 0


def scrape_trip_attractions(region_query: str, list_name: str = "Хочу посетить", limit: int = 300, stop_callback=None) -> list:
    print(f"=== Поиск объектов для '{region_query}' (целевой лимит: {limit}) ===")

    scroll_log_path = Path(__file__).resolve().parent.parent / "logs" / "trip_scroll.log"
    scroll_log_path.parent.mkdir(parents=True, exist_ok=True)

    def _log_scroll(msg: str):
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        line = f"[{ts}] [{region_query}] {msg}\n"
        try:
            with open(scroll_log_path, "a", encoding="utf-8") as lf:
                lf.write(line)
        except Exception:
            pass

    runtime_cfg = get_settings()
    max_stuck = max(2, int(runtime_cfg.get("trip_max_stuck", 6)))

    _log_scroll(f"START scrape limit={limit} max_stuck={max_stuck} list='{list_name}'")
    results = []

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(**_build_launch_kwargs(TRIP_PROFILE_DIR))
        page = context.pages[0] if context.pages else context.new_page()

        try:
            if stop_callback and stop_callback():
                print("\n[!] Сбор остановлен пользователем.")
                return results

            encoded_query = urllib.parse.quote(region_query)
            search_url = f"https://uk.trip.com/global-gssearch/searchlist/search?keyword={encoded_query}&locale=en-GB&curr=RUB"

            print(f"Открытие поиска: {search_url}")
            page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3500)

            if stop_callback and stop_callback():
                print("\n[!] Сбор остановлен пользователем.")
                return results

            _wait_for_captcha_resolution(page, context_label="поиск региона", stop_callback=stop_callback)

            try:
                cookie_btn = page.locator('button:has-text("Accept"), .ibu-cookie-banner button, div[role="dialog"] button').first
                if cookie_btn.is_visible(timeout=2000):
                    cookie_btn.click()
                    page.wait_for_timeout(500)
            except Exception:
                pass

            destinations = []
            seen_hrefs = set()

            cards = page.locator('a[href*="/travel-guide/"]').all()
            for card in cards:
                try:
                    text = card.inner_text().strip()
                    href = card.get_attribute("href")
                    if text and href:
                        clean_href = href.split('?')[0]
                        if clean_href.rstrip('/') in ["https://uk.trip.com/travel-guide", "/travel-guide"]:
                            continue
                        if text.lower() == "travel guides":
                            continue

                        if "/travel-guide/" in clean_href and len(text) > 1:
                            if clean_href not in seen_hrefs:
                                seen_hrefs.add(clean_href)
                                destinations.append({"name": text, "href": clean_href})
                except Exception:
                    continue

            destinations = destinations[:6]
            if not destinations:
                raise Exception(f"Не удалось найти регион '{region_query}'.")

            selected_dest = None
            query_lower = region_query.strip().lower()
            for dest in destinations:
                if dest['name'].strip().lower() == query_lower:
                    selected_dest = dest
                    break

            if selected_dest:
                print(f"Выбран регион: {selected_dest['name']} ({selected_dest['href']})")
            else:
                selected_dest = destinations[0]
                print(f"Выбран первый подходящий регион: {selected_dest['name']}")

            base_href = selected_dest['href']
            if "/destination/" in base_href:
                base_href = base_href.replace("/destination/", "/attraction/")

            if not base_href.startswith("http"):
                target_attractions_url = f"https://uk.trip.com{base_href.rstrip('/')}/tourist-attractions/"
            else:
                target_attractions_url = f"{base_href.rstrip('/')}/tourist-attractions/"

            print(f"Переход к достопримечательностям: {target_attractions_url}")
            _log_scroll(f"GOTO list url={target_attractions_url}")
            page.goto(target_attractions_url, wait_until="domcontentloaded", timeout=30000)
            print("Ожидание прорисовки списка достопримечательностей...")
            page.wait_for_timeout(3000)

            _wait_for_captcha_resolution(page, context_label="список объектов", stop_callback=stop_callback)

            raw_attractions = []
            seen_attraction_hrefs = set()
            max_scrolls = 600
            stuck_count = 0

            for scroll_step in range(max_scrolls):
                if stop_callback and stop_callback():
                    print("\n[!] Остановка сбора по запросу пользователя.")
                    _log_scroll(f"STOP by stop_callback at step={scroll_step} raw={len(raw_attractions)}")
                    break

                if _wait_for_captcha_resolution(page, context_label="скролл списка", stop_callback=stop_callback):
                    stuck_count = 0
                    _log_scroll(f"CAPTCHA resolved at step={scroll_step} raw={len(raw_attractions)}")

                prev_raw = len(raw_attractions)
                batch_items, dom_cards_cnt = _collect_visible_list_cards(page)

                for entry in batch_items:
                    clean_href = entry["href"]
                    if clean_href in seen_attraction_hrefs:
                        continue
                    seen_attraction_hrefs.add(clean_href)
                    raw_attractions.append({"name": entry["name"], "href": clean_href})
                    if len(raw_attractions) >= limit:
                        break

                if len(raw_attractions) >= limit:
                    _log_scroll(f"REACHED limit={limit} at step={scroll_step} raw={len(raw_attractions)}")
                    break

                added_now = len(raw_attractions) - prev_raw
                prev_height = page.evaluate("document.body.scrollHeight")

                _smooth_wheel_down(page, total_delta=1200, steps=3, step_pause_ms=450, stop_callback=stop_callback)
                if stop_callback and stop_callback():
                    print("\n[!] Остановка сбора по запросу пользователя.")
                    _log_scroll(f"STOP by stop_callback during scroll at step={scroll_step} raw={len(raw_attractions)}")
                    break

                page.wait_for_timeout(1100)
                new_height = page.evaluate("document.body.scrollHeight")

                if added_now > 0 or new_height != prev_height:
                    stuck_count = 0
                else:
                    stuck_count += 1
                    _smooth_wheel_down(page, total_delta=600, steps=2, step_pause_ms=300, stop_callback=stop_callback)
                    if stuck_count % 3 == 0 and not (stop_callback and stop_callback()):
                        page.mouse.wheel(0, -450)
                        page.wait_for_timeout(400)
                        _smooth_wheel_down(page, total_delta=800, steps=2, step_pause_ms=300, stop_callback=stop_callback)
                    page.wait_for_timeout(700)

                    if stuck_count >= max_stuck:
                        print("Список объектов на странице полностью исчерпан.")
                        _log_scroll(
                            f"EXHAUSTED at step={scroll_step} raw={len(raw_attractions)}/{limit} "
                            f"dom_cards={dom_cards_cnt} h={prev_height}->{new_height} stuck={stuck_count}"
                        )
                        break

                captcha_now = _is_captcha_present(page)
                if (
                    added_now > 0
                    or new_height != prev_height
                    or stuck_count in (1, 3, max_stuck - 1)
                    or 140 <= len(raw_attractions) <= 180
                    or captcha_now
                ):
                    _log_scroll(
                        f"step={scroll_step} raw={len(raw_attractions)}/{limit} (+{added_now}) "
                        f"dom_cards={dom_cards_cnt} h={prev_height}->{new_height} "
                        f"stuck={stuck_count} captcha={captcha_now} url={page.url}"
                    )

            print(f"\nСобрано ссылок из списка: {len(raw_attractions)}. Начинаем парсинг детальных карточек...")
            _log_scroll(f"END scroll raw={len(raw_attractions)}")

            for idx, item in enumerate(raw_attractions, 1):
                if stop_callback and stop_callback():
                    print("\n[!] Остановка сбора по запросу пользователя.")
                    break

                en_name = item["name"]
                detail_url = item["href"]
                if not detail_url.startswith("http"):
                    detail_url = f"https://uk.trip.com{detail_url}"

                orig_name = ""
                img_url = ""
                gallery_urls: list[str] = []
                lat = 0.0
                lon = 0.0
                address_text = ""

                for attempt in range(2):
                    if stop_callback and stop_callback():
                        break
                    try:
                        page.goto(detail_url, wait_until="domcontentloaded", timeout=25000)
                        page.wait_for_timeout(int(random.uniform(1400, 2600)))

                        if stop_callback and stop_callback():
                            break

                        if _wait_for_captcha_resolution(page, context_label=en_name, stop_callback=stop_callback):
                            if stop_callback and stop_callback():
                                break
                            page.goto(detail_url, wait_until="domcontentloaded", timeout=25000)
                            page.wait_for_timeout(1500)

                        geo_info = page.evaluate(r"""() => {
                            let res = { lat: 0.0, lon: 0.0, coordType: "", address: "" };

                            try {
                                const nextDataEl = document.getElementById('__NEXT_DATA__');
                                if (nextDataEl) {
                                    const json = JSON.parse(nextDataEl.innerText);
                                    const basicInfo = json?.props?.pageProps?.initialState?.appData?.overviewData?.basicInfo;
                                    if (basicInfo && basicInfo.coordinate) {
                                        res.lat = parseFloat(basicInfo.coordinate.latitude) || 0.0;
                                        res.lon = parseFloat(basicInfo.coordinate.longitude) || 0.0;
                                        res.coordType = String(basicInfo.coordinate.coordinateType || "").toUpperCase();
                                    }
                                    if (basicInfo && basicInfo.address) {
                                        res.address = basicInfo.address;
                                    }
                                }
                            } catch(e){}

                            if (!res.lat) {
                                try {
                                    const scripts = document.querySelectorAll('script[type="application/ld+json"]');
                                    for (let s of scripts) {
                                        try {
                                            const data = JSON.parse(s.innerText);
                                            const graph = data['@graph'] || [data];
                                            for (let item of graph) {
                                                if (item.geo && item.geo.latitude && item.geo.longitude) {
                                                    res.lat = parseFloat(item.geo.latitude);
                                                    res.lon = parseFloat(item.geo.longitude);
                                                }
                                                if (item.address && !res.address) {
                                                    let ad = item.address;
                                                    res.address = typeof ad === 'string' ? ad : (ad.streetAddress || '');
                                                }
                                            }
                                        } catch(e){}
                                    }
                                } catch(e){}
                            }

                            if (!res.lat) {
                                try {
                                    const htmlText = document.documentElement.innerHTML;
                                    const mLat = htmlText.match(/"latitude":\s*([0-9]+\.[0-9]+)/);
                                    const mLon = htmlText.match(/"longitude":\s*([0-9]+\.[0-9]+)/);
                                    if (mLat && mLon) {
                                        res.lat = parseFloat(mLat[1]);
                                        res.lon = parseFloat(mLon[1]);
                                    }
                                } catch(e){}
                            }

                            if (!res.address) {
                                const addrEl = document.querySelector('div[class*="address"], span[class*="Address"], div[class*="location"]');
                                if (addrEl) {
                                    const clone = addrEl.cloneNode(true);
                                    clone.querySelectorAll('button, a, i, svg, [class*="map"], [class*="icon"]').forEach(el => el.remove());
                                    res.address = clone.innerText || clone.textContent || "";
                                }
                            }

                            return res;
                        }""")

                        if geo_info:
                            lat = float(geo_info.get("lat") or 0.0)
                            lon = float(geo_info.get("lon") or 0.0)
                            coord_type = str(geo_info.get("coordType") or "").upper()
                            if lat and lon and coord_type != "WGS84":
                                lat, lon = gcj02_to_wgs84(lat, lon)

                            raw_addr = str(geo_info.get("address") or "").strip()
                            raw_addr = re.sub(r'^Address[:\s]*', '', raw_addr, flags=re.IGNORECASE)
                            raw_addr = re.sub(r'[\r\n\t]+', ' ', raw_addr)
                            raw_addr = re.sub(r'[\s|·•]*Map\b.*$', '', raw_addr, flags=re.IGNORECASE)
                            address_text = re.sub(r'[\uE000-\uF8FF\uFFF0-\uFFFF\u25A0-\u25FF]', '', raw_addr).strip()

                        orig_el = page.locator('h1 + div, div[class*="subTitle"], span[class*="local"], h2[class*="sub"]').first
                        if orig_el.count() > 0:
                            candidate = orig_el.inner_text().strip().split('\n')[0]
                            if candidate and candidate != en_name:
                                orig_name = candidate

                        if not orig_name:
                            headers = page.locator('h1, h2, span').all()
                            for h in headers:
                                htext = h.inner_text().strip()
                                if htext and htext != en_name and any('\u4e00' <= char <= '\u9fff' for char in htext):
                                    if len(htext) < 30:
                                        orig_name = htext
                                        break

                        gallery_urls = _extract_trip_page_photos(page, limit=12)
                        if gallery_urls:
                            img_url = gallery_urls[0]

                        if not lat and not lon and not img_url and not orig_name and attempt == 0:
                            print(f"  [!] Пустой ответ для {en_name} (URL: {page.url}), переоткрываем вкладку...")
                            try:
                                page.close()
                            except Exception:
                                pass
                            page = context.new_page()
                            continue

                        break

                    except Exception as e:
                        print(f"  [!] Ошибка при парсинге карточки {en_name} (попытка {attempt + 1}/2): {e}")
                        if attempt == 0:
                            try:
                                page.close()
                            except Exception:
                                pass
                            page = context.new_page()

                if stop_callback and stop_callback():
                    print("\n[!] Остановка сбора по запросу пользователя.")
                    break

                new_item = {
                    "id": len(results) + 1,
                    "name": en_name,
                    "original_name": orig_name,
                    "url": detail_url,
                    "image": img_url,
                    "images": gallery_urls,
                    "lat": lat,
                    "lon": lon,
                    "address": address_text,
                    "search_region": region_query,
                    "rating": "-",
                    "rating_comment": "",
                    "list_name": list_name,
                    "status": "В очереди",
                    "error": ""
                }
                results.append(new_item)

                coord_mark = f" 📍 [{lat:.4f}, {lon:.4f}]" if lat and lon else " ⚠️ [Без координат]"
                photo_mark = f" 🖼×{len(gallery_urls)}" if len(gallery_urls) > 1 else ""
                display_str = f"{en_name} ({orig_name})" if orig_name else en_name
                print(f"  [{new_item['id']}/{len(raw_attractions)}] Parsed: {display_str}{coord_mark}{photo_mark}")

        except Exception as e:
            print(f"Ошибка при сборе: {e}")
            _log_scroll(f"ERROR scrape: {e}")
        finally:
            context.close()

    print(f"\nВсего успешно обработано: {len(results)} объектов.")
    _log_scroll(f"DONE results={len(results)}")
    return results


def enrich_missing_trip_items(items: list, stop_callback=None) -> tuple[list, int]:
    to_fix = [
        x for x in items
        if (
            not float(x.get("lat") or 0.0)
            or not float(x.get("lon") or 0.0)
            or not (x.get("address") or "").strip()
        )
        and "trip.com" in (x.get("url") or "").lower()
    ]

    if not to_fix:
        print("Нет неполных объектов с ссылкой на Trip.com.")
        return [], 0

    print(f"=== Дозагрузка данных для {len(to_fix)} неполных объектов из БД ===")
    updated_items = []

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            **_build_launch_kwargs(TRIP_PROFILE_DIR, extra_args=["--window-position=-2400,-2400"])
        )
        page = context.pages[0] if context.pages else context.new_page()

        try:
            for idx, item in enumerate(to_fix, 1):
                if stop_callback and stop_callback():
                    print("\n[!] Дозагрузка остановлена пользователем.")
                    break

                en_name = item.get("name") or ""
                detail_url = item["url"]

                for attempt in range(2):
                    if stop_callback and stop_callback():
                        break
                    try:
                        page.goto(detail_url, wait_until="domcontentloaded", timeout=25000)
                        page.wait_for_timeout(int(random.uniform(1500, 2700)))

                        if _wait_for_captcha_resolution(page, context_label=en_name, stop_callback=stop_callback):
                            if stop_callback and stop_callback():
                                break
                            page.goto(detail_url, wait_until="domcontentloaded", timeout=25000)
                            page.wait_for_timeout(1500)

                        geo_info = page.evaluate(r"""() => {
                            let res = { lat: 0.0, lon: 0.0, coordType: "", address: "" };

                            try {
                                const nextDataEl = document.getElementById('__NEXT_DATA__');
                                if (nextDataEl) {
                                    const json = JSON.parse(nextDataEl.innerText);
                                    const basicInfo = json?.props?.pageProps?.initialState?.appData?.overviewData?.basicInfo;
                                    if (basicInfo && basicInfo.coordinate) {
                                        res.lat = parseFloat(basicInfo.coordinate.latitude) || 0.0;
                                        res.lon = parseFloat(basicInfo.coordinate.longitude) || 0.0;
                                        res.coordType = String(basicInfo.coordinate.coordinateType || "").toUpperCase();
                                    }
                                    if (basicInfo && basicInfo.address) {
                                        res.address = basicInfo.address;
                                    }
                                }
                            } catch(e){}

                            if (!res.lat || !res.address) {
                                try {
                                    const scripts = document.querySelectorAll('script[type="application/ld+json"]');
                                    for (let s of scripts) {
                                        try {
                                            const data = JSON.parse(s.innerText);
                                            const graph = data['@graph'] || [data];
                                            for (let it of graph) {
                                                if (!res.lat && it.geo && it.geo.latitude && it.geo.longitude) {
                                                    res.lat = parseFloat(it.geo.latitude);
                                                    res.lon = parseFloat(it.geo.longitude);
                                                }
                                                if (!res.address && it.address) {
                                                    let ad = it.address;
                                                    res.address = typeof ad === 'string' ? ad : (ad.streetAddress || '');
                                                }
                                            }
                                        } catch(e){}
                                    }
                                } catch(e){}
                            }

                            if (!res.lat) {
                                try {
                                    const htmlText = document.documentElement.innerHTML;
                                    const mLat = htmlText.match(/"latitude":\s*([0-9]+\.[0-9]+)/);
                                    const mLon = htmlText.match(/"longitude":\s*([0-9]+\.[0-9]+)/);
                                    if (mLat && mLon) {
                                        res.lat = parseFloat(mLat[1]);
                                        res.lon = parseFloat(mLon[1]);
                                    }
                                } catch(e){}
                            }

                            if (!res.address) {
                                const addrEl = document.querySelector('div[class*="address"], span[class*="Address"], div[class*="location"]');
                                if (addrEl) {
                                    const clone = addrEl.cloneNode(true);
                                    clone.querySelectorAll('button, a, i, svg, [class*="map"], [class*="icon"]').forEach(el => el.remove());
                                    res.address = clone.innerText || clone.textContent || "";
                                }
                            }

                            return res;
                        }""")

                        lat = float((geo_info or {}).get("lat") or 0.0)
                        lon = float((geo_info or {}).get("lon") or 0.0)
                        coord_type = str((geo_info or {}).get("coordType") or "").upper()
                        if lat and lon and coord_type != "WGS84":
                            lat, lon = gcj02_to_wgs84(lat, lon)

                        raw_addr = str((geo_info or {}).get("address") or "").strip()
                        raw_addr = re.sub(r'^Address[:\s]*', '', raw_addr, flags=re.IGNORECASE)
                        raw_addr = re.sub(r'[\r\n\t]+', ' ', raw_addr)
                        raw_addr = re.sub(r'[\s|·•]*Map\b.*$', '', raw_addr, flags=re.IGNORECASE)
                        address_text = re.sub(r'[\uE000-\uF8FF\uFFF0-\uFFFF\u25A0-\u25FF]', '', raw_addr).strip()

                        orig_name = (item.get("original_name") or "").strip()
                        if not orig_name:
                            orig_el = page.locator('h1 + div, div[class*="subTitle"], span[class*="local"], h2[class*="sub"]').first
                            if orig_el.count() > 0:
                                candidate = orig_el.inner_text().strip().split('\n')[0]
                                if candidate and candidate != en_name:
                                    orig_name = candidate

                        if not orig_name:
                            headers = page.locator('h1, h2, span').all()
                            for h in headers:
                                htext = h.inner_text().strip()
                                if htext and htext != en_name and any('\u4e00' <= char <= '\u9fff' for char in htext):
                                    if len(htext) < 30:
                                        orig_name = htext
                                        break

                        gallery_urls = _extract_trip_page_photos(page, limit=12)
                        img_url = (item.get("image") or "").strip()
                        if not img_url and gallery_urls:
                            img_url = gallery_urls[0]

                        if lat or lon or orig_name or img_url or address_text or gallery_urls:
                            if lat and lon:
                                item["lat"] = lat
                                item["lon"] = lon
                            if address_text and not (item.get("address") or "").strip():
                                item["address"] = address_text
                            if orig_name:
                                item["original_name"] = orig_name
                            if img_url:
                                item["image"] = img_url
                            if gallery_urls:
                                item["images"] = gallery_urls
                            updated_items.append(item)
                            coord_mark = f"📍 [{lat:.4f}, {lon:.4f}]" if (lat and lon) else "⚠️ [Без координат]"
                            addr_mark = f" | {address_text}" if address_text else ""
                            print(f"  [{idx}/{len(to_fix)}] Обновлено: {en_name} ({orig_name}) {coord_mark}{addr_mark}")
                            break
                        elif attempt == 0:
                            try:
                                page.close()
                            except Exception:
                                pass
                            page = context.new_page()
                    except Exception as e:
                        print(f"  [!] Ошибка дозагрузки {en_name}: {e}")
                        if attempt == 0:
                            try:
                                page.close()
                            except Exception:
                                pass
                            page = context.new_page()
        finally:
            context.close()

    print(f"=== Дозагрузка завершена: обновлено {len(updated_items)} из {len(to_fix)} ===")
    return updated_items, len(updated_items)


if __name__ == "__main__":
    region = input("Введите регион: ").strip()
    limit_count = int(input("Лимит (300): ") or "300")
    target_list = input("Список (Хочу посетить): ").strip() or "Хочу посетить"
    items = scrape_trip_attractions(region, list_name=target_list, limit=limit_count)