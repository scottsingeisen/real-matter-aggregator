"""Group headlines from different outlets that report the same story.

Two headlines are the same story when they were published within a few days of each other and share
enough distinctive words. Rare words count more than common ones (IDF weighting), so "Sheraton" and
"Westin" tie two hotel stories together while "Raleigh" and "council" do not.
City records and the City's meeting videos are never grouped: each is its own event.
Each headline joins the group whose FIRST headline it matches best (no chaining through a third story).
"""
import math
import re
from collections import Counter
from datetime import date

WINDOW_DAYS = 4
THRESHOLD = 0.5      # share of the shorter headline's weight that must be shared
MIN_SHARED = 3       # distinct shared words

STOP = set("""a an and are as at be been but by for from has have he her his in into is it its new of on or our
says say said she that the their them they this to was were what when where which who will with would you your
after amid over about more than up down out off how why not just now year years week month day today
raleigh raleigh's nc n.c north carolina carolina's wake county triangle city city's forward move moving plan plans first look update updates report police
january february march april may june july august september october november december 2023 2024 2025 2026 2027""".split())
TOKEN = re.compile(r"[a-z0-9$']+")


def tokens(title):
    out = set()
    for t in TOKEN.findall(title.lower().replace("’", "'")):
        t = t.strip("'").removesuffix("'s")
        if len(t) < 2 or t in STOP:
            continue
        if len(t) > 4 and t.endswith("s") and not t.endswith("ss"):
            t = t[:-1]
        out.add(t)
    return out


def group(items):
    """items: list of dicts with id, title, date (YYYY-MM-DD), civic (bool).
    Returns {item id: group id}; the group id is the id of the group's earliest item."""
    toks = {it["id"]: tokens(it["title"]) for it in items if not it["civic"]}
    df = Counter(t for ts in toks.values() for t in ts)
    n = max(1, len(toks))
    idf = {t: math.log((n + 1) / (c + 0.5)) for t, c in df.items()}
    weight = lambda ts: sum(idf[t] for t in ts)  # noqa: E731

    leaders = []          # (ordinal day, id, tokens, weight)
    gid = {}
    news = sorted((it for it in items if not it["civic"]), key=lambda it: it["date"])
    for it in news:
        ta = toks[it["id"]]
        d = date.fromisoformat(it["date"]).toordinal()
        best, best_s = None, THRESHOLD
        wa = weight(ta) if ta else 0
        for ld, lid, lt, lw in reversed(leaders):
            if d - ld > WINDOW_DAYS:
                break
            shared = ta & lt
            if len(shared) < MIN_SHARED:
                continue
            sim = weight(shared) / min(wa, lw)
            if sim >= best_s:
                best, best_s = lid, sim
        if best:
            gid[it["id"]] = best
        else:
            gid[it["id"]] = it["id"]
            if ta:
                leaders.append((d, it["id"], ta, wa))
    return {it["id"]: gid.get(it["id"], it["id"]) for it in items}
