#web_search.py
import json
import sys
import concurrent.futures
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

def _get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR        = _get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
GEMINI_SEARCH_MODEL = "gemini-3.8-flash"
_INDIA_TZ = timezone(timedelta(hours=5, minutes=30))
_INDIAN_INDICES = (
    ("NIFTY 50", "^NSEI"),
    ("SENSEX", "^BSESN"),
)


def _get_api_key() -> str:
    with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _gemini_search(query: str) -> str:
    from google import genai

    print(f"[WebSearch] Gemini generateContent model: {GEMINI_SEARCH_MODEL}")
    client   = genai.Client(api_key=_get_api_key())
    response = client.models.generate_content(
        model=GEMINI_SEARCH_MODEL,
        contents=query,
        config={"tools": [{"google_search": {}}]},
    )

    text_parts = []
    sources = []
    seen_urls = set()
    for candidate in response.candidates or []:
        content = getattr(candidate, "content", None)
        for part in getattr(content, "parts", None) or []:
            part_text = getattr(part, "text", None)
            if part_text:
                text_parts.append(part_text)

        grounding = getattr(candidate, "grounding_metadata", None)
        for chunk in getattr(grounding, "grounding_chunks", None) or []:
            web_source = getattr(chunk, "web", None)
            url = getattr(web_source, "uri", None)
            if url and url not in seen_urls:
                seen_urls.add(url)
                title = getattr(web_source, "title", None) or url
                sources.append(f"- {title}: {url}")

    text = "".join(text_parts).strip()
    if not text:
        raise ValueError("Gemini returned an empty response.")
    if sources:
        text += "\n\nSources:\n" + "\n".join(sources)
    return text


def _ddg_search(query: str, max_results: int = 6) -> list[dict]:
    try:
        from ddgs import DDGS
    except ImportError:
        from duckduckgo_search import DDGS

    results = []
    with DDGS() as ddgs:
        for r in ddgs.text(query, max_results=max_results):
            results.append({
                "title":   r.get("title",  ""),
                "snippet": r.get("body",   ""),
                "url":     r.get("href",   ""),
            })
    return results


def _ddg_news(query: str, max_results: int = 8) -> list[dict]:
    """DDG news search — returns actual articles, not website homepages."""
    try:
        from ddgs import DDGS
    except ImportError:
        from duckduckgo_search import DDGS

    try:
        results = []
        with DDGS() as ddgs:
            for r in ddgs.news(query, max_results=max_results):
                results.append({
                    "title":   r.get("title",  ""),
                    "snippet": r.get("body",   ""),
                    "url":     r.get("url",    ""),
                    "source":  r.get("source", ""),
                    "date":    r.get("date",   ""),
                })
    except Exception as e:
        print(f"[WebSearch] ⚠️ DDG news() failed ({e}) — falling back to text search")
        results = []

    if not results:
        print("[WebSearch] ⚠️ DDG news returned no articles — trying text search")
        text_results = _ddg_search(query, max_results=max_results)
        results = [
            {
                "title": item.get("title", ""),
                "snippet": item.get("snippet", ""),
                "url": item.get("url", ""),
                "source": "DuckDuckGo Search",
                "date": "",
            }
            for item in text_results
        ]
    return results


def _fetch_yahoo_index(name: str, symbol: str) -> dict:
    encoded_symbol = urllib.parse.quote(symbol, safe="")
    endpoint = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded_symbol}"
        "?range=1d&interval=1m"
    )
    request = urllib.request.Request(
        endpoint,
        headers={"User-Agent": "Mozilla/5.0 (compatible; SYRA market lookup)"},
    )
    with urllib.request.urlopen(request, timeout=6) as response:
        payload = json.load(response)

    chart = payload.get("chart", {})
    if chart.get("error"):
        raise RuntimeError(str(chart["error"]))
    results = chart.get("result") or []
    if not results:
        raise RuntimeError("Yahoo Finance returned no chart data.")

    meta = results[0].get("meta", {})
    try:
        price = float(meta["regularMarketPrice"])
        previous_close = float(meta.get("chartPreviousClose") or meta["previousClose"])
        timestamp = int(meta["regularMarketTime"])
    except (KeyError, TypeError, ValueError) as e:
        raise RuntimeError("Yahoo Finance response is missing a quote, previous close, or timestamp.") from e
    if previous_close == 0:
        raise RuntimeError("Yahoo Finance returned an invalid previous close.")

    change = price - previous_close
    change_percent = change / previous_close * 100
    return {
        "name": name,
        "price": price,
        "currency": meta.get("currency", "INR"),
        "change": change,
        "change_percent": change_percent,
        "updated": datetime.fromtimestamp(timestamp, _INDIA_TZ).strftime("%Y-%m-%d %H:%M:%S IST"),
        "url": f"https://finance.yahoo.com/quote/{encoded_symbol}/",
    }


