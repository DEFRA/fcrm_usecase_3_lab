# OSM tags for verifying flood defence bids

Goal: for each kind of claim a bid makes about **why** funding is needed (the asset, its condition,
and what lies behind it), list the OpenStreetMap tags that an Overpass query could use to check it.
The tags apply to any bid; this guide does not describe individual bids.

Usage counts are from the taginfo API (`/api/4/tag/stats`, data as of 2026-10-29), to show which tags
are well established. A low count means the tag exists but most mappers use something else; a query
that relies on it will often find nothing, even where the feature is real.

The full set of tags checked and their counts is in [osm_tag_catalogue.json](context_helper/osm_tag_catalogue.json), a reference
for agents to use without querying taginfo again.

## How to read this

- **What OSM can check:** whether a feature exists, what type it is, where it is, how near it is to the
  defence asset, and roughly how many there are (buildings, shops, listed buildings, and so on).
- **What OSM cannot check:** asset condition (section 3 is mostly inspection findings), money, visitor or
  job numbers, residents' ages, pupil or customer counts, agricultural land grade, and flood frequency.
  These are *not verifiable* in OSM.
- **Location:** bids usually give an OS grid reference. Convert it to WGS84 lat/lon with the
  `os_grid_to_latlon` tool and use `(around:R,lat,lon)` or a bbox. Place, river and road names in
  bids are real and can be geocoded or matched, but OSM names can be spelled differently or be
  missing, so confirm a name match with feature type + proximity, and use `ref=*` for road numbers.

Example pattern (homes behind an embankment):

```
[out:json][timeout:60];
(
  way["building"~"^(house|residential|detached|semidetached_house|terrace|apartments)$"](around:1500,{lat},{lon});
  node["addr:housenumber"](around:1500,{lat},{lon});
);
out count;
```

---

## 1. Consolidated tag list

### 1a. The defence assets themselves (section 2: does the asset exist where stated?)

| Asset type | Tags | Uses | Notes |
|---|---|---|---|
| Earth embankment / levee | `man_made=dyke` | 38k | Correct tag for flood embankments |
| | `embankment=yes` | 300k | Usually on a road or railway way, not the defence |
| | `man_made=embankment` | 364k | Any artificial slope; secondary match |
| Flood wall | `barrier=wall` + `wall=flood_wall` | 5.1k | Prefer this to `barrier=flood_wall` (35) |
| Seawall | `barrier=wall` + `wall=seawall` | 3.6k | `man_made=seawall` has only 3 uses |
| Breakwater / revetment | `man_made=breakwater` | 65k | `man_made=revetment` has only 61 uses |
| Groynes | `man_made=groyne` | 52k | |
| Flood gate / tidal barrier / demountable gates | `waterway=floodgate` | 1.1k | Best option; `barrier=flood_gate` (51), `waterway=flood_gate` (0) |
| Sluice | `waterway=sluice_gate` | 5.2k | |
| Pumping station | `man_made=pumping_station` | 39k | |
| | `pumping_station=sewage` / `substance=sewage` | 1.2k / 14k | Wastewater pumping station |
| | `pumping_station=drain` / `drainage` | 19 / 6 | Rare; land drainage stations are mostly untyped |
| Culvert | `tunnel=culvert` on `waterway=stream`/`river`/`drain` | 4.2M | |
| Trash screen | none established | – | `man_made=trash_screen` has only 4 uses; not reliably checkable |
| Weir | `waterway=weir` | 155k | |
| Fish pass (proposed) | `waterway=fish_pass` | 3.5k | Should *not* exist yet |
| Dam / reservoir | `waterway=dam` | 273k | |
| | `natural=water` + `water=reservoir` | 900k | |
| Spillway | `man_made=spillway` | 143 | `waterway=spillway` has only 32 uses |
| Attenuation basin | `water=basin` / `landuse=basin` | 344k / 276k | |
| | `basin=detention` / `basin=retention` | 25k / 41k | A dry attenuation basin is `detention` |
| Watercourse (all) | `waterway=river` / `stream` / `drain` / `ditch` | 2.1M / 30M / 1.9M / 5.0M | |
| Tidal / estuarine water | `tidal=yes`, `water=river`, `natural=coastline` | 83k / 531k / 1.3M | |
| Flood risk annotations (any) | `flood_prone=yes` | 34k | On roads/land; a useful supporting signal |
| | `hazard=flooding` | 1.2k | Usually hazard signs |

### 1b. Receptors (section 4: what is behind the asset?)

