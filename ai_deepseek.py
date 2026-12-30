from difflib import SequenceMatcher
import base64
import json
import logging
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import httpx
from openai import APIConnectionError, APITimeoutError, OpenAI

import config
try:
    from settings_service import get_http_proxy_url, get_settings
except ImportError:
    from services.settings_service import get_http_proxy_url, get_settings


logger = logging.getLogger("ai_deepseek")

try:
    from babel import Locale as _BabelLocale
except ImportError:
    _BabelLocale = None

_OTA_DOMAINS = (
    "trip.com", "ctrip.com", "klook.com", "getyourguide.com",
    "viator.com", "booking.com", "agoda.com", "mafengwo.cn", "qunar.com",
)

_UGC_PATH_RE = re.compile(
    r"(?i)/(?:moments?|reviews?|forum|forums|bbs|blog|blogs|posts?|notes?|diar(?:y|ies)|"
    r"youji|travels?|community|qa|questions?|answers?|ugc|user|members?|profile|"
    r"trips?|itinerar(?:y|ies)|stories|journal|thread|topic)/"
)

_UGC_DOMAINS = (
    "reddit.com", "quora.com", "zhihu.com", "xiaohongshu.com", "medium.com",
)

_ENCYCLOPEDIA_DOMAINS = (
    "wikipedia.org", "wikivoyage.org", "baike.baidu.com", "britannica.com", "whc.unesco.org",
)

_NEWS_URL_RE = re.compile(
    r"(?i)(?:/(?:news|press|article|articles|events?|release)/|/(?:20\d{2})[/-]\d{2}/|/20\d{6}/)"
)

_NEWS_HOST_RE = re.compile(
    r"(?i)(?:^|\.)(?:news|press|gov|media|times|daily|post)\."
)

_QUERY_ANCHORS: dict[str, str] = {
    "zh": "百科 简介",
    "ja": "概要 観光",
    "ko": "개요 관광",
    "ru": "википедия описание",
    "en": "wikipedia overview",
    "de": "wikipedia überblick",
    "fr": "wikipédia aperçu",
    "es": "wikipedia guía",
    "it": "wikipedia guida",
    "pt": "wikipedia guia",
    "tr": "vikipedi rehber",
}

_GEO_CARD_DOMAINS = (
    "mapcarta.com", "wikidata.org",
)

_STOCK_DOMAINS = (
    "alamy.",
    "shutterstock.",
    "gettyimages.",
    "dreamstime.",
    "istockphoto.",
    "depositphotos.",
    "123rf.",
)

_MULTILINGUAL_BRAND_HOSTS = {
    "alamy": "alamy.com",
    "shutterstock": "shutterstock.com",
    "gettyimages": "gettyimages.com",
    "dreamstime": "dreamstime.com",
    "istockphoto": "istockphoto.com",
    "depositphotos": "depositphotos.com",
    "123rf": "123rf.com",
}

_MIRROR_PATH_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("baike.baidu.com", re.compile(r"/item/[^/]+/(\d+)"), "item/{0}"),
    ("alamy.com", re.compile(r"(?:^|[-_])(image\d+)(?:\.html)?$", re.IGNORECASE), "{0}"),
)

_MAP_NOISE_RE = re.compile(
    r"(?i)(?:卫星地图|在线地图|操作指南|gis\s*office|satellite\s+map|open\s+location\s+code)"
)

_COORD_LINE_RE = re.compile(
    r"(?i)(?:经度|纬度|latitude|longitude|open\s+location\s+code|openstreetmap\s+id|wikidata\s+id)"
)

_KV_OR_LIST_LINE_RE = re.compile(
    r"(?i)^(?:\s*[-*•]\s*)?(?:type|description|latitude|longitude|open\s+location\s+code|"
    r"openstreetmap\s+id|wikidata\s+id|in\s+other\s+languages|notable\s+places|nearby\s+places)\b"
)

_FACT_METRIC_RE = re.compile(
    r"(?i)(?:\b(?:1\d{3}|20\d{2})\s*(?:年|ad|ce|bce)?\b|\b\d{1,2}(?:st|nd|rd|th)?\s*century\b|"
    r"\d+\s*(?:世纪|米|公里|平方公里|公顷|万|m|km|ha|asl)\b)"
)

_LOCAL_SEARCH_HINTS: dict[str, str] = {
    "zh": "百科 地理 概况 历史沿革 地质 地貌 面积 海拔 保护区 景点",
    "ja": "観光案内 歴史 建築 概要 文化財 見どころ",
    "ko": "관광 안내 역사 건축 개요 문화재 특징",
    "es": "guía turística historia arquitectura patrimonio descripción",
    "el": "τουριστικός οδηγός ιστορία αρχιτεκτονική αξιοθέατα μνημείο",
    "de": "Reiseführer Geschichte Architektur Beschreibung Kulturdenkmal",
    "fr": "guide touristique histoire architecture patrimoine description",
    "it": "guida turistica storia architettura patrimonio descrizione",
    "pt": "guia turístico história arquitetura património descrição",
    "tr": "gezi rehberi tarih mimari tanıtım kültürel miras",
    "ru": "энциклопедия география история геология площадь высота статус охраны",
    "en": "encyclopedia geography history geology area elevation heritage overview",
}

