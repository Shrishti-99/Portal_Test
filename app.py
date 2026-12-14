"""
FastAPI Server for Mazda Portal Regression Testing Agent
Provides Web UI and REST API for automated portal testing and regression comparison.
"""

import os
import sys
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, HTTPException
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
    headless: bool = True


@app.get("/", response_class=HTMLResponse)
@app.head("/", response_class=HTMLResponse)
async def get_index():
    template_file = BASE_DIR / "templates" / "index.html"
    if not template_file.exists():
        raise HTTPException(status_code=404, detail="Template file not found")
    return HTMLResponse(content=template_file.read_text(encoding="utf-8"))


@app.post("/api/compare")
async def api_compare(req: ComparisonRequest):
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
        headless=req.headless
    )

    try:
        report = await comparator.run_full_comparison()
        return report
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Comparison execution failed: {str(e)}")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8090))
    print(f"Starting Enterprise Portal Testing Agent on http://127.0.0.1:{port}")
    uvicorn.run("app:app", host="127.0.0.1", port=port, reload=False)
