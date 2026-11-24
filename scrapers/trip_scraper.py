import sys
from pathlib import Path
import re
import json
import random

# Добавляем корень проекта в путь поиска Python
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import urllib.parse
from playwright.sync_api import sync_playwright

from config import TRIP_PROFILE_DIR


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
    """
    Если обнаружена капча, выводит окно браузера на экран и ждёт её прохождения
    без блокирующего input() (безопасно для фонового потока FastAPI).
    Возвращает True, если капча была и успешно пройдена.
    """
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


def scrape_trip_attractions(region_query: str, list_name: str = "Хочу посетить", limit: int = 300, stop_callback=None) -> list:
    print(f"=== Поиск объектов для '{region_query}' (целевой лимит: {limit}) ===")
    
    results = []
    
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(TRIP_PROFILE_DIR.resolve()),
            channel="chrome",
            headless=False,
            chromium_sandbox=True,
            viewport={"width": 1366, "height": 900},
            args=[
                "--disable-blink-features=AutomationControlled",
                "--lang=en-GB",

            ]
        )
        
        page = context.pages[0] if context.pages else context.new_page()

        try:
            if stop_callback and stop_callback():
                print("\n[!] Сбор остановлен пользователем.")
                return results

            # 1. Поиск региона на Trip.com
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

            # 2. Поиск региона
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

            # 3. Переход к списку
            base_href = selected_dest['href']
            if "/destination/" in base_href:
                base_href = base_href.replace("/destination/", "/attraction/")

            if not base_href.startswith("http"):
                target_attractions_url = f"https://uk.trip.com{base_href.rstrip('/')}/tourist-attractions/"
            else:
                target_attractions_url = f"{base_href.rstrip('/')}/tourist-attractions/"

            print(f"Переход к достопримечательностям: {target_attractions_url}")
            page.goto(target_attractions_url, wait_until="domcontentloaded", timeout=30000)
            print("Ожидание прорисовки списка достопримечательностей...")
            page.wait_for_timeout(3000)

            _wait_for_captcha_resolution(page, context_label="список объектов", stop_callback=stop_callback)

            # 4. Сбор ссылок и названий из списка со скроллом
            raw_attractions = []
            max_scrolls = 600
            stuck_count = 0

            for scroll_step in range(max_scrolls):
                if stop_callback and stop_callback():
                    print("\n[!] Остановка сбора по запросу пользователя.")
                    break

                if _wait_for_captcha_resolution(page, context_label="скролл списка", stop_callback=stop_callback):
                    stuck_count = 0

                poi_cards = page.locator('div.PoiCell_outerV2_pc__ZOyTY, div[class*="PoiCell"], div[class*="poilist-item"]').all()

                for card in poi_cards:
                    try:
                        link_el = card.locator('a[href*="/travel-guide/attraction/"], a[href]').first
                        if link_el.count() == 0:
                            continue

                        href = link_el.get_attribute("href")
                        clean_href = href.split('?')[0] if href else ""

                        title_el = card.locator('h2.Title_titleText_pc__rCDPs, h2').first
                        if title_el.count() > 0:
                            txt = title_el.inner_text().strip()
                        else:
                            txt = link_el.get_attribute("title") or ""

                        if txt and clean_href and len(txt) > 2:
                            txt = txt.split('\n')[0].strip()
                            if not any(x['href'] == clean_href for x in raw_attractions):
                                raw_attractions.append({"name": txt, "href": clean_href})
                                if len(raw_attractions) >= limit:
                                    break
                    except Exception:
                        continue
                
                if len(raw_attractions) >= limit:
                    break

                prev_height = page.evaluate("document.body.scrollHeight")
                page.mouse.wheel(0, 1600)
                page.wait_for_timeout(2000)
                new_height = page.evaluate("document.body.scrollHeight")
                
                if new_height == prev_height:
                    stuck_count += 1
                    page.mouse.wheel(0, -600)
                    page.wait_for_timeout(800)
                    page.mouse.wheel(0, 2200)
                    page.wait_for_timeout(1800)

                    if stuck_count >= 15:
                        print("Список объектов на странице полностью исчерпан.")
                        break
                else:
                    stuck_count = 0

            print(f"\nСобрано ссылок из списка: {len(raw_attractions)}. Начинаем парсинг детальных карточек...")

            # 5. Проваливаемся в каждую карточку для получения оригинального названия, превью, координат и адреса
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
                lat = 0.0
                lon = 0.0
                address_text = ""

                for attempt in range(2):
                    try:
                        page.goto(detail_url, wait_until="domcontentloaded", timeout=25000)
                        page.wait_for_timeout(int(random.uniform(1400, 2600)))

                        if _wait_for_captcha_resolution(page, context_label=en_name, stop_callback=stop_callback):
                            # После прохождения капчи перезагружаем целевую карточку
                            page.goto(detail_url, wait_until="domcontentloaded", timeout=25000)
                            page.wait_for_timeout(1500)

                        # Трехуровневое извлечение координат
                        geo_info = page.evaluate(r"""() => {
                            let res = { lat: 0.0, lon: 0.0, address: "" };

                            try {
                                const nextDataEl = document.getElementById('__NEXT_DATA__');
                                if (nextDataEl) {
                                    const json = JSON.parse(nextDataEl.innerText);
                                    const basicInfo = json?.props?.pageProps?.initialState?.appData?.overviewData?.basicInfo;
                                    if (basicInfo && basicInfo.coordinate) {
                                        res.lat = parseFloat(basicInfo.coordinate.latitude) || 0.0;
                                        res.lon = parseFloat(basicInfo.coordinate.longitude) || 0.0;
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

                        for img_sel in [
                            'div[class*="Banner"] img', 
                            'div[class*="gallery"] img', 
                            'div[class*="photo"] img', 
                            'img[class*="banner"]', 
                            'div.banner-image img',
                            '.view-gallery img',
                            'img'
                        ]:
                            img_el = page.locator(img_sel).first
                            if img_el.count() > 0:
                                candidate_url = (
                                    img_el.get_attribute("src") or 
                                    img_el.get_attribute("data-src") or 
                                    img_el.get_attribute("data-original") or ""
                                )
                                if candidate_url and candidate_url.startswith("http"):
                                    img_url = candidate_url
                                    break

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

                new_item = {
                    "id": len(results) + 1,
                    "name": en_name,
                    "original_name": orig_name,
                    "url": detail_url,
                    "image": img_url,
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
                display_str = f"{en_name} ({orig_name})" if orig_name else en_name
                print(f"  [{new_item['id']}/{len(raw_attractions)}] Parsed: {display_str}{coord_mark}")

        except Exception as e:
            print(f"Ошибка при сборе: {e}")
        finally:
            context.close()

    print(f"\nВсего успешно обработано: {len(results)} объектов.")
    return results


def enrich_missing_trip_items(items: list, stop_callback=None) -> tuple[list, int]:
    """
    Проходит по переданному списку словарей из БД, находит те, у которых
    отсутствуют координаты (lat == 0 или lon == 0) или адрес, но есть ссылка на trip.com,
    и дозаполняет координаты, адрес, оригинальное название и превью.
    """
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
            user_data_dir=str(TRIP_PROFILE_DIR.resolve()),
            channel="chrome",
            headless=False,
            chromium_sandbox=True,
            viewport={"width": 1366, "height": 900},
            args=[
                "--disable-blink-features=AutomationControlled",
                "--lang=en-GB",
                "--window-position=-2400,-2400"
            ]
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
                    try:
                        page.goto(detail_url, wait_until="domcontentloaded", timeout=25000)
                        page.wait_for_timeout(int(random.uniform(1500, 2700)))

                        if _wait_for_captcha_resolution(page, context_label=en_name, stop_callback=stop_callback):
                            page.goto(detail_url, wait_until="domcontentloaded", timeout=25000)
                            page.wait_for_timeout(1500)

                        # Полный блок извлечения координат и адреса (аналогичный scrape_trip_attractions)
                        geo_info = page.evaluate(r"""() => {
                            let res = { lat: 0.0, lon: 0.0, address: "" };

                            try {
                                const nextDataEl = document.getElementById('__NEXT_DATA__');
                                if (nextDataEl) {
                                    const json = JSON.parse(nextDataEl.innerText);
                                    const basicInfo = json?.props?.pageProps?.initialState?.appData?.overviewData?.basicInfo;
                                    if (basicInfo && basicInfo.coordinate) {
                                        res.lat = parseFloat(basicInfo.coordinate.latitude) || 0.0;
                                        res.lon = parseFloat(basicInfo.coordinate.longitude) || 0.0;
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

                        img_url = (item.get("image") or "").strip()
                        if not img_url:
                            for img_sel in [
                                'div[class*="Banner"] img',
                                'div[class*="gallery"] img',
                                'div[class*="photo"] img',
                                'img[class*="banner"]',
                                'div.banner-image img',
                                '.view-gallery img',
                                'img'
                            ]:
                                img_el = page.locator(img_sel).first
                                if img_el.count() > 0:
                                    candidate_url = (
                                        img_el.get_attribute("src") or
                                        img_el.get_attribute("data-src") or
                                        img_el.get_attribute("data-original") or ""
                                    )
                                    if candidate_url and candidate_url.startswith("http"):
                                        img_url = candidate_url
                                        break

                        if lat or lon or orig_name or img_url or address_text:
                            if lat and lon:
                                item["lat"] = lat
                                item["lon"] = lon
                            if address_text and not (item.get("address") or "").strip():
                                item["address"] = address_text
                            if orig_name:
                                item["original_name"] = orig_name
                            if img_url:
                                item["image"] = img_url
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