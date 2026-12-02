# Planning Data API (planning.data.gov.uk): Agent Guide

**Purpose:** Tell an AI agent what this API is, how to call it, and when to use it instead of other sources.
**Sources:** https://www.planning.data.gov.uk/docs, `/openapi.json`, `/dataset.json`, and live test calls (checked 2026-11-03).
**Provenance note:** Facts marked *(verified)* came from the OpenAPI spec or a live response. Facts marked *(inferred)* were deduced from names and are not documented.

---

## 1. What it is

A single REST API (run by DLUHC / MHCLG) that serves **planning and housing data for England**, drawn from 100+ datasets. Each dataset is published by its authoritative owner (Historic England, Natural England, the Environment Agency, local planning authorities and others).

- **Geography:** England only. Scotland, Wales, and Northern Ireland are not covered.
- **Licence:** Most datasets are Open Government Licence v3 (`ogl3`). Check each dataset's `licence` and `attribution-text` field before redistributing.
- **Auth:** None required. No API key was needed for any call tested.
- **Maturity:** Many datasets are `alpha` or `beta`, and only a handful are `live`. Coverage is incomplete, so see section 8.

**One-line summary:** OpenStreetMap tells you what physically exists at a place. This API tells you what the land is *legally designated as*, what constraints apply, and what planning policy covers it.

---

## 2. Base URL and endpoints (verified)

Base URL: `https://www.planning.data.gov.uk`

| Method | Path | Purpose |
|---|---|---|
| GET | `/entity.{json\|geojson\|html}` | Search entities with filters (the main endpoint) |
| GET | `/entity/{entity}.{json\|geojson\|html}` | Fetch one entity by integer ID |
| GET | `/dataset.json` | List all datasets and their metadata |
| GET | `/dataset/{dataset}.json` | Fetch one dataset's metadata |
| GET | `/openapi.json` | OpenAPI spec (use it to generate clients) |

All endpoints are GET only. Bulk downloads (CSV, JSON, GeoJSON, Parquet) are on each dataset's page. For whole-dataset analysis, use those instead of paging the API.

---

## 3. Query parameters for `/entity.{ext}` (verified)

### Spatial
| Parameter | Type | Notes |
|---|---|---|
| `latitude`, `longitude` | number | Must be sent together. Returns entities whose geometry **intersects the point** (WGS84). |
| `q` | string | Postcode or UPRN lookup. |
| `geometry` | string[] | WKT geometry in WGS84 (EPSG:4326). Percent-encode spaces. Repeatable. |
| `geometry_relation` | enum | `within` (default), `equals`, `disjoint`, `intersects`, `touches`, `contains`, `covers`, `coveredby`, `overlaps`, `crosses`. |
| `geometry_entity` | int[] | Use the geometry of existing entities as the search shape. |
| `geometry_reference` | string[] | Same, but by entity reference. |
| `geometry_curie` | string[] | Same, but by CURIE (`prefix:reference`). |

**Important:** `geometry_relation` defaults to `within`. For a polygon or buffer search to return designations that overlap your area, set `geometry_relation=intersects` explicitly. The `within` default only returns entities fully inside your shape.

### Filters
| Parameter | Type | Notes |
|---|---|---|
| `dataset` | string[] | Dataset slug, e.g. `conservation-area`. Repeatable. |
| `typology` | string[] | e.g. `geography`, `category`, `document`, `legal-instrument`, `policy`, `organisation`. |
| `entity` | int[] | Entity IDs. |
| `reference`, `prefix`, `curie` | string[] | Identity filters. |
| `organisation_entity` | int[] | Entities managed by a given organisation (e.g. a council). |
| `quality` | string[] | Quality filter, e.g. `some` appears in responses. |
| `period` | string[] | `current`, `historical`, `all`. |
| `start_date_*`, `end_date_*`, `entry_date_*` | int + `*_match` | Year, month, and day parts plus `*_match`: `match`, `before`, `since`, `empty`. |

