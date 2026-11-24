import json
import logging
import re
import time
import config
from config import GUIDE_PROMPT_FILE, AUDIT_PROMPT_FILE
from db import get_db
import ai_google
import ai_openai
import ai_deepseek
from geo_service import get_primary_lang_by_location
from pathlib import Path

logger = logging.getLogger("ai_service")

# Единый реестр моделей для полной генерации (источник правды для бэкенда и UI).
# В интерфейсе автоматически отображаются только те модели, для которых в config.py задан непустой API-ключ.
AVAILABLE_GUIDE_MODELS = [
    # --- Google Gemini ---
    {
        "id": "gemini-3.8-flash",
        "label": "Gemini 3.8 Flash (быстрая, кэш)",
        "provider": "google",
        "base_url": None,
        "key_attr": "GEMINI_API_KEY",
    },
    {
        "id": "gemini-3.8-pro",
        "label": "Gemini 3.8 Pro (макс. качество, кэш)",
        "provider": "google",
        "base_url": None,
        "key_attr": "GEMINI_API_KEY",
    },
    {
        "id": "gemini-4-hydrogen",
        "label": "Gemini 4 Hydrogen",
        "provider": "google",
        "base_url": None,
        "key_attr": "GEMINI_API_KEY",
    },
    {
        "id": "gemini-4-argon",
        "label": "Gemini 4 Argon",
        "provider": "google",
        "base_url": None,
        "key_attr": "GEMINI_API_KEY",
    },
    {
        "id": "gemini-4-carbon",
        "label": "Gemini 4 Carbon",
        "provider": "google",
        "base_url": None,
        "key_attr": "GEMINI_API_KEY",
    },
    {
        "id": "gemini-3.5-flash-lite",
        "label": "Gemini 3.5 Flash-Lite (эконом)",
        "provider": "google",
        "base_url": None,
        "key_attr": "GEMINI_API_KEY",
    },

    # --- DeepSeek (активируется при добавлении DEEPSEEK_API_KEY в config.py) ---
    {
        "id": "deepseek-v4-pro",
        "label": "DeepSeek V4 Pro",
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "key_attr": "DEEPSEEK_API_KEY",
        "thinking_effort": "low",
        "use_search": False,
    },
    {
        "id": "deepseek-v4-pro-search",
        "api_model": "deepseek-v4-pro",
        "label": "DeepSeek V4 Pro + Web Search",
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "key_attr": "DEEPSEEK_API_KEY",
        "thinking_effort": "low",
        "use_search": True,
    },
    {
        "id": "deepseek-flash",
        "label": "DeepSeek V4.1 Flash (ультра-эконом)",
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "key_attr": "DEEPSEEK_API_KEY",
        "thinking_effort": "none",
    },
    {
        "id": "deepseek-flash-search",
        "api_model": "deepseek-flash",
        "label": "DeepSeek V4.1 Flash + Web Search",
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "key_attr": "DEEPSEEK_API_KEY",
        "thinking_effort": "none",
        "use_search": True,
    },

    # --- OpenAI / ChatGPT (активируется при добавлении OPENAI_API_KEY в config.py) ---
    {
        "id": "gpt-6.1-terra",
        "label": "GPT-6.1 Terra (быстрая, кэш)",
        "provider": "openai",
        "base_url": None,
        "key_attr": "OPENAI_API_KEY",
        "thinking_effort": "medium",
    },
    {
        "id": "gpt-6.1-sol",
        "label": "GPT-6.1 Sol (макс. качество)",
        "provider": "openai",
        "base_url": None,
        "key_attr": "OPENAI_API_KEY",
        "thinking_effort": "medium",
    },

    # --- xAI Grok (активируется при добавлении XAI_API_KEY в config.py) ---
    {
        "id": "grok-4.3",
        "label": "Grok 4.3 (быстрая)",
        "provider": "deepseek",
        "base_url": "https://api.x.ai/v1",
        "key_attr": "XAI_API_KEY",
        "thinking_effort": "low",
    },
    {
        "id": "grok-4.7",
        "label": "Grok 4.7 (флагман)",
        "provider": "deepseek",
        "base_url": "https://api.x.ai/v1",
        "key_attr": "XAI_API_KEY",
        "thinking_effort": "low",
    },

    # --- OpenRouter (единый ключ ко всем моделям: OPENROUTER_API_KEY в config.py) ---
    {
        "id": "deepseek/deepseek-v4-pro",
        "label": "DeepSeek V4 Pro (OpenRouter)",
        "provider": "deepseek",
        "base_url": "https://openrouter.ai/api/v1",
        "key_attr": "OPENROUTER_API_KEY",
        "thinking_effort": "low",
    },
    {
        "id": "openai/gpt-6.1-terra",
        "label": "GPT-6.1 Terra (OpenRouter)",
        "provider": "deepseek",
        "base_url": "https://openrouter.ai/api/v1",
        "key_attr": "OPENROUTER_API_KEY",
        "thinking_effort": "low",
    },
]
DEFAULT_GUIDE_MODEL = "gemini-3.8-flash"