def _fetch_indian_market_snapshot() -> str:
    quotes = []
    failures = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        futures = {
            executor.submit(_fetch_yahoo_index, name, symbol): name
            for name, symbol in _INDIAN_INDICES
        }
        try:
            for future in concurrent.futures.as_completed(futures, timeout=7):
                name = futures[future]
                try:
                    quotes.append(future.result())
                except Exception as e:
                    failures.append(f"{name}: {e}")
        except concurrent.futures.TimeoutError:
            finished = {future for future in futures if future.done()}
            failures.extend(
                f"{futures[future]}: request timed out"
                for future in futures
                if future not in finished
            )

    if not quotes:
        raise RuntimeError("; ".join(failures) or "No current index quotes were returned.")

    lines = ["Indian index snapshot — last reported values (Yahoo Finance):"]
    for quote in sorted(quotes, key=lambda item: item["name"]):
        lines.extend((
            f"{quote['name']}: {quote['price']:,.2f} {quote['currency']} "
            f"({quote['change']:+,.2f}, {quote['change_percent']:+.2f}%)",
            f"  Updated: {quote['updated']}",
            f"  Source: {quote['url']}",
        ))
    if failures:
        lines.append("Unavailable index data: " + "; ".join(failures))
    lines.append("Top gainers/losers: not provided by this index quote feed.")
    print(f"[WebSearch] Yahoo Finance index quotes captured: {len(quotes)}/{len(_INDIAN_INDICES)}")
    return "\n".join(lines)


def _google_news_rss(query: str, max_results: int = 6) -> list[dict]:
    """Fetch personal-use Google News RSS headlines with source and publish time."""
    params = urllib.parse.urlencode({
        "q": query,
        "hl": "en-IN",
        "gl": "IN",
        "ceid": "IN:en",
    })
    endpoint = f"https://news.google.com/rss/search?{params}"
    request = urllib.request.Request(
        endpoint,
        headers={"User-Agent": "Mozilla/5.0 (compatible; SYRA market news)"},
    )
    with urllib.request.urlopen(request, timeout=6) as response:
        root = ET.fromstring(response.read())

    articles = []
    seen_urls = set()
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or "").strip()
        if not title or not url or url in seen_urls:
            continue
        seen_urls.add(url)
        published = (item.findtext("pubDate") or "").strip()
        if published:
            try:
                published_at = parsedate_to_datetime(published)
                if published_at.tzinfo is None:
                    published_at = published_at.replace(tzinfo=timezone.utc)
                published = published_at.astimezone(_INDIA_TZ).strftime("%Y-%m-%d %H:%M IST")
            except (TypeError, ValueError, OverflowError):
                pass
        articles.append({
            "title": title,
            "source": (item.findtext("source") or "").strip(),
            "date": published,
            "url": url,
        })
        if len(articles) >= max_results:
            break
    print(f"[WebSearch] Google News RSS headlines captured: {len(articles)}")
    return articles


def _format_ddg(query: str, results: list[dict]) -> str:
    if not results:
        return f"No results found for: {query}"

    lines = [f"Search results for: {query}\n"]
    for i, r in enumerate(results, 1):
        if r.get("title"):   lines.append(f"{i}. {r['title']}")
        if r.get("snippet"): lines.append(f"   {r['snippet']}")
        if r.get("url"):     lines.append(f"   Source: {r['url']}")
        lines.append("")
    return "\n".join(lines).strip()


def _format_news(query: str, results: list[dict]) -> str:
    if not results:
        return f"No news found for: {query}"

    lines = [f"Latest news: {query}\n"]
    for i, r in enumerate(results, 1):
        title = r.get("title", "")
        if not title:
            continue
        metadata = [value for value in (r.get("source"), r.get("date")) if value]
        src = f"  [{' | '.join(metadata)}]" if metadata else ""
        lines.append(f"{i}. {title}{src}")
        if r.get("snippet"):
            snippet = r["snippet"].strip()
            lines.append(f"   {snippet[:300]}{'...' if len(snippet) > 300 else ''}")
        if r.get("url"):
            lines.append(f"   {r['url']}")
        lines.append("")
    formatted = "\n".join(lines).strip()
    return formatted if len(lines) > 1 else f"No news found for: {query}"


