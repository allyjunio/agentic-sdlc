"""URL shortener used as the deterministic implementation template."""
import hmac
import ipaddress
import logging
import os
import re
import secrets
import sqlite3
import string
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

app = FastAPI(title="URL Shortener", version="1.0.0")
logger = logging.getLogger("url_shortener.audit")
if not logger.handlers:
    logger.addHandler(logging.StreamHandler())
logger.setLevel(logging.INFO)
logger.propagate = False
DATABASE = Path(os.environ.get("SHORTENER_DB", Path(__file__).with_name("shortener.db")))
REQUIRE_API_KEY = True
ENABLE_HARDENING = True
RATE_LIMIT = 60
RATE_WINDOW_SECONDS = 60
_rate_buckets: dict[str, list[float]] = {}
_rate_lock = Lock()
ALPHABET = string.ascii_letters + string.digits
RESERVED = {"health", "docs", "redoc", "openapi.json"}
ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class ShortenRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    ttl_seconds: int | None = Field(default=None, gt=0, le=31536000)
    custom_alias: str | None = Field(default=None, min_length=1, max_length=64)


@contextmanager
def _db():
    conn = sqlite3.connect(DATABASE, timeout=10)
    try:
        with conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS links (code TEXT PRIMARY KEY, url TEXT NOT NULL, "
                "expires_at REAL, clicks INTEGER NOT NULL DEFAULT 0)"
            )
            yield conn
    finally:
        conn.close()


def _validate_url(url: str) -> None:
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        parsed.port
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid URL") from None
    if (
        parsed.scheme not in ("http", "https")
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
        or "\\" in url
    ):
        raise HTTPException(status_code=400, detail="Invalid URL scheme or host")
    if ENABLE_HARDENING:
        host = hostname.lower().rstrip(".")
        if host == "localhost" or host.endswith(".localhost"):
            raise HTTPException(status_code=400, detail="Local hosts are blocked")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return
        if not ip.is_global:
            raise HTTPException(status_code=400, detail="Non-public IP addresses are blocked")


def _authorize(request: Request, api_key: str | None) -> None:
    if not REQUIRE_API_KEY:
        return
    expected = os.environ.get("SHORTENER_API_KEY")
    if not expected:
        raise HTTPException(status_code=503, detail="API key is not configured")
    if not api_key or not hmac.compare_digest(api_key.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Missing or invalid API key")
    client = request.client.host if request.client else "unknown"
    now = time.monotonic()
    with _rate_lock:
        # Remove inactive clients as well as expired requests.
        for key in list(_rate_buckets):
            recent = [t for t in _rate_buckets[key] if now - t < RATE_WINDOW_SECONDS]
            if recent:
                _rate_buckets[key] = recent
            else:
                del _rate_buckets[key]
        bucket = _rate_buckets.setdefault(client, [])
        if len(bucket) >= RATE_LIMIT:
            raise HTTPException(status_code=429, detail="Rate limit exceeded")
        bucket.append(now)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/v1/urls", status_code=201)
def shorten_url(payload: ShortenRequest, request: Request, x_api_key: str | None = Header(default=None)):
    _authorize(request, x_api_key)
    _validate_url(payload.url)
    alias = payload.custom_alias
    if alias is not None:
        if not ENABLE_HARDENING:
            raise HTTPException(status_code=400, detail="Custom aliases are not enabled")
        if not ALIAS_RE.fullmatch(alias) or alias.lower() in RESERVED:
            raise HTTPException(status_code=400, detail="Invalid or reserved alias")
    expires_at = time.time() + payload.ttl_seconds if payload.ttl_seconds is not None else None
    with _db() as conn:
        for _ in range(10):
            code = alias or "".join(secrets.choice(ALPHABET) for _ in range(7))
            try:
                conn.execute("INSERT INTO links (code, url, expires_at) VALUES (?, ?, ?)",
                             (code, payload.url, expires_at))
                break
            except sqlite3.IntegrityError:
                if alias:
                    raise HTTPException(status_code=409, detail="Alias already exists") from None
        else:
            raise HTTPException(status_code=503, detail="Unable to allocate a short code")
    logger.info('{"event":"link_created","code":"%s"}', code)
    return {"short_code": code, "url": payload.url}


@app.get("/{code}")
def redirect_url(code: str):
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        record = conn.execute("SELECT url, expires_at FROM links WHERE code = ?", (code,)).fetchone()
        if not record:
            raise HTTPException(status_code=404, detail="Not found")
        if record[1] is not None and time.time() >= record[1]:
            raise HTTPException(status_code=410, detail="Link expired")
        conn.execute("UPDATE links SET clicks = clicks + 1 WHERE code = ?", (code,))
    return RedirectResponse(url=record[0], status_code=302)


@app.get("/api/v1/urls/{code}/analytics")
def analytics(code: str):
    with _db() as conn:
        record = conn.execute("SELECT clicks FROM links WHERE code = ?", (code,)).fetchone()
    if not record:
        raise HTTPException(status_code=404, detail="Not found")
    return {"short_code": code, "clicks": record[0]}