TOTAL_SEARCH_QUERIES = 0


def _format_anchor_rationale(raw_rationale: str, compact: bool = False) -> str:
    """Извлекает из rationale точную разбивку осей A/B/C, модификаторов и краткую суть."""
    text = (raw_rationale or "").strip()
    if not text:
        return ""

    m_a = re.search(r'Axis\s*A\s*:.*?->\s*(\d+(?:[.,]\d+)?)', text, re.IGNORECASE)
    m_b = re.search(r'Axis\s*B\s*:.*?->\s*(\d+(?:[.,]\d+)?)', text, re.IGNORECASE)
    m_c = re.search(r'Axis\s*C\s*:.*?->\s*(\d+(?:[.,]\d+)?)', text, re.IGNORECASE)

    parts = []
    if m_a and m_b and m_c:
        a_val = m_a.group(1).replace(",", ".")
        b_val = m_b.group(1).replace(",", ".")
        c_val = m_c.group(1).replace(",", ".")
        parts.append(f"Axes: A={a_val}, B={b_val}, C={c_val}")

        m_boost = re.search(r'(?m)^[ \t]*[-*•]?\s*Boosters\s*:\s*(.+)$', text, re.IGNORECASE)
        m_pen = re.search(r'(?m)^[ \t]*[-*•]?\s*Penalties\s*:\s*(.+)$', text, re.IGNORECASE)
        mods = []
        empty_vals = ("", "0", "0.0", "[0.0]", "[none: 0.0]", "[or 0.0]", "none")

        if m_boost:
            b_str = m_boost.group(1).strip()
            if b_str.lower() not in empty_vals:
                mods.append(b_str)
        if m_pen:
            p_str = m_pen.group(1).strip()
            if p_str.lower() not in empty_vals:
                mods.append(p_str)

        if mods and not compact:
            parts.append("Mods: " + "; ".join(mods))

        reasons = []
        for pat in (
            r'Axis\s*A\s*:\s*(.+?)\s*->',
            r'Axis\s*B\s*:\s*(.+?)\s*->',
            r'Axis\s*C\s*:\s*(.+?)\s*->',
        ):
            mr = re.search(pat, text, re.IGNORECASE)
            if mr:
                reasons.append(mr.group(1).strip())
        if reasons:
            summary = "; ".join(reasons)
            if compact and len(summary) > 120:
                summary = summary[:120].rstrip(" ,.;") + "…"
            parts.append(summary)

        return " | ".join(parts)

    clean = " ".join(
        line.strip().lstrip("-*• ")
        for line in text.splitlines()
        if line.strip()
    )
    if compact and len(clean) > 120:
        clean = clean[:120].rstrip(" ,.;") + "…"
    return clean


