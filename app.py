"""
FastAPI Server for Mazda Portal Regression Testing Agent
Provides Web UI and REST API for automated portal testing and regression comparison.
"""

import asyncio
import os
import socket
import sys
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
import uvicorn

BASE_DIR = Path(__file__).resolve().parent
sys.path.append(str(BASE_DIR))

from comparator import PortalComparator

app = FastAPI(
    title="Mazda Portal Comparison Agent",
    description="Automated comparative regression tester for Mazda Contao portals",
    version="1.1.0"
)

class ComparisonRequest(BaseModel):
    old_portal_url: Optional[str] = None
    new_portal_url: Optional[str] = None
    portal1_url: Optional[str] = None
    portal2_url: Optional[str] = None
    username: str
    password: str
    languages: Optional[list] = None
    test_mode: str = "FULL"
    headless: bool = True


@app.get("/", response_class=HTMLResponse)
@app.head("/", response_class=HTMLResponse)
async def get_index():
    template_file = BASE_DIR / "templates" / "index.html"
    if not template_file.exists():
        raise HTTPException(status_code=404, detail="Template file not found")
    return HTMLResponse(
        content=template_file.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"}
    )


@app.post("/api/compare")
async def api_compare(req: ComparisonRequest, request: Request):
    old_url = req.old_portal_url or req.portal2_url or "https://portal.mazdaeur.com/mme/"
    new_url = req.new_portal_url or req.portal1_url or "https://mme.portal.mazdaeur.com/"

    if not old_url or not new_url:
        raise HTTPException(status_code=400, detail="Both Old Portal and New Portal URLs are required")
    if not req.username or not req.password:
        raise HTTPException(status_code=400, detail="Username and password are required")

    comparator = PortalComparator(
        old_portal_url=old_url,
        new_portal_url=new_url,
        username=req.username,
        password=req.password,
        languages=req.languages,
        test_mode=req.test_mode,
        headless=req.headless
    )

    task = asyncio.create_task(comparator.run_full_comparison())
    try:
        # A page refresh / closed tab aborts the run so no stale test keeps running or leaks into the next one.
        while not task.done():
            if await request.is_disconnected():
                task.cancel()
                raise HTTPException(status_code=499, detail="Client disconnected; run cancelled")
            await asyncio.wait({task}, timeout=1.0)
        return task.result()
    except asyncio.CancelledError:
        raise HTTPException(status_code=499, detail="Run cancelled")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Comparison execution failed: {str(e)}")


def _free_port(start: int) -> int:
    for port in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError("No free port found")


if __name__ == "__main__":
    port = _free_port(int(os.environ.get("PORT", 8110)))
    print(f"Starting Enterprise Portal Testing Agent on http://127.0.0.1:{port}", flush=True)
    uvicorn.run("app:app", host="127.0.0.1", port=port, reload=False)
