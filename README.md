# EA FCRM AI Lab Use Case #3 - Streamlining FCRM Bid Moderation and Review Process

AI Agent to assist in the bid moderation and review process within EA FCRM (Environment Agency Flood & Coastal Risk Management).

The agent reads flood defence Bid Forms (`.docx`), checks their claims against open map and data sources (OpenStreetMap/Overpass, Nominatim, postcodes.io, Planning Data API, EA Data Platform), and uses moderation guidance to write a review report for each bid.

## Repository layout

| Path | Contents |
| --- | --- |
| `app/` | Streamlit / Databricks App front end: Bid Form and review side by side, verdict summary, recommendation box and click-to-highlight claims (see [`app/README.md`](app/README.md)) |
| `context_helper/` | Reference guides, moderation/MIOS guidance and the OSM tag catalogue given to the agent as context, plus a Bid Form structure summary (`bid_form_structure_summary.md`) used to create synthetic forms |
| `drop_folder/inbox/` | Example Bid Forms for local testing. `reports/` and `reports_meta/` are created next to it |
| `supporting_notebooks/` | One-off Databricks notebooks that prepare the agent's context files (see [`supporting_notebooks/README.md`](supporting_notebooks/README.md)) |

## Python files

### Local scripts (Anthropic Claude)

| File | Purpose |
| --- | --- |
| `main.py` | Main local agent. Watches `drop_folder/inbox/` for new or changed `.docx` Bid Forms and reviews each one with a Claude Managed Agent and custom tools (geocoding, OS grid conversion, Overpass, Planning Data, EA Data APIs and others). Writes reports to `drop_folder/reports/`, and run logs, traces and a config snapshot to `drop_folder/reports_meta/`. |
| `main_simple.py` | Reviews the Bid Forms given on the command line, with no folder watching. Uses the same agent, tools and state as `main.py`. Usage: `python main_simple.py bid.docx [...] [-o DIR]`. |
| `main_meta.py` | Meta analysis across the most recent reports from `main.py`. It sends the reports, bids, logs, traces and config to Claude in one request. Claude assesses how the agent performed and which data sources it used, and compares the results with the previous meta analysis. Supports `--dry-run` and `--no-compare`. |
| `nextgis_openstreet.py` | Small test script for the NextGIS Overpass (OpenStreetMap) API. |
| `os_names.py` | Standalone helper/test script for the OS Names API, including converting an OS grid reference to easting/northing. Not used by the agents, which convert grid references with their own `os_grid_to_latlon` tool. |

### Databricks notebooks (Unity Catalog)

| File | Purpose |
| --- | --- |
| `main_databricks_cld.py` | Databricks version of `main.py` that uses Claude. It polls a UC volume `inbox/` for Bid Forms. A Delta history table tracks which files have been reviewed and retries failed reviews. Reports go to `reports/` and logs and traces go to `reports_meta/`. |
| `main_databricks_gpt.py` | Same as above, but uses `system.ai.gpt-oss-120b` through the Databricks AI Gateway. The tool-calling loop runs inside the notebook. |
| `main_meta_databricks_cld.py` | Databricks version of `main_meta.py` that uses Claude. It runs the meta analysis over recent reports in the volume. |
| `main_meta_databricks_gpt.py` | Databricks version of `main_meta.py` that uses `gpt-oss-120b`. Inputs are trimmed harder to fit the model's smaller context window (about 131k tokens). |

### `supporting_notebooks/`

Run each of these once, before the main agent notebooks. See [`supporting_notebooks/README.md`](supporting_notebooks/README.md) for inputs, outputs and steps.

| File | Purpose |
| --- | --- |
| `convert_guidance_docs.py` | Parses the guidance PDFs (Moderation and MIOS) with `ai_parse_document()`, converts them to markdown and saves them to `context_helper/`. |
| `analyse_form_structure.ipynb` | Converts real Bid Forms to text and uses `gpt-oss-120b` to write `context_helper/bid_form_structure_summary.md` (common structure, essential fields and a template), which guides the creation of synthetic Bid Forms. |
| `generate_review_guidance.py` | Loads the 26/27 moderation review spreadsheet into a UC table and summarises each review with `gpt-oss-120b`. It pairs example Bid Forms with their reviews, then generates `example_review_guidance.md` for the agent. |

## Local setup

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
source .venv/Scripts/activate
```

Create a `.env` file with the required keys: `ANTHROPIC_API_KEY` and `NEXTGIS_OVERPASS_KEY`. `OS_API_KEY` is only needed to run `os_names.py`. Then run:

```bash
python main.py          # watch drop_folder/inbox
python main_meta.py     # meta analysis of recent reports
python app/app_local.py # browse bids and reports in the front end
```

## Report format

Reports end in `_report_<EFFORT>.md` (e.g. `_report_MEDIUM.md`) so versions made at different reasoning-effort levels sit side by side. Each report has an "At a glance" summary, a claims table (`Claim`, `What we found`, `Verdict`, `Evidence`, and a hidden `Bid text` column holding the exact passage the claim came from), points to raise, a recommendation based on the moderation guidance, sources and a Data Annex with linked references. The app uses these to build the verdict summary, the recommendation box and the claim highlighting.

## Acknowledgements

The review agents use the open data and services below. Each licence requires the credit shown; reports carry the same credits in a closing "Data credits" line. See [`tools-about.md`](tools-about.md) for the tools that use each source and the licence references.

- **Environment Agency**: contains public sector information licensed under the [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/). © Environment Agency copyright and/or database right. All rights reserved.
- **Environment Agency real-time flood-monitoring API**: this uses Environment Agency flood and river level data from the real-time data API (Beta).
- **Environment Agency Postcodes in Areas at Risk**: © Environment Agency copyright and/or database right. All rights reserved. Some features of this map are based on digital spatial data from the Centre for Ecology & Hydrology, © NERC (CEH). © Crown Copyright and Database Rights OS AC0000807064. This product is produced in part from PAF® and Multiple Residence Data, the copyright in which is owned by Royal Mail Group Limited and/or Royal Mail Group plc. All rights reserved. Licence number AC0000807064.
- **Historic England (National Heritage List for England)**: © Historic England. Contains Ordnance Survey data © Crown copyright and database right. Released under the Open Government Licence v3.0.
- **planning.data.gov.uk**: licensed under the Open Government Licence v3.0, with each dataset's own attribution, including © Historic England, © Natural England copyright and Ordnance Survey data © Crown copyright and database right.
- **postcodes.io (ONS Postcode Directory and OS Open Names)**: contains OS data © Crown copyright and database right. Contains Royal Mail data © Royal Mail copyright and database right. Source: Office for National Statistics licensed under the Open Government Licence v3.0. The postcodes.io service is released under the MIT licence.
- **OpenStreetMap (Overpass via NextGIS, Nominatim and Taginfo)**: map data © OpenStreetMap contributors, available under the [Open Database License](https://www.openstreetmap.org/copyright). Nominatim is used under the [OSMF Nominatim Usage Policy](https://operations.osmfoundation.org/policies/nominatim/), and Overpass access is provided by [NextGIS](https://nextgis.com/terms/).
