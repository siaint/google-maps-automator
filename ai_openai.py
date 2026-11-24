import logging
import time
from openai import OpenAI

logger = logging.getLogger("ai_openai")

_CLIENTS_CACHE: dict[str, OpenAI] = {}


def _get_client(api_key: str) -> OpenAI:
    client = _CLIENTS_CACHE.get(api_key)
    if client is None:
        client = OpenAI(api_key=api_key)
        _CLIENTS_CACHE[api_key] = client
    return client


def _extract_usage(resp) -> dict:
    usage = getattr(resp, "usage", None)
    if not usage:
        return {"raw_in_tok": 0, "cached_tok": 0, "out_tok": 0, "thoughts_tok": 0, "search_queries_count": 0}

    raw_in_tok = getattr(usage, "prompt_tokens", 0) or 0
    out_tok = getattr(usage, "completion_tokens", 0) or 0

    cached_tok = 0
    prompt_details = getattr(usage, "prompt_tokens_details", None)
    if prompt_details:
        cached_tok = getattr(prompt_details, "cached_tokens", 0) or 0

    thoughts_tok = 0
    comp_details = getattr(usage, "completion_tokens_details", None)
    if comp_details:
        thoughts_tok = getattr(comp_details, "reasoning_tokens", 0) or 0

    visible_out_tok = max(0, out_tok - thoughts_tok) if thoughts_tok > 0 and out_tok >= thoughts_tok else out_tok

    return {
        "raw_in_tok": raw_in_tok,
        "cached_tok": cached_tok,
        "out_tok": visible_out_tok,
        "thoughts_tok": thoughts_tok,
        "search_queries_count": 0,
    }


def generate_guide(
    model_name: str,
    system_prompt: str,
    user_query: str,
    place_name: str,
    api_key: str,
    log_cb,
    thinking_effort: str = "low",
) -> tuple[str, str]:
    if not api_key:
        return "", f"Не задан API-ключ для модели {model_name}"

    client = _get_client(api_key=api_key)
    last_err = ""

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_query},
    ]

    kwargs = {
        "model": model_name,
        "messages": messages,
        "max_completion_tokens": 8192 if thinking_effort != "none" else 4096,
    }

    if thinking_effort == "none":
        kwargs["reasoning_effort"] = "none"
        kwargs["temperature"] = 0.0
    elif thinking_effort in ("low", "medium", "high", "max"):
        kwargs["reasoning_effort"] = thinking_effort

    for attempt in range(1, 4):
        t0 = time.perf_counter()
        try:
            resp = client.chat.completions.create(**kwargs)
            elapsed = time.perf_counter() - t0

            metrics = _extract_usage(resp)
            log_cb(f"Гайд ({model_name}): {place_name}", elapsed, **metrics)

            choices = getattr(resp, "choices", [])
            if not choices:
                last_err = "Пустой список choices в ответе API"
                continue

            text_resp = (getattr(choices[0].message, "content", None) or "").strip()
            finish_reason = str(getattr(choices[0], "finish_reason", ""))

            if len(text_resp) < 150 or finish_reason == "length":
                last_err = f"Неполный ответ модели ({len(text_resp)} симв., finish_reason={finish_reason})"
                logger.warning(f"⚠️ Попытка {attempt} модели {model_name}: {last_err}")
                continue

            return text_resp, ""

        except Exception as e:
            elapsed = time.perf_counter() - t0
            last_err = str(e)
            logger.warning(f"Попытка {attempt} модели {model_name} завершилась ошибкой ({elapsed:.2f}s): {e}")

            if any(code in last_err.lower() for code in ("429", "502", "503", "504", "rate limit", "overloaded", "timeout")):
                time.sleep(attempt * 2)
                continue
            break

    return "", last_err