import difflib
import logging
import math
import re
import sys
import urllib.parse
from playwright.sync_api import sync_playwright
import config
from config import PROFILE_DIR
import ai_service
import os
from settings_service import get_playwright_proxy

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("maps_automator")


def _strip_audit_block(text: str) -> str:
    """Удаляет технический блок ===AUDIT=== перед отправкой заметки в Google Maps."""
    if not text:
        return ""
    cleaned = re.split(
        r'\n\s*(?:={3,}\s*AUDIT\s*={3,}|-{3,}\s*AUDIT\s*-{3,}|-{3,}\s*\**\s*(?:Аудит|Audit)\s*\**)',
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    return cleaned.strip()


def _chinese_char_similarity(target_orig: str, card_text: str) -> float:
    if not target_orig or not card_text:
        return 0.0
    t_chars = set(re.findall(r'[\u4e00-\u9fff]', target_orig))
    c_chars = set(re.findall(r'[\u4e00-\u9fff]', card_text))
    if not t_chars or not c_chars:
        return 0.0
    intersection = t_chars.intersection(c_chars)
    coverage = len(intersection) / len(t_chars)
    return coverage if coverage >= 0.5 else 0.0


class MapsAutomator:
    def __init__(self):
        self.playwright = None
        self.context = None
        self.page = None
        self.is_cancelled = False

    def start(self):
        self.is_cancelled = False
        if not self.context:
            self.playwright = sync_playwright().start()

            proxy_cfg = get_playwright_proxy(scope="maps")
            launch_kwargs = {
                "user_data_dir": str(PROFILE_DIR.resolve()),
                "channel": "chrome",
                "headless": False,
                "chromium_sandbox": True,
                "ignore_default_args": ["--enable-automation"],
                "viewport": {"width": 1366, "height": 900},
                "args": ["--lang=en-US"],
            }
            if proxy_cfg:
                launch_kwargs["proxy"] = proxy_cfg
                logger.info(f"🌐 [maps_automator] Запуск Chrome с прокси: {proxy_cfg.get('server')}")
            else:
                logger.info("🌐 [maps_automator] Запуск Chrome без прокси")

            self.context = self.playwright.chromium.launch_persistent_context(**launch_kwargs)
            self.context.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            """)
            if len(self.context.pages) > 0:
                self.page = self.context.pages[0]
            else:
                self.page = self.context.new_page()


    def stop(self):
        if self.context:
            try:
                self.context.close()
            except Exception:
                pass
            self.context = None
        if self.playwright:
            try:
                self.playwright.stop()
            except Exception:
                pass
            self.playwright = None

    def cancel(self):
        self.is_cancelled = True
        self.stop()

    def _wait_cancelled(self, timeout_ms: int) -> bool:
        elapsed = 0
        while elapsed < timeout_ms:
            if self.is_cancelled:
                return True
            try:
                self.page.wait_for_timeout(100)
            except Exception:
                return True
            elapsed += 100
        return self.is_cancelled

    def _get_card_panel(self):
        h1 = self.page.locator('h1.DUwDvf').first
        if h1.is_visible():
            return h1.locator("xpath=ancestor::div[@role='main'][1]")
        return self.page.locator('div[role="main"]').last

    def _extract_title(self) -> str:
        selectors = [
            'h1.DUwDvf',
            'div[role="main"] h1.DUwDvf',
            'div.TI69fd h1',
            'div[role="main"] h1'
        ]
        for sel in selectors:
            loc = self.page.locator(sel).first
            try:
                if loc.is_visible(timeout=1000):
                    txt = loc.inner_text().strip()
                    if txt and txt.lower() not in ["результаты", "results", "места", "places"]:
                        try:
                            card_panel = self._get_card_panel()
                            header_text = card_panel.inner_text()[:400]
                            cjk_matches = re.findall(r'[\u4e00-\u9fff]{2,}', header_text)
                            if cjk_matches:
                                return f"{txt} / {cjk_matches[0]}"
                        except Exception:
                            pass
                        return txt
            except Exception:
                continue
        return ""

    def _extract_card_address(self) -> str:
        card_panel = self._get_card_panel()
        try:
            addr_btn = card_panel.locator('button[data-item-id="address"]').first
            if addr_btn.is_visible(timeout=1000):
                txt = addr_btn.inner_text().strip()
                if txt:
                    return txt
        except Exception:
            pass

        try:
            addr_loc = card_panel.locator('div.Io6YTe.fontBodyMedium.kR9Mgf').first
            if addr_loc.is_visible(timeout=1000):
                txt = addr_loc.inner_text().strip()
                if txt:
                    return txt
        except Exception:
            pass
        return ""

    def _haversine(self, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        if not lat1 or not lon1 or not lat2 or not lon2:
            return 0.0
        R = 6371.0
        dlat = math.radians(lat2 - lat1)
        dlon = math.radians(lon2 - lon1)
        a = (math.sin(dlat / 2) ** 2 +
             math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2)
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        return R * c

    def _get_current_coords(self, hint_url: str = "") -> tuple[float, float]:
        if hint_url:
            m_3d4d = re.search(r'!3d([0-9.-]+)!4d([0-9.-]+)', hint_url)
            if m_3d4d:
                return float(m_3d4d.group(1)), float(m_3d4d.group(2))

        card_panel = self._get_card_panel()

        for _ in range(12):
            url = self.page.url

            match_3d4d = re.search(r'!3d([0-9.-]+)!4d([0-9.-]+)', url)
            if match_3d4d:
                return float(match_3d4d.group(1)), float(match_3d4d.group(2))

            dir_btn = card_panel.locator('a[data-value="Directions"], button[data-value="Directions"], a[aria-label*="Directions" i]').first
            if dir_btn.count() > 0:
                try:
                    href = dir_btn.get_attribute("href") or ""
                    m_dest = re.search(r'destination=([0-9.-]+)(?:%2C|,)([0-9.-]+)', href)
                    if m_dest:
                        return float(m_dest.group(1)), float(m_dest.group(2))

                    data_coords = dir_btn.get_attribute("data-destination-lat-lng")
                    if data_coords and "," in data_coords:
                        parts = data_coords.split(",")
                        return float(parts[0]), float(parts[1])
                except Exception:
                    pass

            try:
                self.page.wait_for_timeout(350)
            except Exception:
                break

        match_coords = re.search(r'@([0-9.-]+),([0-9.-]+)', self.page.url)
        if match_coords:
            return float(match_coords.group(1)), float(match_coords.group(2))

        return 0.0, 0.0

    def _inspect_current_card(self, target_lat: float, target_lon: float, hint_url: str = "") -> dict:
        max_dist_km = float(getattr(config, "GEO_MAX_DISTANCE_KM", 50.0))

        card_panel = self._get_card_panel()
        try:
            card_panel.wait_for(state="visible", timeout=1500)
        except Exception:
            pass

        raw_text = card_panel.inner_text() if card_panel.count() > 0 else ""
        raw_text_lower = raw_text.lower()
        g_lat, g_lon = self._get_current_coords(hint_url=hint_url)
        dist = self._haversine(target_lat, target_lon, g_lat, g_lon) if (target_lat and target_lon and g_lat and g_lon) else None

        has_tickets_or_website = (
            card_panel.locator('a[data-item-id="authority"], a[aria-label*="website" i]').count() > 0 or
            "tickets" in raw_text_lower or "admission" in raw_text_lower or "official site" in raw_text_lower
        )
        has_about_tab = "about" in raw_text_lower or "о месте" in raw_text_lower
        has_phone = bool(re.search(r'\+\d[\d\s-]{6,}', raw_text_lower)) or card_panel.locator('[data-item-id*="phone"]').count() > 0

        scenic_keywords = ["scenic spot", "tourist attraction", "historical landmark", "park", "парк", "достопримечательность", "景点", "公园", "风景区"]
        has_scenic_category = any(c in raw_text_lower for c in scenic_keywords)
        has_hours = any(w in raw_text_lower for w in ["open", "closed", "hours", "открыто", "закрыто", "часы работы", "onsite services"])
        is_saved = "saved in" in raw_text_lower or "сохранено в" in raw_text_lower

        reviews_count = 0
        rev_match = re.search(r'\((\d[\d,]*)\)', raw_text_lower)
        if rev_match:
            try:
                reviews_count = int(rev_match.group(1).replace(',', ''))
            except Exception:
                pass

        card_title_opened = self._extract_title()
        top_slice = raw_text[:500]
        cjk_found = re.findall(r'[\u4e00-\u9fff]{2,}', top_slice)
        extracted_cjk = cjk_found[0] if cjk_found else ""

        quality_score = 0.0
        if is_saved:
            quality_score += 60.0
        if has_tickets_or_website:
            quality_score += 40.0
        if has_phone:
            quality_score += 10.0
        if has_about_tab:
            quality_score += 20.0
        if has_scenic_category:
            quality_score += 25.0
        if has_hours:
            quality_score += 15.0

        quality_score += math.log10(reviews_count + 1) * 40.0

        if dist is not None:
            if dist < 5.0:
                quality_score += 40.0
            elif dist > max_dist_km:
                quality_score -= 50.0

        return {
            "dist": dist,
            "has_website": has_tickets_or_website,
            "has_phone": has_phone,
            "has_hours": has_hours,
            "is_saved": is_saved,
            "reviews_count": reviews_count,
            "quality_score": quality_score,
            "card_title_opened": card_title_opened,
            "card_raw_text": raw_text,
            "extracted_cjk": extracted_cjk
        }

    def _validate_current_card(self, place_name: str, original_name: str, address: str, search_region: str, lat: float, lon: float) -> tuple[bool, str]:
        max_dist_km = float(getattr(config, "GEO_MAX_DISTANCE_KM", 50.0))

        title = ""
        for _ in range(12):
            if self.is_cancelled:
                return False, "Прервано пользователем"
            title = self._extract_title()
            if title:
                break
            if self._wait_cancelled(500):
                return False, "Прервано пользователем"

        if not title:
            return False, "Не удалось определить заголовок карточки (таймаут отрисовки)"

        g_lat, g_lon = self._get_current_coords()
        if lat and lon and g_lat and g_lon:
            dist = self._haversine(lat, lon, g_lat, g_lon)
            print(f">>> [GEO CHECK] Исходные: ({lat}, {lon}) | Карточка: ({g_lat}, {g_lon}) | Расстояние: {dist:.1f} км", flush=True)
            if dist > max_dist_km:
                return False, f"Отклонено гео-фильтром: карточка находится в {dist:.1f} км от исходной точки (лимит {max_dist_km:.0f} км)"
        else:
            print(f">>> [GEO WARNING] Проверка расстояния пропущена: исходные=({lat}, {lon}), получено с карты=({g_lat}, {g_lon})", flush=True)

        card_address = self._extract_card_address()
        combined_card_title = f"{title} (Адрес на карте: {card_address})" if card_address else title

        geo_context = address if address else search_region
        return ai_service.verify_place_match(
            place_name=place_name,
            original_name=original_name,
            geo_context=geo_context,
            card_title=combined_card_title
        )

    def _save_to_list(self, list_name: str, report=None) -> tuple[bool, bool, str]:
        """
        Универсальная подпроцедура сохранения открытой карточки в указанный список Google Maps.
        Возвращает: (success: bool, is_already_checked: bool, error_msg: str)
        """
        page = self.page
        found = False
        target_text_locator = None

        for page_attempt in range(2):
            if self.is_cancelled:
                return False, False, "Прервано пользователем"

            if page_attempt > 0:
                page.reload(wait_until="domcontentloaded", timeout=20000)

            card_panel = self._get_card_panel()
            save_btn = card_panel.locator(
                'button[data-value*="Сохран"], button[aria-label*="Сохран" i], '
                'button[data-value*="Save"], button[aria-label*="Save" i], '
                'button:has([data-icon="bookmark"])'
            ).first

            try:
                save_btn.wait_for(state="visible", timeout=8000)
            except Exception:
                continue

            btn_txt = save_btn.inner_text().strip().lower()
            aria_lbl = (save_btn.get_attribute("aria-label") or "").strip().lower()
            already_saved = any(w in btn_txt or w in aria_lbl for w in ["saved", "сохран"])

            if not already_saved:
                try:
                    page.wait_for_load_state("networkidle", timeout=4000)
                except Exception:
                    pass
                if self._wait_cancelled(2505):
                    return False, False, "Прервано пользователем"

            save_btn.click(force=True)
            target_text_locator = page.get_by_text(list_name, exact=True).first

            for _ in range(15):
                if self.is_cancelled:
                    return False, False, "Прервано пользователем"
                if target_text_locator.is_visible():
                    found = True
                    break
                if self._wait_cancelled(300):
                    return False, False, "Прервано пользователем"

            if found:
                break

            page.keyboard.press("Escape")
            self._wait_cancelled(600)

        if not found or not target_text_locator:
            return False, False, f"Список \"{list_name}\" не подгрузился"

        target_text_locator.scroll_into_view_if_needed()
        row_elem = target_text_locator.locator("xpath=ancestor::*[@aria-checked][1]")
        aria_val = row_elem.get_attribute("aria-checked") if row_elem.count() > 0 else None
        is_already_checked = (aria_val or "").lower() == "true"

        if is_already_checked:
            if report:
                report(f"Объект УЖЕ в списке \"{list_name}\", повторный клик отменен.")
            page.keyboard.press("Escape")
            self._wait_cancelled(500)
            return True, True, ""

        if report:
            report(f"Добавляем в список \"{list_name}\"...")
        target_text_locator.click(force=True)

        saved_toast = page.locator(f':text("Saved to {list_name}"), :text("Сохранено в {list_name}")').first
        card_badge = page.locator(f':text("Saved in {list_name}"), :text("Сохранено в {list_name}")').first

        saved_confirmed = False
        for _ in range(60):
            if self.is_cancelled:
                return False, False, "Прервано пользователем"
            if saved_toast.is_visible() or card_badge.is_visible():
                saved_confirmed = True
                break
            if self._wait_cancelled(250):
                return False, False, "Прервано пользователем"

        if target_text_locator.is_visible():
            page.keyboard.press("Escape")
            self._wait_cancelled(500)

        if not saved_confirmed and not card_badge.is_visible():
            return False, False, f"Не удалось подтвердить сохранение в список \"{list_name}\""

        if report:
            report(f"Успешно сохранено в \"{list_name}\"!")
        return True, False, ""

    def _add_or_update_note(self, list_name: str, guide_text: str, report=None) -> bool | None:
        """
        Гарантированно находит блок заметки для указанного списка и надёжно
        сохраняет текст гайда с достаточным таймаутом на запись в Google Maps.
        Возвращает:
          - True: заметка вставлена и подтверждена;
          - False: была попытка вставки, но сработал таймаут подтверждения;
          - None: заметка уже была заполнена ранее или поле ввода не найдено.
        """
        page = self.page
        card_panel = self._get_card_panel()
        self._wait_cancelled(800)

        # 0. Защита от случайного переключения табов: возвращаем Overview, если выбран Tickets/Reviews
        overview_tab = card_panel.locator('button[role="tab"]:has-text("Overview"), div[role="tab"]:has-text("Overview"), [role="tab"]:has-text("Обзор")').first
        try:
            if overview_tab.is_visible(timeout=500):
                if overview_tab.get_attribute("aria-selected") != "true":
                    overview_tab.click()
                    self._wait_cancelled(500)
        except Exception:
            pass

        # 1. Если список свернут в аккордеон ("Saved in ... & X more lists"), мягко кликаем по самому тексту
        more_lbl = card_panel.get_by_text(re.compile(r"more lists|еще \d+ спис", re.I)).first
        try:
            if more_lbl.is_visible(timeout=800):
                if report:
                    report("Раскрываем список сохраненных категорий...")
                more_lbl.click(force=True)
                self._wait_cancelled(600)
        except Exception:
            pass

        # 2. Ищем заголовок конкретного списка (например "Китай - Liaoning" или "World Must See")
        list_header = card_panel.locator(f':text("{list_name}")').first
        note_target = None

        if list_header.is_visible():
            candidate = list_header.locator("xpath=following::*[(self::input or self::textarea) and not(@type='hidden')][1]")
            if candidate.is_visible():
                note_target = candidate

        # Fallback для одиночного списка
        if not note_target or not note_target.is_visible():
            note_target = card_panel.locator('textarea, input[placeholder*="note" i], input[placeholder*="заметк" i]').first

        # Если поле ввода еще свернуто в кнопку 'Add a note'
        if not note_target or not note_target.is_visible():
            trigger_btn = card_panel.locator(
                f'button:has-text("{list_name}"), div[role="button"]:has-text("{list_name}"), '
                ':text("Add a note"), :text("Add note"), :text("Добавить заметку"), :text("Добавьте заметку")'
            ).first

            if trigger_btn.is_visible():
                trigger_btn.scroll_into_view_if_needed()
                trigger_btn.click(force=True)
                self._wait_cancelled(600)
                if list_header.is_visible():
                    candidate = list_header.locator("xpath=following::*[(self::input or self::textarea) and not(@type='hidden')][1]")
                    if candidate.is_visible():
                        note_target = candidate
                if not note_target or not note_target.is_visible():
                    note_target = card_panel.locator('textarea, input[placeholder*="note" i], input[placeholder*="заметк" i]').first

        try:
            note_target.wait_for(state="visible", timeout=3000)
        except Exception:
            pass

        if note_target and note_target.is_visible():
            note_target.scroll_into_view_if_needed()
            note_target.click(force=True)
            self._wait_cancelled(400)

            active_el = note_target
            try:
                focused = card_panel.locator('textarea:focus, input:focus').first
                if focused.is_visible():
                    active_el = focused
            except Exception:
                pass

            current_text = ""
            try:
                current_text = active_el.input_value().strip()
            except Exception:
                try:
                    current_text = active_el.inner_text().strip()
                except Exception:
                    pass

            if not current_text or current_text.lower() in ["add a note", "добавить заметку"]:
                if report:
                    report(f"7/7: Вставка заметки в список \"{list_name}\" ({len(guide_text)} зн.)...")

                clean_guide = guide_text.strip()

                # Помечаем заголовок этого списка, чтобы при 2+ открытых списках читать строго его textarea
                try:
                    card_panel.locator('[data-active-note-list="1"]').evaluate_all(
                        "els => els.forEach(el => el.removeAttribute('data-active-note-list'))"
                    )
                    if list_header.is_visible():
                        list_header.evaluate("el => el.setAttribute('data-active-note-list', '1')")
                except Exception:
                    pass

                # Вставляем текст через insert_text и добавляем Enter в конец как маркер сохранения
                active_el.click()
                page.keyboard.press("Control+A")
                page.keyboard.press("Backspace")
                self._wait_cancelled(150)

                page.keyboard.insert_text(clean_guide)
                page.keyboard.press("Enter")
                self._wait_cancelled(300)

                # Снимаем фокус с актуального элемента, чтобы Google Maps запустил сохранение
                page.evaluate("() => { if (document.activeElement) document.activeElement.blur(); }")

                if report:
                    report("7/7: Ожидание подтверждения сохранения (обрезка финального Enter)...")

                saved_ok = False
                for step_i in range(64):
                    if self.is_cancelled:
                        return False
                    try:
                        scoped_ta = card_panel.locator('[data-active-note-list="1"] >> xpath=following::textarea[1]')
                        if scoped_ta.count() > 0 and scoped_ta.first.is_visible():
                            target_ta = scoped_ta.first
                        else:
                            vis_tas = page.locator('textarea:visible')
                            target_ta = vis_tas.last if vis_tas.count() > 0 else None

                        if target_ta is not None:
                            val = target_ta.input_value()
                            if val and not val.endswith("\n") and len(val) >= min(20, len(clean_guide)):
                                saved_ok = True
                                break
                            if step_i == 4:
                                target_ta.evaluate("el => el.blur()")
                    except Exception:
                        pass
                    if self._wait_cancelled(250):
                        return False

                try:
                    card_panel.locator('[data-active-note-list="1"]').evaluate_all(
                        "els => els.forEach(el => el.removeAttribute('data-active-note-list'))"
                    )
                except Exception:
                    pass

                if report:
                    if saved_ok:
                        report(f"7/7: Заметка для \"{list_name}\" подтверждена сервером!")
                    else:
                        report(f"7/7: ⚠ Таймаут ожидания обрезки Enter (возможно, не сохранилось).")

                return saved_ok

        return None

    def _is_world_must_see(self, place_data: dict) -> bool:
        """
        Проверяет, заслуживает ли объект автодобавления в World Must See:
        рейтинг >= WORLD_MUST_SEE_MIN_RATING и целевой список не является World Must See.
        """
        primary_list = (place_data.get("list_name") or "").strip()
        if primary_list.lower() == "world must see":
            return False

        min_wms_rating = float(getattr(config, "WORLD_MUST_SEE_MIN_RATING", 9.0))
        rating_raw = place_data.get("rating") or place_data.get("personal_rating") or ""
        m = re.search(r'(\d+(?:\.\d+)?)', str(rating_raw))
        if not m:
            return False

        try:
            return float(m.group(1)) >= min_wms_rating
        except (ValueError, TypeError):
            return False

    def _add_to_world_must_see(self, place_data: dict, guide_text: str = "", report=None) -> tuple[bool, str]:
        """
        Сохраняет топовый объект в список World Must See, дополняет imported_list
        и дублирует туда заметку гайда.
        """
        must_see_list = "World Must See"
        min_wms_rating = float(getattr(config, "WORLD_MUST_SEE_MIN_RATING", 9.0))
        rating_raw = place_data.get("rating") or place_data.get("personal_rating") or ""
        m = re.search(r'(\d+(?:\.\d+)?)', str(rating_raw))
        rating_str = f" {m.group(1)}" if m else ""

        if report:
            report(f"★ Топовый объект (рейтинг{rating_str} ≥ {min_wms_rating:.1f})! Добавляем в \"{must_see_list}\"...")

        success, _, err = self._save_to_list(must_see_list, report=report)
        if success:
            curr_lists = [l.strip() for l in place_data.get("imported_list", "").split(",") if l.strip()]
            if must_see_list not in curr_lists:
                curr_lists.append(must_see_list)
                place_data["imported_list"] = ", ".join(curr_lists)

            # Дублируем заметку в World Must See
            wms_note_ok = None
            if guide_text:
                if report:
                    report(f"Дублируем заметку в \"{must_see_list}\"...")
                wms_note_ok = self._add_or_update_note(must_see_list, guide_text, report=report)

            return True, "NOTE_WARN" if wms_note_ok is False else must_see_list
        else:
            if report:
                report(f"⚠ Не удалось сохранить в \"{must_see_list}\": {err}")
            return False, err

    def process_item(self, place_data, status_cb=None) -> tuple[bool, str]:
        max_dist_km = float(getattr(config, "GEO_MAX_DISTANCE_KM", 50.0))

        if isinstance(place_data, dict):
            place_name = place_data.get("name", "")
            original_name = place_data.get("original_name", "")
            search_region = place_data.get("search_region", "")
            address = place_data.get("address", "")
            lat = float(place_data.get("lat") or 0.0)
            lon = float(place_data.get("lon") or 0.0)
            list_name = place_data.get("list_name", "Хочу посетить")
            guide_text = _strip_audit_block(place_data.get("rating_comment", ""))
            full_query = place_data.get("search_query", "").strip()
            validated_url = place_data.get("validated_url", "").strip()
            last_search_query = place_data.get("last_search_query", "").strip()
        else:
            place_name = str(place_data)
            original_name, search_region, address = "", "", ""
            lat, lon = 0.0, 0.0
            list_name, guide_text, full_query = "Хочу посетить", "", ""
            validated_url, last_search_query = "", ""

        if not full_query:
            query_parts = []
            if original_name:
                query_parts.append(original_name)
            if place_name and place_name != original_name:
                query_parts.append(place_name)
            full_query = " ".join(query_parts)

        def report(step_text: str):
            if status_cb:
                status_cb(step_text)
            print(f">>> [{place_name}] {step_text}", flush=True)

        try:
            self.is_cancelled = False
            report("Открытие браузера...")
            self.start()
            if self.is_cancelled:
                return False, "Прервано пользователем"

            page = self.page
            is_valid_match = False

            use_cached_url = bool(validated_url and last_search_query and (full_query == last_search_query))
            print(f">>> [CACHE DEBUG] full_query='{full_query}' | last_search_query='{last_search_query}' | validated_url='{validated_url[:60]}'", flush=True)

            if use_cached_url:
                report("Используем кэшированный URL карточки (минуем поиск)...")
                page.goto(validated_url, wait_until="domcontentloaded", timeout=30000)
                if self._wait_cancelled(2000):
                    return False, "Прервано пользователем"
                is_valid_match = True

            if not use_cached_url:
                encoded_base_query = urllib.parse.quote(full_query)
                report(f"1/7: Поиск на карте: '{full_query}'...")
                page.goto(f"https://www.google.com/maps/search/{encoded_base_query}?hl=en", wait_until="commit", timeout=30000)

                if self._wait_cancelled(2500):
                    return False, "Прервано пользователем"

                # Проверяем: это страница со списком результатов или сразу карточка?
                feed = page.locator('div[role="feed"], div[aria-label*="Results" i], div.m6QErb[aria-label]').first
                has_h1 = page.locator('h1.DUwDvf').first.is_visible(timeout=1500)
                is_feed_view = not has_h1 and (feed.is_visible(timeout=2000) or page.get_by_text(re.compile(r"^Results", re.I)).first.is_visible())

                if is_feed_view:
                    report("2/7: Выдача списком. Первичный отбор кандидатов...")
                    page.wait_for_timeout(600)

                    # Ищем карточки кандидатов универсально
                    link_locators = page.locator('a.hfpxzc, a[href*="/maps/place/"]').all()
                    if not link_locators:
                        return False, "Объект не найден на картах (пустая выдача)"

                    raw_candidates = []
                    seen_hrefs = set()
                    for idx, link in enumerate(link_locators[:6]):
                        try:
                            href = link.get_attribute("href") or ""
                            if not href or href in seen_hrefs:
                                continue
                            seen_hrefs.add(href)

                            card_block = link.locator("xpath=ancestor::div[contains(@class, 'bfdHYd') or contains(@class, 'i0jCxf') or contains(@class, 'THOPZb')][1]")
                            text_content = card_block.inner_text() if card_block.count() > 0 else link.inner_text()
                            primary_title = text_content.split("\n")[0].strip() if text_content else ""

                            raw_candidates.append({
                                "index": idx,
                                "href": href,
                                "title_hint": primary_title,
                                "snippet_raw": text_content
                            })
                        except Exception:
                            continue

                    report(f"Локальный осмотр кандидатов в DOM (всего: {len(raw_candidates)})...")
                    inspected = []

                    for cand in raw_candidates:
                        if self.is_cancelled:
                            return False, "Прервано пользователем"

                        page.goto(cand["href"], wait_until="commit", timeout=30000)
                        if self._wait_cancelled(1200):
                            return False, "Прервано пользователем"

                        g_lat, g_lon = self._get_current_coords(hint_url=cand.get("href", ""))

                        if lat and lon and g_lat and g_lon:
                            dist_pre = self._haversine(lat, lon, g_lat, g_lon)
                            if dist_pre > max_dist_km:
                                report(f"  -> Отсечено предфильтром по гео: '{cand['title_hint']}' слишком далеко ({dist_pre:.1f} км)")
                                continue
                        else:
                            report(f"  -> Координаты пока не считались, кандидат '{cand['title_hint']}' остается в отборе")

                        meta = self._inspect_current_card(lat, lon, hint_url=cand.get("href", ""))
                        meta.update(cand)
                        inspected.append(meta)

                    if not inspected:
                        return False, f"Все кандидаты отсечены гео-фильтром по расстоянию (>{max_dist_km:.0f} км)"

                    for cand in inspected:
                        pos_bonus = max(0, (4 - cand["index"]) * 3.0)
                        cand["quality_score"] += pos_bonus

                        cand_title = cand.get("card_title_opened") or cand.get("title_hint", "")
                        cand_cjk = cand.get("extracted_cjk", "")
                        cand_raw_card = cand.get("card_raw_text", "")
                        cand_snippet = cand.get("snippet_raw", "")

                        orig_sim = 0.0
                        if original_name:
                            orig_clean = original_name.strip()
                            if orig_clean in cand_raw_card or orig_clean in cand_title:
                                orig_sim = 1.0
                            elif cand_cjk and (orig_clean in cand_cjk or cand_cjk in orig_clean):
                                orig_sim = 0.95
                            else:
                                full_cjk_haystack = f"{cand_cjk} {cand_title} {cand_snippet}"
                                cjk_cov = _chinese_char_similarity(orig_clean, full_cjk_haystack)
                                str_ratio = difflib.SequenceMatcher(None, orig_clean, cand_title).ratio()
                                orig_sim = max(cjk_cov, str_ratio)

                        cand["orig_sim"] = orig_sim
                        cand["quality_score"] += orig_sim * 120.0

                        engl_sim = 0.0
                        if place_name:
                            p_clean = place_name.strip().lower()
                            title_lower = cand_title.lower()
                            p_main = p_clean.split()[0] if p_clean else ""
                            if p_main and p_main in title_lower:
                                engl_sim = 0.75
                            else:
                                engl_sim = difflib.SequenceMatcher(None, p_clean, title_lower).ratio()

                        cand["engl_sim"] = engl_sim
                        cand["quality_score"] += engl_sim * 40.0

                    inspected.sort(key=lambda x: x["quality_score"], reverse=True)

                    for c in inspected:
                        short_title = (c.get("card_title_opened") or c["title_hint"]).split("/")[0].strip()
                        cjk_disp = c.get("extracted_cjk") or "-"
                        report(
                            f"  -> '{short_title}' [{cjk_disp}]: {c['quality_score']:.1f} б "
                            f"(orig={c.get('orig_sim', 0):.2f}, rev={c['reviews_count']}, tel={c['has_phone']})"
                        )

                    best_cand = inspected[0]
                    chosen_title = best_cand.get("card_title_opened") or best_cand["title_hint"]
                    report(f"4/7: Выбран лидер по скорингу: '{chosen_title}' ({best_cand['quality_score']:.1f} б)")

                    # Гарантированно открываем карточку победителя
                    if page.url != best_cand["href"]:
                        page.goto(best_cand["href"], wait_until="commit", timeout=30000)

                    try:
                        page.locator('h1.DUwDvf').first.wait_for(state="visible", timeout=6000)
                    except Exception:
                        pass

                    self._wait_cancelled(1000)
                    is_valid_match = True

                else:
                    report("2/7: Объект открыт сразу без промежуточного списка. Проверка гео-фильтра...")
                    if self.is_cancelled:
                        return False, "Прервано пользователем"

                    g_lat, g_lon = self._get_current_coords()
                    if lat and lon and g_lat and g_lon:
                        dist = self._haversine(lat, lon, g_lat, g_lon)
                        print(f">>> [GEO CHECK] Исходные: ({lat}, {lon}) | Карточка: ({g_lat}, {g_lon}) | Расстояние: {dist:.1f} км", flush=True)
                        if dist > max_dist_km:
                            return False, f"Отклонено гео-фильтром: карточка находится в {dist:.1f} км от исходной точки (лимит {max_dist_km:.0f} км)"
                    else:
                        print(f">>> [GEO INFO] Точные координаты карточки не определены, проверка расстояния пропущена", flush=True)

                    report("4/7: Карточка открыта напрямую и принята!")
                    is_valid_match = True

            if not is_valid_match:
                return False, "Объект не прошел валидацию"

            if self.is_cancelled:
                return False, "Прервано пользователем"

            place_data["validated_url"] = page.url
            place_data["last_search_query"] = full_query

            # --- ШАГ 6/7: СОХРАНЕНИЕ В ОСНОВНОЙ СПИСОК ---
            report(f"6/7: Сохранение в основной список \"{list_name}\"...")
            save_ok, is_already_checked, save_err = self._save_to_list(list_name, report=report)
            if not save_ok:
                return False, save_err

            # --- ШАГ 7/7: РАБОТА С ЗАМЕТКОЙ ДЛЯ ОСНОВНОГО СПИСКА ---
            report(f"7/7: Сохранение заметки для \"{list_name}\"...")
            if not guide_text:
                guide_text = f"Объект: {place_name} ({search_region})"

            note_was_added = self._add_or_update_note(list_name, guide_text, report=report)
            if self.is_cancelled:
                return False, "Прервано пользователем"

            # --- АВТОДОБАВЛЕНИЕ ТОП-ОБЪЕКТОВ (9+) В 'World Must See' С ДУБЛИРОВАНИЕМ ЗАМЕТКИ ---
            wms_note_warn = False
            if self._is_world_must_see(place_data):
                wms_ok, wms_info = self._add_to_world_must_see(place_data, guide_text=guide_text, report=report)
                if wms_ok and wms_info == "NOTE_WARN":
                    wms_note_warn = True

            if is_already_checked:
                if note_was_added is True and not wms_note_warn:
                    return True, f"Уже был в списке '{list_name}', добавлена заметка"
                if note_was_added is False or wms_note_warn:
                    return True, f"⚠ Уже в '{list_name}', но заметка не подтверждена (проверить)"
                return True, f"Уже есть в списке '{list_name}'"

            if note_was_added is False or wms_note_warn:
                return True, f"⚠ Сохранено в '{list_name}', но заметка не подтверждена (проверить)"

            return True, f"Сохранено в '{list_name}'"

        except Exception as e:
            if self.is_cancelled or "closed" in str(e).lower():
                return False, "Прервано пользователем"
            return False, f"Исключение браузера: {e}"

        finally:
            self.stop()