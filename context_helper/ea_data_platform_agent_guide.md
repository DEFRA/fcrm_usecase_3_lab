# Environment Agency / Defra Data Services Platform: Agent Guide

**Purpose:** Tell an AI agent how to fetch data from the EA datasets on `environment.data.gov.uk`: which endpoints exist, the exact slugs and collection names, the query syntax that works, and what to watch for.
**Context:** Used to verify claims in flood and coastal risk management (FCERM) bids against open data.
**Verified:** 2026-11-03. Items marked *(verified)* were checked with live requests. Items marked *(catalogue)* come from the data.gov.uk catalogue and were not queried. Items marked *(unverified)* are assumptions. The WFS `propertyName` recipe, the `AIMS_Channel` culvert filter and the internal drainage district lookup were verified on 2026-11-12.

## Source-selection rules for bid reviews

Use the sources in this order, choosing the authoritative source for the claim rather than treating
all matches and empty results as equal:

1. **Environment Agency (EA) data first for flood assets, flood risk and flood history.** For
   flood-specific claims (whether a defence is recorded, its length or condition, a point's Flood
   Zone, recorded past flooding, or a reservoir flood extent), use the relevant EA dataset first.
   An EA hit is strong evidence that the feature or designation is recorded. An EA miss means
   **"not recorded in this dataset"**, not that it does not exist: EA asset datasets may omit
   council-owned assets, and flood-history datasets cover only recorded/surveyed events and can lag.
2. **Planning Data API next for legal designations and planning constraints.** Use it for matters
   such as conservation areas, listed-building grade, scheduled monuments, SSSI/Ramsar status,
   Green Belt, and the responsible local planning authority. For SSSI, Ramsar and agricultural
   land classification, the EA platform also hosts Natural England versions; the Planning Data
   API is usually simpler for these designations. Its coverage is incomplete, so an empty result
   means **"none found in the available data"**, not "none exists". Do not use it to find
   individual planning applications; that dataset is empty.
3. **OpenStreetMap (Overpass) last for physical features and spatial context.** Use it for what
   physically exists and how things relate spatially: buildings, roads, bus stops, shops, schools,
   farmland, named features and distances. It is useful for placing receptors around an asset.
   For flood or legal-status claims, OSM is supporting context only; it rarely records assets such
   as culverts, flood banks, basins and trash screens. Never use an OSM absence to contradict a bid.

**When sources disagree, authority beats coverage.** An official dataset hit outranks a conflicting
OSM result; an OSM absence is not evidence against the claim. An absence in an official dataset is
a question to raise with the applicant, not a finding that the asset, event or designation is
absent. For a fuller assessment, combine the sources: EA for recorded flood assets/risk/history,
Planning Data for applicable constraints, and OSM for nearby homes, roads and services.

