"""FastAPI entrypoint for SiteSentinel QA dashboard, API, and auto-started Demo Site."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import (
    DEMO_SITE_HOST,
    DEMO_SITE_PORT,
    DEMO_SITE_URL,
    RUNS_DIR,
    STATIC_DIR,
    get_gemini_api_key,
    get_gemini_model,
)
from app.crawler import is_valid_http_url
from app.models import RunOptions, RunProgress
from app.runner import (
    execute_qa_run,
    generate_run_id,
    get_run_progress,
    get_run_report,
)

_BACKGROUND_TASKS: dict[str, asyncio.Task] = {}
_DEMO_SERVER: uvicorn.Server | None = None
_DEMO_THREAD: threading.Thread | None = None


def _is_port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, port)) == 0


def start_demo_site_background() -> None:
    """Start the Vanguard Digital demo site on port 8001 if not already running."""
    global _DEMO_SERVER, _DEMO_THREAD
    if _is_port_open(DEMO_SITE_HOST, DEMO_SITE_PORT):
        return

    from demo_site.server import demo_app

    config = uvicorn.Config(
        demo_app,
        host=DEMO_SITE_HOST,
        port=DEMO_SITE_PORT,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    _DEMO_SERVER = server

    def _serve() -> None:
        server.run()

    t = threading.Thread(target=_serve, name="demo-site-uvicorn", daemon=True)
    t.start()
    _DEMO_THREAD = t
    for _ in range(25):
        if _is_port_open(DEMO_SITE_HOST, DEMO_SITE_PORT):
            break
        time.sleep(0.1)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    start_demo_site_background()
    yield
    if _DEMO_SERVER is not None:
        _DEMO_SERVER.should_exit = True


app = FastAPI(title="SiteSentinel QA", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="dashboard_static")


@app.get("/", include_in_schema=False)
async def dashboard_home():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/health")
async def api_health():
    return {
        "status": "ok",
        "demo_url": DEMO_SITE_URL,
        "demo_reachable": _is_port_open(DEMO_SITE_HOST, DEMO_SITE_PORT),
        "gemini_configured": bool(get_gemini_api_key()),
        "gemini_model": get_gemini_model(),
    }


@app.post("/api/runs")
async def create_run(options: RunOptions):
    url = options.url.strip()
    if not is_valid_http_url(url):
        raise HTTPException(
            status_code=400,
            detail="Invalid URL. Enter a full http:// or https:// website address (for example, http://127.0.0.1:8001).",
        )
    run_id = generate_run_id()
    task = asyncio.create_task(execute_qa_run(run_id, options.model_copy(update={"url": url})))
    _BACKGROUND_TASKS[run_id] = task
    return {"run_id": run_id, "status": "running"}


@app.get("/api/runs")
async def list_runs():
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    items: list[dict] = []
    for entry in sorted(RUNS_DIR.iterdir(), key=lambda p: p.name, reverse=True):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        rep = get_run_report(entry.name)
        if rep:
            items.append(
                {
                    "run_id": rep.run_id,
                    "target_url": rep.target_url,
                    "started_at": rep.started_at,
                    "status": rep.status,
                    "score": rep.health_score.score,
                    "grade": rep.health_score.grade,
                    "totals": rep.totals.model_dump(),
                    "issue_count": len(rep.issues),
                }
            )
        else:
            prog = get_run_progress(entry.name)
            if prog:
                items.append(
                    {
                        "run_id": prog.run_id,
                        "target_url": prog.current_page,
                        "started_at": "",
                        "status": prog.status,
                        "score": None,
                        "grade": "-",
                        "totals": None,
                        "issue_count": 0,
                    }
                )
        if len(items) >= 20:
            break
    return {"runs": items}


@app.get("/api/runs/{run_id}/progress")
async def run_progress(run_id: str):
    prog = get_run_progress(run_id)
    if not prog:
        raise HTTPException(status_code=404, detail="Run not found.")
    return prog


@app.get("/api/runs/{run_id}")
async def run_detail(run_id: str):
    rep = get_run_report(run_id)
    if rep:
        return rep
    prog = get_run_progress(run_id)
    if prog:
        return JSONResponse(status_code=202, content={"status": prog.status, "progress": prog.model_dump()})
    raise HTTPException(status_code=404, detail="Run not found.")


@app.get("/api/runs/{run_id}/files/{file_path:path}")
async def run_file(run_id: str, file_path: str):
    run_dir = (RUNS_DIR / run_id).resolve()
    target = (run_dir / file_path).resolve()
    if not str(target).startswith(str(run_dir)) or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Evidence file not found.")
    return FileResponse(target)


@app.get("/api/runs/{run_id}/report/{fmt}")
async def download_report(run_id: str, fmt: str):
    fmt_clean = fmt.lower().strip()
    if fmt_clean not in {"html", "pdf", "json"}:
        raise HTTPException(status_code=400, detail="Format must be html, pdf, or json.")
    run_dir = RUNS_DIR / run_id
    file_path = run_dir / f"report.{fmt_clean}"
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Report file not found yet.")
    media_types = {
        "html": "text/html; charset=utf-8",
        "pdf": "application/pdf",
        "json": "application/json",
    }
    return FileResponse(
        path=file_path,
        media_type=media_types[fmt_clean],
        filename=f"SiteSentinel_{run_id}.{fmt_clean}",
    )
