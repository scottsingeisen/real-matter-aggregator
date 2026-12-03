"""Collect new items from every source into data/rma.db.

Usage:
  python3 rma/collect.py                 # daily run: all feeds + recent city records
  python3 rma/collect.py --backfill 24   # also pull ~24 months of Google News history and all city records
"""
import argparse
import datetime as dt
import json
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from common import (clean_text, db, epoch_ms_to_iso, fetch, fetch_json, load_json,  # noqa: E402
                    make_id, norm_title, now_iso, parse_date)


# ---------------------------------------------------------------- feeds
def parse_feed(xml_bytes):
    """Yield dicts from RSS 2.0 or Atom (incl. YouTube media:description)."""
    root = ET.fromstring(xml_bytes)
    items = root.findall(".//item")
    if items:  # RSS
        for it in items:
            src = it.find("source")
            yield {
                "title": (it.findtext("title") or "").strip(),
                "url": (it.findtext("link") or "").strip(),
                "summary": it.findtext("description") or it.findtext("{*}encoded") or "",
                "published": it.findtext("pubDate") or it.findtext("{*}date"),
                "outlet": src.text.strip() if src is not None and src.text else None,
            }
        return
    for e in root.findall("{*}entry"):  # Atom
        link = ""
        for ln in e.findall("{*}link"):
            if ln.get("rel", "alternate") == "alternate":
                link = ln.get("href", "")
        summary = (e.findtext("{*}summary") or e.findtext("{*}content")
                   or e.findtext(".//{*}description") or "")
        yield {
            "title": (e.findtext("{*}title") or "").strip(),
            "url": link,
            "summary": summary,
            "published": e.findtext("{*}published") or e.findtext("{*}updated"),
            "outlet": None,
        }


