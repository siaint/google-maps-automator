import json
import logging
import time
import urllib.error
import urllib.request
from openai import OpenAI

logger = logging.getLogger("ai_deepseek")

try:
    from babel import Locale as _BabelLocale
except ImportError:
    _BabelLocale = None

_LOCAL_SEARCH_HINTS: dict[str, str] = {
    "zh": "景区介绍 历史沿革 建筑特色 规模 级别 文物保护",
    "ja": "観光案内 歴史 建築 概要 文化財 見どころ",
    "ko": "관광 안내 역사 건축 개요 문화재 특징",
    "es": "guía turística historia arquitectura patrimonio descripción",
    "el": "τουριστικός οδηγός ιστορία αρχιτεκτονική αξιοθέατα μνημείο",
    "de": "Reiseführer Geschichte Architektur Beschreibung Kulturdenkmal",
    "fr": "guide touristique histoire architecture patrimoine description",
    "it": "guida turistica storia architettura patrimonio descrizione",
    "pt": "guia turístico história arquitetura património descrição",
    "tr": "gezi rehberi tarih mimari tanıtım kültürel miras",
    "ru": "туристическая справка история архитектура описание достопримечательность",
    "en": "tourist guide history architecture overview landmark heritage",
}


def _build_search_intent(query: str, lang_code: str) -> str:
    code = (lang_code or "en").lower()
    hint = _LOCAL_SEARCH_HINTS.get(code)
    if hint:
        return f"{query} {hint}".strip()
    # Если выпал редкий язык (например, армянский 'hy', тайский 'th', польский 'pl'):
    lang_name = ""
    if _BabelLocale is not None:
        try:
            lang_name = _BabelLocale.parse("en").languages.get(code, "")
        except Exception:
            pass
    if lang_name:
        return f"{query} ({lang_name} local encyclopedia history architecture guide)".strip()
    return f"{query} tourist guide history architecture overview landmark heritage".strip()



_CLIENTS_CACHE: dict[tuple[str, str | None], OpenAI] = {}


def _get_client(api_key: str, base_url: str | None = "https://api.deepseek.com") -> OpenAI:
    cache_key = (api_key, base_url)
    client = _CLIENTS_CACHE.get(cache_key)
    if client is None:
        client = OpenAI(api_key=api_key, base_url=base_url)
        _CLIENTS_CACHE[cache_key] = client
    return client


