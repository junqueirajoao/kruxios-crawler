from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from playwright.async_api import Browser, Playwright, async_playwright

try:
    from playwright_stealth import Stealth

    _STEALTH_RUNNER = Stealth()
    HAS_STEALTH = True
except Exception:
    try:
        from playwright_stealth import stealth_async as _stealth_async  # type: ignore

        _STEALTH_RUNNER = _stealth_async
        HAS_STEALTH = True
    except Exception:
        _STEALTH_RUNNER = None
        HAS_STEALTH = False


CONCURRENCY = int(os.getenv("CRAWLER_CONCURRENCY", "4"))
PLAYWRIGHT_CONCURRENCY = int(os.getenv("PLAYWRIGHT_CONCURRENCY", "1"))
TIMEOUT_SECONDS = float(os.getenv("CRAWLER_TIMEOUT_SECONDS", "25.0"))

STEALTH_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    "Upgrade-Insecure-Requests": "1",
}

MESSAGES: dict[str, dict[str, str]] = {
    "pt": {
        "found": "ENCONTRADO",
        "not_found_in_page": "NÃO ENCONTRADO",
        "redirect": "REDIRECIONADO",
        "not_found_url": "PÁGINA NÃO ENCONTRADA (404)",
        "error": "ERRO",
        "summary_title": "RESUMO DA VARREDURA",
        "summary_total": "Total de URLs",
        "summary_found": "Encontrados",
        "summary_absent": "Não encontrados",
        "summary_redirected": "Redirecionados",
        "summary_not_found": "404 / Não encontrados",
        "summary_errors": "Erros",
    },
    "en": {
        "found": "FOUND",
        "not_found_in_page": "NOT FOUND",
        "redirect": "REDIRECTED",
        "not_found_url": "NOT FOUND (404)",
        "error": "ERROR",
        "summary_title": "SCAN SUMMARY",
        "summary_total": "Total URLs",
        "summary_found": "Found",
        "summary_absent": "Not found",
        "summary_redirected": "Redirected",
        "summary_not_found": "404 / Not found",
        "summary_errors": "Errors",
    },
}


def extract_youtube_id(value: str) -> str:
    cleaned = value.strip()
    patterns = [
        r"(?:v=|/embed/|/shorts/|/live/|youtu\.be/)([A-Za-z0-9_-]{11})",
        r"^([A-Za-z0-9_-]{11})$",
    ]
    for pattern in patterns:
        match = re.search(pattern, cleaned)
        if match:
            return match.group(1)
    return cleaned


def search_pattern(mode: str, query: str, lang: str = "pt") -> re.Pattern[str]:
    _ = lang
    cleaned = query.strip()
    if not cleaned:
        raise ValueError("Query cannot be empty.")

    if mode == "Asset":
        return re.compile(re.escape(cleaned), re.IGNORECASE)
    if mode == "YouTube":
        vid = extract_youtube_id(cleaned)
        return re.compile(re.escape(vid), re.IGNORECASE)
    if mode == "Keyword":
        tokens = [re.escape(part) for part in cleaned.split() if part]
        joined = r"\s+".join(tokens) if tokens else re.escape(cleaned)
        return re.compile(joined, re.IGNORECASE)

    raise ValueError(f"Unsupported mode: {mode}")


def _strip_chrome_sections(html: str) -> str:
    cleaned = re.sub(r"<(header|nav|footer)\b[^>]*>.*?</\1>", " ", html, flags=re.IGNORECASE | re.DOTALL)
    return cleaned


def _extract_candidate_asset_urls(html: str, base_url: str, pattern: re.Pattern[str]) -> list[str]:
    matches: list[str] = []
    attr_matches = re.findall(r"""(?:src|href|data-src|content)=["']([^"']+)["']""", html, flags=re.IGNORECASE)
    for raw in attr_matches:
        if pattern.search(raw):
            resolved = urljoin(base_url, raw)
            if resolved not in matches:
                matches.append(resolved)
    return matches


def _match_in_content(content: str, mode: str, pattern: re.Pattern[str], base_url: str, include_chrome: bool) -> tuple[bool, list[str]]:
    target_html = content if (mode != "Keyword" or include_chrome) else _strip_chrome_sections(content)
    text_only = re.sub(r"<[^>]+>", " ", target_html)
    text_only = re.sub(r"\s+", " ", text_only).strip()

    if mode == "Asset":
        matched_urls = _extract_candidate_asset_urls(target_html, base_url, pattern)
        if matched_urls:
            return True, matched_urls
        if pattern.search(target_html):
            return True, []
        return False, []

    if mode == "YouTube":
        found = bool(pattern.search(target_html))
        return found, []

    found = bool(pattern.search(text_only)) or bool(pattern.search(target_html))
    return found, []


@dataclass
class PlaywrightFallback:
    max_concurrent: int = PLAYWRIGHT_CONCURRENCY

    def __post_init__(self) -> None:
        self._semaphore = asyncio.Semaphore(self.max_concurrent)
        self._lock = asyncio.Lock()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None

    async def _ensure_browser(self) -> Browser:
        async with self._lock:
            if self._browser is None:
                self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
            return self._browser

    async def _apply_stealth(self, page: Any) -> None:
        if not HAS_STEALTH or _STEALTH_RUNNER is None:
            return
        try:
            if hasattr(_STEALTH_RUNNER, "apply_stealth_async"):
                await _STEALTH_RUNNER.apply_stealth_async(page)
            elif callable(_STEALTH_RUNNER):
                res = _STEALTH_RUNNER(page)
                if asyncio.iscoroutine(res):
                    await res
        except Exception:
            pass

    async def fetch_html(self, url: str) -> str:
        async with self._semaphore:
            browser = await self._ensure_browser()
            context = await browser.new_context(
                user_agent=STEALTH_HEADERS["User-Agent"],
                locale="pt-BR",
            )
            page = await context.new_page()
            try:
                await self._apply_stealth(page)
                await page.goto(url, wait_until="domcontentloaded", timeout=int(TIMEOUT_SECONDS * 1000))
                await page.wait_for_timeout(1200)
                return await page.content()
            finally:
                await context.close()

    async def close(self) -> None:
        async with self._lock:
            if self._browser is not None:
                await self._browser.close()
                self._browser = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None


