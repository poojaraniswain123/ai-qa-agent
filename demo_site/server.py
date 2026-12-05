"""Standalone FastAPI server for the Vanguard Digital demo agency website."""

from __future__ import annotations

from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

DEMO_DIR = Path(__file__).resolve().parent
STATIC_DIR = DEMO_DIR / "static"
PAGES_DIR = DEMO_DIR / "pages"

demo_app = FastAPI(title="Vanguard Digital — Demo Agency Site")
demo_app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="demo_static")


@demo_app.get("/", include_in_schema=False)
async def home():
    return FileResponse(PAGES_DIR / "index.html")


@demo_app.get("/services", include_in_schema=False)
async def services():
    return FileResponse(PAGES_DIR / "services.html")


@demo_app.get("/about", include_in_schema=False)
async def about():
    return FileResponse(PAGES_DIR / "about.html")


@demo_app.get("/contact", include_in_schema=False)
async def contact():
    return FileResponse(PAGES_DIR / "contact.html")


@demo_app.post("/api/contact")
async def submit_contact(request: Request):
    """Intentional HTTP 500 bug for contact form QA verification."""
    _ = await request.body()
    return JSONResponse(
        status_code=500,
        content={
            "status": "error",
            "detail": "SMTP relay gateway timeout (500): unable to dispatch contact inquiry.",
        },
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("demo_site.server:demo_app", host="127.0.0.1", port=8001, reload=False)