# ── Briefing helper ────────────────────────────────────────────────────────────

def _gemini_headlines(n: int = 5) -> tuple[list[str], str]:
    """
    Fetches current headlines via Gemini grounded search.
    Optimised for speed: minimal prompt + strict token cap.
    Returns (headline_list, raw_text_for_display).
    """
    import re
    from google import genai

    client = genai.Client(api_key=_get_api_key())
    response = client.models.generate_content(
        model=GEMINI_SEARCH_MODEL,
        contents=f"Current world news: {n} headlines. Numbered list, titles only.",
        config={"tools": [{"google_search": {}}]},
    )

    raw = ""
    for part in response.candidates[0].content.parts:
        if hasattr(part, "text") and part.text:
            raw += part.text

    headlines = []
    for line in raw.strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        # Only accept lines that begin with a number — skips preamble/closing sentences
        if not re.match(r'^[\d]+[.\)\-]', line):
            continue
        clean = re.sub(r'^[\d]+[.\)\-]\s*', '', line)
        clean = re.sub(r'^\*+\s*',          '', clean).strip()
        if clean and len(clean) > 10:
            headlines.append(clean)

    return headlines[:n], raw.strip()


# ── Modes ──────────────────────────────────────────────────────────────────────

def _search(query: str) -> str:
    """Default search — Gemini grounded, DDG fallback."""
    try:
        return _gemini_search(query)
    except Exception as e:
        print(f"[WebSearch] ⚠️ Gemini failed ({e}) — trying DDG...")
        results = _ddg_search(query)
        return _format_ddg(query, results)


def _is_indian_market_query(query: str) -> bool:
    lowered = query.casefold()
    market_terms = (
        "share market", "stock market", "market news", "market today",
        "nifty", "sensex", "nse", "bse",
    )
    other_market_terms = (
        "nasdaq", "dow jones", "s&p 500", "wall street", "ftse", "nikkei",
        "hang seng", "tsx", "asx", "us market", "us stock", "usa stock",
        "uk market", "uk stock", "united states", "united kingdom",
        "world market", "global market", "world stock",
    )
    return (
        any(term in lowered for term in market_terms)
        and not any(term in lowered for term in other_market_terms)
    )