def _build_calibration_anchors_list(compact: bool = False) -> tuple[str, int]:
    """Возвращает (нумерованный список эталонов из БД, количество активных эталонов)."""
    try:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT name, original_name, location, category, target_score, rationale
            FROM rating_anchors
            WHERE is_active = 1
            ORDER BY target_score DESC, id ASC
        """)
        rows = cursor.fetchall()
        conn.close()
    except Exception as e:
        logger.warning(f"Не удалось загрузить эталоны оценки из БД: {e}")
        return "", 0

    if not rows:
        return "", 0

    categories = sorted({(r["category"] or "").strip() for r in rows if (r["category"] or "").strip()})
    cat_header = f"Available categories (choose strictly one): {', '.join(categories)}\n\n" if categories else ""

    lines = []
    for idx, r in enumerate(rows, 1):
        orig = f" ({r['original_name']})" if r["original_name"] else ""
        loc = f" [{r['location']}]" if r["location"] else ""
        cat = f" <{r['category'].strip()}>" if (r["category"] or "").strip() else ""
        score = float(r["target_score"])
        rationale_str = _format_anchor_rationale(r["rationale"] or "", compact=compact)

        if compact:
            lines.append(f"{idx}. {r['name']}{orig}{loc}{cat} = {score:.1f} ({rationale_str})")
        else:
            lines.append(f"{idx}. {r['name']}{orig}{loc}{cat} = {score:.1f} — {rationale_str}")

    return cat_header + "\n".join(lines), len(rows)


def _assemble_system_prompt(template_path: Path, compact_anchors: bool = False, save_debug_name: str = "") -> tuple[str, int]:
    """
    Читает шаблон системного промпта и подставляет {{CALIBRATION_ANCHORS}} в самый конец
    для максимальной эффективности префиксного кэширования.
    """
    raw_template = template_path.read_text(encoding="utf-8").strip()
    anchors_list, count = _build_calibration_anchors_list(compact=compact_anchors)

    if "{{CALIBRATION_ANCHORS}}" in raw_template:
        if anchors_list:
            final_prompt = raw_template.replace("{{CALIBRATION_ANCHORS}}", anchors_list)
        else:
            # Если эталонов нет — убираем пустой блок калибровки из хвоста промпта
            final_prompt = re.sub(
                r'\n*=== CALIBRATION SCALE[\s\S]*?\{\{CALIBRATION_ANCHORS\}\}\s*$',
                '',
                raw_template,
            ).strip()
            # И убираем строку ANCHOR_MATCH из футера, чтобы не ссылаться на пустой список эталонов
            final_prompt = re.sub(
                r'\n*[ \t]*-?[ \t]*ANCHOR_MATCH\s*:[^\n]*',
                '',
                final_prompt,
            ).strip()
    else:
        final_prompt = f"{raw_template}\n\n{anchors_list}".strip() if anchors_list else raw_template

    if save_debug_name:
        try:
            debug_path = Path("logs") / save_debug_name
            debug_path.parent.mkdir(parents=True, exist_ok=True)
            debug_path.write_text(final_prompt, encoding="utf-8")
        except Exception as e:
            logger.warning(f"Не удалось сохранить {save_debug_name}: {e}")

    return final_prompt, count


def get_enabled_guide_models() -> list[dict]:
    """Возвращает только те модели, для которых в config задан непустой API-ключ."""
    enabled = []
    for m in AVAILABLE_GUIDE_MODELS:
        key_attr = m.get("key_attr", "")
        api_key = str(getattr(config, key_attr, "") or "").strip()
        if api_key:
            enabled.append({
                "id": m["id"],
                "label": m["label"],
                "provider": m["provider"],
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
):
    """Унифицированный логгер расхода токенов для всех движков."""
    global TOTAL_SEARCH_QUERIES

    fresh_in_tok = max(0, raw_in_tok - cached_tok)
    real_total_tok = fresh_in_tok + thoughts_tok + out_tok
    TOTAL_SEARCH_QUERIES += search_queries_count

    cache_info = f" (кэш={cached_tok})" if cached_tok > 0 else " (кэш=0)"
    thoughts_part = f"thoughts={thoughts_tok}, " if thoughts_tok > 0 else ""

    logger.info(
        f"⚡ [{operation_name}] {elapsed:.2f}s | "
        f"Токены: вход={fresh_in_tok}{cache_info}, {thoughts_part}выход={out_tok}, всего={real_total_tok} | "
        f"Search: {search_queries_count} (сессия: {TOTAL_SEARCH_QUERIES})"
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

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    try:
        return json.loads(text, strict=False)
    except json.JSONDecodeError:
        pass

    try:
        cleaned = re.sub(r'(?<!\\)"(?=(?:[^"]*"[^"]*")*[^"]*$)', r'\"', text)
        return json.loads(cleaned, strict=False)
    except Exception as e:
        logger.error(f"Сырой сломанный ответ модели (первые 400 символов): {text[:400]}")
        raise e


def _parse_and_assemble_guide(raw_text: str, place_name: str = "") -> tuple[str, str, float, float]:
    """
    Разделяет ответ модели на основной текст и блок аудита, собирает заголовок из TITLE_*,
    извлекает рейтинг и вердикт, вклеивает их в основной текст и возвращает
    (clean_guide, audit_part, personal_rating, global_rating).
    """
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

    # 0. Собираем заголовок из полей TITLE_ORIG / TITLE_TRANSLIT / TITLE_RU и ставим в самое начало
    if audit_part:
        def _extract_audit_field(key: str) -> str:
            escaped_key = key.replace("_", r"\\?_")
            m = re.search(
                rf'(?m)^[ \t]*[-*•]?[ \t]*\**\s*{escaped_key}\s*\**\s*[:\-–—]\s*\**\s*(.+)$',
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

        t_orig = _extract_audit_field("TITLE_ORIG")
        t_translit = _extract_audit_field("TITLE_TRANSLIT")
        t_ru = _extract_audit_field("TITLE_RU") or place_name.strip()

        if t_ru:
            parens_items = []
            for item in (t_orig, t_translit):
                if (
                    item
                    and item.lower() != t_ru.lower()
                    and not any(item.lower() == existing.lower() for existing in parens_items)
                ):
                    parens_items.append(item)

            assembled_title = f"{t_ru} ({' / '.join(parens_items)})" if parens_items else t_ru
            guide_part = f"{assembled_title}\n\n{guide_part}"

    # 1. Извлекаем личный рейтинг (приоритет — блок аудита)
    personal_rating = 0.0
    score_patterns = [
        r'(?:SCORE|Final\s*Score|Личный\s*рейтинг|Personal\s*Rating)\s*\**\s*[:\-–—]\s*\**\s*(\d+(?:[.,]\d+)?)\s*\**',
        r'(?:^|\n)\s*\**Рейтинг\**\s*:\s*\**\s*(\d+(?:[.,]\d+)?)\s*\**',
    ]
    for source in (audit_part, guide_part):
        if not source:
            continue
        for pat in score_patterns:
            m = re.search(pat, source, re.IGNORECASE)
            if m:
                try:
                    val = float(m.group(1).replace(",", "."))
                    if 1.0 <= val <= 10.0:
                        personal_rating = val
                        break
                except ValueError:
                    pass
        if personal_rating > 0.0:
            break

    # 2. Извлекаем глобальный рейтинг (если модель его вывела)
    global_rating = 0.0
    m_gr = re.search(
        r'(?:GLOBAL\s*SCORE|Глобальный\s*рейтинг|Global\s*Rating)\s*\**\s*[:\-–—]\s*\**\s*(\d+(?:[.,]\d+)?)\s*\**',
        raw_text,
        re.IGNORECASE,
    )
    if m_gr:
        try:
            val = float(m_gr.group(1).replace(",", "."))
            if 1.0 <= val <= 10.0:
                global_rating = val
        except ValueError:
            pass

    # 3. Извлекаем VERDICT из блока аудита
    verdict_text = ""
    if audit_part:
        verdict_matches = list(
            re.finditer(
                r'(?:^|\n)[ \t]*[-*•]?[ \t]*\**\s*(?:VERDICT|Verdict|Вердикт)\s*\**\s*[:\-–—]\s*\**\s*(.+)',
                audit_part,
                re.IGNORECASE,
            )
        )
        if verdict_matches:
            verdict_text = verdict_matches[-1].group(1).strip().rstrip("*")

    # 4. Вклеиваем **Рейтинг:** X.X сразу после первой строки (названия объекта), если цифры там ещё нет
    if personal_rating > 0.0 and not re.search(r'(?:^|\n)\s*\**Рейтинг\**\s*:\s*\**\s*\d', guide_part, re.IGNORECASE):
        rating_line = f"**Рейтинг:** {personal_rating:.1f}"
        lines = guide_part.split("\n", 1)
        if len(lines) == 2:
            guide_part = f"{lines[0].strip()}\n{rating_line}\n\n{lines[1].lstrip()}"
        else:
            guide_part = f"{guide_part}\n{rating_line}"

    # 5. Вклеиваем Вердикт в конец **Практическая информация** (если его там ещё нет)
    if verdict_text and not re.search(r'(?:Вердикт|Verdict)\s*\**\s*:', guide_part, re.IGNORECASE):
        guide_part = f"{guide_part.rstrip()}\n- **Вердикт:** {verdict_text}"

    return guide_part.strip(), audit_part, personal_rating, global_rating


def quick_audit_attraction(place_name: str, region: str = "", original_name: str = "", address: str = "") -> dict:
    if not AUDIT_PROMPT_FILE.exists():
        err_msg = f"Ошибка: файл промпта аудита {AUDIT_PROMPT_FILE.name} не найден"
        logger.error(err_msg)
        return {"personal_rating": 0.0, "global_rating": 0.0, "comment": err_msg}

    audit_instruction = AUDIT_PROMPT_FILE.read_text(encoding="utf-8").strip()

    orig_part = f' (original name: "{original_name}")' if original_name else ''
    addr_part = f', address: "{address}"' if address else f', region: "{region}"'
    user_query = f'Target place: "{place_name}"{orig_part}{addr_part}. Provide quick audit.'

    try:
        text_resp = ai_google.generate_utility_text(
            operation_name=f"Экспресс-аудит: {place_name}",
            prompt=user_query,
            log_cb=log_usage_metrics,
            system_instruction=audit_instruction,
            temperature=0.0,
            max_output_tokens=180,
        )
    except Exception as e:
        logger.error(f"Ошибка экспресс-аудита для '{place_name}': {e}")
        return {"personal_rating": 0.0, "global_rating": 0.0, "comment": f"Ошибка AI: {e}"}

    personal_rating = 0.0
    global_rating = 0.0

    m_pr = re.search(r'(?:личный\s+рейтинг|personal\s+rating)[:\s*]*(\d+(?:\.\d+)?)', text_resp, re.IGNORECASE)
    if m_pr:
        try:
            val = float(m_pr.group(1))
            if 1.0 <= val <= 10.0:
                personal_rating = val
        except (ValueError, TypeError):
            pass

    m_gr = re.search(r'(?:глобальный\s+рейтинг|global\s+rating)[:\s*]*(\d+(?:\.\d+)?)', text_resp, re.IGNORECASE)
    if m_gr:
        try:
            val = float(m_gr.group(1))
            if 1.0 <= val <= 10.0:
                global_rating = val
        except (ValueError, TypeError):
            pass

    return {
        "personal_rating": personal_rating,
        "global_rating": global_rating,
        "comment": text_resp
    }


def rate_attraction(
    place_name: str,
    region: str = "",
    original_name: str = "",
    full_description: bool = False,
    address: str = "",
    status_cb=None,
    model_name: str = DEFAULT_GUIDE_MODEL,
    local_location: str = "",
) -> dict:
    def report(msg):
        if status_cb:
            status_cb(msg)
        logger.info(f"  [AI-Guide] {msg}")

    if not GUIDE_PROMPT_FILE.exists():
        err_msg = f"Ошибка: файл гайда {GUIDE_PROMPT_FILE.name} не найден"
        logger.error(err_msg)
        return {"personal_rating": 0.0, "global_rating": 0.0, "comment": err_msg}

    skill_instruction, anchors_count = _assemble_system_prompt(
        GUIDE_PROMPT_FILE,
        compact_anchors=False,
        save_debug_name="last_system_prompt.txt",
    )

    loc_val = address if address else region
    selected_model = (model_name or DEFAULT_GUIDE_MODEL).strip()
    model_meta = next((m for m in AVAILABLE_GUIDE_MODELS if m["id"] == selected_model), None)
    provider = model_meta["provider"] if model_meta else "google"

    # В user_query передаём только конкретные данные объекта — все общие инструкции уже в system_prompt (кэшируются)
    loc_display = f"{loc_val} ({local_location})" if (local_location and loc_val) else (loc_val or local_location)
    loc_prefix = f'Location: "{loc_display}". ' if loc_display else ''
    orig_part = f' (original name: "{original_name}")' if original_name else ''
    user_query = f'{loc_prefix}Target place: "{place_name}"{orig_part}.'

    logger.info(
        f"📤 [AI-Prompt: {place_name}] Провайдер: {provider} | Модель: {selected_model} | "
        f"Эталонов: {anchors_count} | Запрос: {user_query}"
    )
    report(f"Генерация подробного описания ({selected_model})...")

    if provider == "google":
        text_resp, last_err = ai_google.generate_guide(
            model_name=selected_model,
            system_prompt=skill_instruction,
            user_query=user_query,
            place_name=place_name,
            log_cb=log_usage_metrics,
        )
    elif provider == "openai":
        key_attr = model_meta.get("key_attr", "") if model_meta else ""
        api_key = str(getattr(config, key_attr, "") or "").strip()
        thinking_effort = model_meta.get("thinking_effort", "low") if model_meta else "low"

        text_resp, last_err = ai_openai.generate_guide(
            model_name=selected_model,
            system_prompt=skill_instruction,
            user_query=user_query,
            place_name=place_name,
            api_key=api_key,
            log_cb=log_usage_metrics,
            thinking_effort=thinking_effort,
        )
    elif provider == "deepseek":
        key_attr = model_meta.get("key_attr", "") if model_meta else ""
        api_key = str(getattr(config, key_attr, "") or "").strip()
        api_model = model_meta.get("api_model", selected_model) if model_meta else selected_model
        use_search = bool(model_meta.get("use_search", False)) if model_meta else False

        loc_parts = []
        if loc_val:
            for p in loc_val.split(","):
                clean_p = p.strip()
                if clean_p and clean_p.lower() not in [x.lower() for x in loc_parts]:
                    loc_parts.append(clean_p)
        admin_parts = loc_parts[1:4] if len(loc_parts) > 1 else loc_parts
        clean_geo = " ".join(admin_parts)
        geo_for_search = local_location.strip() if local_location.strip() else clean_geo

        if original_name:
            search_q = f"{geo_for_search} {original_name}".strip()
            fallback_q = f"{place_name} {clean_geo}".strip()
        else:
            search_q = f"{place_name} {clean_geo}".strip()
            fallback_q = place_name.strip()

        search_lang = get_primary_lang_by_location(loc_val)

        text_resp, last_err = ai_deepseek.generate_guide(
            model_name=api_model,
            system_prompt=skill_instruction,
            user_query=user_query,
            place_name=place_name,
            api_key=api_key,
            log_cb=log_usage_metrics,
            base_url=(model_meta.get("base_url") if model_meta else None) or "[https://api.deepseek.com](https://api.deepseek.com)",
            thinking_effort=(model_meta.get("thinking_effort") if model_meta else None) or "low",
            use_search=use_search,
            search_query=search_q,
            fallback_search_query=fallback_q,
            search_lang=search_lang,
        )
    else:
        return {
            "personal_rating": 0.0,
            "global_rating": 0.0,
            "comment": f"Ошибка AI: неизвестный провайдер '{provider}'"
        }

    if not text_resp:
        logger.error(f"Ошибка генерации для '{place_name}': {last_err}")
        return {
            "personal_rating": 0.0,
            "global_rating": 0.0,
            "comment": f"Ошибка AI: {last_err}"
        }

    clean_guide, audit_part, personal_rating, global_rating = _parse_and_assemble_guide(text_resp, place_name=place_name)

    should_compress = (
        full_description
        and (len(clean_guide) > 4000)
        and (personal_rating == 0.0 or personal_rating >= 5.5)
    )

    if should_compress:
        report(f"Текст превысил лимит ({len(clean_guide)} зн.). Сокращаем текст (второй проход)...")
        compress_prompt = f"""
