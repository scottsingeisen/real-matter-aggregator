"""Export the dashboard's data files (docs/data/items.json, docs/data/meta.json)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DOCS_DATA, db, load_json, now_iso  # noqa: E402
from cluster import group  # noqa: E402
from geo import LAYERS, AreaIndex  # noqa: E402


def main():
    con = db()
    areas = AreaIndex()
    topics = load_json("topics.json")["topics"]
    tindex = {t["id"]: i for i, t in enumerate(topics)}
    tones = ["neutral", "positive", "negative", "contested"]
    sources, sindex = [], {}
    items = []
    cache = {}
    for r in con.execute("SELECT * FROM items WHERE relevant=1 ORDER BY published DESC"):
        key = (r["source_name"], r["source_type"])
        if key not in sindex:
            sindex[key] = len(sources)
            sources.append({"name": r["source_name"], "type": r["source_type"]})
        places = []
        for p in json.loads(r["places"] or "[]"):
            ck = (round(p["lat"], 5), round(p["lon"], 5))
            if ck not in cache:
                cache[ck] = areas.lookup(*ck)
            places.append({"n": p["name"], "lat": ck[0], "lon": ck[1], "a": cache[ck], **({"x": 1} if p.get("exact") else {}), **({"st": 1} if p.get("street") else {}), **({"ap": 1} if p.get("approx") else {})})
        items.append({
            "id": r["id"], "t": r["title"], "u": r["url"], "d": (r["published"] or "")[:10],
            "s": sindex[key], "tp": [tindex[t] for t in json.loads(r["topics"]) if t in tindex],
            "tn": tones.index(r["tone"] or "neutral"), "p": places,
            "x": (r["summary"] or "")[:280],
        })
    # one story, many outlets: mark repeats with "g" = the id of the story's first item
    groups = group([{"id": it["id"], "title": it["t"], "date": it["d"] or "1970-01-01",
                     "civic": sources[it["s"]]["type"] == "civic" or sources[it["s"]]["name"].startswith("City of Raleigh (YouTube")}
                    for it in items])
    sizes = {}
    for g in groups.values():
        sizes[g] = sizes.get(g, 0) + 1
    for it in items:
        g = groups[it["id"]]
        if sizes[g] > 1:
            it["g"] = g
    DOCS_DATA.mkdir(parents=True, exist_ok=True)
    (DOCS_DATA / "items.json").write_text(json.dumps(items, separators=(",", ":"), ensure_ascii=False))
    last_runs = {row["source_id"]: dict(row) for row in con.execute(
        "SELECT source_id, status, ts, n_new, error FROM runs WHERE rowid IN (SELECT max(rowid) FROM runs GROUP BY source_id)")}
    meta = {
        "generated": now_iso(),
        "topics": [{"id": t["id"], "label": t["label"]} for t in topics],
        "tones": tones,
        "sources": sources,
        "layers": {k: v[0] for k, v in LAYERS.items()},
        "total_archived": con.execute("SELECT count(*) FROM items").fetchone()[0],
        "first_date": con.execute("SELECT min(published) FROM items WHERE relevant=1").fetchone()[0],
        "source_health": {k: {"status": v["status"], "ts": v["ts"]} for k, v in last_runs.items()},
    }
    (DOCS_DATA / "meta.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False))
    print(f"exported {len(items)} items as {len(sizes)} stories")


if __name__ == "__main__":
    main()
