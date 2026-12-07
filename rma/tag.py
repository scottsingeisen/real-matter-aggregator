"""Derive tags for every item: Raleigh relevance, topics, places, tone.

Re-running is safe and cheap, so editing config/topics.json or config/places.json and running
`python3 rma/tag.py` re-tags the whole archive.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import db, load_json  # noqa: E402
from geo import load_gazetteer  # noqa: E402


def kw_pattern(words):
    parts = []
    for w in words:
        w = w.strip()
        if w.endswith("*"):
            parts.append(re.escape(w[:-1]) + r"[\w'-]*")
        else:
            parts.append(re.escape(w))
    # case-sensitive for short all-caps acronyms (BRT, CAC, UDO), otherwise case-insensitive
    acr = [p for p, w in zip(parts, words) if w.isupper() and len(w) <= 5]
    rest = [p for p, w in zip(parts, words) if not (w.isupper() and len(w) <= 5)]
    pats = []
    if rest:
        pats.append(re.compile(r"(?<![\w-])(?:" + "|".join(rest) + r")(?![\w])", re.I))
    if acr:
        pats.append(re.compile(r"(?<![\w-])(?:" + "|".join(acr) + r")(?![\w])"))
    return pats


def hits(pats, text):
    return [m.group(0) for p in pats for m in p.finditer(text)]


TOPICS = [(t["id"], kw_pattern(t["keywords"])) for t in load_json("topics.json")["topics"]]
SECONDARY = {"civic", "economy", "institutions", "culture"}
RALEIGH = re.compile(r"\bRaleigh\b|\bRaleigh's\b")

# Tone: a rough automated read, not sentiment science. "contested" = signs of disagreement or mixed signals.
POS = kw_pattern(["approve*", "approval", "celebrat*", "opens", "opened", "opening", "unveil*", "expand*", "improv*",
                  "invest*", "award*", "win", "wins", "boost*", "revitaliz*", "restor*", "success*", "milestone",
                  "breaks ground", "groundbreaking", "welcom*", "funded", "grant", "new park", "safer", "thriv*"])
NEG = kw_pattern(["crash*", "killed", "deaths", "fatal*", "dies", "died", "flood*", "evict*", "displac*", "demolish*",
                  "demolition", "closure*", "closing", "shut*", "delay*", "cut", "cuts", "shortage*", "crisis",
                  "declin*", "lawsuit*", "sue", "sued", "danger*", "unsafe", "violat*", "fail*", "loses", "lost",
                  "rising costs", "skyrocket*", "struggl*", "blight*", "vacant", "deni*",
                  "shot", "shooting*", "injur*", "struck", "hit-and-run", "deadly", "dead", "death", "assault*",
                  "robber*", "stabb*", "homicide", "murder*", "fire", "fires", "collapse*", "leak*", "outage*",
                  "spill*", "contaminat*", "losing", "suffer*", "backlog*", "costs push", "priced out",
                  "consider leaving", "unaffordab*", "barricad*"])
CONTEST = kw_pattern(["oppos*", "pushback", "push back", "pushes back", "debate*", "divided", "divisive", "controvers*",
                      "contentious", "appeal*", "protest*", "critics", "criticiz*", "concerns", "backlash", "split vote",
                      "fight*", "battle*", "clash*", "petition*", "disput*", "objections", "versus", "vs."])


def tone_of(text):
    p, n, c = hits(POS, text), hits(NEG, text), hits(CONTEST, text)
    if c or (p and n):
        tone = "contested"
    elif p:
        tone = "positive"
    elif n:
        tone = "negative"
    else:
        tone = "neutral"
    return tone, {"pos": p[:6], "neg": n[:6], "contest": c[:6]}


def compile_gazetteer():
    out = []
    for g in load_gazetteer():
        names = [g["name"]] + g.get("aliases", [])
        if g.get("weak"):
            names = [n for n in names if len(n.split()) >= 2]  # skip one-word HOA names (too ambiguous)
            if not names:
                continue
        pat = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")(?![\w])")
        out.append((g, pat))
    return out


# ------------------------------------------------------------ streets, addresses and intersections
STREETS_FILE = Path(__file__).resolve().parent.parent / "data" / "streets.json"
SUFFIX = (r"Road|Rd|Street|St|Avenue|Ave|Av|Drive|Dr|Boulevard|Blvd|Lane|Ln|Court|Ct|Place|Pl|Parkway|Pkwy|"
          r"Circle|Cir|Trail|Trl|Way|Terrace|Ter|Highway|Hwy|Expressway|Expy|Loop")
STREET_RE = re.compile(
    r"(?:(?<![\d,.$])(\d{2,5})\s+(?:block\s+of\s+)?)?"                    # optional house number / block
    r"((?:[A-Z0-9][\w'’.-]*\s+){1,4}?)"                                    # 1-4 capitalised words
    r"(" + SUFFIX + r")\b\.?(?!\s*[A-Z][a-z]+'s)")                          # suffix, not "St. Augustine's"
DIRS = {"n", "s", "e", "w", "n.", "s.", "e.", "w.", "north", "south", "east", "west"}
CONNECTORS = {"the", "on", "at", "near", "in", "and", "of", "a", "to", "from", "along", "crossing"}
NOT_STREETS = {"raleigh", "wake", "downtown", "city", "main"}   # too generic to place on their own


class StreetIndex:
    def __init__(self, skip_names=()):
        self.s = json.loads(STREETS_FILE.read_text()) if STREETS_FILE.exists() else {}
        # corridors with a well-known meaning (Fayetteville St = downtown) keep their curated point
        skip = {n.lower().replace("street", "st").replace("avenue", "ave") for n in skip_names}
        self.s = {k: v for k, v in self.s.items() if v["name"].lower() not in skip}
        self.nodes = {k: set(v["nodes"]) for k, v in self.s.items()}

    def _key(self, words, suffix):
        from geo import STYPES
        typ = STYPES.get(suffix.lower().rstrip("."))
        ws = [w.strip(".,'’").lower() for w in words.split()]
        for i in range(len(ws)):                      # longest trailing run of words that names a real street
            cand = [w for w in ws[i:] if w not in DIRS]
            if not cand or cand[0] in CONNECTORS or (len(cand) == 1 and cand[0] in NOT_STREETS):
                continue
            name = " ".join(cand)
            for variant in (name, name + "s", name[:-1] if name.endswith("s") else None):
                if variant and f"{variant}|{typ}" in self.s:
                    return f"{variant}|{typ}"
        return None

    def find(self, text):
        """-> list of places: an address, an intersection, or a street that is short / mostly in one CAC."""
        if not self.s:
            return []
        hits = []
        for m in STREET_RE.finditer(text):
            key = self._key(m.group(2), m.group(3))
            if key and key not in [h[0] for h in hits]:
                hits.append((key, int(m.group(1)) if m.group(1) else None))
        out, used = [], set()
        for key, num in hits:                          # 1) house number on a segment's address range
            if num:
                for lo, hi, lat, lon in self.s[key]["seg"]:
                    if lo <= num <= hi:
                        out.append({"name": f"{num} block, {self.s[key]['name']}", "lat": lat, "lon": lon, "street": 1})
                        used.add(key)
                        break
        keys = [k for k, _ in hits]
        for i, a in enumerate(keys):                   # 2) two named streets that meet
            for b in keys[i + 1:]:
                if a in used and b in used:
                    continue
                common = self.nodes[a] & self.nodes[b]
                if common:
                    lat, lon = map(float, sorted(common)[0].split(","))
                    out.append({"name": f"{self.s[a]['name']} & {self.s[b]['name']}", "lat": lat, "lon": lon, "street": 1})
                    used |= {a, b}
        for key in keys:                               # 3) the street alone, only if that is not misleading
            if key not in used and self.s[key]["place"]:
                lat, lon = self.s[key]["place"]
                out.append({"name": self.s[key]["name"], "lat": lat, "lon": lon, "street": 1, "approx": 1})
        return out


def tag_all():
    gaz = compile_gazetteer()
    streets = StreetIndex([g["name"] for g, _ in gaz if g.get("kind") == "corridor"])
    con = db()
    rows = con.execute("SELECT id, source_type, title, summary, raw FROM items").fetchall()
    stats = {"raleigh": 0, "topical": 0, "placed": 0}
    for r in rows:
        raw = json.loads(r["raw"] or "{}")
        # Google News summaries only repeat the headline plus the outlet name ("Raleigh News & Observer"),
        # which would make every story look like a Raleigh story, so read the headline alone.
        text = r["title"] if r["source_type"] == "aggregator" else f"{r['title']}. {r['summary'] or ''}"
        topics = sorted({tid for tid, pats in TOPICS if hits(pats, text)})
        places = []
        if r["source_type"] == "civic":
            topics = sorted(set(topics) | ({"zoning"} if "Rezoning" in r["title"] else {"development"}))
            if raw.get("units"):
                topics = sorted(set(topics) | {"housing"})
            if raw.get("lat"):
                places.append({"name": r["title"].split(":")[0], "lat": raw["lat"], "lon": raw["lon"], "exact": True})
        strong_place = False
        for g, pat in gaz:
            if pat.search(text):
                strong_place |= not g.get("weak")
                if g.get("kind") != "street":   # roads are placed from the street index (address/intersection), not one point
                    places.append({"name": g["name"], "lat": g["lat"], "lon": g["lon"]})
        is_raleigh = (r["source_type"] == "civic" or bool(RALEIGH.search(text)) or strong_place
                      or not raw.get("require_raleigh", True))
        if not is_raleigh:
            places = []
        # "Relevant" = shown on the dashboard: about Raleigh AND on a core built-environment topic,
        # or on a secondary topic (governance, business, schools, arts) while naming a specific Raleigh place.
        relevant = is_raleigh and bool(set(topics) - SECONDARY or (topics and places))
        if relevant and r["source_type"] != "civic":
            places += streets.find(text)
        tone, tone_hits = ("neutral", {}) if r["source_type"] == "civic" else tone_of(text)
        con.execute("UPDATE items SET raleigh=?, relevant=?, topics=?, places=?, tone=?, tone_hits=? WHERE id=?",
                    (int(is_raleigh), int(relevant), json.dumps(topics), json.dumps(places), tone, json.dumps(tone_hits), r["id"]))
        stats["raleigh"] += is_raleigh
        stats["topical"] += relevant
        stats["placed"] += bool(relevant and places)
    con.commit()
    print(f"tagged {len(rows)} items: {stats['raleigh']} about Raleigh, {stats['topical']} on built-environment topics, "
          f"{stats['placed']} placed on the map")


if __name__ == "__main__":
    tag_all()
