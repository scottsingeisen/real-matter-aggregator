"""Map layers and place lookup.

  python3 rma/geo.py --boundaries   # download City of Raleigh boundary layers to docs/data/boundaries/
  python3 rma/geo.py --geocode      # fill missing coordinates in config/places.json (OpenStreetMap Nominatim)
  python3 rma/geo.py --streets      # build data/streets.json from Wake County street centerlines
"""
import argparse
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import CONFIG, DOCS_DATA, fetch, fetch_json  # noqa: E402

AGOL = "https://services.arcgis.com/v400IkDOw1ad7Yad/arcgis/rest/services"
# id -> (label, layer url, name field, extra fields)
LAYERS = {
    "cac":      ("Citizen Advisory Councils", f"{AGOL}/Raleigh_Citizen_Advisory_Council/FeatureServer/0", "name", []),
    "council":  ("City Council districts", "https://maps.raleighnc.gov/arcgis/rest/services/Boundaries/MapServer/2", "COUNCIL_DIST", []),
    "planning": ("Planning districts", f"{AGOL}/Raleigh_Planning_Districts/FeatureServer/0", "NAME", []),
    "nbhd":     ("Registered neighborhoods", f"{AGOL}/Raleigh_Neighborhood_Registry/FeatureServer/0", "Name", []),
    "tract":    ("Census tracts (with demographics)", f"{AGOL}/CensusTract_RaleighETJ_ESRIEnriched_2/FeatureServer/0", "NAMELSAD10",
                 ["TOTPOP_CY", "MEDHINC_CY", "RENTER_CY", "OWNER_CY", "TOTHU_CY", "BLACK_CY_P", "HISPPOP_CY_P", "WHITE_CY_P", "ASIAN_CY_P", "POPDENS_CY"]),
}
BOUNDS = (35.65, -78.90, 36.02, -78.43)  # S, W, N, E around Raleigh's ETJ


def download_boundaries():
    out = DOCS_DATA / "boundaries"
    out.mkdir(parents=True, exist_ok=True)
    index = {}
    for lid, (label, url, name_field, extra) in LAYERS.items():
        params = {"where": "1=1", "outFields": ",".join([name_field] + extra), "outSR": 4326, "f": "geojson",
                  "maxAllowableOffset": 0.0002, "geometryPrecision": 5, "resultRecordCount": 2000}
        gj = fetch_json(url + "/query?" + urllib.parse.urlencode(params), timeout=90)
        feats = []
        for f in gj["features"]:
            p = f["properties"]
            name = str(p.get(name_field) or "").strip()
            if lid == "council":
                name = f"District {name}"
            if lid == "planning":
                name = name.title()
            props = {"name": name}
            if lid == "tract":
                hu = p.get("TOTHU_CY") or 0
                occ = (p.get("RENTER_CY") or 0) + (p.get("OWNER_CY") or 0)
                props.update({
                    "pop": p.get("TOTPOP_CY"), "income": p.get("MEDHINC_CY"),
                    "renter_pct": round(100 * (p.get("RENTER_CY") or 0) / occ, 1) if occ else None,
                    "black_pct": p.get("BLACK_CY_P"), "hispanic_pct": p.get("HISPPOP_CY_P"),
                    "white_pct": p.get("WHITE_CY_P"), "asian_pct": p.get("ASIAN_CY_P"),
                    "density": p.get("POPDENS_CY"), "housing_units": hu,
                })
            feats.append({"type": "Feature", "properties": props, "geometry": f["geometry"]})
        (out / f"{lid}.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": feats}, separators=(",", ":")))
        index[lid] = {"label": label, "count": len(feats)}
        print(f"  {lid:<9} {len(feats):>4} areas")
    (out / "index.json").write_text(json.dumps(index, indent=1))


