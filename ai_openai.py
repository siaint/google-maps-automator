import base64
import json
import logging
import time
import httpx
from openai import APIConnectionError, APITimeoutError, OpenAI

import config
try:
    from settings_service import get_http_proxy_url, get_settings
except ImportError:
    from services.settings_service import get_http_proxy_url, get_settings

logger = logging.getLogger("ai_openai")

_CLIENTS_CACHE: dict[tuple[str, str | None, float, str | None], OpenAI] = {}


def _get_client(api_key: str, base_url: str | None = None) -> OpenAI:
    runtime_cfg = get_settings()
    timeout_sec = float(
        runtime_cfg.get("llm_request_timeout_sec")
        or runtime_cfg.get("llm_timeout_sec")
        or getattr(config, "LLM_REQUEST_TIMEOUT_SEC", 45.0)
    )
    proxy_url = get_http_proxy_url()
    normalized_base = (base_url or "").strip() or None
    if normalized_base and "api.deepseek.com" in normalized_base:
        normalized_base = None
    cache_key = (api_key, normalized_base, timeout_sec, proxy_url)
    client = _CLIENTS_CACHE.get(cache_key)
    if client is None:
        http_client = httpx.Client(
            proxy=proxy_url if proxy_url else None,
            timeout=httpx.Timeout(timeout_sec, connect=15.0),
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=30.0),
        )
        client_kwargs: dict = {
            "api_key": api_key,
            "timeout": timeout_sec,
            "max_retries": 0,
            "http_client": http_client,
        }
        if normalized_base:
            client_kwargs["base_url"] = normalized_base
        client = OpenAI(**client_kwargs)
        _CLIENTS_CACHE[cache_key] = client
    return client


def _extract_usage(resp) -> dict:
    usage = getattr(resp, "usage", None)
    if not usage:
        return {
            "raw_in_tok": 0,
            "cached_tok": 0,
            "out_tok": 0,
            "thoughts_tok": 0,
            "search_queries_count": 0,
        }

    raw_in_tok = getattr(usage, "prompt_tokens", 0) or 0
    completion_tok = getattr(usage, "completion_tokens", 0) or 0

    cached_tok = 0
    prompt_details = getattr(usage, "prompt_tokens_details", None)
    if prompt_details is not None:
        cached_tok = getattr(prompt_details, "cached_tokens", 0) or 0
    else:
        cached_tok = getattr(usage, "prompt_cache_hit_tokens", 0) or 0

    thoughts_tok = 0
    comp_details = getattr(usage, "completion_tokens_details", None)
    if comp_details is not None:
        thoughts_tok = getattr(comp_details, "reasoning_tokens", 0) or 0

    visible_out_tok = max(0, completion_tok - thoughts_tok)

    return {
        "raw_in_tok": raw_in_tok,
        "cached_tok": cached_tok,
        "out_tok": visible_out_tok,
        "thoughts_tok": thoughts_tok,
        "search_queries_count": 0,
    }


def _dump_obj(obj, limit: int = 600) -> str:
    if obj is None:
        return ""
    try:
        raw = obj.model_dump(exclude_none=True) if hasattr(obj, "model_dump") else str(obj)
        return json.dumps(raw, ensure_ascii=False)[:limit]
    except Exception:
        return str(obj)[:limit]