_NOISE_LINE_RE = re.compile(
    r"(?i)(?:contact\s*us|privacy\s*policy|terms\s*of\s*use|all\s*rights\s*reserved|cookie\s*policy|site\s*map|"
    r"browser\s+is\s+not\s+supported|we['’]d\s+love\s+your\s+help|"
    r"联系我们|版权所有|隐私政策|用户协议|登录|注册|首页|网站地图|icp备|一键登录|返回搜狐|查看全部照片|"
    r"拼版照|本文图片|视觉中国\s*图|评价于：|发布于：|"
    r"(?:^|\b)(?:zoom\s+in|zoom\s+out|pan\s+map|map\s+controls?|sdk\s+api|offline\s+maps?)(?:\b|$)|"
    r"(?:地图控件|缩放|平移|图层切换|离线地图|坐标定位))"
)

_DATE_BYLINE_RE = re.compile(
    r"^(?:20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}(?:\s+\d{1,2}:\d{2})?|20\d{2}年\d{1,2}月\d{1,2}日(?:\s+\d{1,2}:\d{2})?)$"
)

_NARRATIVE_HINT_RE = re.compile(
    r"(?i)(?:[2345]A级?|国家重点|文物保护|文保|世界遗产|风景名胜|历史文化|传说|故事|历史|建于|始建|明代|清代|宋代|唐代|汉代|命名|由来|神话|文化|遗址|古|"
    r"unesco|heritage|monument|protected|legend|myth|history|built|founded|origin|dynasty|century|"
    r"юнеско|наследи|памятник|охраня|истори|легенд|основан|век|эпох)"
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CITATION_BRACKET_RE = re.compile(r"\[(?:\d+(?:[-–—]\d+)?(?:\s*,\s*\d+(?:[-–—]\d+)?)*)\]")
_MD_HEADING_RE = re.compile(r"^#{1,6}\s*")
_TOUR_CLAUSE_RE = re.compile(
    r"(?i)(?:费用说明|费用包含|单房差|退费|不可抗力|起价|免责|检票口|电子门票|"
    r"cancellation|refund|voucher|itinerary\s+terms|terms\s+and\s+conditions|"
    r"\b\d{1,2}:\d{2}\s*(?:出发|集合|返回|午餐|晚餐|抵达|散团)\b)"
)
_REF_FENCE_RE = re.compile(r"(?:【\d+】|\[\d+\]|\*\s*\d+\s*[^\s]*[．.]|引用日期)")

_GENERIC_GEO_STOPWORDS = {
    "china", "cn", "sichuan", "tibet", "xizang", "province", "county", "city", "district",
    "中国", "四川省", "四川", "西藏", "自治区", "自治州", "县", "市", "区",
}

_HOST_PREFIX_RE = re.compile(r"^(?:www|m|wap|amp|mobile)\.")


def _is_ota(item: dict) -> bool:
    haystack = (item.get("url") or item.get("site_name") or "").lower()
    return any(d in haystack for d in _OTA_DOMAINS)


def _is_ugc(item: dict) -> bool:
    url = (item.get("url") or "").lower()
    if _UGC_PATH_RE.search(url):
        return True
    return any(d in url for d in _UGC_DOMAINS)


def _normalize_host(url: str) -> str:
    if not url:
        return ""
    host = (urlparse(url).hostname or "").lower()
    host = _HOST_PREFIX_RE.sub("", host)
    if host == "wapbaike.baidu.com":
        return "baike.baidu.com"

    parts = host.split(".")
    if len(parts) >= 2:
        brand = parts[0]
        if brand in _MULTILINGUAL_BRAND_HOSTS and host.startswith(f"{brand}."):
            return _MULTILINGUAL_BRAND_HOSTS[brand]
    return host


def _root_domain(url: str) -> str:
    host = _normalize_host(url)
    if not host:
        return ""
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    if len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "net", "gov", "edu"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _clean_search_text(raw_text: str, title: str = "") -> str:
    if not raw_text:
        return ""
    norm_title = _normalize_title_for_dedup(title)
    cleaned_lines: list[str] = []
    seen_lines: set[str] = set()
    skipped_leading_title = False

    for line in raw_text.splitlines():
        s = _MD_HEADING_RE.sub("", " ".join(line.split()).strip()).strip()
        if len(s) < 12:
            continue
        if _DATE_BYLINE_RE.match(s):
            continue
        if _NOISE_LINE_RE.search(s):
            continue
        line_key = _normalize_sentence_for_dedup(s)
        if not skipped_leading_title and norm_title and (
            line_key == norm_title
            or SequenceMatcher(None, line_key[:120], norm_title[:120]).ratio() >= 0.88
        ):
            skipped_leading_title = True
            continue
        if line_key in seen_lines:
            continue
        seen_lines.add(line_key)
        cleaned_lines.append(s)
    return " ".join(cleaned_lines)


def _factual_content_for_metrics(clean_text: str) -> str:
    if not clean_text:
        return ""
    parts = [p.strip() for p in re.split(r"(?<=[。！？.!?])\s+", clean_text) if p.strip()]
    kept = [
        p for p in parts
        if not _COORD_LINE_RE.search(p) and not _KV_OR_LIST_LINE_RE.search(p)
    ]
    return " ".join(kept)


def _split_sentences(cleaned_text: str) -> list[str]:
    if not cleaned_text:
        return []
    return [p.strip() for p in re.split(r"(?<=[。！？.!?])\s+", cleaned_text) if len(p.strip()) >= 15]


def _normalize_sentence_for_dedup(text: str) -> str:
    s = _MD_HEADING_RE.sub("", text or "")
    s = _CITATION_BRACKET_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def _tokenize_for_dedup(text: str) -> set[str]:
    norm = _normalize_sentence_for_dedup(text)
    cjk = re.findall(r"[\u4e00-\u9fff]", norm)
    cjk_bigrams = [
        norm[i:i + 2]
        for i in range(len(norm) - 1)
        if re.fullmatch(r"[\u4e00-\u9fff]{2}", norm[i:i + 2])
    ]
    words = re.findall(r"[a-zа-яё0-9]{3,}", norm)
    return set(cjk + cjk_bigrams + words)


def _is_tour_clause_chunk(text: str) -> bool:
    if not text:
        return False
    if _TOUR_CLAUSE_RE.search(text):
        return True
    stripped = text.lstrip()
    if stripped.startswith(("•", "▪", "▸", "（1）", "（2）", "（3）", "（4）", "（5）", "（6）")):
        return len(stripped) < 140
    return False


def _is_reference_fence(text: str) -> bool:
    if not text:
        return False
    hits = len(_REF_FENCE_RE.findall(text))
    if hits >= 3:
        return True
    non_prose = len(re.findall(r"[\[\]【】0-9*·•\s引用日期．./-]", text))
    return len(text) >= 20 and (non_prose / len(text)) > 0.55


def _is_near_duplicate(
    candidate_tokens: set[str],
    seen_token_sets: list[set[str]],
    threshold: float | None = None,
) -> bool:
    if threshold is None:
        threshold = getattr(config, "SEARCH_DEDUP_THRESHOLD", 0.8)
    if not candidate_tokens:
        return True
    for prev in seen_token_sets:
        union_len = len(candidate_tokens | prev)
        if union_len and (len(candidate_tokens & prev) / union_len) >= threshold:
            return True
    return False


def _canonical_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    host = _normalize_host(url)
    path = parsed.path.rstrip("/").lower()

    for rule_host, pattern, template in _MIRROR_PATH_RULES:
        if host == rule_host or host.endswith(f".{rule_host}"):
            m = pattern.search(path)
            if m:
                return f"{rule_host}/{template.format(*m.groups()).lower()}"
    return f"{host}{path}"


def _normalize_title_for_dedup(title: str) -> str:
    t = re.sub(r"[»|｜\-–—_]+", " ", (title or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _extract_relevance_terms(*queries: str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for q in queries:
        if not q:
            continue
        for tok in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-zА-Яа-яЁё]{3,}", q.lower()):
            if tok in _GENERIC_GEO_STOPWORDS or tok in seen:
                continue
            seen.add(tok)
            terms.append(tok)
    return terms


def _relevance_score(item: dict, relevance_terms: list[str]) -> float:
    base_rerank = float(item.get("rerank_score", 2.0) or 0.0)
    title = str(item.get("title") or "").lower()
    raw_content = str(item.get("content") or item.get("summary") or item.get("snippet") or "")
    clean_content = _clean_search_text(_HTML_TAG_RE.sub(" ", raw_content), title=title)
    item["_clean_content_len"] = len(clean_content)

    body = " ".join(
        str(item.get(k) or "")
        for k in ("site_name", "summary", "snippet", "content")
    ).lower()
    url = str(item.get("url") or "")
    host = _normalize_host(url)

    term_hits_title = 0
    term_hits_body = 0
    if relevance_terms:
        for term in relevance_terms:
            if term in title:
                term_hits_title += 1
            elif term in body:
                term_hits_body += 1

    relevance_delta = 0.0
    if relevance_terms:
        if term_hits_title == 0 and term_hits_body == 0:
            relevance_delta -= 1.2
        else:
            relevance_delta += min(0.6, 0.25 * term_hits_title) + min(0.25, 0.08 * term_hits_body)

    is_encyclopedia = any(d in host for d in _ENCYCLOPEDIA_DOMAINS)
    if is_encyclopedia:
        relevance_delta += 0.45
    elif any(d in host for d in _GEO_CARD_DOMAINS):
        relevance_delta += 0.05

    if not is_encyclopedia and (_NEWS_HOST_RE.search(host) or _NEWS_URL_RE.search(url)):
        relevance_delta -= 0.45

    if any(d in host for d in _STOCK_DOMAINS):
        relevance_delta -= 0.70
    if _MAP_NOISE_RE.search(f"{title} {body[:300]}"):
        relevance_delta -= 0.45

    factual_text = _factual_content_for_metrics(clean_content)
    item["_factual_content_len"] = len(factual_text)
    if factual_text:
        len_bonus = min(0.20, len(factual_text) / 6000.0)
        metric_hits = len(_FACT_METRIC_RE.findall(factual_text[:2000]))
        metric_bonus = min(0.10, 0.02 * metric_hits)
        relevance_delta += len_bonus + metric_bonus

    return round(base_rerank + relevance_delta, 4)


def _is_relevant_result(item: dict, relevance_terms: list[str]) -> bool:
    if not relevance_terms:
        return True
    haystack = " ".join(
        str(item.get(k) or "")
        for k in ("title", "site_name", "summary", "snippet", "content")
    ).lower()
    return any(term in haystack for term in relevance_terms)


def _curate_web_context(
    filtered_results: list[dict],
    max_total_chars: int | None = None,
    max_per_item: int | None = None,
    overflow_margin: int | None = None,
    snippets_only: bool = False,
) -> str:
    if max_total_chars is None:
        max_total_chars = getattr(config, "SEARCH_MAX_TOTAL_CHARS", 5000)
    if max_per_item is None:
        max_per_item = getattr(config, "SEARCH_MAX_PER_ITEM_CHARS", 1000)
    if overflow_margin is None:
        overflow_margin = getattr(config, "SEARCH_ITEM_OVERFLOW_MARGIN", 100)

    hard_item_limit = max_per_item + max(0, int(overflow_margin))
    seen_tokens: list[set[str]] = []
    global_seen_norm: list[str] = []
    blocks: list[str] = []
    used_chars = 0

    for idx, item in enumerate(filtered_results, 1):
        title = _HTML_TAG_RE.sub(" ", item.get("title") or "")
        title = " ".join(title.split()).strip()
        site = " ".join((item.get("site_name") or "").split()).strip()
        date_str = (item.get("date") or "")[:10]

        raw_snippet = _HTML_TAG_RE.sub(" ", item.get("summary") or item.get("snippet") or "")
        raw_content = "" if snippets_only else _HTML_TAG_RE.sub(" ", item.get("content") or "")

        snippet_clean = _clean_search_text(raw_snippet, title=title)
        content_clean = _clean_search_text(raw_content, title=title)
        item["_clean_content_len"] = len(content_clean)
        item["_factual_content_len"] = len(_factual_content_for_metrics(content_clean))

        if not snippet_clean and not content_clean:
            continue

        content_chunks = _split_sentences(content_clean) if content_clean else []
        if not content_chunks and content_clean:
            content_chunks = [content_clean[:hard_item_limit]]

        if snippets_only:
            snippet_chunks = _split_sentences(snippet_clean) if snippet_clean else []
            if not snippet_chunks and snippet_clean:
                snippet_chunks = [snippet_clean[:hard_item_limit]]
            all_chunks = snippet_chunks
            snip_count = len(snippet_chunks)
            short_snippet = True
        else:
            has_rich_content = len(content_clean) >= max(len(snippet_clean) * 1.5, 400)
            if has_rich_content or not snippet_clean:
                snippet_chunks = []
            else:
                snippet_chunks = _split_sentences(snippet_clean)
                if not snippet_chunks:
                    snippet_chunks = [snippet_clean[:hard_item_limit]]
            all_chunks = snippet_chunks + content_chunks
            snip_count = len(snippet_chunks)
            short_snippet = len(snippet_clean) < 120

        ordered_chunks = sorted(
            enumerate(all_chunks),
            key=lambda pair: (
                0 if (short_snippet or pair[0] < snip_count) else 1,
                1 if (_is_tour_clause_chunk(pair[1]) or _is_reference_fence(pair[1])) else 0,
                0 if _NARRATIVE_HINT_RE.search(pair[1]) else 1,
                pair[0],
            ),
        )

        kept_pairs: list[tuple[int, str]] = []
        kept_norm: list[str] = []
        for orig_pos, sent in ordered_chunks:
            norm_sent = _normalize_sentence_for_dedup(sent)
            if not norm_sent:
                continue
            toks = _tokenize_for_dedup(norm_sent)
            if _is_near_duplicate(toks, seen_tokens):
                continue
            if any(
                SequenceMatcher(None, norm_sent[:240], prev[:240]).ratio() >= 0.75
                for prev in kept_norm
            ):
                continue
            if any(
                SequenceMatcher(None, norm_sent[:220], prev[:220]).ratio() >= 0.80
                for prev in global_seen_norm
            ):
                continue
            seen_tokens.append(toks)
            kept_norm.append(norm_sent)
            global_seen_norm.append(norm_sent)
            kept_pairs.append((orig_pos, sent))

        selected_pairs: list[tuple[int, str]] = []
        item_len = 0
        for orig_pos, sent in kept_pairs:
            add_len = len(sent) + (1 if selected_pairs else 0)
            if item_len + add_len <= max_per_item:
                selected_pairs.append((orig_pos, sent))
                item_len += add_len
            elif item_len + add_len <= hard_item_limit:
                selected_pairs.append((orig_pos, sent))
                item_len += add_len
                break
            else:
                if not selected_pairs:
                    cut = (
                        sent[:hard_item_limit].rsplit(" ", 1)[0].rstrip(" ,.;")
                        if " " in sent[:hard_item_limit]
                        else sent[:hard_item_limit]
                    )
                    selected_pairs.append((orig_pos, f"{cut}…"))
                break

        selected_pairs.sort(key=lambda pair: pair[0])
        body = " ".join(sent for _, sent in selected_pairs).strip()
        if not body:
            continue

        meta = ", ".join(p for p in [site, date_str] if p)
        header = f"[{idx}] {title}" + (f" ({meta})" if meta else "")
        entry = f"{header}\n{body}"

        if used_chars + len(entry) + 2 > max_total_chars:
            remain = max_total_chars - used_chars - len(header) - 3
            if remain >= 160:
                cut = (
                    body[:remain].rsplit(" ", 1)[0].rstrip(" ,.;")
                    if " " in body[:remain]
                    else body[:remain]
                )
                entry = f"{header}\n{cut}…"
                blocks.append(entry)
                used_chars += len(entry) + 2
            break

        blocks.append(entry)
        used_chars += len(entry) + 2

    return "\n\n".join(blocks)


def _build_search_intent(query: str, lang_code: str) -> str:
    code = (lang_code or "en").lower()
    hint = _LOCAL_SEARCH_HINTS.get(code)
    if hint:
        return f"{query} {hint}".strip()
    lang_name = ""
    if _BabelLocale is not None:
        try:
            lang_name = _BabelLocale.parse("en").languages.get(code, "")
        except Exception:
            pass
    if lang_name:
        return f"{query} ({lang_name} local encyclopedia history architecture guide)".strip()
    return f"{query} encyclopedia geography history geology area elevation heritage overview".strip()


_CLIENTS_CACHE: dict[tuple[str, str | None, float, str | None], OpenAI] = {}


def _get_client(api_key: str, base_url: str | None = "https://api.deepseek.com") -> OpenAI:
    runtime_cfg = get_settings()
    timeout_sec = float(
        runtime_cfg.get("llm_request_timeout_sec")
        or runtime_cfg.get("llm_timeout_sec")
        or getattr(config, "LLM_REQUEST_TIMEOUT_SEC", 90.0)
    )
    proxy_url = get_http_proxy_url()
    cache_key = (api_key, base_url, timeout_sec, proxy_url)
    client = _CLIENTS_CACHE.get(cache_key)
    if client is None:
        http_client = httpx.Client(
            proxy=proxy_url if proxy_url else None,
            timeout=httpx.Timeout(timeout_sec, connect=15.0),
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=30.0),
        )
        client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_sec,
            max_retries=0,
            http_client=http_client,
        )
        _CLIENTS_CACHE[cache_key] = client
    return client


def _call_deepseek_search_api(
    api_key: str,
    query: str,
    user_prompt: str = "",
    count: int | None = None,
    need_content: bool | None = None,
) -> tuple[list[dict], bool]:
    if count is None:
        count = getattr(config, "SEARCH_API_COUNT", 8)

    clean_query = " ".join(query.split())[:128].strip()
    if not clean_query:
        return [], False

    eff_need_content = (
        bool(getattr(config, "SEARCH_NEED_CONTENT", True))
        if need_content is None
        else bool(need_content)
    )
    payload_dict: dict = {
        "query": clean_query,
        "count": max(1, min(int(count), 50)),
        "need_content": eff_need_content,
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

    timeout_sec = float(getattr(config, "SEARCH_TIMEOUT_SEC", 15.0))
    proxy_url = get_http_proxy_url()
    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
        if proxy_url
        else urllib.request.build_opener()
    )
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            results = data if isinstance(data, list) else data.get("results", [])
            if not results:
                return [], False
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


def _dedup_near_mirror_titles(items: list[dict], relevance_terms: list[str]) -> list[dict]:
    scored = [
        dict(r, _effective_score=_relevance_score(r, relevance_terms))
        for r in items
    ]
    scored.sort(
        key=lambda r: (
            float(r.get("_effective_score", 0.0)),
            int(r.get("_factual_content_len", 0)),
            int(r.get("_clean_content_len", 0)),
        ),
        reverse=True,
    )

    kept: list[dict] = []
    for cand in scored:
        c_host = _root_domain(cand.get("url") or "")
        c_site = (cand.get("site_name") or "").strip().lower()
        c_title = _normalize_title_for_dedup(cand.get("title") or "")

        is_dup = False
        for prev in kept:
            p_host = _root_domain(prev.get("url") or "")
            p_site = (prev.get("site_name") or "").strip().lower()
            same_source = bool((c_host and c_host == p_host) or (c_site and c_site == p_site))
            if not same_source or not c_title:
                continue
            p_title = _normalize_title_for_dedup(prev.get("title") or "")
            if not p_title:
                continue
            ratio = SequenceMatcher(None, c_title, p_title).ratio()
            if ratio >= 0.85 or (c_title in p_title or p_title in c_title):
                is_dup = True
                break
        if not is_dup:
            kept.append(cand)
    return kept


def _filter_and_rank_results(
    results: list[dict],
    max_res: int,
    fb_res: int,
    min_score: float,
    max_per_domain: int,
    relevance_terms: list[str] | None = None,
) -> tuple[list[dict], list[dict]]:
    seen_urls: set[str] = set()
    uniq_results: list[dict] = []
    for r in results:
        key = _canonical_url(r.get("url") or "")
        if key and key in seen_urls:
            continue
        if key:
            seen_urls.add(key)
        uniq_results.append(r)

    if relevance_terms:
        relevant = [r for r in uniq_results if _is_relevant_result(r, relevance_terms)]
        base_pool = relevant if relevant else uniq_results
    else:
        base_pool = uniq_results

    non_ugc = [r for r in base_pool if not _is_ugc(r)]
    base = non_ugc if non_ugc else base_pool

    non_ota = [r for r in base if not _is_ota(r)]
    candidate_pool = non_ota if non_ota else base

    ranked = _dedup_near_mirror_titles(candidate_pool, relevance_terms or [])

    seen_domains: dict[str, int] = {}
    diverse_results: list[dict] = []
    overflow_by_domain: list[dict] = []
    for r in ranked:
        dom = _root_domain(r.get("url") or "")
        if dom:
            cnt = seen_domains.get(dom, 0)
            if cnt >= max_per_domain:
                overflow_by_domain.append(r)
                continue
            seen_domains[dom] = cnt + 1
        diverse_results.append(r)

    filtered = [r for r in diverse_results if float(r.get("_effective_score", 0.0)) >= min_score][:max_res]
    if not filtered:
        filtered = diverse_results[:fb_res]

    if not diverse_results and overflow_by_domain:
        existing_keys = {_canonical_url(x.get("url") or "") for x in filtered}
        for r in overflow_by_domain:
            k = _canonical_url(r.get("url") or "")
            if k and k in existing_keys:
                continue
            filtered.append(r)
            if k:
                existing_keys.add(k)
            if len(filtered) >= fb_res:
                break

    return ranked, filtered


def _fetch_web_context(
    api_key: str,
    primary_query: str,
    fallback_query: str = "",
    user_prompt: str = "",
    search_lang: str = "en",
    snippets_only: bool = False,
) -> tuple[str, int]:
    api_count = 5 if snippets_only else getattr(config, "SEARCH_API_COUNT", 8)
    min_score = getattr(config, "SEARCH_RERANK_MIN_SCORE", 1.2)
    max_res = 4 if snippets_only else getattr(config, "SEARCH_MAX_RESULTS", 5)
    fb_res = 3 if snippets_only else getattr(config, "SEARCH_FALLBACK_RESULTS", 4)
    max_per_domain = int(getattr(config, "SEARCH_MAX_PER_DOMAIN", 1))
    relevance_terms = _extract_relevance_terms(primary_query, fallback_query)

    anchor = _QUERY_ANCHORS.get((search_lang or "en").lower(), "wikipedia")
    q_primary = f"{primary_query} {anchor}".strip() if primary_query else ""
    q_fallback = ""

    raw_results, billed = _call_deepseek_search_api(
        api_key=api_key,
        query=q_primary,
        user_prompt=user_prompt,
        count=api_count,
        need_content=False if snippets_only else None,
    )
    searches_count = 1 if billed else 0
    combined = list(raw_results)

    if not snippets_only and fallback_query and fallback_query != primary_query:
        fb_intent_lang = search_lang if fallback_query.isascii() is False else "en"
        fb_anchor = (
            "travel guide visit duration"
            if fb_intent_lang == "en"
            else _QUERY_ANCHORS.get(fb_intent_lang, "wikipedia")
        )
        q_fallback = f"{fallback_query} {fb_anchor}".strip()
        fb_results, billed_fb = _call_deepseek_search_api(
            api_key=api_key,
            query=q_fallback,
            user_prompt=_build_search_intent(fallback_query, fb_intent_lang),
            count=api_count,
        )
        if billed_fb:
            searches_count += 1
        if fb_results:
            combined.extend(fb_results)

    ranked, filtered = _filter_and_rank_results(
        results=combined,
        max_res=max_res,
        fb_res=fb_res,
        min_score=min_score,
        max_per_domain=max_per_domain,
        relevance_terms=relevance_terms,
    )

    if not filtered:
        return "", searches_count

    max_total_chars = 1800 if snippets_only else getattr(config, "SEARCH_MAX_TOTAL_CHARS", 5000)
    max_per_item = 450 if snippets_only else getattr(config, "SEARCH_MAX_PER_ITEM_CHARS", 1000)
    overflow_margin = 60 if snippets_only else getattr(config, "SEARCH_ITEM_OVERFLOW_MARGIN", 100)

    curated = _curate_web_context(
        filtered,
        max_total_chars=max_total_chars,
        max_per_item=max_per_item,
        overflow_margin=overflow_margin,
        snippets_only=snippets_only,
    )
    mode_tag = "snippets" if snippets_only else "full"
    logger.info(
        f"🔍 [DeepSeek Search:{mode_tag}] '{q_primary}' -> найдено {len(filtered)} шт. "
        f"({len(curated)} симв.): {[r.get('title', '')[:40] for r in filtered]}"
    )

    if not snippets_only and getattr(config, "SEARCH_DUMP_TO_FILE", False):
        try:
            logs_dir = Path(__file__).resolve().parent / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            dump_path = logs_dir / "search_dump.log"
            with open(dump_path, "w", encoding="utf-8") as f:
                f.write("=" * 80 + "\n")
                f.write(f"PRIMARY: {q_primary!r} | FALLBACK: {q_fallback!r} | LANG: {search_lang}\n")
                f.write(f"RAW COUNT: {len(ranked)} | FILTERED COUNT: {len(filtered)}\n\n")
                f.write("--- FILTERED ITEMS (URL / TITLE / SCORE / SNIPPET / CONTENT) ---\n")
                for idx, r in enumerate(filtered, 1):
                    f.write(
                        f"[{idx}] score={r.get('_effective_score', r.get('rerank_score'))} "
                        f"(raw={r.get('rerank_score')}, content_clean_len={r.get('_clean_content_len', 0)}, "
                        f"factual_len={r.get('_factual_content_len', 0)}) | "
                        f"site={r.get('site_name')} | title={r.get('title')!r} | url={r.get('url')}\n"
                    )
                    snip = _clean_search_text(r.get("summary") or r.get("snippet") or "", title=r.get("title") or "")
                    cont = _clean_search_text(r.get("content") or "", title=r.get("title") or "")
                    if snip:
                        f.write(f"  SNIPPET: {snip[:600]}\n")
                    if cont:
                        f.write(f"  CONTENT: {cont[:800]}\n")
                f.write("\n--- CURATED CONTEXT (SENT TO MODEL) ---\n")
                f.write(curated + "\n\n")
        except Exception as dump_err:
            logger.warning(f"⚠️ Не удалось записать logs/search_dump.log: {dump_err}")

    return curated, searches_count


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
            snippets_only=False,
        )

        if web_context:
            final_user_query = (
                f"{user_query}\n\n"
                f"=== WEB SEARCH DATA "
                f"(use ONLY verifiable facts explicitly about the target place: "
                f"dates, architecture, scale, protection status, history, and points of interest. "
                f"Ignore seasonal promos, lottery/medal campaigns, opening-day hype, "
                f"reference lists/citations, unrelated itinerary stops, "
                f"ads, prices/tickets, booking tips, and hype) ===\n"
                f"{web_context}"
            )

    client = _get_client(api_key, base_url=base_url)

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": final_user_query},
    ]

    thinking_mode = (thinking_effort or "low").strip().lower()
    max_tok = (
        getattr(config, "GUIDE_MAX_TOKENS_STD", 4096)
        if thinking_mode == "none"
        else getattr(config, "GUIDE_MAX_TOKENS_HIGH", 8192)
    )

    kwargs: dict = {
        "model": model_name,
        "messages": messages,
        "max_tokens": max_tok,
        "stream": True,
        "stream_options": {"include_usage": True},
    }

    if thinking_mode == "none":
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        kwargs["temperature"] = 0
        effort_log = "disabled(none)"
    elif thinking_mode in ("low", "medium", "high", "max"):
        kwargs["reasoning_effort"] = thinking_mode
        effort_log = f"reasoning_effort={thinking_mode}"
    else:
        kwargs["extra_body"] = {"thinking": {"type": "enabled"}}
        effort_log = "enabled(auto)"

    logger.info(
        f"📤 [DeepSeek Req: {place_name}] model={model_name} | {effort_log} | max_tokens={max_tok}"
    )

    last_err = ""
    for attempt in range(1, 4):
        t0 = time.perf_counter()
        try:
            stream = client.chat.completions.create(**kwargs)
            content_parts: list[str] = []
            reasoning_parts: list[str] = []
            chunk_count = 0
            usage = None
            finish_reason = ""
            last_chunk_dump = ""
            non_empty_delta_keys: set[str] = set()

            for chunk in stream:
                chunk_count += 1
                if getattr(chunk, "usage", None) is not None:
                    usage = chunk.usage
                choices = getattr(chunk, "choices", None) or []
                if choices:
                    choice0 = choices[0]
                    fr = getattr(choice0, "finish_reason", None)
                    if fr:
                        finish_reason = str(fr)
                    delta = getattr(choice0, "delta", None)
                    if delta is not None:
                        try:
                            d_dict = delta.model_dump(exclude_none=True) if hasattr(delta, "model_dump") else {}
                            if isinstance(d_dict, dict) and d_dict:
                                non_empty_delta_keys.update(d_dict.keys())
                        except Exception:
                            pass
                        r_piece = getattr(delta, "reasoning_content", None)
                        if r_piece:
                            reasoning_parts.append(r_piece)
                        piece = getattr(delta, "content", None)
                        if piece:
                            content_parts.append(piece)
                try:
                    last_chunk_dump = json.dumps(
                        chunk.model_dump(exclude_none=True) if hasattr(chunk, "model_dump") else str(chunk),
                        ensure_ascii=False,
                    )[:600]
                except Exception:
                    last_chunk_dump = str(chunk)[:600]

            duration_sec = time.perf_counter() - t0
            text = "".join(content_parts).strip()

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

            if not text:
                reasoning_text = "".join(reasoning_parts).strip()
                reasoning_tail = reasoning_text[-240:].replace("\n", " ") if reasoning_text else ""
                usage_dump = ""
                try:
                    usage_dump = json.dumps(
                        usage.model_dump(exclude_none=True) if hasattr(usage, "model_dump") else str(usage),
                        ensure_ascii=False,
                    )[:400]
                except Exception:
                    usage_dump = str(usage)[:400]

                err_detail = (
                    f"Модель {model_name} вернула пустой ответ "
                    f"(finish_reason={finish_reason or '-'}, chunks={chunk_count}, "
                    f"delta_keys={sorted(non_empty_delta_keys)}, "
                    f"reasoning_chars={len(reasoning_text)}, thoughts={thoughts_tokens})"
                )
                logger.warning(
                    f"⚠️ Пустой стрим DeepSeek ({model_name}) для '{place_name}': "
                    f"finish_reason={finish_reason or '-'} | chunks={chunk_count} | "
                    f"delta_keys={sorted(non_empty_delta_keys)} | "
                    f"reasoning_chars={len(reasoning_text)} | thoughts={thoughts_tokens} | out={output_tokens} | "
                    f"usage={usage_dump or '-'} | last_chunk={last_chunk_dump or '-'} | "
                    f"reasoning_tail={reasoning_tail or '-'}"
                )
                if (prompt_tokens + completion_tokens + thoughts_tokens) > 0:
                    log_cb(
                        operation_name=op_label,
                        elapsed=duration_sec,
                        raw_in_tok=prompt_tokens,
                        cached_tok=cached_tokens,
                        out_tok=output_tokens,
                        thoughts_tok=thoughts_tokens,
                        search_queries_count=search_count,
                    )
                return "", err_detail

            logger.info(
                f"✅ [DeepSeek Resp: {place_name}] {duration_sec:.2f}s | finish_reason={finish_reason or '-'} | "
                f"chunks={chunk_count} | reasoning_chars={len(reasoning_parts)} | thoughts={thoughts_tokens} | out={output_tokens}"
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
        except (APIConnectionError, APITimeoutError) as e:
            last_err = str(e)
            logger.warning(f"⚠️ Сетевой сбой DeepSeek ({model_name}, попытка {attempt}/3) для '{place_name}': {e}")
            if attempt < 3:
                time.sleep(attempt * 1.5)
                continue
        except Exception as e:
            last_err = str(e)
            logger.error(f"Ошибка при вызове DeepSeek ({model_name}): {e}")
            if ("connection" in last_err.lower() or "429" in last_err or "503" in last_err) and attempt < 3:
                time.sleep(attempt * 1.5)
                continue
            break

    return "", f"Ошибка API DeepSeek ({model_name}): {last_err}"


def generate_visual_observations(
    images_bytes: list[tuple[bytes, str]],
    prompt: str,
    place_name: str,
    log_cb,
    model_name: str,
    api_key: str,
    base_url: str | None = "https://api.deepseek.com",
    max_output_tokens: int = 512,
    thinking_effort: str = "none",
) -> str:
    """Мультимодальный вызов через клиент DeepSeek (OpenAI-совместимый формат image_url)."""
    if not images_bytes:
        return ""
    if not api_key:
        raise RuntimeError(f"Не задан API-ключ для модели {model_name}")

    client = _get_client(api_key=api_key, base_url=base_url or "https://api.deepseek.com")
    content: list[dict] = [{"type": "text", "text": prompt}]
    for raw_bytes, mime in images_bytes:
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:{mime or 'image/jpeg'};base64,{b64}"},
        })

    thinking_mode = (thinking_effort or "none").strip().lower()
    kwargs: dict = {
        "model": model_name,
        "messages": [{"role": "user", "content": content}],
        "max_tokens": max_output_tokens,
    }
    if thinking_mode == "none":
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        kwargs["temperature"] = 0
    elif thinking_mode in ("low", "medium", "high", "max"):
        kwargs["reasoning_effort"] = thinking_mode
    else:
        kwargs["extra_body"] = {"thinking": {"type": "enabled"}}

    t0 = time.perf_counter()
    resp = client.chat.completions.create(**kwargs)
    elapsed = time.perf_counter() - t0

    usage = getattr(resp, "usage", None)
    raw_in_tok = getattr(usage, "prompt_tokens", 0) or 0
    completion_tok = getattr(usage, "completion_tokens", 0) or 0
    prompt_details = getattr(usage, "prompt_tokens_details", None)
    cached_tok = (
        getattr(prompt_details, "cached_tokens", 0)
        if prompt_details is not None
        else getattr(usage, "prompt_cache_hit_tokens", 0)
    ) or 0
    comp_details = getattr(usage, "completion_tokens_details", None)
    thoughts_tok = (getattr(comp_details, "reasoning_tokens", 0) or 0) if comp_details is not None else 0
    safety_tok = (getattr(comp_details, "safety_tokens", 0) or 0) if comp_details is not None else 0
    out_tok = max(0, completion_tok - thoughts_tok)

    log_cb(
        f"Фото-дескриптор ({model_name}): {place_name}",
        elapsed,
        raw_in_tok=raw_in_tok,
        cached_tok=cached_tok,
        out_tok=out_tok,
        thoughts_tok=thoughts_tok,
        search_queries_count=0,
    )

    choices = getattr(resp, "choices", None) or []
    if not choices:
        return ""
    choice0 = choices[0]
    msg = getattr(choice0, "message", None)
    text = (getattr(msg, "content", None) or "").strip()
    if not text:
        finish_reason = getattr(choice0, "finish_reason", None) or "-"
        refusal = getattr(msg, "refusal", None) or ""
        reasoning_len = len(getattr(msg, "reasoning_content", None) or "")
        logger.warning(
            f"⚠️ Пустой ответ Vision DeepSeek ({model_name}) для '{place_name}': "
            f"finish_reason={finish_reason} | thoughts={thoughts_tok} | safety={safety_tok} | "
            f"completion={completion_tok} | reasoning_chars={reasoning_len} | refusal={refusal!r}"
        )
    return text