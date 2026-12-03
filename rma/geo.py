"""Map layers and place lookup.

  python3 rma/geo.py --boundaries   # download City of Raleigh boundary layers to docs/data/boundaries/
  python3 rma/geo.py --geocode      # fill missing coordinates in config/places.json (OpenStreetMap Nominatim)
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


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--boundaries", action="store_true")
    ap.add_argument("--geocode", action="store_true")
    a = ap.parse_args()
    if a.boundaries:
        download_boundaries()
    if a.geocode:
        geocode_places()