def _build_summary_lines(records: list[dict[str, Any]], lang: str = "pt") -> list[str]:
    labels = MESSAGES[lang]
    found = sum(1 for r in records if r.get("status") == "success" and r.get("found"))
    absent = sum(1 for r in records if r.get("status") == "success" and not r.get("found"))
    redirected = sum(1 for r in records if r.get("status") == "redirect")
    not_found = sum(1 for r in records if r.get("status") == "not_found")
    errors = sum(1 for r in records if r.get("status") == "error")

    return [
        f"=== {labels['summary_title']} ===",
        f"{labels['summary_total']}: {len(records)}",
        f"{labels['summary_found']}: {found}",
        f"{labels['summary_absent']}: {absent}",
        f"{labels['summary_redirected']}: {redirected}",
        f"{labels['summary_not_found']}: {not_found}",
        f"{labels['summary_errors']}: {errors}",
    ]


async def analyze_url_chain(
    client: httpx.AsyncClient,
    target_url: str,
    mode: str,
    pattern: re.Pattern[str],
    lang: str = "pt",
    fallback: PlaywrightFallback | None = None,
    include_chrome: bool = True,
) -> tuple[list[str], list[dict[str, Any]]]:
    labels = MESSAGES[lang]
    normalized_url = target_url if urlparse(target_url).scheme else f"https://{target_url}"
    lines: list[str] = []
    records: list[dict[str, Any]] = []

    try:
        response = await client.get(normalized_url, headers=STEALTH_HEADERS, follow_redirects=False)
        status_code = response.status_code

        if 300 <= status_code < 400:
            location = response.headers.get("location", "")
            resolved_loc = urljoin(normalized_url, location) if location else ""
            msg = f"[{labels['redirect']}] {normalized_url} -> {resolved_loc or location} ({status_code})"
            lines.append(msg)
            records.append(
                {
                    "url": normalized_url,
                    "status": "redirect",
                    "http_status": status_code,
                    "redirect_to": resolved_loc or location,
                    "found": False,
                    "matches": [],
                    "message": msg,
                }
            )
            return lines, records

        if status_code == 404:
            msg = f"[{labels['not_found_url']}] {normalized_url} (404)"
            lines.append(msg)
            records.append(
                {
                    "url": normalized_url,
                    "status": "not_found",
                    "http_status": 404,
                    "found": False,
                    "matches": [],
                    "message": msg,
                }
            )
            return lines, records

        html = response.text
        used_fallback = False

        if status_code in {401, 403, 429} or len(html.strip()) < 200:
            if fallback is not None:
                try:
                    html = await fallback.fetch_html(normalized_url)
                    used_fallback = True
                    status_code = 200
                except Exception:
                    pass

        if status_code >= 400 and not used_fallback:
            msg = f"[{labels['error']}] {normalized_url} (HTTP {status_code})"
            lines.append(msg)
            records.append(
                {
                    "url": normalized_url,
                    "status": "error",
                    "http_status": status_code,
                    "found": False,
                    "matches": [],
                    "message": msg,
                }
            )
            return lines, records

        found, matches = _match_in_content(
            html,
            mode=mode,
            pattern=pattern,
            base_url=normalized_url,
            include_chrome=include_chrome,
        )
        tag = labels["found"] if found else labels["not_found_in_page"]
        suffix = " [stealth-browser]" if used_fallback else ""
        detail = f" -> {', '.join(matches)}" if matches else ""
        msg = f"[{tag}] {normalized_url}{detail}{suffix}"
        lines.append(msg)
        records.append(
            {
                "url": normalized_url,
                "status": "success",
                "http_status": status_code,
                "found": found,
                "matches": matches,
                "used_playwright": used_fallback,
                "message": msg,
            }
        )
        return lines, records

    except Exception as exc:
        if fallback is not None:
            try:
                html = await fallback.fetch_html(normalized_url)
                found, matches = _match_in_content(
                    html,
                    mode=mode,
                    pattern=pattern,
                    base_url=normalized_url,
                    include_chrome=include_chrome,
                )
                tag = labels["found"] if found else labels["not_found_in_page"]
                detail = f" -> {', '.join(matches)}" if matches else ""
                msg = f"[{tag}] {normalized_url}{detail} [stealth-browser]"
                lines.append(msg)
                records.append(
                    {
                        "url": normalized_url,
                        "status": "success",
                        "http_status": 200,
                        "found": found,
                        "matches": matches,
                        "used_playwright": True,
                        "message": msg,
                    }
                )
                return lines, records
            except Exception:
                pass

        msg = f"[{labels['error']}] {normalized_url} ({exc})"
        lines.append(msg)
        records.append(
            {
                "url": normalized_url,
                "status": "error",
                "http_status": None,
                "found": False,
                "matches": [],
                "error": str(exc),
                "message": msg,
            }
        )
        return lines, records