| Claim category | Tags | Uses |
|---|---|---|
| **Residential properties** | `building=house` / `residential` / `detached` / `semidetached_house` / `terrace` / `apartments` | 69M / 17M / 11M / 2.1M / 1.4M / 8.1M |
| | `landuse=residential` | 11M |
| | `addr:housenumber` (address count as proxy for dwellings) | 185M (key) |
| | `building:levels` (flats above shops) | 44M (key) |
| | `amenity=social_facility` + `social_facility=nursing_home` (partial proxy for vulnerable residents) | 182k / 36k |
| **Commercial and business** | `shop=*`, `amenity=cafe` / `restaurant` / `pub`, `tourism=hotel`, `office=*`, `craft=*` | cafe 656k, hotel 456k |
| | `building=retail` | 1.3M |
| | `amenity=marketplace` (market hall, fish market) | 99k |
| | `shop=seafood` (fish market) | 25k |
| | `leisure=marina` | 32k |
| | `tourism=museum`, `man_made=watermill` (mill museum) | 112k / 15k |
| | `tourism=caravan_site` (+ `capacity`) | 36k |
| **Roads and transport** | `highway=*` + `ref=A6012` etc. | `ref` key 24M |
| | `highway=primary` / `secondary` | 4.1M / 5.9M |
| | `flood_prone=yes` on the road way | 34k |
| | `bridge=yes` / `man_made=bridge` | 7.2M / 339k |
| | `tunnel=yes` / `layer<0` (underpass) | 1.3M |
| | `railway=rail`, `route=train` (named line) | 2.8M / 19k |
| | `railway=station` / `railway=halt` | 104k / 35k |
| | `station=subway` (Underground) | 21k |
| | `amenity=bus_station`, `highway=bus_stop`, `route=bus` | 68k / 4.2M / 347k |
| **Utilities and infrastructure** | `power=substation` (+ `substation=distribution` / `transmission`) | 892k |
| | `power=line` / `power=minor_line` + `voltage=33000` (33 kV line) | 1.2M / 1.7M / 33k |
| | `man_made=pipeline` + `substance=gas` | 385k / 178k |
| | `pipeline=substation` + `substance=gas` (pressure reduction station) | 43k |
| | `man_made=wastewater_plant` / `man_made=water_works` | 93k / 47k |
| | `telecom=exchange` | 26k |
| | `power=generator` + `generator:source=diesel` (hospital back-up) | 7.4k |
| | `power=plant` / `generator` + `plant:source` / `generator:source=hydro` | 16k / 14k |
| | `amenity=hospital` / `healthcare=hospital` | 218k / 134k |
| | `amenity=doctors` / `healthcare=centre` (health centre) | 211k / 47k |
| | `landuse=industrial` + `industrial=fuel_depot` / `industrial=oil`; `man_made=storage_tank` + `content=fuel` | 301 / 136k; 893k / 26k |
| **Community and schools** | `amenity=school` (+ `capacity`) | 1.5M |
| **Environment and heritage** | `heritage=2` + `heritage:operator=Historic England` + `HE_ref` | 102k / 8.4k / 11k |
| | `listed_status=Grade I` / `Grade II*` / `Grade II` | 3.1k / 3.1k / 22k |
| | `listed_status=Scheduled Monument` | 216 |
| | `boundary=protected_area` + `protection_title=Conservation Area` | 137k / 572 |
| | `protection_title=Site of Special Scientific Interest` or `designation=site_of_special_scientific_interest` | 202 / 324 |
| | `protection_title=Special Area of Conservation` / `Special Protection Area` / `Ramsar…` | 54 / 18 / ~30 |
| | `leisure=nature_reserve` | 151k |
| | `building=cathedral`, `amenity=place_of_worship`, `historic=monastery`, `historic=building`, `historic=bridge` | 3.5k / 1.6M / 3k / 95k / 2.8k |
| | `man_made=pier` | 755k |
| | `natural=beach` | 251k |
| | `natural=wetland` + `wetland=saltmarsh` / `marsh` / `tidalflat` | 4.9M / 43k / 558k / 47k |
| **Surrounding land use** | `landuse=farmland` (+ `crop=vegetables`) | 12M (1.2k) |
| | `landuse=meadow` (grazing marsh) | 5.6M |
| | `landuse=farmyard` (livestock) | 1.6M |
| | `landuse=allotments` | 495k |

UK statutory designations (SSSI, SAC, SPA, Ramsar, conservation areas) have low counts because mappers
mostly don't add them to OSM. For those claims the authoritative source is Natural England / Historic
England open data. Treat an empty OSM result as *unconfirmed*, not *false*.

---

## 2. Tags to avoid (low or no usage)

`man_made=flood_wall` (0), `man_made=seawall` (3), `waterway=flood_gate` (0), `flood_barrier=yes` (0),
`man_made=trash_screen` (4), `waterway=spillway` (32), `pumping_station=drainage` (6),
`designation=conservation_area` (3), `designation=special_protection_area` (0),
`designation=ramsar_site` (0), `substation=reduction` (0).
