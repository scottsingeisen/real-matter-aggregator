"""Shared helpers for the Real Matter Aggregator (standard library only)."""
import datetime as dt
import email.utils
import hashlib
import html
import json
import re
import ssl
import sqlite3
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
DATA = ROOT / "data"
DOCS_DATA = ROOT / "docs" / "data"
DB_PATH = DATA / "rma.db"

UA = "Mozilla/5.0 (compatible; RMA-RealMatterAggregator/0.1; civic research)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY,
  source_id TEXT, source_name TEXT, source_type TEXT,
  title TEXT, summary TEXT, url TEXT,
  published TEXT,          -- ISO date-time (UTC)
  fetched TEXT,
  raw TEXT,                -- JSON: anything source-specific (geometry, case fields)
  -- derived by tag.py (safe to recompute at any time)
  raleigh INTEGER, relevant INTEGER, topics TEXT, places TEXT, tone TEXT, tone_hits TEXT
);
CREATE INDEX IF NOT EXISTS items_published ON items(published);
CREATE TABLE IF NOT EXISTS runs (
  ts TEXT, source_id TEXT, status TEXT, n_seen INTEGER, n_new INTEGER, error TEXT
);
"""


def db():
    DATA.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def load_json(name):
    return json.loads((CONFIG / name).read_text())


def _ssl_context():
    # python.org builds on macOS ship without a CA bundle; fall back to the system one.
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs() and Path("/etc/ssl/cert.pem").exists():
        ctx = ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    return ctx


SSL_CTX = _ssl_context()


def fetch(url, timeout=25, retries=1):
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise
            last = e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if "CERTIFICATE" in str(e) or "nodename" in str(e):
                raise
            last = e
        time.sleep(3 * (attempt + 1))
    raise last


def fetch_json(url, **kw):
    return json.loads(fetch(url, **kw))


TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")


def clean_text(s, limit=1200):
    if not s:
        return ""
    s = html.unescape(s)
    s = TAG_RE.sub(" ", s)
    s = html.unescape(s)
    s = WS_RE.sub(" ", s).strip()
    return s[:limit]


def norm_title(t):
    return re.sub(r"[^a-z0-9]+", "", (t or "").lower())


def make_id(*parts):
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def now_iso():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def parse_date(s):
    """RFC-822 (RSS) or ISO-8601 (Atom) -> ISO UTC string, or None."""
    if not s:
        return None
    s = s.strip()
    try:
        d = email.utils.parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat()


def epoch_ms_to_iso(ms):
    if ms in (None, ""):
        return None
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).replace(microsecond=0).isoformat()
