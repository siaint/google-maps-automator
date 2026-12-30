import hashlib
import logging
import time
import httpx
from google import genai
from google.genai import types
import config
from config import GEMINI_API_KEY

from settings_service import get_http_proxy_url

logger = logging.getLogger("ai_google")

_CLIENT: genai.Client | None = None
_CLIENT_PROXY_URL: str | None = "__UNSET__"

_GUIDE_CACHES_BY_MODEL: dict[str, dict] = {}
_DISABLED_CACHE_UNTIL: dict[str, float] = {}
_CACHE_RETRY_COOLDOWN_SEC = 24 * 3600


def _norm_model_key(model_name: str) -> str:
    return (model_name or "").strip().lower()


def _is_cache_disabled(model_key: str, now: float) -> bool:
    until = _DISABLED_CACHE_UNTIL.get(model_key)
    if until is None:
        return False
    if now >= until:
        _DISABLED_CACHE_UNTIL.pop(model_key, None)
        return False
    return True


def _is_transient_cache_err(err_text: str) -> bool:
    s = (err_text or "").lower()
    return any(tok in s for tok in ("429", "503", "500", "unavailable", "resource_exhausted", "timeout", "timed out", "connection"))


def _get_client() -> genai.Client:
    global _CLIENT, _CLIENT_PROXY_URL
    proxy_url = get_http_proxy_url()
    if _CLIENT is None or proxy_url != _CLIENT_PROXY_URL:
        if proxy_url:
            http_client = httpx.Client(proxy=proxy_url)
            _CLIENT = genai.Client(
                api_key=GEMINI_API_KEY,
                http_options=types.HttpOptions(httpx_client=http_client),
            )
            logger.info(f"🌐 [ai_google] Клиент Gemini пересоздан с прокси: {proxy_url}")
        else:
            _CLIENT = genai.Client(api_key=GEMINI_API_KEY)
            logger.info("🌐 [ai_google] Клиент Gemini пересоздан без прокси")
        _CLIENT_PROXY_URL = proxy_url
    return _CLIENT


def cleanup_old_guide_caches(keep_names: set[str] | None = None):
    keep = keep_names or set()
    client = _get_client()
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


def extract_google_usage(resp) -> dict:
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
    model_key = _norm_model_key(model_name)
    now = time.time()

    if _is_cache_disabled(model_key, now):
        return None

    prompt_hash = hashlib.sha256(skill_instruction.encode("utf-8")).hexdigest()

    stale_models = [
        m for m, entry in _GUIDE_CACHES_BY_MODEL.items()
        if entry["prompt_hash"] != prompt_hash or now >= (entry["expires_at"] - 60)
    ]
    for m in stale_models:
        _GUIDE_CACHES_BY_MODEL.pop(m, None)

    existing = _GUIDE_CACHES_BY_MODEL.get(model_key)
    if existing:
        return existing["cache_name"]

    ttl_seconds = getattr(config, "GEMINI_CACHE_TTL_SEC", 2700)
    client = _get_client()
    try:
        cached = client.caches.create(
            model=model_name,
            config=types.CreateCachedContentConfig(
                system_instruction=skill_instruction,
                ttl=f"{ttl_seconds}s",
            ),
        )
        active_cache_names = {entry["cache_name"] for entry in _GUIDE_CACHES_BY_MODEL.values()}
        active_cache_names.add(cached.name)
        cleanup_old_guide_caches(keep_names=active_cache_names)

        _GUIDE_CACHES_BY_MODEL[model_key] = {
            "cache_name": cached.name,
            "prompt_hash": prompt_hash,
            "expires_at": now + ttl_seconds,
        }
        logger.info(f"💾 [AI-Cache] Создан Explicit Cache ({cached.name}) для {model_name} на {ttl_seconds // 60} мин.")
        return cached.name
    except Exception as e:
        err_str = str(e)
        logger.warning(f"⚠️ [AI-Cache] Не удалось создать Explicit Cache для {model_name} (переходим на Implicit): {e}")
        if not _is_transient_cache_err(err_str):
            _DISABLED_CACHE_UNTIL[model_key] = now + _CACHE_RETRY_COOLDOWN_SEC
            logger.info(f"🔕 [AI-Cache] Explicit Cache отключён для {model_name} на 24ч.")
        return None


