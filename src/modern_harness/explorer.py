"""Static first-party explorer; all data uses the existing bearer-protected REST API."""
from pathlib import Path
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

router = APIRouter(include_in_schema=False)
ROOT = Path(__file__).parent / "explorer_assets"
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
ASSETS = {"index.html": "text/html", "style.css": "text/css", "app.js": "text/javascript"}


@router.get("/explorer")
@router.get("/explorer/")
def index():
    return FileResponse(ROOT / "index.html", media_type="text/html", headers=HEADERS)


@router.get("/explorer/{asset}")
def asset(asset: str):
    if asset not in ASSETS or asset == "index.html":
        raise HTTPException(404)
    return FileResponse(ROOT / asset, media_type=ASSETS[asset], headers=HEADERS)
