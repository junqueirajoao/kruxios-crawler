from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

import main as crawler


class ScanRequest(BaseModel):
    language: Literal["pt", "en"] = "pt"
    mode: Literal["Asset", "YouTube", "Keyword"]
    query: str = Field(..., min_length=1)
    include_chrome: bool = True
    urls: list[str] | str

    @field_validator("query")
    @classmethod
    def validate_query_not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Query cannot be empty.")
        return cleaned

    @field_validator("urls")
    @classmethod
    def normalize_urls(cls, value: list[str] | str) -> list[str]:
        raw_items = value.split() if isinstance(value, str) else value
        cleaned = [item.strip() for item in raw_items if item and item.strip()]
        deduped = list(dict.fromkeys(cleaned))
        if not deduped:
            raise ValueError("At least one URL is required.")
        return deduped


class ExportRequest(BaseModel):
    format: Literal["txt", "json"] = "json"
    language: Literal["pt", "en"] = "pt"
    mode: Literal["Asset", "YouTube", "Keyword"] = "Keyword"
    query: str = ""
    include_chrome: bool = True
    job_id: str | None = None
    lines: list[str] = Field(default_factory=list)
    records: list[dict[str, Any]] = Field(default_factory=list)


JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = asyncio.Lock()
MAX_STORED_JOBS = 100


def _build_summary_dict(records: list[dict[str, Any]], lang: str) -> dict[str, Any]:
    labels = crawler.MESSAGES[lang]
    found = sum(1 for r in records if r.get("status") == "success" and r.get("found"))
    absent = sum(1 for r in records if r.get("status") == "success" and not r.get("found"))
    redirected = sum(1 for r in records if r.get("status") == "redirect")
    not_found = sum(1 for r in records if r.get("status") == "not_found")
    errors = sum(1 for r in records if r.get("status") == "error")

    return {
        "title": labels["summary_title"],
        "total": len(records),
        "found": found,
        "absent": absent,
        "redirected": redirected,
        "not_found": not_found,
        "errors": errors,
        "labels": {
            "total": labels["summary_total"],
            "found": labels["summary_found"],
            "absent": labels["summary_absent"],
            "redirected": labels["summary_redirected"],
            "not_found": labels["summary_not_found"],
            "errors": labels["summary_errors"],
        },
        "formatted_lines": crawler._build_summary_lines(records, lang),
    }


async def _prune_old_jobs() -> None:
    async with JOBS_LOCK:
        if len(JOBS) <= MAX_STORED_JOBS:
            return
        completed_ids = [
            job_id
            for job_id, data in JOBS.items()
            if data.get("status") in {"completed", "failed"}
        ]
        overflow = len(JOBS) - MAX_STORED_JOBS
        for job_id in completed_ids[:overflow]:
            JOBS.pop(job_id, None)


async def _run_scan_job(job_id: str, payload: ScanRequest) -> None:
    async with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        job["status"] = "running"
        job["started_at"] = datetime.now(timezone.utc).isoformat()

    try:
        pattern = crawler.search_pattern(payload.mode, payload.query, payload.language)
        semaphore = asyncio.Semaphore(crawler.CONCURRENCY)
        fallback = crawler.PlaywrightFallback(max_concurrent=crawler.PLAYWRIGHT_CONCURRENCY)

        all_lines: list[str] = []
        all_records: list[dict[str, Any]] = []
        completed_urls = 0

        async def run_single(client: httpx.AsyncClient, target_url: str) -> tuple[list[str], list[dict[str, Any]]]:
            async with semaphore:
                await asyncio.sleep(0.25)
                return await crawler.analyze_url_chain(
                    client,
                    target_url,
                    payload.mode,
                    pattern,
                    lang=payload.language,
                    fallback=fallback,
                    include_chrome=payload.include_chrome,
                )

        try:
            async with httpx.AsyncClient(
                max_redirects=10,
                timeout=crawler.TIMEOUT_SECONDS,
            ) as client:
                tasks = [asyncio.create_task(run_single(client, u)) for u in payload.urls]
                for coro in asyncio.as_completed(tasks):
                    lines_out, records = await coro
                    completed_urls += 1
                    async with JOBS_LOCK:
                        if job_id in JOBS:
                            JOBS[job_id]["completed_urls"] = completed_urls
                    all_lines.extend(lines_out)
                    all_records.extend(records)
        finally:
            await fallback.close()

        summary = _build_summary_dict(all_records, payload.language)

        async with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id].update(
                    {
                        "status": "completed",
                        "completed_urls": len(payload.urls),
                        "lines": all_lines,
                        "records": all_records,
                        "summary": summary,
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
    except Exception as exc:
        async with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id].update(
                    {
                        "status": "failed",
                        "error": str(exc),
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                    }
                )


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    async with JOBS_LOCK:
        JOBS.clear()


app = FastAPI(title="Kruxios Crawler API", version="1.0.0", lifespan=lifespan)

allowed_origins_raw = os.getenv("ALLOWED_ORIGINS", "*")
allowed_origins = [origin.strip() for origin in allowed_origins_raw.split(",") if origin.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins or ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {
        "status": "ok",
        "playwright_stealth": str(crawler.HAS_STEALTH).lower(),
    }


@app.post("/api/scan", status_code=202)
async def create_scan(payload: ScanRequest) -> dict[str, Any]:
    try:
        crawler.search_pattern(payload.mode, payload.query, payload.language)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    await _prune_old_jobs()
    job_id = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()

    async with JOBS_LOCK:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "queued",
            "created_at": now_iso,
            "language": payload.language,
            "mode": payload.mode,
            "query": payload.query,
            "include_chrome": payload.include_chrome,
            "total_urls": len(payload.urls),
            "completed_urls": 0,
            "lines": [],
            "records": [],
            "summary": None,
            "error": None,
        }

    asyncio.create_task(_run_scan_job(job_id, payload))
    return {
        "job_id": job_id,
        "status": "queued",
        "total_urls": len(payload.urls),
    }


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str) -> dict[str, Any]:
    async with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found.")
        return dict(job)


@app.post("/api/export")
async def export_results(
    payload: ExportRequest,
    download: bool = Query(default=True),
) -> Response:
    lines = list(payload.lines)
    records = list(payload.records)
    lang = payload.language
    mode = payload.mode
    query = payload.query
    include_chrome = payload.include_chrome

    if payload.job_id:
        async with JOBS_LOCK:
            job = JOBS.get(payload.job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found.")
        if job.get("status") != "completed":
            raise HTTPException(status_code=409, detail="Job is not completed yet.")
        lines = list(job.get("lines", []))
        records = list(job.get("records", []))
        lang = job.get("language", lang)
        mode = job.get("mode", mode)
        query = job.get("query", query)
        include_chrome = bool(job.get("include_chrome", include_chrome))

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"resultados_{timestamp}.{payload.format}"

    if payload.format == "json":
        report = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "language": lang,
            "mode": mode,
            "query": query,
            "search_in_menus_headers_footers": include_chrome,
            "total_results": len(records),
            "results": records,
        }
        body = json.dumps(report, ensure_ascii=False, indent=2)
        media_type = "application/json; charset=utf-8"
    else:
        summary_lines = crawler._build_summary_lines(records, lang)
        txt_lines = [*lines, "", *summary_lines]
        body = "\n".join(txt_lines) + "\n"
        media_type = "text/plain; charset=utf-8"

    headers = {}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'

    return Response(content=body.encode("utf-8"), media_type=media_type, headers=headers)