def _build_guide_config(model_name: str, skill_instruction: str, cache_name: str | None) -> types.GenerateContentConfig:
    model_key = _norm_model_key(model_name)
    is_gemini_4 = model_key.startswith("gemini-4")
    thinking_cfg = (
        types.ThinkingConfig(thinking_level=getattr(config, "GEMINI_4_THINKING_LEVEL", "LOW"))
        if is_gemini_4
        else types.ThinkingConfig(thinking_budget=getattr(config, "GEMINI_THINKING_BUDGET", 512))
    )
    max_tokens = (
        getattr(config, "GUIDE_MAX_TOKENS_HIGH", 8192)
        if is_gemini_4
        else getattr(config, "GUIDE_MAX_TOKENS_STD", 4096)
    )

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
    client = _get_client()
    model_key = _norm_model_key(model_name)
    last_err = ""
    cache_name = get_or_create_guide_cache(model_name, system_prompt)
    cfg = _build_guide_config(model_name, system_prompt, cache_name)

    for attempt in range(1, 4):
        t0 = time.perf_counter()
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=user_query,
                config=cfg,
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
                _GUIDE_CACHES_BY_MODEL.pop(model_key, None)
                cache_name = None
                cfg = _build_guide_config(model_name, system_prompt, None)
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
    max_output_tokens: int | None = None,
    thinking_budget: int | None = None,
    response_mime_type: str | None = None,
    model_name: str | None = None,
) -> str:
    client = _get_client()
    effective_model = model_name or getattr(config, "UTILITY_MODEL", "gemini-3.5-flash-lite")
    effective_max_tokens = (
        max_output_tokens
        if max_output_tokens is not None
        else getattr(config, "BLITZ_MAX_TOKENS", 450)
    )

    cfg_kwargs = {
        "temperature": temperature,
        "max_output_tokens": effective_max_tokens,
    }
    if system_instruction:
        cfg_kwargs["system_instruction"] = system_instruction
    if thinking_budget is not None:
        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=thinking_budget)
    if response_mime_type:
        cfg_kwargs["response_mime_type"] = response_mime_type

    t0 = time.perf_counter()
    resp = client.models.generate_content(
        model=effective_model,
        contents=prompt,
        config=types.GenerateContentConfig(**cfg_kwargs),
    )
    elapsed = time.perf_counter() - t0
    metrics = extract_google_usage(resp)
    log_cb(operation_name, elapsed, **metrics)
    return (resp.text or "").strip()


def generate_visual_observations(
    images_bytes: list[tuple[bytes, str]],
    prompt: str,
    place_name: str,
    log_cb,
    model_name: str | None = None,
    max_output_tokens: int = 320,
) -> str:
    """Один мультимодальный вызов Gemini по 3–4 фото для извлечения сухих архитектурно-визуальных фактов."""
    if not images_bytes:
        return ""
    client = _get_client()
    effective_model = (model_name or getattr(config, "VISUAL_OBS_MODEL", "gemini-3.5-flash-lite")).strip()

    contents: list = [prompt]
    for raw_bytes, mime in images_bytes:
        contents.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime or "image/jpeg"))

    t0 = time.perf_counter()
    resp = client.models.generate_content(
        model=effective_model,
        contents=contents,
        config=types.GenerateContentConfig(
            temperature=0.0,
            max_output_tokens=max_output_tokens,
        ),
    )
    elapsed = time.perf_counter() - t0
    metrics = extract_google_usage(resp)
    log_cb(f"Фото-дескриптор ({effective_model}): {place_name}", elapsed, **metrics)
    return (resp.text or "").strip()