def _news(query: str) -> str:
    """
    Runs Gemini grounded search and DDG news in parallel, returning each
    available result so a single generic or incomplete backend cannot mask the
    other source.
    """
    import threading

    original_query = query.strip() or "world news today"
    lowered_query = original_query.casefold()
    is_indian_market_query = _is_indian_market_query(original_query)
    if is_indian_market_query:
        ddg_query = (
            f"India NSE BSE Nifty 50 Sensex {original_query}"
            if "india" not in lowered_query
            else original_query
        )
        gemini_query = (
            f"Latest Indian stock-market news for {ddg_query}. "
            "Report factual headlines with the source and publication date/time in Indian Standard Time when available. "
            "Do not invent live index values, percentage changes, dates, or source links; "
            "say clearly if an exact live quote is unavailable."
        )
        rss_query = f"India NSE BSE Nifty 50 Sensex {original_query}"
    else:
        ddg_query = original_query
        gemini_query = f"latest news today: {original_query}"
        rss_query = ""

    result_box = {"Gemini Search": "", "DuckDuckGo News": ""}
    if is_indian_market_query:
        result_box["Yahoo Finance Indices"] = ""
        result_box["Google News RSS"] = ""
    failure_box = []
    lock = threading.Lock()
    done_evt = threading.Event()
    completed = [0]
    finished_sources = set()
    expected_sources = len(result_box)

    def _store(source: str, result: str = "", error: str = "") -> None:
        with lock:
            finished_sources.add(source)
            if result and not result.startswith("No news found for:"):
                result_box[source] = result
            if error:
                failure_box.append(f"{source}: {error}")
            completed[0] += 1
            if completed[0] == expected_sources:
                done_evt.set()

    def _try_gemini():
        try:
            result = _gemini_search(gemini_query).strip()
            _store("Gemini Search", result=result, error="" if result else "empty response")
        except Exception as e:
            print(f"[WebSearch] ⚠️ Gemini news failed ({e})")
            _store("Gemini Search", error=str(e))

    def _try_ddg():
        try:
            results = _ddg_news(ddg_query, max_results=8)
            if results:
                _store("DuckDuckGo News", result=_format_news(ddg_query, results))
            else:
                _store("DuckDuckGo News", error="no matching articles or search snippets")
        except Exception as e:
            print(f"[WebSearch] ⚠️ DDG news failed ({e})")
            _store("DuckDuckGo News", error=str(e))

    workers = [
        threading.Thread(target=_try_gemini, daemon=True),
        threading.Thread(target=_try_ddg, daemon=True),
    ]
    if is_indian_market_query:
        def _try_yahoo_indices():
            try:
                _store("Yahoo Finance Indices", result=_fetch_indian_market_snapshot())
            except Exception as e:
                print(f"[WebSearch] ⚠️ Yahoo Finance indices failed ({e})")
                _store("Yahoo Finance Indices", error=str(e))

        def _try_google_news():
            try:
                articles = _google_news_rss(rss_query, max_results=6)
                if articles:
                    _store("Google News RSS", result=_format_news(rss_query, articles))
                else:
                    _store("Google News RSS", error="no matching headlines")
            except Exception as e:
                print(f"[WebSearch] ⚠️ Google News RSS failed ({e})")
                _store("Google News RSS", error=str(e))

        workers.extend((
            threading.Thread(target=_try_yahoo_indices, daemon=True),
            threading.Thread(target=_try_google_news, daemon=True),
        ))

    for worker in workers:
        worker.start()

    done_evt.wait(timeout=15.0)
    with lock:
        available = [f"=== {source} ===\n{result}" for source, result in result_box.items() if result]
        failures = list(failure_box)
        pending = [source for source in result_box if source not in finished_sources]

    if available:
        combined = "\n\n".join(available)
        if failures:
            combined += "\n\nUnavailable sources: " + "; ".join(failures)
        if pending:
            combined += f"\n\n[Timed out waiting for: {', '.join(pending)}.]"
        return combined
    detail = "; ".join(failures)
    if pending:
        detail = "; ".join(part for part in (detail, f"timed out: {', '.join(pending)}") if part)
    return f"Couldn't retrieve current news for: {original_query}. {detail or 'No matching articles were returned.'}"


def _research(query: str) -> str:
    """
    Deep dive — asks Gemini for a comprehensive answer with context.
    Falls back to a wider DDG fetch.
    """
    research_query = (
        f"Comprehensive, detailed explanation of: {query}. "
        "Include background context, key facts, current state, and important nuances."
    )
    try:
        return _gemini_search(research_query)
    except Exception as e:
        print(f"[WebSearch] ⚠️ Research Gemini failed ({e}) — DDG fallback...")
        results = _ddg_search(query, max_results=10)
        return _format_ddg(query, results)


def _is_metal_rate_query(query: str) -> bool:
    lowered = query.casefold()
    has_metal = any(term in lowered for term in ("gold", "silver", "sona", "sone", "chandi"))
    has_rate_intent = any(
        term in lowered
        for term in ("rate", "price", "per gram", "per 10g", "per 10 g", "bhav", "bhaav", "daam")
    )
    return has_metal and has_rate_intent