def _call_deepseek_search_api(
    api_key: str,
    query: str,
    user_prompt: str = "",
    count: int = 6,
) -> tuple[list[dict], bool]:
    """Выполняет одиночный POST-запрос к /v1/tools/search.
    Возвращает (список результатов, был_ли_успешный_тарифицируемый_ответ).
    """
    clean_query = " ".join(query.split())[:128].strip()
    if not clean_query:
        return [], False

    payload_dict: dict = {
        "query": clean_query,
        "count": max(1, min(count, 50)),
        "need_content": True,
    }
    if user_prompt:
        payload_dict["user_prompt"] = " ".join(user_prompt.split())[:128]

    req = urllib.request.Request(
        "https://api.deepseek.com/v1/tools/search",
        data=json.dumps(payload_dict, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            results = data if isinstance(data, list) else data.get("results", [])
            if not results:
                return [], False  # пустые ответы не тарифицируются
            return results, True
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="ignore")[:200]
        except Exception:
            pass
        logger.warning(f"⚠️ DeepSeek Search HTTP {e.code} для '{clean_query}': {body}")
        return [], False
    except Exception as e:
        logger.warning(f"⚠️ DeepSeek Search ошибка для '{clean_query}': {e}")
        return [], False


def _fetch_web_context(
    api_key: str,
    primary_query: str,
    fallback_query: str = "",
    user_prompt: str = "",
    search_lang: str = "en",
) -> tuple[str, int]:
    """Делает 1 результативный поиск (с бесплатным фолбэком при пустом ответе)
    и форматирует выжимки для вставки в промпт.
    """
    results, billed = _call_deepseek_search_api(
        api_key=api_key,
        query=primary_query,
        user_prompt=user_prompt,
        count=8,
    )
    searches_count = 1 if billed else 0

    if not results and fallback_query and fallback_query != primary_query:
        results, billed_fb = _call_deepseek_search_api(
            api_key=api_key,
            query=fallback_query,
            user_prompt=user_prompt,
            count=8,
        )
        if billed_fb:
            searches_count += 1

    if not results:
        return "", searches_count

    # Для материкового Китая сдвигаем международный trip.com в хвост выдачи
    if search_lang == "zh":
        results = sorted(
            results,
            key=lambda r: "trip.com" in (r.get("url") or r.get("site_name") or "").lower(),
        )

    # Отбираем наиболее релевантные результаты (rerank_score >= 1.2 или топ-5)
    filtered = [r for r in results if float(r.get("rerank_score", 2.0)) >= 1.2][:5]
    if not filtered:
        filtered = results[:4]

    lines = []
    for idx, item in enumerate(filtered, 1):
        title = (item.get("title") or "").strip()
        site = (item.get("site_name") or "").strip()
        raw_content = (item.get("content") or item.get("summary") or item.get("snippet") or "").strip()
        summary = raw_content[:1200]
        date_str = (item.get("date") or "")[:10]
        if summary:
            meta = ", ".join(p for p in [site, date_str] if p)
            header = f"[{idx}] {title}" + (f" ({meta})" if meta else "")
            lines.append(f"{header}\n{summary}")

    logger.info(f"🔍 [DeepSeek Search] '{primary_query}' -> найдено {len(filtered)} шт.: {[r.get('title', '')[:40] for r in filtered]}")

    return "\n\n".join(lines), searches_count


def generate_guide(
    model_name: str,
    system_prompt: str,
    user_query: str,
    place_name: str,
    api_key: str,
    log_cb,
    base_url: str | None = "https://api.deepseek.com",
    thinking_effort: str = "low",
    use_search: bool = False,
    search_query: str = "",
    fallback_search_query: str = "",
    search_lang: str = "en",
) -> tuple[str, str]:
    """Генерирует путеводитель через DeepSeek API с опциональным Search API."""
    if not api_key:
        return "", f"Не задан API-ключ для модели {model_name}"

    search_count = 0
    final_user_query = user_query

    if use_search and base_url and "api.deepseek.com" in base_url:
        q_main = (search_query or place_name).strip()
        web_context, search_count = _fetch_web_context(
            api_key=api_key,
            primary_query=q_main,
            fallback_query=fallback_search_query.strip(),
            user_prompt=_build_search_intent(q_main, search_lang),
            search_lang=search_lang,
        )

        if web_context:
            final_user_query = (
                f"{user_query}\n\n"
                f"=== ДАННЫЕ ИЗ ВЕБ-ПОИСКА (используй для сверки фактов, статуса 2A-5A, охраны памятников, истории и точек интереса) ===\n"
                f"{web_context}"
            )

    client = _get_client(api_key, base_url=base_url)

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": final_user_query},
    ]

    kwargs: dict = {
        "model": model_name,
        "messages": messages,
        "max_tokens": 8192,
    }

    if thinking_effort == "none":
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        kwargs["temperature"] = 0  # Жестко снижаем разброс оценок
    else:
        kwargs["extra_body"] = {"thinking": {"type": "enabled"}}
        if thinking_effort in ("low", "medium", "high", "max"):
            kwargs["reasoning_effort"] = thinking_effort

    t0 = time.perf_counter()
    try:
        response = client.chat.completions.create(**kwargs)
        duration_sec = time.perf_counter() - t0

        text = ""
        if response.choices:
            text = (response.choices[0].message.content or "").strip()

        if not text:
            return "", f"Модель {model_name} вернула пустой ответ"

        usage = getattr(response, "usage", None)
        prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
        completion_tokens = getattr(usage, "completion_tokens", 0) or 0

        cached_tokens = 0
        prompt_details = getattr(usage, "prompt_tokens_details", None)
        if prompt_details is not None:
            cached_tokens = getattr(prompt_details, "cached_tokens", 0) or 0
        else:
            cached_tokens = getattr(usage, "prompt_cache_hit_tokens", 0) or 0

        thoughts_tokens = 0
        comp_details = getattr(usage, "completion_tokens_details", None)
        if comp_details is not None:
            thoughts_tokens = getattr(comp_details, "reasoning_tokens", 0) or 0

        output_tokens = max(0, completion_tokens - thoughts_tokens)

        op_label = (
            f"Гайд ({model_name}+search): {place_name}"
            if search_count
            else f"Гайд ({model_name}): {place_name}"
        )
        log_cb(
            operation_name=op_label,
            elapsed=duration_sec,
            raw_in_tok=prompt_tokens,
            cached_tok=cached_tokens,
            out_tok=output_tokens,
            thoughts_tok=thoughts_tokens,
            search_queries_count=search_count,
        )

        return text, ""
    except Exception as e:
        logger.error(f"Ошибка при вызове DeepSeek ({model_name}): {e}")
        return "", f"Ошибка API DeepSeek ({model_name}): {e}"