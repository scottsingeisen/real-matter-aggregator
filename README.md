# Real Matter Aggregator (RMA)

A free, automated collector of Raleigh built-environment issues for the Real Matter advisory board (in situ studio). Every day it collects local news, blogs, YouTube channels, Google News searches and City of Raleigh rezoning and development records into a permanent archive, tags each item by topic, place and tone, and publishes a dashboard with a map and a topic-by-day heat ledger.

RMA **aggregates**; it does not summarize or draw conclusions. That work belongs to the fellows.

## How it works

```
config/sources.json   what to collect (feeds, Google News searches, City open data)
config/topics.json    the topic tags and their keywords
config/places.json    named Raleigh places (+ the City's neighborhood registry, added automatically)
rma/collect.py        fetch everything new  -> data/rma.db (SQLite archive, kept forever)
rma/tag.py            Raleigh relevance, topics, places, tone  (re-run any time to re-tag the archive)
rma/export.py         write docs/data/*.json for the dashboard
rma/geo.py            download boundary layers; geocode places
rma/cluster.py        group headlines from different outlets that report the same story
docs/index.html       the dashboard (static; served by GitHub Pages)
.github/workflows/daily.yml   runs collect -> tag -> export every morning and commits the results
```

Standard-library Python only: nothing to install, and it costs nothing to run.

## Run it locally

```bash
python3 rma/collect.py            # daily pull
python3 rma/collect.py --backfill 24   # one-time: ~24 months of Google News history + full City records
python3 rma/tag.py
python3 rma/export.py
python3 -m http.server 8765 -d docs    # open http://localhost:8765
```

## Change what it watches

- **Add a source:** add a line to `config/sources.json`. Any RSS/Atom feed works; YouTube channels use `https://www.youtube.com/feeds/videos.xml?channel_id=...`.
- **Add a topic or keyword:** edit `config/topics.json`, then `python3 rma/tag.py && python3 rma/export.py`. The whole archive is re-tagged.
- **Add a place:** add it to `config/places.json` (without `lat`/`lon`), then `python3 rma/geo.py --geocode`.

## Repeated stories

When several outlets run the same story within a few days, RMA groups them. The dashboard counts each story once by default ("Count each story once") and lists the other outlets under it; untick the box to count every article, which shows how loudly a story was covered. Grouping is deliberately cautious: it may miss a repeat, but it should not merge two different stories. City records are never grouped.

## How stories are placed

1. City records carry their own coordinates.
2. Named places (Dix Park, Five Points, Oberlin, the City's registered neighborhoods) come from `config/places.json`.
3. Streets come from Wake County's street centerlines (`data/streets.json`, rebuilt with `python3 rma/geo.py --streets`):
   a house number ("4000 block of Six Forks Road") is placed on that block; two named streets that meet
   ("Atlantic Avenue at Hodges Street") are placed at the intersection; a street named alone is placed only if it is
   short, under 8 km, or mostly inside one CAC, and is marked *approximate*. Long roads named alone (Capital Boulevard,
   Glenwood Avenue) are not placed, because a single point would put the story in the wrong part of the city.

## Map layers

Citizen Advisory Councils, City Council districts, planning districts, registered neighborhoods and census tracts (with demographic estimates: income, renter share, race and ethnicity, density), all from City of Raleigh open data. Any layer can be outlined, and any one layer can be shaded by story count or by a demographic measure.

## Known limits (first version)

- Tone is keyword-based: a rough first pass, not a judgement.
- Google News gives headlines only; paywalled stories (N&O, TBJ, Axios Pro) stay paywalled.
- Many headlines name no place at all ("at a Raleigh apartment complex"); those stories are counted but not mapped. Reading full article text would place more of them.
- Story grouping matches headline wording, so a repeat that is worded very differently stays separate.
- Not yet collected: email newsletters, Reddit, council agendas and minutes (see roadmap).