Compress the following text about "{place_name}" to strictly under 4000 characters total (reduce by ~15-20%).
Preserve the exact template structure, key facts, ratings, and practical info, trimming only redundant descriptions and filler words.

CRITICAL: Output ONLY the final Markdown text. No preamble, commentary, or closing remarks. Start immediately with the site name.

Text:
{clean_guide}
"""
        for attempt in range(1, 3):
            try:
                comp_text = ai_google.generate_utility_text(
                    operation_name=f"Сжатие текста: {place_name}",
                    prompt=compress_prompt,
                    log_cb=log_usage_metrics,
                    temperature=0.2,
                    max_output_tokens=1500,
                )
                if comp_text:
                    clean_guide = comp_text.strip()
                    report(f"Текст успешно сокращен до {len(clean_guide)} символов.")
                    break
            except Exception as e:
                logger.error(f"Ошибка при сжатии текста (попытка {attempt}): {e}")
                if attempt == 2:
                    report("Не удалось выполнить сжатие, используется оригинальный текст.")
    elif full_description and len(clean_guide) > 4050:
        report(f"Объект имеет рейтинг {personal_rating} (< 6.0). Пропуск сжатия длинного текста.")

    full_comment = f"{clean_guide}\n\n===AUDIT===\n{audit_part}" if audit_part else clean_guide

    return {
        "personal_rating": personal_rating,
        "global_rating": global_rating,
        "comment": full_comment,
    }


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

    for attempt in range(1, 3):
        try:
            raw_reply = ai_google.generate_utility_text(
                operation_name=f"Валидация карточки: {place_name}",
                prompt=prompt,
                log_cb=log_usage_metrics,
                temperature=0.0,
                max_output_tokens=40,
                response_mime_type="application/json",
            )
            data = _safe_parse_json(raw_reply) if raw_reply else {}
            is_matched = bool(data.get("is_match", False))
            reason = data.get("reason", "OK" if is_matched else "Rejected by AI")

            logger.info(f"🔎 [AI-Validation: {place_name}] Результат: match={is_matched} | Причина: '{reason}' | Ответ: {raw_reply}")
            return is_matched, reason
        except Exception as e:
            logger.warning(f"Ошибка попытки {attempt} валидации: {e}")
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
        "Output ONLY lines in format: ID|RATING|SHORT_REASON_UNDER_8_WORDS"
    )

    try:
        raw_text = ai_google.generate_utility_text(
            operation_name="Блиц-оценка пачки",
            prompt="\n".join(lines),
            log_cb=log_usage_metrics,
            system_instruction=blitz_system_instruction,
            temperature=0.0,
            max_output_tokens=450,
        )

        results_by_id = {}
        for line in raw_text.splitlines():
            parts = [x.strip() for x in line.split("|", 2)]
            if len(parts) >= 2 and parts[0].isdigit():
                try:
                    results_by_id[int(parts[0])] = (
                        float(parts[1]),
                        parts[2] if len(parts) > 2 else "",
                    )
                except ValueError:
                    continue

        structured_results = []
        for idx, p in enumerate(places, 1):
            rating, reason = results_by_id.get(idx, (0.0, ""))
            structured_results.append({
                "name": p.get("name", ""),
                "rating": rating,
                "reason": reason,
            })
        return structured_results

    except Exception as e:
        logger.error(f"Ошибка пакетной блиц-оценки: {e}")
        return []