def _price(query: str) -> str:
    """Look up product prices and current India gold/silver rates."""
    lowered = query.casefold()
    metal = next(
        (term for term in ("gold", "silver") if term in lowered),
        None,
    )
    is_india_query = any(term in lowered for term in ("india", "inr", "rupee", "rupees"))
    non_indian_markers = (
        "dubai", "uae", "usd", "united states", "usa", "uk", "london",
        "singapore", "canada", "australia", "europe", "euro",
    )

    if metal:
        if is_india_query or not any(term in lowered for term in non_indian_markers):
            fallback_query = f"{metal} rate today India 22K 24K INR per gram per 10 grams"
            price_query = (
                f"Find today's {metal} rate in India. Give 22K and 24K rates in INR per gram "
                "and per 10 grams when available. Include the source URL and its update date/time "
                "in IST. Do not guess or present an undated value as live."
            )
        else:
            fallback_query = f"{query} rate today source updated date time"
            price_query = (
                f"Find the current {query} rate. Include currency, unit, source URL, and update "
                "date/time. Do not guess or present an undated value as live."
            )
    else:
        price_query = f"current price of {query} — how much does it cost today"
        fallback_query = f"{query} price buy"

    try:
        return _gemini_search(price_query)
    except Exception as e:
        print(f"[WebSearch] ⚠️ Price Gemini failed ({e}) — DDG fallback...")
        try:
            results = _ddg_search(fallback_query, max_results=6)
        except Exception as ddg_error:
            print(f"[WebSearch] ❌ Price DDG fallback failed ({ddg_error})")
            return f"Couldn't verify the current {metal or 'price'} for {query}. Gemini and DuckDuckGo search both failed."

        if not results:
            if metal:
                return (
                    f"Couldn't verify today's {metal} rate for {query}: Gemini search failed "
                    f"({e}) and DuckDuckGo returned no matching results. No rate was quoted."
                )
            return _format_ddg(query, results)

        formatted = _format_ddg(fallback_query, results)
        if metal:
            formatted += (
                "\n\nSearch snippets only: confirm the source's update date/time before "
                "treating a value as today's live rate."
            )
        return formatted


def _compare(items: list[str], aspect: str) -> str:
    query = (
        f"Compare {', '.join(items)} in terms of {aspect}. "
        "Give specific facts and data."
    )
    try:
        return _gemini_search(query)
    except Exception as e:
        print(f"[WebSearch] ⚠️ Gemini compare failed: {e} — falling back to DDG")

    all_results: dict[str, list] = {}
    for item in items:
        try:
            all_results[item] = _ddg_search(f"{item} {aspect}", max_results=3)
        except Exception:
            all_results[item] = []

    lines = [f"Comparison — {aspect.upper()}", "─" * 40]
    for item in items:
        lines.append(f"\n▸ {item}")
        for r in all_results.get(item, [])[:2]:
            if r.get("snippet"):
                lines.append(f"  • {r['snippet']}")
            if r.get("url"):
                lines.append(f"    {r['url']}")
    return "\n".join(lines)


# ── Public entry point ─────────────────────────────────────────────────────────

def web_search(
    parameters:     dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    query  = params.get("query", "").strip()
    mode   = params.get("mode",  "search").lower().strip()
    items  = params.get("items", [])
    aspect = params.get("aspect", "general").strip() or "general"

    if not query and not items:
        return "Please provide a search query."

    if items and mode not in ("compare",):
        mode = "compare"
    elif mode == "news" and _is_metal_rate_query(query):
        mode = "price"
        params["mode"] = mode
    elif mode == "search" and _is_indian_market_query(query):
        mode = "news"
        params["mode"] = mode

    if player:
        player.write_log(f"[Search:{mode}] {query or ', '.join(items)}")

    print(f"[WebSearch] 🔍 mode={mode!r}  query={query!r}")

    try:
        if mode == "compare" and items:
            return _compare(items, aspect)
        if mode == "news":
            return _news(query)
        if mode == "research":
            return _research(query)
        if mode == "price":
            return _price(query)
        return _search(query)

    except Exception as e:
        print(f"[WebSearch] ❌ All backends failed: {e}")
        return f"Search failed: {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "web_search",
    "description": "Searches the web. Use for ANY question about current facts, events, prices, or topics — always prefer this over guessing. Use mode='news' for current headlines rather than browser navigation; mode='price' for current gold/silver rates and product prices. Generic Indian 'share market' or 'stock market' news queries default to NSE/BSE/Nifty 50/Sensex. This tool reports sourced results; do not claim an exact live quote unless the returned result includes the value, source, and update time. Modes: 'search' (default), 'news' (latest headlines on a topic), 'research' (deep comprehensive answer), 'price' (product or commodity price lookup), 'compare' (side-by-side comparison of items).",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "query": {
                "type": "STRING",
                "description": "Search query or topic"
            },
            "mode": {
                "type": "STRING",
                "description": "search | news | research | price | compare"
            },
            "items": {
                "type": "ARRAY",
                "items": {
                    "type": "STRING"
                },
                "description": "Items to compare (compare mode)"
            },
            "aspect": {
                "type": "STRING",
                "description": "Comparison aspect: price | specs | reviews | features"
            }
        },
        "required": [
            "query"
        ]
    },
    "handler": web_search,
}