def insert(con, row):
    cur = con.execute(
        """INSERT OR IGNORE INTO items (id, source_id, source_name, source_type, title, summary,
           url, published, fetched, raw) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (row["id"], row["source_id"], row["source_name"], row["source_type"], row["title"],
         row["summary"], row["url"], row["published"], now_iso(), json.dumps(row.get("raw") or {})),
    )
    return cur.rowcount


def log_run(con, source_id, status, seen=0, new=0, error=None):
    con.execute("INSERT INTO runs VALUES (?,?,?,?,?,?)", (now_iso(), source_id, status, seen, new, error))


def collect_feed(con, src):
    seen = new = 0
    for it in parse_feed(fetch(src["url"])):
        if not it["title"]:
            continue
        title = it["title"]
        name = src["name"]
        if src["type"] == "aggregator" and it["outlet"]:
            name = it["outlet"]
            suffix = " - " + it["outlet"]
            if title.endswith(suffix):
                title = title[: -len(suffix)]
        seen += 1
        new += insert(con, {
            # dedupe on headline so the same story via Google News and a direct feed counts once
            "id": make_id("t", norm_title(title)),
            "source_id": src["id"], "source_name": name, "source_type": src["type"],
            "title": title, "summary": clean_text(it["summary"]), "url": it["url"],
            "published": parse_date(it["published"]) or now_iso(),
            "raw": {"require_raleigh": src.get("require_raleigh", True), "via": src["id"]},
        })
    return seen, new


def google_news_url(query, after=None, before=None):
    q = query
    if after:
        q += f" after:{after}"
    if before:
        q += f" before:{before}"
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": q, "hl": "en-US", "gl": "US", "ceid": "US:en"})


def google_sources(cfg, backfill_months=0):
    queries = cfg["google_news"]["queries"]
    for i, q in enumerate(queries):
        base = {"id": f"gn{i:02d}", "name": "Google News", "type": "aggregator", "require_raleigh": True}
        yield {**base, "url": google_news_url(q, after=(dt.date.today() - dt.timedelta(days=7)).isoformat())}
        if backfill_months:
            end = dt.date.today().replace(day=1)
            for m in range(backfill_months):
                start = (end - dt.timedelta(days=1)).replace(day=1)
                yield {**base, "id": f"gn{i:02d}-{start:%Y%m}", "url": google_news_url(q, start.isoformat(), end.isoformat())}
                end = start


# ---------------------------------------------------------------- city of Raleigh open data
def arcgis_query(layer_url, where, fields, order=None):
    out, offset = [], 0
    while True:
        params = {"where": where, "outFields": fields, "outSR": 4326, "f": "geojson",
                  "resultOffset": offset, "resultRecordCount": 1000, "geometryPrecision": 6}
        if order:
            params["orderByFields"] = order
        page = fetch_json(layer_url + "/query?" + urllib.parse.urlencode(params), timeout=60)
        feats = page.get("features", [])
        out += feats
        if len(feats) < 1000:
            return out
        offset += 1000


def centroid(geom):
    if not geom:
        return None
    if geom["type"] == "Point":
        return geom["coordinates"][1], geom["coordinates"][0]
    rings = geom["coordinates"] if geom["type"] == "Polygon" else [r for p in geom["coordinates"] for r in p]
    pts = [pt for ring in rings[:1] for pt in ring] if geom["type"] == "Polygon" else [pt for r in rings for pt in r]
    if not pts:
        return None
    return sum(p[1] for p in pts) / len(pts), sum(p[0] for p in pts) / len(pts)


def ms_days_ago(days):
    d = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    return d.strftime("%Y-%m-%d %H:%M:%S")


def collect_rezoning(con, url, full):
    where = "1=1" if full else f"StatusDate >= timestamp '{ms_days_ago(45)}'"
    feats = arcgis_query(url, where, "ZONE_CASE,Location,Acres,PrevZoning,ZON_REQ,STATUS,StatusDate,CASE_TYPE,CurrentInfoLink,ZN_CASE_YEAR")
    seen = new = 0
    for f in feats:
        p = f["properties"]
        case = p.get("ZONE_CASE") or "case"
        status = (p.get("STATUS") or "").strip()
        c = centroid(f.get("geometry"))
        title = f"Rezoning {case}: {p.get('Location') or 'location n/a'} ({status or 'status n/a'})"
        summary = (f"{p.get('CASE_TYPE') or 'Rezoning'} request, {p.get('Acres') or '?'} acres. "
                   f"Current zoning {p.get('PrevZoning') or '?'}; requested {p.get('ZON_REQ') or '?'}.")
        seen += 1
        new += insert(con, {
            "id": make_id("rz", case, status),
            "source_id": "city-rezoning", "source_name": "City of Raleigh: Rezoning cases",
            "source_type": "civic", "title": title, "summary": summary,
            "url": p.get("CurrentInfoLink") or "https://raleighnc.gov/planning/services/rezoning-process/current-rezoning-cases",
            "published": epoch_ms_to_iso(p.get("StatusDate")) or now_iso(),
            "raw": {"lat": c[0], "lon": c[1]} if c else {},
        })
    return seen, new


def collect_devplans(con, url, full):
    where = "1=1" if full else f"updated >= timestamp '{ms_days_ago(45)}'"
    if full:  # keep the archive to the last ~6 years of plans
        where = f"submitted >= timestamp '{ms_days_ago(365 * 6)}'"
    feats = arcgis_query(url, where, "plan_name,plan_type,status,submitted,approved,updated,acreage,major_street,units_req,units_apprv,missing_middle,plan_number,zoning,developer")
    seen = new = 0
    for f in feats:
        p = f["properties"]
        num = p.get("plan_number") or "plan"
        status = (p.get("status") or "").strip()
        c = centroid(f.get("geometry"))
        units = p.get("units_apprv") or p.get("units_req")
        bits = [p.get("plan_type") or "Development plan"]
        if p.get("acreage"):
            bits.append(f"{p['acreage']} acres")
        if units:
            bits.append(f"{units} housing units")
        if p.get("zoning"):
            bits.append(f"zoning {p['zoning']}")
        if p.get("missing_middle") in ("Yes", "Y", 1, "1", True):
            bits.append("missing middle housing")
        title = f"Development plan {num}: {p.get('plan_name') or p.get('major_street') or ''} ({status or 'status n/a'})"
        seen += 1
        new += insert(con, {
            "id": make_id("dp", num, status),
            "source_id": "city-devplans", "source_name": "City of Raleigh: Development plans",
            "source_type": "civic", "title": title.strip(), "summary": "; ".join(bits) + (f". Near {p['major_street']}." if p.get("major_street") else ""),
            "url": "https://raleighnc.gov/permits/services/development-plans-and-permits",
            # date the event itself (approval, else submission); the City's "updated" field is bulk-edited at times
            "published": epoch_ms_to_iso(p.get("approved") if p.get("approved") and "approv" in status.lower()
                                         else p.get("submitted") or p.get("approved")) or now_iso(),
            "raw": {**({"lat": c[0], "lon": c[1]} if c else {}), "units": units, "missing_middle": p.get("missing_middle"),
                    "submitted": epoch_ms_to_iso(p.get("submitted")), "approved": epoch_ms_to_iso(p.get("approved"))},
        })
    return seen, new


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", type=int, default=0, help="months of Google News history to pull")
    args = ap.parse_args()
    cfg = load_json("sources.json")
    con = db()
    total_new = 0
    jobs = [(s, collect_feed) for s in cfg["feeds"]]
    jobs += [(s, collect_feed) for s in google_sources(cfg, args.backfill)]
    for src, fn in jobs:
        try:
            seen, new = fn(con, src)
            log_run(con, src["id"], "ok", seen, new)
            total_new += new
            print(f"  {src['id']:<18} seen {seen:>4}  new {new:>4}")
        except Exception as e:  # one bad source never stops the run
            log_run(con, src["id"], "error", error=repr(e)[:300])
            print(f"  {src['id']:<18} ERROR {e!r}"[:160])
        con.commit()
        if src["type"] == "aggregator":
            time.sleep(1.0)  # be polite to Google News
    for sid, fn, url in (("city-rezoning", collect_rezoning, cfg["city_data"]["rezoning"]),
                         ("city-devplans", collect_devplans, cfg["city_data"]["devplans"])):
        try:
            seen, new = fn(con, url, full=bool(args.backfill))
            log_run(con, sid, "ok", seen, new)
            total_new += new
            print(f"  {sid:<18} seen {seen:>4}  new {new:>4}")
        except Exception as e:
            log_run(con, sid, "error", error=repr(e)[:300])
            print(f"  {sid:<18} ERROR {e!r}"[:160])
        con.commit()
    print(f"collected {total_new} new items")


if __name__ == "__main__":
    main()