**If planning.data.gov.uk is unavailable** (5xx errors or timeouts on repeated calls): stop calling
it, do not wait for it, and use the Natural England datasets on this platform (section 4.4) for
SSSI, Ramsar, SPA, SAC and other nature designations, and the agricultural land classification.
Use the `heritage_near` tool (Historic England's National Heritage List, the official register)
for listed buildings, scheduled monuments, registered parks and gardens, battlefields and World
Heritage Sites. Treat OSM conservation areas and other heritage features as unconfirmed, and say
in the report that official planning designations such as conservation areas could not be checked.

---

## 1. How the platform is organised

Two kinds of service live under `https://environment.data.gov.uk`. They are not interchangeable.

| Kind | Base path | Used for | Style |
|---|---|---|---|
| **Geospatial datasets** (Defra Data Services Platform) | `/spatialdata/<slug>/...` | Flood defences, flood maps, reservoir extents, designations, main rivers | One service set **per dataset** (WMS, WFS, OGC API Features) |
| **Real-time and historic REST APIs** | `/flood-monitoring/`, `/hydrology/` | Warnings, river and tide levels, rainfall, flow | JSON REST, no slugs |

There is **no single cross-dataset API**. To check several things at a point, call one endpoint per dataset and combine the results yourself.

### Using the EA query tool

The review agent has a read-only `ea_data_api_get` tool. Select `spatialdata`,
`flood-monitoring`, `hydrology`, or `catalogue` as the service and pass the relative endpoint path
and query parameters separately. For example, use `spatialdata` with
`<slug>/ogc/features/v1/collections` and `{"f": "json"}` to discover collections, or
`<slug>/ogc/features/v1/collections/<collection>/items` with `f`, `limit`, `filter-lang`,
`filter` and optional `properties` parameters for features. Use `spatialdata` with `<slug>/wms`
for `GetFeatureInfo`; use `flood-monitoring` with `id/floods`, and `catalogue` with
`package_search`. Paths are relative to the selected service, and query values belong in the
separate parameters object. The tool uses fixed EA/data.gov.uk hosts and permits GET requests only.

### Service pattern for every spatial dataset *(verified)*
```
https://environment.data.gov.uk/spatialdata/<slug>/wfs                  OGC WFS 2.0.0
https://environment.data.gov.uk/spatialdata/<slug>/wms                  OGC WMS 1.3.0
https://environment.data.gov.uk/spatialdata/<slug>/ogc/features/v1      OGC API Features (preferred)
```
- **Prefer OGC API Features.** It returns GeoJSON, supports CQL filtering, and is the easiest to call.
- Some datasets are **WMS-only** (notably the NaFRA2 risk maps). See section 5.
- No API key or authentication was needed for any request.
- Licence is Open Government Licence v3 for the datasets listed. Check each dataset's metadata before redistributing.

---

## 2. Querying OGC API Features (verified)

Base: `https://environment.data.gov.uk/spatialdata/<slug>/ogc/features/v1`

| Request | URL |
|---|---|
| Collections (to get the collection id) | `.../collections?f=json` |
| Items | `.../collections/<collection_id>/items?f=json&...` |
| Conformance | `.../conformance?f=json` |

**The collection id is not always the slug.** A dataset slug may contain several collections. Always list collections first, or use the table in section 4.

### Parameters that work
| Parameter | Example | Notes |
|---|---|---|
| `f` | `f=json` | Output format. |
| `limit` | `limit=500` | `limit=1000` worked on a small result set. Max not documented. |
| `offset` | `offset=100` | Paging. A `next` link is also returned in `links`. |
| `bbox` | `bbox=-1.24,52.90,-1.18,52.94` | **lon,lat order (minLon,minLat,maxLon,maxLat), WGS84.** |
| `properties` | `properties=flood_zone` | Meant to return only the listed attributes, but **it does not drop geometry**, and on some collections (e.g. `AIMS_Channel`) it was ignored and every attribute came back *(verified 2026-11-12)*. To get attributes without geometry, use the WFS `propertyName` recipe below. |
| `filter` + `filter-lang` | see below | CQL filtering. This is the most powerful option. |

### CQL filtering (verified)
The service supports CQL2 text and ECQL. The geometry attribute is named **`shape`** in the datasets tested. Check each collection's schema, because it may differ.

```
# Point in polygon
filter-lang=cql-text&filter=INTERSECTS(shape,POINT(-1.2139 52.9166))

# Same in CQL2
filter-lang=cql2-text&filter=S_INTERSECTS(shape,POINT(-1.2139 52.9166))

# Features within 500 m of a point
filter-lang=cql-text&filter=DWITHIN(shape,POINT(-1.2139 52.9166),500,meters)

# Attribute filter
filter-lang=cql-text&filter=flood_zone='FZ3'

# Combined
filter-lang=cql-text&filter=DWITHIN(shape,POINT(-1.2139 52.9166),2000,meters) AND asset_sub_type='Embankment'
```
- Points are written `POINT(longitude latitude)` in these CQL filters. This worked for all OGC API queries below.
- URL-encode spaces (`%20`) when building URLs in code.
- `DWITHIN(..., meters)` returns distance-based hits without you building a buffer.

### Gotchas (verified)
1. **Unknown query parameters are silently ignored.** `&flood_zone=FZ3` did nothing and returned all 157 features. Use the `filter` parameter for attribute filtering.
2. **`numberMatched` gives the total** and `numberReturned` the page. The default page is small, so set `limit` and follow `links.next`.
3. **Empty strings, not nulls.** Many attribute fields hold `""` for missing values, so `IS NOT NULL` does not exclude them. Use `<> ''`.
4. **WFS point queries failed for me.** `cql_filter=INTERSECTS(shape,POINT(-1.2139 52.9166))` on the WFS returned 0 results (an axis-order trap with EPSG:4326 in WFS 2.0). Prefer OGC API Features. If you must use WFS, use a bbox with `srsName=EPSG:4326` and the lat,lon order (`bbox=52.90,-1.24,52.94,-1.18,urn:ogc:def:crs:EPSG::4326`), which worked.
5. **Large national layers:** always use `bbox`, `DWITHIN`, or `INTERSECTS` to keep the response small. Use a `DWITHIN` radius of **1.5 km or less**, or a bbox of similar size, and widen only after a result. Wider searches, and attribute filters on wide searches, were the cause of 120 s timeouts in earlier reviews; the same request with a smaller radius returned in under a second.
6. **Timeouts:** the review tool gives up after **30 s**. On a timeout, do not repeat the same request: shrink the radius or bbox, lower `limit`, or drop the attribute filter, and retry at most twice.
7. **Geometry makes results large.** Polygon layers (SSSI, flood zones, ALC) can return tens of thousands of characters per feature, which gets the result truncated and can hide the attribute you need (e.g. an SSSI name or ALC grade). The review tool summarises geometry (centroid, bbox, line length) by default; if you still need attributes only, use the WFS `propertyName` recipe below.
8. **Check paging before saying "none recorded".** If `numberMatched` is larger than `numberReturned`, or a `next` link is present, fetch the next page before concluding that an asset is absent.

### Attributes without geometry: WFS `propertyName` *(verified 2026-11-12)*

The WFS honours `propertyName` and returns `"geometry": null`, which keeps the response to a few hundred characters. Use a lat,lon bbox (see gotcha 4):

```
GET https://environment.data.gov.uk/spatialdata/sites-of-special-scientific-interest-england/wfs
  ?service=WFS&version=2.0.0&request=GetFeature
  &typeNames=Sites_of_Special_Scientific_Interest_England
  &bbox=52.497,0.238,52.537,0.298,urn:ogc:def:crs:EPSG::4326    # minLat,minLon,maxLat,maxLon
  &propertyName=name,ref_code
  &outputFormat=application/json&count=5
```
- Returned the site's `name` and `ref_code` with `"geometry": null`.
- `typeNames` is the collection id from section 4. Attribute names are the same as in OGC API Features.
- The feature `bbox` in the response is in British National Grid metres, not lat/lon.
- Use it for the attribute you need (SSSI name, ALC grade, asset type); use OGC API Features with `DWITHIN` when you need the distance-based search.

### Minimal Python example
```python
import requests

BASE = "https://environment.data.gov.uk/spatialdata"

def features_near(slug, collection, lon, lat, metres=500, props=None, limit=500):
    url = f"{BASE}/{slug}/ogc/features/v1/collections/{collection}/items"
    params = {
        "f": "json",
        "limit": limit,
        "filter-lang": "cql-text",
        "filter": f"DWITHIN(shape,POINT({lon} {lat}),{metres},meters)",
    }
    if props:
        params["properties"] = ",".join(props)
    out = []
    while url:
        r = requests.get(url, params=params, timeout=30)
        r.raise_for_status()
        j = r.json()
        out += j["features"]
        nxt = next((l["href"] for l in j.get("links", []) if l.get("rel") == "next"), None)
        url, params = nxt, None            # next link already carries the query
    return out

# Example: flood defences within 1 km of a point
defences = features_near(
    "spatial-flood-defences-including-standardised-attributes",
    "Spatial_Flood_Defences_Including_Standardised_Attributes",
    -1.2139, 52.9166, 1000)
```

---

## 3. Choosing a dataset for a verification question

| Question | Dataset (section 4 slug) | Notes |
|---|---|---|
| Does this embankment, wall or weir exist? How long? Who owns it? What condition? | `spatial-flood-defences-including-standardised-attributes` | Only **EA-recorded** defences. Council-owned assets may be missing. |
| Other EA structures (weirs, pumping and other structures, channels, beach structures) | `aims-asset-bundle` | Multiple layers. |
| Is there a culvert? How long? When was it last inspected? | `aims-asset-bundle` / `AIMS_Channel` | Culverts are channel assets, not structures: filter `asset_sub_type LIKE '%Culvert%'` (section 4.1). |
| Is the point in Flood Zone 2 or 3? | `flood-map-for-planning-flood-zones` | Planning zones, not depth. |
| What is the river or sea flood risk band (High/Medium/Low/Very low)? | `nafra2-risk-of-flooding-from-rivers-and-sea` | **WMS only**. Section 5. |
| Surface water flood risk | `nafra2-risk-of-flooding-from-surface-water` | **WMS only**. |
| Defended versus undefended extents and depths | `rivers-and-sea-defended-and-undefended-flood-risk-extents-present-day` and `...-depths-present-day` | Several collections per return period. |
| Has it flooded before? | `recorded-flood-outlines`, `historic-flood-map` | Recorded events carry names and dates. May lag recent events. |
| Is there a reservoir? Who is the undertaker? Breach extent? | `reservoir-flood-extents-wet-day` (and `-dry-day`, `-fluvial-contribution`) | Features carry reservoir name, undertaker and risk designation. |
| Is a watercourse statutory main river (EA responsibility)? | `statutory-main-river-map` | |
| Flood warning or alert area covering the site | `flood-warning-areas`, `flood-alert-areas` | |
| SSSI, Ramsar, SPA, SAC, NNR, AONB, ancient woodland | Natural England datasets (section 4.4) | Same platform and syntax. |
| Agricultural land grade | `agricultural-land-classification-provisional-england` (or post-1988 survey) | Provisional is predictive, so state its limits. |
| Internal drainage district (who operates a pumping station or drains farmland) | `administrative-boundaries-internal-drainage-districts-in-england` | WMS only. Returns the drainage board's name; see the section 5 recipe. Use it for pumping station bids, especially where EA records no pumping station. |
| Extreme sea levels, tide data | `coastal-design-sea-levels-coastal-flood-boundary-*` | Design levels, not live. |
| Shoreline management plan policy | `shoreline-management-plan-mapping` | Coastal bids. |
| Live river or tide level, current warnings | Flood-monitoring API (section 6) | |
| Long-term river flow or level | Hydrology API (section 6) | |

---

## 4. Dataset reference

`Coll` = collection id for the `/collections/<id>/items` path. Datasets marked *(verified)* were queried live, and the rest come from the catalogue listing and still need their collection ids confirmed with `.../collections?f=json`.

### 4.1 Flood defences and assets

| Slug | Coll | Status | Notes |
|---|---|---|---|
| `spatial-flood-defences-including-standardised-attributes` | `Spatial_Flood_Defences_Including_Standardised_Attributes` | verified | Line geometry (MultiLineString). |
| `aims-asset-bundle` | `AIMS_Spatial_Flood_Defences_Including_Standardised_Attributes`, `AIMS_Structure_Point`, `AIMS_Structure_Line`, `AIMS_Channel`, `AIMS_Channel_Crossing`, `AIMS_Beach_Structure`, `AIMS_Instrument`, `AIMS_Land`, `AIMS_Building_Compounds`, `AIMS_Aid_to_Navigation_Line`, `AIMS_Aid_to_Navigation_Point` | verified (collection list; `AIMS_Structure_Point` queried) | The wider asset inventory. `AIMS_Structure_Point` returned point structures such as stilling wells and steps. |
| `aims-beach-structure` | *(unverified)* | catalogue | Standalone beach structures. |

**Spatial flood defences attributes (verified):**
`asset_id`, `asset_name`, `asset_sub_type` (e.g. `Natural High Ground`), `primary_purpose`, `alternative_purpose_1/2`, `asset_length` (metres), `toe_level`, `protection_type` (e.g. `Fluvial`), `asset_maintainer`, `asset_operator`, `asset_owner`, **`current_condition`, `target_condition`**, **`current_sop`, `current_sop_date`, `design_sop`** (standard of protection), `design_ucl`, `year_last_refurbished`, `last_inspection_date`, `next_inspection_date`, `asset_start_date`, `actual_dcl`, `actual_ucl`, `effective_cl`, `bank` (Left/Right), `include_in_flood_map`, `water_management_area`, `local_authority`, `frms_code`, `water_course_name`. Dates are `dd/mm/yyyy` strings. Many fields are empty strings.

**AIMS `AIMS_Structure_Point` attributes (verified):** `asset_id`, `asset_name`, `asset_sub_type`, `primary_purpose`, `alternative_purpose_1/2`, `asset_maintainer/operator/owner`, `asset_start_date`, `water_management_area`, `local_authority`, `frms_code`, `water_course_name`.

**Culverts are in `AIMS_Channel` *(verified 2026-11-12)*.** Use `filter=DWITHIN(shape,POINT(lon lat),500,meters) AND asset_sub_type LIKE '%Culvert%'`. In a test this returned seven `Simple Culvert` features within 500 m in under a second; other features in the layer are `Open Channel`. Attributes include `asset_length` (metres), `asset_maintainer/operator/owner`, `design_sop`, `last_inspection_date`, `next_inspection_date`, `latest_culvert_inspection_date`, `local_authority` and `water_course_name`. A culvert can be split into several features, so sum `asset_length` for the same watercourse. Trash screens, if recorded, are in `AIMS_Structure_Point`.

**Use for:** the length, type, condition grade and standard-of-protection claims in bids (e.g. "condition grade 4", "1 in 100", "1.8 km embankment"). Sum `asset_length` for the relevant `asset_sub_type` and `water_course_name`.
**Caveat:** a bid asset that is not in this layer is not proof it doesn't exist, because the dataset holds EA-recorded assets.

### 4.2 Flood risk and flood history

| Slug | Coll | Status | Notes |
|---|---|---|---|
| `flood-map-for-planning-flood-zones` | `Flood_Zones_2_3_Rivers_and_Sea` | verified | Attributes: `origin` (modelled / recorded / mixed), `flood_zone` (`FZ2`, `FZ3`), `flood_source` (river, sea...). |
| `flood-zones-plus-climate-change` | *(unverified)* | catalogue | Future scenarios. |
| `flood-map-for-planning-rivers-and-sea-flood-storage-areas` | *(unverified)* | catalogue | Water storage areas. |
| `rivers-and-sea-defended-and-undefended-flood-risk-extents-present-day` | `Rivers_1in1000_Sea_1in1000_defended_extents`, `..._undefended_extents`, `Rivers_1in100_Sea_1in200_defended_extents`, `..._undefended_extents` (and more) | verified (collection list) | One collection per return period and defended state. Always check all collections. |
| `rivers-and-sea-defended-and-undefended-flood-risk-extents-climate-change`, `...-depths-present-day`, `...-depths-climate-change` | *(unverified)* | catalogue | |
| `rivers-and-sea-1in30-defended-flood-risk-depths-present-day`, `...-climate-change`, `rivers-sea-1in30-defended-climate-change` | *(unverified)* | catalogue | Note: slugs differ from dataset titles. |
| `recorded-flood-outlines` | `Recorded_Flood_Outlines` | verified | Attributes: `name` (event name, e.g. "Fluvial Trent October 2000"), `start_date`, `end_date`, `flood_src`, `flood_caus`, `fluvial_f/coastal_f/tidal_f`, `data_src`, `data_qual`. |
| `historic-flood-map` | `Historic_Flood_Map` | verified | Extent of any recorded flooding, no event detail. |
| `flood-warning-areas`, `flood-alert-areas` | *(unverified)* | catalogue | |

### 4.3 Reservoirs and main rivers

| Slug | Coll | Status | Notes |
|---|---|---|---|
| `reservoir-flood-extents-wet-day` | `Reservoir_Flood_Extents_Wet_Day` | verified | Attributes: `reservoir` (name), `ngr`, `llfa_name`, `undertaker`, `risk_designation` (e.g. `High-risk`, `Not high-risk`), `comments`. |
| `reservoir-flood-extents-dry-day` | *(unverified)* | catalogue | |
| `reservoir-flood-extents-fluvial-contribution` | *(unverified)* | catalogue | |
| `statutory-main-river-map` | `Statutory_Main_River_Map` | verified | Attributes: `status` ("Main River"), `length_km`. Line geometry. |
| `main-river-consultation-area` | *(unverified)* | catalogue | |

**Reservoir notes:**
- The extents are **flood inundation outlines per reservoir**, so they tell you which reservoirs have breach extents covering a point, not capacity or condition.
- There is also a downloadable individual-reservoir dataset and a search tool at `https://environment.data.gov.uk/reservoir-flood-maps`.
- I found **no machine-readable reservoir register** on the platform. Capacity, inspection and Reservoirs Act status still need the applicant's documents.

### 4.4 Designations hosted on the same platform (Natural England and Defra)

All follow the same pattern. Geometry attribute is expected to be `shape`. Collection ids marked *(unverified)* need confirming.

| Slug | Coll | Status |
|---|---|---|
| `sites-of-special-scientific-interest-england` | `Sites_of_Special_Scientific_Interest_England` | verified. Attributes: `ref_code`, `name`, `label`, `hyperlink`, `measure`. |
| `sites-of-special-scientific-interest-units-england` | *(unverified)* | catalogue |
| `ramsar-england`, `proposed-ramsar-england` | *(unverified)* | catalogue |
| `special-protection-areas-england`, `potential-special-protection-areas-england` | *(unverified)* | catalogue |
| `special-areas-of-conservation-england`, `possible-special-areas-of-conservation-england` | *(unverified)* | catalogue |
| `national-nature-reserves-england` | *(unverified)* | catalogue |
| `ancient-woodland-england` | *(unverified)* | catalogue |
| `areas-of-outstanding-natural-beauty-england` | *(unverified)* | catalogue |
| `agricultural-land-classification-provisional-england` | `Agricultural_Land_Classification_Provisional_England` | verified (collection list) |
| `agricultural-land-classification-grades-post-1988-survey-england` | *(unverified)* | catalogue |
| `predictive-alc-england` | *(unverified)* | catalogue. Predictive model, not survey. |

For designations you can alternatively use planning.data.gov.uk (see `planning-data-api-agent-guide.md`). It has one API and one query style.

### 4.5 Coastal and other

| Slug | Notes |
|---|---|
| `coastal-design-sea-levels-coastal-flood-boundary-extreme-sea-levels` | Extreme sea level design values. |
| `coastal-design-sea-levels-coastal-flood-boundary-gauge-data`, `...-estuary-intervals`, `...-surge-shapes`, `...-confidence-intervals` | Supporting CFB 2018 data. |
| `shoreline-management-plan-mapping` | Shoreline management policy units. |
| `thames-estuary-2100-flood-storage-areas` | Thames only. |
| `nfm-hotspots`, `wwnp-woodland-constraints` | Natural flood management planning. Probably not needed for bid verification. |

All of these are catalogue-listed with WFS and OGC API Features endpoints. Collection ids are not yet confirmed.

---

## 5. WMS-only datasets (point lookups via GetFeatureInfo)

These datasets have **no WFS or OGC API Features endpoint** in the catalogue. Query them with a WMS `GetFeatureInfo` request, or download the file.

| Slug | Layers (verified for the first two) |
|---|---|
| `nafra2-risk-of-flooding-from-rivers-and-sea` | `rofrs_4band` (risk band), plus depth layers `rofrs_4band_0_2m_depth`, `..._0_3m_depth`, `..._0_6m_depth`, `..._0_9m_depth`, `..._1_2m_depth` |
| `nafra2-risk-of-flooding-from-surface-water` | `rofsw`, plus depth layers `rofsw_0_2m_depth` ... `rofsw_1_2m_depth` |
| `nafra2-risk-of-flooding-from-rivers-and-sea-climate-change` | *(unverified layers)* |
| `fmfp-surface_water-extents`, `fmfp-surface-water-climate-change-extents` | *(unverified layers)* |
| `risk-of-flooding-from-multiple-sources-risk-band`, `...-suitability` | *(unverified layers)* |
| `risk-of-flooding-from-surface-water-speed` | *(unverified layers)* |
| `administrative-boundaries-internal-drainage-districts-in-england` | `Administrative_Boundaries_Internal_Drainage_Districts_In_England` *(verified 2026-11-12)* |
| `river-arun-internal-drainage-district` | *(unverified layers)* |

**GetFeatureInfo recipe (verified):**
```
GET https://environment.data.gov.uk/spatialdata/nafra2-risk-of-flooding-from-rivers-and-sea/wms
  ?service=WMS&version=1.3.0&request=GetFeatureInfo
  &layers=rofrs_4band&query_layers=rofrs_4band&styles=
  &crs=EPSG:4326
  &bbox=<lat-d>,<lon-d>,<lat+d>,<lon+d>     # WMS 1.3.0 with EPSG:4326 is LAT,LON order
  &width=101&height=101&i=50&j=50
  &info_format=application/json&feature_count=5
```
- Returns `properties.risk_band` = `High`, `Medium`, `Low`, `Very low`. When two bands overlap you get several features. Take the highest.
- An empty `features` list means no mapped risk at that pixel (it is not an error).
- Axis order is the common mistake. For WMS 1.3.0 with `EPSG:4326`, `bbox` is `minLat,minLon,maxLat,maxLon`.
- Choose `d` around 0.0005 degrees (about 50 m) for point lookups. Add a few probes around the point for a "near" test.
- The same layer names are used for `GetCapabilities` discovery:
  `.../wms?service=WMS&version=1.3.0&request=GetCapabilities`.

**For counting properties at risk,** WMS point lookups are not enough. Download the full dataset (`environment.data.gov.uk/explore/<id>?download=true`, or the data.gov.uk download links) and intersect it with property data locally.

**Internal drainage district recipe *(verified 2026-11-12)*:** use the GetFeatureInfo recipe above with
`<slug>` = `administrative-boundaries-internal-drainage-districts-in-england` and
`layers` = `query_layers` = `Administrative_Boundaries_Internal_Drainage_Districts_In_England`.
- The answer is in `properties.idb_name`, the drainage board's name (e.g. `... Internal Drainage Board`).
- An empty `features` list means the point is outside any internal drainage district.
- The feature comes with its full district outline (about 40,000 characters); the review tool summarises it.
- The service was intermittently slow (one 90 s timeout, then a 0.6 s answer). If it times out, retry once and then report it as unavailable.
- Use it to say which drainage board is likely to operate a pumping station or drain farmland. It does not list the board's assets.

---

## 6. Real-time REST APIs

### 6.1 Flood monitoring API (verified)
Base: `https://environment.data.gov.uk/flood-monitoring/`. Beta, JSON/CSV, OGL v3. Reference: `.../flood-monitoring/doc/reference`.

| Purpose | Request | Notes |
|---|---|---|
| Current warnings near a point | `/id/floods?lat=52.9166&long=-1.2139&dist=5` | `dist` in km. Empty `items` means no current warnings (verified). |
| Flood areas around a point | `/id/floodAreas?lat=..&long=..&dist=3&_limit=2` | Returns `fwdCode`, `label`, `riverOrSea`, `eaAreaName`, polygon link (verified). |
| Monitoring stations near a point | `/id/stations?lat=..&long=..&dist=5&_limit=3` | Add `parameter=level` to restrict to level stations (verified). Returns `label`, `stationReference`. |
| Readings for a station | `/id/stations/{stationReference}/readings?_sorted&_limit=100` | *(unverified, from the API reference)* |
| Latest readings, all stations | `/data/readings?latest` | *(unverified)* |
| Archive of historic readings | `/archive` | *(catalogue)* |

- Responses are JSON-LD with `meta` and `items`. Add `.csv` or `.html` to the path for other formats.
- A station-type filter of `type=TideGauge` returned no items in one test, so for tidal gauges use `parameter=level` near the coast and inspect the `type` field *(unverified)*.
- This is **live data, not history**: a "no warnings" result today says nothing about past events.

### 6.2 Hydrology API (verified to respond)
Base: `https://environment.data.gov.uk/hydrology/`. Example: `/id/stations?_limit=2` (OGL v3, version 2.1.1).
- Formats: `.json`, `.geojson`, `.csv`, `.ttl`, `.html` on the path.
- Use for historic and sub-daily river flow and level series. Station and measure queries use `_limit` and similar parameters. See the reference documentation on the site for filters. *(measure and reading endpoints unverified)*

---

## 7. Worked examples by type of claim

| Claim type | Query |
|---|---|
| Length and condition of an embankment or wall (e.g. "1.8 km embankment, condition grade 4") | Spatial flood defences `DWITHIN` the asset, filtered by `water_course_name`; sum `asset_length` per `asset_sub_type` and read `current_condition`. Check that the records are on the same watercourse and bank as the bid's asset before comparing. |
| "Highest flood risk zone" | `flood-map-for-planning-flood-zones` with `INTERSECTS` at the point (*verified*: returned `FZ3` with `flood_source` river). |
| Reservoir location and undertaker | `reservoir-flood-extents-wet-day`, `INTERSECTS` at the downstream receptor (*verified*: returned reservoir names with undertakers). |
| Weir | `aims-asset-bundle` / `AIMS_Structure_Point` `DWITHIN` 1.5 km; also check `AIMS_Structure_Line` and `AIMS_Channel_Crossing`, where weirs may be recorded. |
| Culvert length (e.g. "410 m culvert") | `AIMS_Channel` with `asset_sub_type LIKE '%Culvert%'` (section 4.1); sum `asset_length` per watercourse. |
| Nearby SSSI or other nature site | Natural England layer `DWITHIN` (section 4.4); read the name with the WFS `propertyName` recipe (section 2) if the result is truncated. |
| Who operates a land drainage pumping station | Internal drainage district recipe (section 5). |
| A named recent flood event | `recorded-flood-outlines` by `start_date` and bbox. These may lag recent events. |
| Road closures caused by high river levels | Flood-monitoring API for nearby level stations; historic closures need local authority data. |

---

## 8. Limitations the agent must report

1. **EA-recorded assets only.** Absence from `spatial-flood-defences` or AIMS does not prove an asset doesn't exist. Say "not recorded in EA data".
2. **Condition and SoP fields are often empty** (blank strings). Report "not recorded", never "no problem".
3. **Recorded Flood Outlines lag recent events** and only cover recorded and surveyed floods.
4. **Reservoir data is extents, not condition.** No register of capacity or inspection status was found.
5. **NaFRA2 risk maps are WMS-only** here. A point lookup gives a risk band, not a property count.
6. **Property counts and people at risk are not in these datasets.** Use AddressBase, the National Receptor Dataset, or Census data.
7. **Coverage is England-only** for most layers (Wales and Scotland have their own agencies).
8. **Slugs and collection ids are not always the title.** For example `rivers-and-sea-3-3-defended-...` titles map to `rivers-and-sea-1in30-...` slugs. Confirm via `.../collections?f=json`.
9. **Dataset versions change.** Newer versions replace old datasets, and old slugs may be retired. Re-check `https://environment.data.gov.uk` and data.gov.uk when a slug returns 404.
10. **Indicative only.** None of this replaces an EA data request, a flood risk assessment, or the applicant's evidence.

---

## 9. Discovering slugs for datasets not listed here

The `environment.data.gov.uk` home page has no queryable catalogue endpoint I could use, and `/dataset` returned 404. The working route is the **data.gov.uk catalogue (CKAN)**:

```
GET https://data.gov.uk/api/action/package_search?q=<keywords>&rows=20
```
Each result's `resources` lists the `WMS`, `WFS`, and `OGC API - Features` URLs. The slug is the path segment after `/spatialdata/`. Filter resources whose URL matches `environment.data.gov.uk/spatialdata` (exclude `api/file/download`).

Then confirm with `<service>/ogc/features/v1/collections?f=json` for collection ids, and with `.../collections/<id>/schema` or a one-feature `items?limit=1` request for attribute names.

---

## 10. Implementation checklist
- Use a generic OGC API Features client. Config per check: `slug`, `collection`, attribute names to read, and distance.
- Always `limit` and page via `links.next`. Always filter spatially (1.5 km or less on national layers). Use the WFS `propertyName` recipe when you need attributes without geometry.
- Timeouts of about 30 s. On a timeout, retry with a smaller request rather than the same one; retry 5xx at most twice.
- Record the dataset slug, collection, query URL and run date in every result for audit.
- Handle three outcomes separately: **found**, **queried and empty**, and **dataset not queryable** (WMS-only or no endpoint).
- Convert British National Grid references to WGS84 first with the review tool `os_grid_to_latlon` (no library install needed).