### Output control
| Parameter | Type | Notes |
|---|---|---|
| `limit` | int 1–500 | Default **10**. Maximum **500**. |
| `offset` | int | Paging. |
| `field` | string[] | Include only these fields. |
| `exclude_field` | string[] | Exclude fields (`field` overrides it). |

**Use `exclude_field=geometry` (or a `field=` allow-list) unless you need shapes.** Geometries are large. An unrestricted point query hit a 10 MB limit in a test, and a GeoJSON request timed out.

### `/dataset.json` parameters
`dataset` (filter), `field`, `exclude_field`, `include_typologies` (default true).

---

## 4. Response shape (verified)

```json
{
  "entities": [
    {
      "entry-date": "2024-06-30",
      "start-date": "",
      "end-date": "",
      "entity": 30021,
      "name": "London",
      "dataset": "local-resilience-forum-boundary",
      "typology": "geography",
      "reference": "E48000021",
      "prefix": "statistical-geography",
      "organisation-entity": 10,
      "point": "POINT (-0.111052 51.500593)",
      "quality": "some"
    }
  ],
  "links": { "first": "...", "last": "...", "next": "...&offset=3" },
  "count": 17
}
```

- Top-level keys are `entities`, `links`, and `count`. `count` is the **total number of matches**, not the page size.
- Pagination is by following `links.next` until it is absent, or by incrementing `offset` by `limit`.
- Common fields are `entity` (integer ID), `dataset`, `typology`, `name` (can be empty), `reference`, `prefix`, `organisation-entity`, `point` (WKT), `geometry` (WKT, large), `quality`, and the dates.
- **Dataset-specific fields are merged in at the top level of each entity**, e.g. `agricultural-land-classification-grade`, or a `grade` field for listed buildings *(inferred for grade)*. Don't assume a fixed schema. Inspect the entity or the dataset metadata.
- The OpenAPI spec types all 200 responses as a plain string, so there is **no formal response schema**. Parse defensively.
- Errors: 422 returns `{"detail": [{"loc","msg","type","input","ctx"}]}`.

### `/dataset.json` record fields (verified)
`dataset`, `name`, `plural`, `description`, `typology`, `themes`, `entity-count`, `phase` (alpha / beta / live / prioritised), `licence`, `attribution-text`, `collection`, `entity-minimum` / `entity-maximum` (ID range), `paint-options`, `start-date` / `end-date`, `wikipedia`.

---

## 5. Key concepts

- **Entity:** one record (a listed building, a conservation area polygon, a planning condition). It has a globally unique integer ID.
- **Dataset:** a collection of entities of one kind. It is identified by a kebab-case slug (`listed-building`, `article-4-direction-area`).
- **Typology:** the broad kind of dataset.
  - `geography`: has a spatial extent, so it is what you query by location.
  - `legal-instrument`, `policy`, `document`: legal text, policy, or document records. They are usually not spatial directly, and link to geographies by reference.
  - `category`: lookup and code lists, e.g. `listed-building-grade`, `flood-risk-level`.
  - `organisation`, `metric`, `timetable`: supporting data.
- **Spatial linkage:** a legal instrument such as an Article 4 direction is a non-spatial record. Its **area** is a separate geography dataset (`article-4-direction-area`) that references it. To go from a point to the legal text, query the area dataset by point, then look up the linked instrument by reference.
- **Dates:** `entry-date` is when the record was added, `start-date` and `end-date` are its validity period. Use `period=current` to exclude ended designations.

---

## 6. Datasets that are useful for place assessment

Dataset counts come from `/dataset.json` at the time of checking. **Always check `entity-count` and `phase` first**, because many datasets are registered with 0 entities.

