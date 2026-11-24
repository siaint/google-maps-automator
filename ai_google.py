import hashlib
import logging
import time
from google import genai
from google.genai import types
from config import GEMINI_API_KEY

logger = logging.getLogger("ai_google")
client = genai.Client(api_key=GEMINI_API_KEY)

# Хранилище активных Explicit-кэшей раздельно по каждой модели:
# model_name -> {"cache_name": str, "prompt_hash": str, "expires_at": float}
_GUIDE_CACHES_BY_MODEL: dict[str, dict] = {}
_DISABLED_CACHE_MODELS: set[str] = set()


def cleanup_old_guide_caches(keep_names: set[str] | None = None):
    """Удаляет все устаревшие или осиротевшие кэши на сервере, кроме списка активных keep_names."""
    keep = keep_names or set()
    try:
        for c in client.caches.list():
            if c.name in keep:
                continue
            try:
                client.caches.delete(name=c.name)
                logger.info(f"🗑️ [AI-Cache] Удалён устаревший кэш: {c.name}")
            except Exception:
                pass
    except Exception as e:
        logger.debug(f"Не удалось получить список кэшей для очистки: {e}")


# Сразу зачищаем старые кэши при старте/перезапуске приложения
cleanup_old_guide_caches()


def extract_google_usage(resp) -> dict:
    """Извлекает метрики расхода токенов и поисковых запросов из ответа Google GenAI SDK."""
    usage = getattr(resp, "usage_metadata", None)
    raw_in_tok = getattr(usage, "prompt_token_count", 0) if usage else 0
    cached_tok = getattr(usage, "cached_content_token_count", 0) or 0
    cand_tok = getattr(usage, "candidates_token_count", 0) if usage else 0
    thoughts_tok = getattr(usage, "thoughts_token_count", 0) or 0

    g_meta = getattr(resp, "grounding_metadata", None)
    if not g_meta:
        candidates = getattr(resp, "candidates", [])
        if candidates:
            g_meta = getattr(candidates[0], "grounding_metadata", None)

    search_queries = []
    if g_meta:
        if hasattr(g_meta, "web_search_queries"):
            search_queries = g_meta.web_search_queries or []
        elif isinstance(g_meta, dict):
            search_queries = g_meta.get("web_search_queries", [])

    return {
        "raw_in_tok": raw_in_tok,
        "cached_tok": cached_tok,
        "out_tok": cand_tok,
        "thoughts_tok": thoughts_tok,
        "search_queries_count": len(search_queries),
    }


def get_or_create_guide_cache(model_name: str, skill_instruction: str) -> str | None:
    """
    Возвращает или создаёт Explicit Cache для конкретной модели.
    При переключении моделей сохраняет активные кэши других моделей, если текст промпта не менялся.
    """
    if model_name in _DISABLED_CACHE_MODELS:
        return None

    prompt_hash = hashlib.sha256(skill_instruction.encode("utf-8")).hexdigest()
    now = time.time()

    stale_models = [
        m for m, entry in _GUIDE_CACHES_BY_MODEL.items()
        if entry["prompt_hash"] != prompt_hash or now >= (entry["expires_at"] - 60)
    ]
    for m in stale_models:
        _GUIDE_CACHES_BY_MODEL.pop(m, None)

    existing = _GUIDE_CACHES_BY_MODEL.get(model_name)
    if existing:
        return existing["cache_name"]

    active_cache_names = {entry["cache_name"] for entry in _GUIDE_CACHES_BY_MODEL.values()}
    cleanup_old_guide_caches(keep_names=active_cache_names)

    ttl_seconds = 2700
    try:
        cached = client.caches.create(
            model=model_name,
            config=types.CreateCachedContentConfig(
                system_instruction=skill_instruction,
                ttl=f"{ttl_seconds}s",
            ),
        )
        _GUIDE_CACHES_BY_MODEL[model_name] = {
            "cache_name": cached.name,
            "prompt_hash": prompt_hash,
            "expires_at": now + ttl_seconds,
        }
        logger.info(f"💾 [AI-Cache] Создан Explicit Cache ({cached.name}) для {model_name} на 45 мин.")
        return cached.name
    except Exception as e:
        logger.warning(f"⚠️ [AI-Cache] Не удалось создать Explicit Cache для {model_name} (переходим на Implicit): {e}")
        if "too small" in str(e).lower() or "not supported" in str(e).lower() or "invalid" in str(e).lower():
            _DISABLED_CACHE_MODELS.add(model_name)
        return None