def generate_guide(
    model_name: str,
    system_prompt: str,
    user_query: str,
    place_name: str,
    api_key: str,
    log_cb,
    base_url: str | None = None,
    thinking_effort: str = "low",
    use_search: bool = False,
    search_query: str = "",
    fallback_search_query: str = "",
    search_lang: str = "en",
) -> tuple[str, str]:
    del use_search, search_query, fallback_search_query, search_lang

    if not api_key:
        return "", f"Не задан API-ключ для модели {model_name}"

    client = _get_client(api_key=api_key, base_url=base_url)
    last_err = ""

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_query},
    ]

    thinking_mode = (thinking_effort or "low").strip().lower()
    max_tokens = (
        getattr(config, "GUIDE_MAX_TOKENS_STD", 4096)
        if thinking_mode == "none"
        else getattr(config, "GUIDE_MAX_TOKENS_HIGH", 8192)
    )

    kwargs: dict = {
        "model": model_name,
        "messages": messages,
        "max_completion_tokens": max_tokens,
    }

    if thinking_mode == "none":
        kwargs["reasoning_effort"] = "none"
        kwargs["temperature"] = 0.0
        effort_log = "reasoning_effort=none"
    elif thinking_mode in ("low", "medium", "high", "max"):
        kwargs["reasoning_effort"] = thinking_mode
        effort_log = f"reasoning_effort={thinking_mode}"
    else:
        effort_log = "default"

    logger.info(
        f"📤 [OpenAI Req: {place_name}] model={model_name} | {effort_log} | max_completion_tokens={max_tokens}"
    )

    op_label = f"Гайд ({model_name}): {place_name}"

    for attempt in range(1, 4):
        t0 = time.perf_counter()
        try:
            resp = client.chat.completions.create(**kwargs)
            elapsed = time.perf_counter() - t0

            metrics = _extract_usage(resp)
            usage_dump = _dump_obj(getattr(resp, "usage", None), limit=400)

            choices = getattr(resp, "choices", None) or []
            if not choices:
                last_err = f"Пустой список choices в ответе API (usage={usage_dump or '-'})"
                logger.warning(f"⚠️ Пустой choices OpenAI ({model_name}) для '{place_name}': {last_err}")
                if (metrics["raw_in_tok"] + metrics["out_tok"] + metrics["thoughts_tok"]) > 0:
                    log_cb(operation_name=op_label, elapsed=elapsed, **metrics)
                return "", last_err

            choice0 = choices[0]
            msg = getattr(choice0, "message", None)
            text_resp = (getattr(msg, "content", None) or "").strip()
            finish_reason = str(getattr(choice0, "finish_reason", "") or "")
            reasoning_text = (getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None) or "").strip()

            if not text_resp:
                reasoning_tail = reasoning_text[-240:].replace("\n", " ") if reasoning_text else ""
                last_err = (
                    f"Модель {model_name} вернула пустой ответ "
                    f"(finish_reason={finish_reason or '-'}, reasoning_chars={len(reasoning_text)}, "
                    f"thoughts={metrics['thoughts_tok']})"
                )
                logger.warning(
                    f"⚠️ Пустой ответ OpenAI ({model_name}) для '{place_name}': "
                    f"finish_reason={finish_reason or '-'} | reasoning_chars={len(reasoning_text)} | "
                    f"thoughts={metrics['thoughts_tok']} | out={metrics['out_tok']} | "
                    f"usage={usage_dump or '-'} | reasoning_tail={reasoning_tail or '-'}"
                )
                if (metrics["raw_in_tok"] + metrics["out_tok"] + metrics["thoughts_tok"]) > 0:
                    log_cb(operation_name=op_label, elapsed=elapsed, **metrics)
                return "", last_err

            logger.info(
                f"✅ [OpenAI Resp: {place_name}] {elapsed:.2f}s | finish_reason={finish_reason or '-'} | "
                f"reasoning_chars={len(reasoning_text)} | thoughts={metrics['thoughts_tok']} | out={metrics['out_tok']}"
            )
            log_cb(operation_name=op_label, elapsed=elapsed, **metrics)
            return text_resp, ""

        except (APIConnectionError, APITimeoutError) as e:
            elapsed = time.perf_counter() - t0
            last_err = str(e)
            logger.warning(f"⚠️ Сетевой сбой OpenAI ({model_name}, попытка {attempt}/3) для '{place_name}' ({elapsed:.2f}s): {e}")
            if attempt < 3:
                time.sleep(attempt * 1.5)
                continue
        except Exception as e:
            elapsed = time.perf_counter() - t0
            last_err = str(e)
            logger.error(f"Ошибка при вызове OpenAI ({model_name}) ({elapsed:.2f}s): {e}")
            if any(code in last_err.lower() for code in ("429", "502", "503", "504", "rate limit", "overloaded", "timeout", "connection")) and attempt < 3:
                time.sleep(attempt * 2)
                continue
            break

    return "", f"Ошибка API OpenAI ({model_name}): {last_err}"


def generate_visual_observations(
    images_bytes: list[tuple[bytes, str]],
    prompt: str,
    place_name: str,
    log_cb,
    model_name: str,
    api_key: str,
    base_url: str | None = None,
    max_output_tokens: int = 320,
    temperature: float | None = None,
    image_detail: str | None = None,
) -> str:
    """Мультимодальный вызов OpenAI-совместимого API (OpenAI, Grok/xAI, кастомные эндпоинты)."""
    if not images_bytes:
        return ""
    if not api_key:
        raise RuntimeError(f"Не задан API-ключ для vision-модели {model_name}")

    client = _get_client(api_key=api_key, base_url=base_url)
    content: list[dict] = [{"type": "text", "text": prompt}]
    total_b64_bytes = 0
    for raw_bytes, mime in images_bytes:
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        total_b64_bytes += len(b64)
        img_url_obj: dict = {"url": f"data:{mime or 'image/jpeg'};base64,{b64}"}
        if image_detail in ("low", "high", "auto"):
            img_url_obj["detail"] = image_detail
        content.append({
            "type": "image_url",
            "image_url": img_url_obj,
        })

    logger.info(
        f"📤 [OpenAI Vision: {place_name}] model={model_name} | photos={len(images_bytes)} | "
        f"b64_total={total_b64_bytes/1024:.1f} KB | detail={image_detail or 'default'}"
    )

    req_kwargs: dict = {
        "model": model_name,
        "messages": [{"role": "user", "content": content}],
        "max_completion_tokens": max_output_tokens,
    }
    if temperature is not None:
        req_kwargs["temperature"] = temperature

    t0 = time.perf_counter()
    resp = client.chat.completions.create(**req_kwargs)
    elapsed = time.perf_counter() - t0
    metrics = _extract_usage(resp)
    log_cb(f"Фото-дескриптор ({model_name}): {place_name}", elapsed, **metrics)

    choices = getattr(resp, "choices", None) or []
    if not choices:
        return ""
    msg = getattr(choices[0], "message", None)
    return (getattr(msg, "content", None) or "").strip()