# ------------------------------------------------------------ point in polygon
def _in_ring(lat, lon, ring):
    inside, j = False, len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def _in_geom(lat, lon, geom):
    if not geom:
        return False
    polys = [geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"]
    for poly in polys:
        if poly and _in_ring(lat, lon, poly[0]) and not any(_in_ring(lat, lon, h) for h in poly[1:]):
            return True
    return False


def _bbox(geom):
    polys = [geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"]
    xs = [p[0] for poly in polys for p in poly[0]]
    ys = [p[1] for poly in polys for p in poly[0]]
    return min(ys), min(xs), max(ys), max(xs)


class AreaIndex:
    """Which boundary areas contain a point, for every layer."""

    def __init__(self):
        self.layers = {}
        for lid in LAYERS:
            path = DOCS_DATA / "boundaries" / f"{lid}.geojson"
            if path.exists():
                feats = json.loads(path.read_text())["features"]
                self.layers[lid] = [(f["properties"]["name"], f["geometry"], _bbox(f["geometry"])) for f in feats if f["geometry"]]

    def lookup(self, lat, lon):
        out = {}
        for lid, feats in self.layers.items():
            for name, geom, (s, w, n, e) in feats:
                if s <= lat <= n and w <= lon <= e and _in_geom(lat, lon, geom):
                    out[lid] = name
                    break
        return out


# ------------------------------------------------------------ gazetteer
SUFFIX_RE = re.compile(
    r"\b(HOA|NA|Inc\.?|INC\.?|Homeowners?'? Association|Home ?Owners Association|Neighborhood Association|"
    r"Community Association|Owners Association|Civic Association|Community Watch|Neighborhood Committee|"
    r"Neighborhood Watch|Townhomes?|Town-homes|Condominiums?|Association|Community Club|Community|Alliance|"
    r"Garden Club|Group|Neighbors|Neighborhood|Subdivision|Block Association|Historic)\b[ ,.]*", re.I)
GENERIC = {"north", "south", "east", "west", "central", "village", "park", "the park", "downtown", "falls", "crossing",
           "commons", "place", "the village", "creek", "heights", "hills", "estates", "glen", "chase", "pointe"}


def neighborhood_registry_places():
    path = DOCS_DATA / "boundaries" / "nbhd.geojson"
    if not path.exists():
        return []
    out, seen = [], set()
    for f in json.loads(path.read_text())["features"]:
        core = SUFFIX_RE.sub(" ", f["properties"]["name"])
        core = re.sub(r"\(.*?\)|[,]+", " ", core)
        core = re.sub(r"\s+", " ", core).strip(" -")
        if len(core) < 6 or core.lower() in GENERIC or core.lower() in seen or not f["geometry"]:
            continue
        seen.add(core.lower())
        s, w, n, e = _bbox(f["geometry"])
        out.append({"name": core, "aliases": [], "kind": "neighborhood", "lat": round((s + n) / 2, 5),
                    "lon": round((w + e) / 2, 5), "weak": True})
    return out


def load_gazetteer():
    curated = json.loads((CONFIG / "places.json").read_text())["places"]
    curated = [p for p in curated if p.get("lat") is not None]
    names = {p["name"].lower() for p in curated} | {a.lower() for p in curated for a in p["aliases"]}
    registry = [p for p in neighborhood_registry_places() if p["name"].lower() not in names]
    return curated + registry


def geocode_places():
    path = CONFIG / "places.json"
    cfg = json.loads(path.read_text())
    s, w, n, e = BOUNDS
    for p in cfg["places"]:
        if p.get("lat") is not None:
            continue
        q = urllib.parse.urlencode({"q": f"{p['name']}, Raleigh, North Carolina", "format": "json", "limit": 1,
                                    "viewbox": f"{w},{n},{e},{s}", "bounded": 1})
        try:
            res = json.loads(fetch("https://nominatim.openstreetmap.org/search?" + q))
        except Exception as ex:  # noqa: BLE001
            res = []
            print("  !", p["name"], ex)
        if res:
            p["lat"], p["lon"] = round(float(res[0]["lat"]), 5), round(float(res[0]["lon"]), 5)
            print(f"  {p['name']:<40} {p['lat']}, {p['lon']}")
        else:
            print(f"  {p['name']:<40} NOT FOUND (add lat/lon by hand)")
        time.sleep(1.2)  # Nominatim usage policy: max 1 request/second
    path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")


# ------------------------------------------------------------ streets
WAKE_STREETS = "https://maps.wake.gov/arcgis/rest/services/Transportation/Transportation/MapServer/1"
STREETS_PATH = Path(__file__).resolve().parent.parent / "data" / "streets.json"
STYPES = {"rd": "Rd", "road": "Rd", "st": "St", "street": "St", "ave": "Ave", "avenue": "Ave", "av": "Ave",
          "dr": "Dr", "drive": "Dr", "blvd": "Blvd", "boulevard": "Blvd", "ln": "Ln", "lane": "Ln",
          "ct": "Ct", "court": "Ct", "pl": "Pl", "place": "Pl", "pkwy": "Pkwy", "parkway": "Pkwy",
          "cir": "Cir", "circle": "Cir", "trl": "Trl", "trail": "Trl", "way": "Way", "ter": "Ter",
          "terrace": "Ter", "hwy": "Hwy", "highway": "Hwy", "expy": "Expy", "expressway": "Expy", "loop": "Loop"}
LONG_STREET_KM = 2.5      # longer streets are only placed where most of their length lies in one CAC
DOMINANT_SHARE = 0.75
MEDIUM_STREET_KM = 8.0


def _km(lat1, lon1, lat2, lon2):
    import math
    return math.hypot((lat2 - lat1) * 111.0, (lon2 - lon1) * 111.0 * math.cos(math.radians(lat1)))


def download_streets():
    """Raleigh street index: per street, address-range segments, intersection nodes and a fair 'place' point."""
    idx = AreaIndex()
    s, w, n, e = 35.66, -78.84, 36.0, -78.45
    feats, offset = [], 0
    while True:
        q = {"where": "1=1", "geometry": f"{w},{s},{e},{n}", "geometryType": "esriGeometryEnvelope", "inSR": 4326,
             "spatialRel": "esriSpatialRelIntersects", "outFields": "STNAME,STYPE,FRLEFT,TOLEFT,FRRIGHT,TORIGHT",
             "outSR": 4326, "geometryPrecision": 5, "f": "json", "resultOffset": offset, "resultRecordCount": 2000,
             "orderByFields": "OBJECTID"}
        page = fetch_json(WAKE_STREETS + "/query?" + urllib.parse.urlencode(q), timeout=120)
        got = page.get("features", [])
        feats += got
        print(f"  {len(feats)} segments", end="\r")
        if len(got) < 2000:
            break
        offset += 2000
    streets = {}
    for f in feats:
        a, g = f["attributes"], f.get("geometry")
        name, typ = (a.get("STNAME") or "").strip(), STYPES.get((a.get("STYPE") or "").strip().lower())
        if not name or not typ or not g or not g.get("paths"):
            continue
        pts = [p for path in g["paths"] for p in path]
        mid = pts[len(pts) // 2]
        lat, lon = mid[1], mid[0]
        areas = idx.lookup(lat, lon)
        if "planning" not in areas:          # keep segments inside Raleigh's planning jurisdiction
            continue
        nums = [x for x in (a.get("FRLEFT"), a.get("TOLEFT"), a.get("FRRIGHT"), a.get("TORIGHT")) if x]
        length = sum(_km(p[1], p[0], q2[1], q2[0]) for path in g["paths"] for p, q2 in zip(path, path[1:]))
        st = streets.setdefault(f"{name.lower()}|{typ}", {"name": f"{name.title()} {typ}", "seg": [], "nodes": set()})
        st["seg"].append([min(nums) if nums else 0, max(nums) if nums else 0, round(lat, 5), round(lon, 5),
                          round(length, 3), areas.get("cac", "")])
        for path in g["paths"]:
            for p in (path[0], path[-1]):
                st["nodes"].add(f"{p[1]:.4f},{p[0]:.4f}")
    out = {}
    for key, st in streets.items():
        segs = st["seg"]
        total = sum(x[4] for x in segs) or 1e-6
        lats, lons = [x[2] for x in segs], [x[3] for x in segs]
        span = _km(min(lats), min(lons), max(lats), max(lons))
        by_cac = {}
        for x in segs:
            by_cac[x[5]] = by_cac.get(x[5], 0) + x[4]
        cac, share = max(by_cac.items(), key=lambda kv: kv[1])
        share /= total
        place = None
        # short street: its centre. Medium (<= 8 km) or mostly-in-one-CAC street: the centre of its part in that CAC.
        if span <= LONG_STREET_KM or span <= MEDIUM_STREET_KM or share >= DOMINANT_SHARE:
            pick = segs if span <= LONG_STREET_KM else [x for x in segs if x[5] == cac]
            w8 = sum(x[4] for x in pick) or 1e-6
            place = [round(sum(x[2] * x[4] for x in pick) / w8, 5), round(sum(x[3] * x[4] for x in pick) / w8, 5)]
        out[key] = {"name": st["name"], "span_km": round(span, 2), "place": place,
                    "seg": [x[:4] for x in segs if x[1]], "nodes": sorted(st["nodes"])}
    STREETS_PATH.write_text(json.dumps(out, separators=(",", ":")))
    placed = sum(1 for v in out.values() if v["place"])
    print(f"\n  {len(out)} Raleigh streets ({placed} placeable without an address or cross street) -> {STREETS_PATH.name}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--boundaries", action="store_true")
    ap.add_argument("--geocode", action="store_true")
    ap.add_argument("--streets", action="store_true")
    a = ap.parse_args()
    if a.boundaries:
        download_boundaries()
    if a.geocode:
        geocode_places()
    if a.streets:
        download_streets()