def _build_guide_config(model_name: str, skill_instruction: str, cache_name: str | None) -> types.GenerateContentConfig:
    is_gemini_4 = model_name.startswith("gemini-4")
    thinking_cfg = (
        types.ThinkingConfig(thinking_level="LOW")
        if is_gemini_4
        else types.ThinkingConfig(thinking_budget=512)
    )
    max_tokens = 8192 if is_gemini_4 else 4096

    if cache_name:
        return types.GenerateContentConfig(
            cached_content=cache_name,
            temperature=0,
            thinking_config=thinking_cfg,
            max_output_tokens=max_tokens,
        )
    return types.GenerateContentConfig(
        system_instruction=skill_instruction,
        temperature=0,
        thinking_config=thinking_cfg,
        max_output_tokens=max_tokens,
    )


def generate_guide(
    model_name: str,
    system_prompt: str,
    user_query: str,
    place_name: str,
    log_cb,
) -> tuple[str, str]:
    """Генерирует полный гайд строго через выбранную модель Google Gemini."""
    last_err = ""
    cache_name = get_or_create_guide_cache(model_name, system_prompt)
    config = _build_guide_config(model_name, system_prompt, cache_name)

    for attempt in range(1, 4):
        t0 = time.perf_counter()
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=user_query,
                config=config,
            )
            elapsed = time.perf_counter() - t0
            metrics = extract_google_usage(resp)
            log_cb(f"Гайд ({model_name}): {place_name}", elapsed, **metrics)

            text_resp = (resp.text or "").strip()

            finish_reason = ""
            candidates = getattr(resp, "candidates", [])
            if candidates:
                finish_reason = str(getattr(candidates[0], "finish_reason", ""))

            if len(text_resp) < 150 or "MAX_TOKENS" in finish_reason:
                last_err = f"Неполный ответ модели ({len(text_resp)} симв., finish_reason={finish_reason})"
                logger.warning(f"⚠️ Попытка {attempt} модели {model_name}: {last_err}")
                continue

            return text_resp, ""
        except Exception as e:
            elapsed = time.perf_counter() - t0
            last_err = str(e)
            logger.warning(f"Попытка {attempt} модели {model_name} завершилась ошибкой ({elapsed:.2f}s): {e}")

            if cache_name and ("cachedcontent" in last_err.lower() or "not found" in last_err.lower() or "404" in last_err):
                logger.info(f"🔄 [AI-Cache] Сброс неактуального кэша для {model_name} и повтор запроса...")
                _GUIDE_CACHES_BY_MODEL.pop(model_name, None)
                cache_name = None
                config = _build_guide_config(model_name, system_prompt, None)
                continue

            if "429" in last_err or "503" in last_err or "unavailable" in last_err.lower():
                time.sleep(attempt * 2)
                continue
            break

    return "", last_err


def generate_utility_text(
    operation_name: str,
    prompt: str,
    log_cb,
    system_instruction: str | None = None,
    temperature: float = 0.0,
    max_output_tokens: int = 450,
    thinking_budget: int | None = None,
    response_mime_type: str | None = None,
    model_name: str = "gemini-3.5-flash-lite",
) -> str:
    """Универсальный вызов дешёвой служебной модели Google для блиц-оценки, аудита, валидации и сжатия."""
    cfg_kwargs = {
        "temperature": temperature,
        "max_output_tokens": max_output_tokens,
    }
    if system_instruction:
        cfg_kwargs["system_instruction"] = system_instruction
    if thinking_budget is not None:
        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=thinking_budget)
    if response_mime_type:
        cfg_kwargs["response_mime_type"] = response_mime_type

    t0 = time.perf_counter()
    resp = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(**cfg_kwargs),
    )
    elapsed = time.perf_counter() - t0
    metrics = extract_google_usage(resp)
    log_cb(operation_name, elapsed, **metrics)
    return (resp.text or "").strip()