### Populated geography datasets (usable now)
| Dataset slug | Entities | Phase | What it tells you |
|---|---|---|---|
| `listed-building` | ~382k | beta | Statutory listed buildings (grade I, II*, II). Mostly point locations. |
| `listed-building-outline` | ~135k | alpha | Listed building footprints. |
| `scheduled-monument` | ~20k | beta | Nationally protected archaeology. |
| `conservation-area` | populated | beta | Areas of special architectural or historic interest. |
| `article-4-direction-area` | populated | beta | Areas where permitted development rights are removed. |
| `tree-preservation-zone` (and `tree`) | populated | beta | Tree preservation order coverage. |
| `green-belt` | populated | beta | Green Belt land. |
| `flood-risk-zone` | populated | beta | Flood zone 2 and 3 (see `flood-risk-level`). |
| `brownfield-land` | populated | beta | Previously developed land registers. |
| `site-of-special-scientific-interest` | ~4.1k | beta | SSSI. |
| `special-area-of-conservation`, `special-protection-area`, `ramsar-site` | 260 / 88 / 73 | beta | European and international nature designations. |
| `national-park`, `area-of-outstanding-natural-beauty`, `heritage-coast` | 10 / populated / populated | beta | Landscape designations. |
| `ancient-woodland` | populated | beta | Long-established woodland. |
| `national-nature-reserve`, `local-nature-reserve` | 225 / ~1.7k | beta | Nature reserves. |
| `historic-parks-and-gardens` | ~1.7k | beta | Registered parks and gardens. |
| `agricultural-land-classification` | 585 | | Agricultural land grades (also shows `Urban`). |
| `air-quality-management-area` | populated | beta | AQMAs. |
| `nutrient-neutrality-catchment` | 39 | beta | Catchments with nutrient restrictions on development. |
| `central-activities-zone` | populated | | Central London and city-centre policy area. |
| `heritage-at-risk`, `battlefield`, `world-heritage-site`, `world-heritage-site-buffer-zone` | | | Further heritage layers. |
| `locally-listed-building` | ~450 | alpha | Sparse, local lists only. |
| `asset-of-community-value` | populated | | Community assets with protection rights. |
| `educational-establishment` | populated | | Schools and colleges. |
| `built-up-area`, `civil-parish`, `ward`, `local-authority-district`, `local-planning-authority`, `region`, `border` | | beta | Administrative boundaries (identifies **which council's rules apply**). |
| `local-plan-boundary` | ~364 | alpha | Area covered by each local plan. |
| `design-code-area` | | | Areas under a design code. |
| `development-policy-area` | | | Policy area geographies. |
| `infrastructure-project` | | | Nationally significant infrastructure projects. |
| `title-boundary` | | | Land title polygons. |

### Non-spatial or supporting datasets
`article-4-direction`, `local-plan`, `minerals-plan`, `planning-condition` (~5.6k), `permitted-development-right` (241) and its `-part`, `developer-agreement` and its `-contribution` / `-transaction`, `community-infrastructure-levy-schedule`, `infrastructure-funding-statement`, `building-safety-levy-rate`, `design-code`, `design-code-rule`, `conservation-area-document`, `development-plan-document`, `listed-building-grade`, `flood-risk-level`, `flood-risk-type`, `planning-permission-status`, `planning-permission-type`.

### Registered but empty or unusable *(check before relying)*
`planning-application` and its related datasets show **0 entities (alpha)**. The docs say the specification is still in development. Many others (`open-space`, `metropolitan-open-land`, `safeguarded-aerodrome`, `main-river`, `contaminated-land`, `local-green-space`, `public-safety-zone-around-airport`, `street`, `postcode`) are registered, but their phase is `prioritised` or `alpha`, with 0 entities.

---

## 7. Recipes

### A. "What planning designations apply at this point?"
```
GET /entity.json?latitude=51.5014&longitude=-0.1419&limit=100&exclude_field=geometry&period=current
```
Then group the results by `dataset`. Each distinct `dataset` is a designation that intersects the point. Note that `count` can exceed `limit`, so page through.

### B. Check specific constraints only
```
GET /entity.json?latitude=..&longitude=..&dataset=conservation-area&dataset=article-4-direction-area&dataset=green-belt&dataset=flood-risk-zone&exclude_field=geometry
```
Fewer, cheaper calls. Repeat `dataset` for multiple values.

### C. By postcode or UPRN
```
GET /entity.json?q=SW1A1AA&exclude_field=geometry
```
*(The semantics are not documented. Test the behaviour before relying on it. It may resolve to a point or return address entities.)*

### D. Area (polygon or buffer) search
```
GET /entity.json?geometry=POLYGON((-0.15 51.50,-0.13 51.50,-0.13 51.51,-0.15 51.51,-0.15 51.50))&geometry_relation=intersects&dataset=listed-building&limit=500&field=entity&field=name&field=reference&field=point&field=dataset
```
Build buffers yourself (e.g. a 200 m buffer around the point with shapely, then convert to WKT). The API has no radius parameter.

### E. Fetch full details for one entity
```
GET /entity/{entity}.json
```

### F. Discover what exists and what is populated
```
GET /dataset.json?field=dataset&field=entity-count&field=phase&field=typology&field=themes
```
Filter to `entity-count > 0` before planning queries.

### G. Resolve who to ask or which rules apply
Query `local-planning-authority` (or `local-authority-district`) at the point. Then use that `organisation-entity` to filter other datasets with `organisation_entity=`.

---

## 8. Limitations and gotchas

1. **Coverage is partial and uneven.** The docs state this directly. An empty result does **not** mean "no constraint". Report it as "none found in this dataset".
2. **Not all councils publish.** Datasets owned by local authorities (Article 4, conservation areas, brownfield, TPOs) vary in completeness by area.
3. **Planning applications are not usable yet.** Do not use this API to find individual planning applications. Use the relevant council portal or a commercial feed.
4. **Point-in-polygon only for `latitude`/`longitude`.** Nearby but non-intersecting designations (e.g. a listed building next door) need a geometry search with a buffer.
5. **Default `geometry_relation=within`.** This is a frequent source of silently empty results (see section 3).
6. **Payload size.** Request `exclude_field=geometry` or an explicit `field` list. Geometries can be huge, and some responses time out.
7. **Schemas vary by dataset.** There is no formal response schema, so handle missing and extra fields.
8. **Dataset slugs and phases change.** Alpha and prioritised datasets can be renamed, populated, or retired. Re-read `/dataset.json` instead of hard-coding assumptions.
9. **Entity IDs are stable but non-semantic.** Use `dataset` + `reference` (or `curie`) as the natural key.
10. **Limits are undocumented.** No rate limit or auth is stated. Add polite retries and backoff, cache responses, and prefer bulk downloads for large jobs.
11. **Spec inconsistencies:** `*_match` accepts `since` while the descriptions say "after", and `/dataset` lists `html` as an extension but describes "Must be json". Use `json`.
12. **Not a legal search.** The data is not a substitute for a formal local authority search or solicitor's due diligence. Present it as indicative.
13. **The service can be down for long periods.** On 2026-11-11 every call (including `/openapi.json` and `/dataset.json`) returned `503 Service Temporarily Unavailable` for at least 36 minutes. If three calls in a row fail with 5xx or time out, stop calling it, do not wait with `sleep` or `curl`, and fall back: Natural England designations (SSSI, Ramsar, SPA, SAC, NNR, ancient woodland) and agricultural land classification are on the EA platform (`ea_data_platform_agent_guide.md` section 4.4); listed buildings, scheduled monuments, registered parks and gardens, battlefields and World Heritage Sites come from Historic England's official register through the `heritage_near` tool; OSM conservation areas and other heritage features are unconfirmed context only. Say in the report that official planning designations such as conservation areas could not be checked.

---

## 9. When to use this API versus other sources

| Question | Best source | Why |
|---|---|---|
| Is the site in a conservation area, listed, or under an Article 4 direction? | **Planning Data API** | Authoritative designation boundaries, standardised across England |
| Is it in the Green Belt, an SSSI, AONB, or national park? | **Planning Data API** | Official statutory boundaries |
| Which council or planning authority governs it? | **Planning Data API** | `local-planning-authority`, `ward`, `civil-parish` |
| Are there TPOs, ancient woodland, or brownfield flags? | **Planning Data API** | Only practical single source |
| Are there planning conditions, developer contributions, or CIL data? | **Planning Data API** | Unique to this API, but sparse |
| What type of building is it, and how big is it? | **OSM / OS NGD / EPC** | Planning Data has no general building footprints or use class |
| Shops, restaurants, amenities, transport stops, cycle paths? | **OSM (Overpass)** or Overture, Foursquare | Planning Data has almost none of this |
| Road network, speed limits, lane or junction detail | **OSM / OS** | Not in scope here |
| Traffic volumes | **DfT AADF / National Highways WebTRIS** | Not in scope here |
| Detailed flood depth, probability bands, live levels | **Environment Agency** directly | The API's `flood-risk-zone` is a coarse planning-oriented view |
| Elevation and slope | **EA LiDAR / OS Terrain** | Not in scope here |
| Demographics, deprivation, earnings | **ONS / Nomis**, IMD | Not in scope here |
| Crime | **data.police.uk** | Not in scope here |
| Sale prices | **HM Land Registry** | Not in scope here |
| Planning applications | **Local authority portal** or commercial feed | Dataset is empty and alpha here |
| Scotland, Wales, NI | **Not this API** | Use the devolved equivalents |
| Precise legal boundaries or ownership | **HM Land Registry** (INSPIRE index polygons, title register) | `title-boundary` here is not definitive |

### Decision rule for the agent
1. Question is about **legal status, constraint, policy, or governing authority** in **England** → call Planning Data API first.
2. Question is about **what physically exists or how people use it** → use OSM and other sources instead.
3. For a full place-profile, use both. Planning Data answers "what is allowed here?" and OSM answers "what is here?".
4. If Planning Data returns nothing, say "no designation found in available data" and note the coverage caveat. Do not claim "unconstrained".

---

## 10. Implementation notes

- **HTTP client:** plain `requests` or `httpx` is enough. Always set a timeout (>= 60 s for geometry-heavy queries) and retry with exponential backoff on 5xx and timeouts.
- **Coordinates:** WGS84 (EPSG:4326). If the user supplies British National Grid (EPSG:27700) eastings and northings, convert first (pyproj). Remember the order: the API takes `latitude` and `longitude` as separate named params, but WKT is `x y` = `lon lat`.
- **Paging helper:** loop on `links.next` until it is absent. Cap `limit` at 500.
- **Dedup and group:** group by `dataset`, and report counts plus the `name` and `reference` of each hit.
- **Caching:** `/dataset.json` changes rarely, so cache it (hours to days). Cache entity responses per `(dataset, reference)`.
- **Output to the user:** state the dataset, the entity reference, the `quality` value if present, the licence or attribution, and an "indicative only" caveat.
- **Generated clients:** `/openapi.json` supports client generation, but because responses are untyped, hand-write the response models.

### Minimal Python example
```python
import requests

BASE = "https://www.planning.data.gov.uk"

def designations_at(lat, lon, datasets=None, current_only=True):
    params = {
        "latitude": lat,
        "longitude": lon,
        "limit": 500,
        "exclude_field": "geometry",
    }
    if datasets:
        params["dataset"] = datasets          # list -> repeated params
    if current_only:
        params["period"] = "current"
    url = f"{BASE}/entity.json"
    out = []
    while url:
        r = requests.get(url, params=params if url.endswith("entity.json") else None, timeout=60)
        r.raise_for_status()
        j = r.json()
        out += j["entities"]
        url = j["links"].get("next")
    return out

hits = designations_at(51.5014, -0.1419)
by_dataset = {}
for e in hits:
    by_dataset.setdefault(e["dataset"], []).append(e)
for ds, items in sorted(by_dataset.items()):
    print(ds, [i.get("name") or i["reference"] for i in items])
```

---

## 11. Open questions to verify before production use
- The exact semantics of `q` (postcode versus UPRN) and what it returns.
- Rate limits and fair-use policy (none documented).
- Which datasets are complete for a given local authority. Compare `entity-count` and `organisation-entity` across authorities.
- Dataset-specific field names (e.g. listed building `listed-building-grade`). Inspect a sample entity per dataset.
- Whether `planning-application` data will become available, and when.
