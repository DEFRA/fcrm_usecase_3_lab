# Databricks notebook source
# /// script
# [tool.databricks.environment]
# environment_version = "6"
# dependencies = [
#   "\"openai>=1.60\"",
#   "\"requests>=2.32\"",
#   "\"python-docx>=1.1\"",
# ]
# ///
# MAGIC %md
# MAGIC # Bid Form moderation agent (Unity Catalog, OpenAI gpt-oss-120b)
# MAGIC
# MAGIC Self-contained Databricks version of `main.py` that uses the `system.ai.gpt-oss-120b` model through the
# MAGIC Databricks AI Gateway (OpenAI-compatible chat completions). Instead of watching a local folder it polls a
# MAGIC Unity Catalog **volume** for `.docx` Bid Forms and uses a **Delta history table** to decide which files still
# MAGIC need a review:
# MAGIC
# MAGIC - A file needs reviewing if its *path + modification time* has no `succeeded` row in the history table
# MAGIC   (so a replaced file is reviewed again).
# MAGIC - Failed reviews are recorded with the error and retried on a later poll, up to `MAX_ATTEMPTS` times.
# MAGIC - Reports are written to `reports/` in the volume and their path is recorded in the history table.
# MAGIC - Each review's output and a structured trace are saved to `reports_meta/` (named after the report), and the
# MAGIC   configuration to `pipeline_config_gpt.json`, for the `main_meta_databricks_gpt` analysis notebook.
# MAGIC - The agent loop runs in this notebook: the model asks for tool calls (map lookups, reading the bid, saving the
# MAGIC   report...) and the notebook runs them, so API keys stay in the notebook.
# MAGIC
# MAGIC Run all cells; the last cell keeps polling until you cancel it.

# COMMAND ----------

# MAGIC %pip install "openai>=1.60" "requests>=2.32" "python-docx>=1.1"

# COMMAND ----------

dbutils.library.restartPython()

# COMMAND ----------

# MAGIC %md
# MAGIC ## 1. Configuration
# MAGIC Replace the `<...>` placeholders (or override them with the widgets at the top of the notebook).
# MAGIC The volume is expected to contain `inbox/`, `reports/` and `context_helper/` folders; they are created if missing.

# COMMAND ----------

import contextlib
import csv
import hashlib
import html
import io
import json
import math
import os
import random
import re
import shutil
import sys
import tempfile
import time
import zipfile
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import docx
import openai
import requests
from databricks.sdk import WorkspaceClient
from docx.table import Table
from openai import OpenAI

# Shared .docx preprocessing (checkbox shapes -> ☒/☐, Reason for Moderation extraction) lives in
# app/backend_helpers; the notebook runs from the repo root of the Git folder.
for _candidate in (Path.cwd() / "app", Path.cwd().parent / "app"):
    if (_candidate / "backend_helpers" / "docx_preprocess.py").is_file():
        sys.path.insert(0, str(_candidate))
        break
from backend_helpers.docx_preprocess import format_moderation_reasons, preprocess_docx_with_reasons

dbutils.widgets.text("catalog", "prd_dash_lab", "Catalog")
dbutils.widgets.text("schema", "ea_fcrm_ai_labs", "Schema")
dbutils.widgets.text("volume", "ai_labs/UC3", "Volume")
dbutils.widgets.text("secret_scope", "fcrm-labs-uc3", "Secret scope")
dbutils.widgets.text("poll_seconds", "30", "Poll interval (seconds)")
dbutils.widgets.dropdown("run_forever", "false", ["false", "true"], "Keep polling")

RUN_FOREVER = dbutils.widgets.get("run_forever").lower() == "true"
CATALOG = dbutils.widgets.get("catalog")
SCHEMA = dbutils.widgets.get("schema")
VOLUME = dbutils.widgets.get("volume")
SECRET_SCOPE = dbutils.widgets.get("secret_scope")
POLL_SECONDS = int(dbutils.widgets.get("poll_seconds"))

for _name, _value in {"catalog": CATALOG, "schema": SCHEMA, "volume": VOLUME, "secret_scope": SECRET_SCOPE}.items():
    if not _value or _value.startswith("<"):
        raise ValueError(f"Set the '{_name}' widget (or replace its placeholder default) before running.")


def _quote_ident(*parts: str) -> str:
    return ".".join(f"`{p.replace('`', '``')}`" for p in parts)


VOLUME_ROOT = f"/Volumes/{CATALOG}/{SCHEMA}/{VOLUME}"
INBOX_DIR = Path(f"{VOLUME_ROOT}/inbox_2")
REPORTS_DIR = Path(f"{VOLUME_ROOT}/reports_2")
CONTEXT_DIR = Path(f"{VOLUME_ROOT}/context_helper")
# Per-review run logs for the meta analysis notebook: <report stem>.log (notebook output) and
# <report stem>.trace.jsonl (structured trace of the agent loop), named after the report they produced.
REPORTS_META_DIR = Path(f"{VOLUME_ROOT}/reports_meta")
# Snapshot of this notebook's configuration (no secrets), read by main_meta_databricks_gpt.py.
PIPELINE_CONFIG_FILE = Path(f"{VOLUME_ROOT}/pipeline_config_gpt.json")
# Downloaded reference data (e.g. the EA postcodes-at-risk table), refreshed when stale.
CACHE_DIR = Path(f"{VOLUME_ROOT}/cache")
PIPELINE_NAME = "databricks_gpt"

# Separate from the Claude notebook's table so both models can review the same inbox independently.
HISTORY_TABLE = _quote_ident(CATALOG, SCHEMA, "bid_review_history_gpt")

MODEL = "system.ai.gpt-oss-120b"
AI_GATEWAY_PATH = "/ai-gateway/mlflow/v1"  # OpenAI-compatible endpoint on the workspace host
REASONING_EFFORT = "medium"  # low | medium | high; set to None to omit (dropped automatically if rejected)
# Reports are saved as "<bid stem>_report_<EFFORT>.md" (e.g. _report_MEDIUM.md) so versions made at
# different effort levels sit side by side; plain "_report.md" if no effort is set.
REPORT_SUFFIX = f"_report_{REASONING_EFFORT.upper()}" if REASONING_EFFORT else "_report"
MAX_OUTPUT_TOKENS = 16_384  # per model reply, including reasoning
LLM_TIMEOUT_SECONDS = 600
LLM_MAX_RETRIES = 5

OSM_CONTEXT_FILES = ("osm_tag_analysis.md", "osm_tag_catalogue.json")
PLANNING_DATA_CONTEXT_FILE = "planning-data-api-agent-guide.md"
EA_DATA_CONTEXT_FILE = "ea_data_platform_agent_guide.md"
CONTEXT_FILES = (*OSM_CONTEXT_FILES, PLANNING_DATA_CONTEXT_FILE, EA_DATA_CONTEXT_FILE)
# User-provided guidance: available when present, but never generated by the builder agent.
MIOS_GUIDANCE_FILE = "mios_guidance.md"
MODERATION_GUIDANCE_FILE = "moderation_guidance.md"
USER_CONTEXT_FILES = (MIOS_GUIDANCE_FILE, MODERATION_GUIDANCE_FILE)
CONTEXT_SAMPLE_SIZE = 5  # bids sampled from the inbox when the context files must be generated

WATCHED_EXTENSIONS = {".docx"}
STABLE_SECONDS = 15  # skip files modified more recently than this - they may still be uploading
MAX_ATTEMPTS = 3  # stop retrying a failed file version after this many attempts
MAX_TOOL_RESULT_CHARS = 30_000  # gpt-oss-120b has a ~131k-token context window, so keep tool results small
READ_CHUNK_CHARS = 30_000  # read_file returns at most this many characters per call
CONTEXT_CHAR_BUDGET = 240_000  # older tool results are dropped from the conversation above this size
KEEP_RECENT_MESSAGES = 6  # never drop tool results from this many most recent messages
MAX_AGENT_TURNS = 80  # model replies per review before giving up
MAX_BUILDER_TURNS = 150  # model replies when building the context files
MAX_NUDGES = 2  # reminders to save the expected output files before giving up
REVIEW_MAX_WAIT_SECONDS = 900
BUILDER_MAX_WAIT_SECONDS = 1800
TRACE_MAX_STRING_CHARS = 4_000  # long strings (tool results, file contents) are clipped in the trace
RESPONSE_CACHE_TTL_SECONDS = 6 * 3600  # how long Overpass and EA spatial responses are reused
RESPONSE_CACHE_MAX_ENTRIES = 300
# Official sources each review must query at least once; the agent is reminded (up to MAX_NUDGES times) if it hasn't.
REVIEW_REQUIRED_SOURCES = {
    "ea_data_api_get": "the Environment Agency data",
    "planning_data_api_get": "the Planning Data API",
}
OUTPUT_SUFFIXES = {".md", ".json", ".txt"}  # files the agent may save
VERBOSE = False  # also print raw tool inputs and errors, for debugging

MAX_EMPTY_TURNS = 6      # consecutive replies with no text and no tool call
SILENT_RETRIES = 2       # resample first, nudge only after this many

EMPTY_TURN_NUDGE = (
    "Your last reply contained no tool call and no answer, so nothing was run. "
    "If you need to read a file or look something up, call the tool now using the "
    "function-calling interface - do not write the call out as text. "
    "If you already have what you need, save the output files with write_file."
)

# Virtual paths the agent sees. The notebook serves these through the read_file/write_file tools.
INPUT_MOUNT_DIR = "/workspace/input"
CONTEXT_MOUNT_DIR = "/workspace/context"
OUTPUT_DIR = "/workspace/outputs"

KEYS_DICT = {
    "NEXTGIS_OVERPASS_KEY": dbutils.secrets.get(SECRET_SCOPE, "OVERPASS_API_KEY"),
}

ENDPOINT_DICT = {
    "NEXTGIS_OVERPASS": f"https://overpass.nextgis.com/{KEYS_DICT['NEXTGIS_OVERPASS_KEY']}/api/interpreter",
    "NOMINATIM": "https://nominatim.openstreetmap.org",
    "POSTCODES_IO": "https://api.postcodes.io",
    "TAGINFO": "https://taginfo.openstreetmap.org/api/4",
}

# Nominatim and taginfo usage policies require an identifying User-Agent.
USER_AGENT = "defra-uc3-playtest-databricks/0.1"

print(f"Volume: {VOLUME_ROOT}")
print(f"History table: {HISTORY_TABLE}")
print(f"Model: {MODEL}")
print(f"Run logs: {REPORTS_META_DIR}")

# COMMAND ----------

# MAGIC %md
# MAGIC ## 2. Agent instructions

# COMMAND ----------

# Exact contents of context_helper/moderation_decision_tree.md, embedded so the review always has it.
# Plain (non f-) string: keep it identical to the source file.
DECISION_TREE_TEXT = """# Moderation review decision tree

Use this decision tree to reach a verdict on a Bid Form. Work through the steps in order, starting at Step 1.
At each question, answer YES or NO using only the bid text and the evidence gathered in this review, then follow the branch indicated.
Stop as soon as you reach a VERDICT.

The "Reason for Moderation" tick boxes in the Bid Form (Statutory Requirement, Time Constrained, Contribution, Legal Agreement, Health & Safety, Other)
and the sections "Evidence/Justification for Moderation" and "Requirement to Undertake Works" are the main places to find the answers.

## Part A: Initial screen

### Step 1. Does the proposal concern a debris screen?
- YES -> VERDICT: **Reject; submit to the debris screen programme.**
- NO -> go to Step 2.

## Part B: Moderation reasons

### Step 2. Is it a MIOS bid?
That is, are the works a measure in the interests of safety (MIOS) recommended in a reservoir safety inspection?
- YES -> go to Step 2a.
- NO -> go to Step 3.

#### Step 2a. Has a section 10 (S10) inspection report been received?
You do not have access to S10 reports, but the bid should indicate whether the S10 report has been received.
If it does not explicitly say, then the presence of quoted content from the S10 report is sufficient evidence that the report exists.
- NO -> VERDICT: **Reject: S10 report required.**
- YES -> go to Step 2b.

#### Step 2b. Does the proposed intervention address the MIOS requirements?
- YES -> VERDICT: **Approve or descope, depending on cost.**
- NO -> go to Step 3.

### Step 3. Is there otherwise a legal obligation, or legal advice to act?
"Otherwise" means a legal obligation other than a MIOS. The bid must name the legislation, agreement or duty that creates the obligation.
If EA has been legally advised that they will be liable for consequences of not acting, this is sufficient.
- YES -> VERDICT: **Approve or descope, depending on cost.**
- NO -> go to Step 4.

### Step 4. Is it a health and safety issue?
- YES -> go to Step 4a.
- NO -> go to Step 5.

#### Step 4a. Is there a significant risk of harm or injury?
- YES -> VERDICT: **Approve, subject to sufficient evidence.**
- NO -> go to Step 4b.

#### Step 4b. Is there a significant risk to nearby property or farmland?
- YES -> VERDICT: **Approve, subject to sufficient evidence (from geodata).** Confirm the property or farmland at risk using the map, flood risk and planning data.
- NO -> go to Step 5.

### Step 5. Is it a time-constrained contribution?
That is, is funding needed to secure a contribution or opportunity that is only available within a fixed time window?
- YES -> go to Step 5a.
- NO -> go to Step 6.

#### Step 5a. Is the business case justification sufficient to justify funding?
- YES -> VERDICT: **Approve, subject to sufficient evidence.**
- NO -> VERDICT: **Reject or descope.**

### Step 6. "Other" reason for moderation only
None of the recognised moderation reasons above applies.
- VERDICT: **Reject: no moderation reason given.**

## Possible verdicts

| Verdict | Reached from |
|---|---|
| Reject; submit to the debris screen programme | Step 1 |
| Reject: S10 report required | Step 2a |
| Approve or descope, depending on cost | Step 2b, Step 3 |
| Approve, subject to sufficient evidence | Step 4a, Step 5a |
| Approve, subject to sufficient evidence (from geodata) | Step 4b |
| Reject or descope | Step 5a |
| Reject: no moderation reason given | Step 6 |

## Applying the tree

- Explain the path taken in plain words, for example "the works are not a debris screen or a reservoir safety measure, and no legal obligation is cited, but the bid describes a health and safety risk to nearby homes". Do not quote step numbers in the report.
- Give a one-line reason for each answer, citing the bid text or the evidence used.
- If a question cannot be answered from the bid or the evidence, say so. Follow the branch best supported by the evidence, and list the missing information as a point to raise with the applicant. Do not assume the answer is YES.
- "Subject to sufficient evidence" means the verdict depends on the applicant providing, or the review confirming, the evidence behind the claim. State what evidence is still needed.
- "Approve or descope, depending on cost" means the reviewer should check whether the cost is proportionate to the obligation and consider reducing the scope if it is not.
- The verdict is advice to the Technical Moderation Reviewer, who makes the final decision.
"""

SYSTEM_PROMPT = f"""You assist a Technical Moderation Reviewer who reviews UK flood-defence
funding "Bid Forms" from local authorities and similar bodies. Verify the bid's claims with your
tools, and recommend an outcome by working through the moderation decision tree below. Use only
evidence from your tools and the bid: no personal opinions or assumptions.

Evidence sources - every review must use all three, not OpenStreetMap alone:
- Environment Agency (EA) data (`ea_data_api_get`): flood defences and assets, flood zones and
  risk, recorded flood history, main rivers, live monitoring.
- planning.data.gov.uk (`planning_data_api_get`): designations and planning constraints
  (conservation areas, listed buildings, scheduled monuments, SSSIs, green belt...) and the
  planning authority.
- OpenStreetMap (`overpass_query`, `geocode_place`, taginfo tools): physical features near the asset.

The bid is read-only under {INPUT_MOUNT_DIR}/ and its text, plus the "Reason for Moderation"
tick boxes extracted from the form, are in the first message. `read_file` returns .docx files as
text (table cells separated by " | ", ticked boxes as ☒, empty ones as ☐). You have no shell: use
`measure_distance` and `distance_to_features` for distances, directions and lengths.

== Moderation decision tree (primary basis for the recommendation) ==
The decision tree is the primary consideration when recommending an outcome to the reviewer. It
is the source of truth: if anything in the moderation guidance, MIOS guidance or other context
files contradicts it, follow the decision tree and note the conflict in one sentence. Use the
extracted moderation reasons in the first message to guide you through it.

<decision_tree>
{DECISION_TREE_TEXT}</decision_tree>

== The report ==
Write for a flood risk reviewer, not a GIS specialist: plain British English, a briefing note of
one to two pages plus the Data Annex, short paragraphs and simple tables. Never mention OSM tag
names, element IDs, tool names, query syntax, file paths, coordinate systems, degree bearings or
reference file names. Round figures ("about 570 homes"), give directions in words, state your
confidence plainly ("likely", "could not confirm"), and quote the bid briefly where it helps.

Structure:
1. "# Review of <bid title>", then one line with the applicant and reference.
2. "## At a glance" - three to five sentences: the bid's purpose, how well claims hold up, key
   concerns. Wording must match the table verdicts ("Could not check" means unconfirmed, not wrong).
3. "## Where the asset is" - one paragraph: where you placed it and on what basis, whether it is
   within the applicant's council area, and your confidence.
4. "## What the bid claims and what we found" - table with columns: Claim (25 words max), What
   we found (one or two sentences), Verdict, Evidence (Data Annex links such as
   "[[1]](#ref-1), [[3]](#ref-3)", or "-"), and Bid text (an exact, character-for-character
   continuous passage of 5 to 40 words from the bid, no ellipses or added quotes, "|" replaced
   by "/"; used by software, not shown to readers). Verdicts:
   - Supported: evidence shows the claimed relationship (exposure, adjacency, count, size), not
     just that a feature exists nearby.
   - Partly supported: evidence shows part of the claim or makes it plausible without confirming it.
   - Not supported: official evidence clearly conflicts for the same asset. If the record may be
     a different asset or rests only on an asset-type label, say it "conflicts with the EA
     record", rate it Partly supported or Could not check, and ask the applicant to confirm.
   - Could not check: no source covered it. Every finding must come from a tool result in this
     review; never describe a search you did not run.
5. "## Points to raise with the applicant" - short numbered list, most important first,
   including any information the decision tree needed but could not get.
6. "## What we recommend":
   - First a paragraph starting "**Possible verdict:**" with exactly one verdict from the
     decision tree, along with the reason for approval or rejection. Then two to four sentences
     giving the path in plain words: each question answered yes or no and the bid text or evidence
     behind it, and any question that could not be answered with the information needed.
   - Then the outcome, in bold, from those the moderation guidance allows (currently
     "Recommend", "Recommend subject to clarification" or "Do not recommend at this stage"),
     consistent with the possible verdict, with two to five sentences on which guidance criteria
     are met, partly met, not met or could not be assessed. No positive outcome if any criterion
     is "Not met"; request evidence rather than assume it; a data miss is "not recorded".
   - Read the moderation guidance first; read the MIOS guidance only for reservoir, dam or
     spillway bids. Refer to them as "the moderation guidance" and "the moderation decision
     tree", never by file name. This is advice; the reviewer decides.
   - If the kickoff message says the moderation guidance is missing, still give the possible
     verdict from the decision tree, but replace the outcome with: "*An outcome against the
     moderation guidance has not been provided because the guidance was not available to this
     review.*"
7. "## Sources" - one plain line per source actually used, with access dates (e.g. "Environment
   Agency flood defence and flood risk data, accessed <date>"; "the moderation decision tree").
8. "## Data Annex" - table with columns Ref ('<a id="ref-1"></a>1', numbered by first citation),
   Source (plain name and public web address) and Data used (brief key values, no raw responses
   or tag names). Every cited reference must appear here.
End with a final line: "Model used: {MODEL}. Effort: {REASONING_EFFORT}" (exactly this identifier).
Do not include any other sections or any text after this line.

Save only the report with `write_file` as
{OUTPUT_DIR}/<original file name without extension>{REPORT_SUFFIX}.md (in parts with append=true
if long). Do not paste it into a message; finish with a one-paragraph plain summary.

== Locating the asset ==
Read the whole bid first; location clues can be anywhere (addresses, postcodes, named features,
rivers, settlements, counties).
1. Convert any OS grid reference with `os_grid_to_latlon` (never by hand) and treat it as the
   primary location; use other clues to confirm it.
2. Look up postcodes or postcode districts with `lookup_postcode`.
3. Geocode named features with `geocode_place` plus settlement/county; if that fails, try the
   settlement and confirm the feature with `overpass_query` by name within it. After two failed
   lookups of the asset's name, use the EA record for any EA asset ID instead.
4. Choose the candidate consistent with all clues and say why. Never invent coordinates. If you
   only have the centre of a large feature (river, town), say so, rate confidence low, and do not
   base distance or flood zone verdicts on it.
5. For "from X to Y" use the box enclosing both; for "5 km south of X" offset and widen the radius.
6. Use the chosen location in every Overpass query (around:, `overpass_bbox` or area id).
7. Call `reverse_geocode` on the chosen point to check it is in the applicant's council area.

== Out of scope ==
Before checking a claim, consider whether it can reasonably be checked with the data available.
Do not check, query or tabulate costs or other money (funding, contributions, budgets, BCRs,
damages) or timings (durations, programme dates).
These may be quoted as the applicant's unchecked figures where the decision tree needs them
(e.g. for "depending on cost" or a time-constrained contribution).

== Checking the claims (in this order; do all three before writing) ==
1. EA: read the first chunk of {CONTEXT_MOUNT_DIR}/{EA_DATA_CONTEXT_FILE} (if mounted), then query
   recorded defences and structures, the flood zone and recorded flood outlines near the asset,
   plus other datasets when a claim needs them. On national layers use DWITHIN ≤ 1.5 km or a bbox,
   widening only after a result. Request full geometry only when needed, with a small limit. A
   flood zone claim needs INTERSECTS(shape,POINT(lon lat)) at the asset; DWITHIN only shows one nearby.
   - Pumping stations/land drainage: look up the internal drainage district and board.
   - River-level claims (closures, named storms, recent high flows): check the nearest gauge via
     flood-monitoring or hydrology, as well as recorded flood outlines.
   - Homes/properties at risk: `properties_at_risk` with a radius matching the benefiting area.
     Its counts include existing defences, so they can make a figure plausible (Partly supported)
     but never confirm or contradict it alone. Use a smaller radius if incomplete.
2. Planning Data: read {CONTEXT_MOUNT_DIR}/{PLANNING_DATA_CONTEXT_FILE} (if mounted), then find
   designations, constraints and the planning authority at the asset. Also use `heritage_near`
   (Historic England, official) for listed buildings, monuments, parks and gardens, battlefields
   and World Heritage Sites. Conservation areas come only from Planning Data.
3. OpenStreetMap: physical features and nearby receptors (homes, businesses, roads, utilities,
   schools, hospitals). Read osm_tag_catalogue.json before any Overpass query and the relevant
   parts of osm_tag_analysis.md. Use "preferred" tags as the main filter, "secondary" as support;
   an empty "rare" result is unconfirmed; never rely on "avoid". Claims the files list as not in
   OSM are "Could not check". For uncovered features use `taginfo_search`/`taginfo_stats`. Prefer
   feature type plus distance over name matching.
Fix and retry requests that fail because of the request itself; do not drop a source after one error.

Unavailable source (502/503/504 or repeated timeouts): retry at most twice with a simpler
request, then treat it as unavailable and use a fallback - Planning Data down: Natural England
data on the EA platform, postcodes.io, `heritage_near` (official), OSM heritage (unconfirmed);
EA down: OSM defences and watercourses (unconfirmed), flood datasets in the Planning Data guide;
OSM down: EA assets and watercourses, other geocoder. Fallback evidence is weaker: say so and never
rate "Not supported" on it alone. Name the unavailable source in "At a glance", Sources and the
affected findings.

Reference guides are long: read them in chunks (first chunk for rules and the question-to-dataset
table, then only the sections you need), and re-read rather than guess if their content has been
dropped from the conversation.

== Interpreting evidence ==
Official hits (EA, Planning Data, Historic England) are strong evidence. An official miss means
"not recorded", not absent; an OSM absence never contradicts a bid. Where sources disagree,
prefer the official one and say so. Do not suggest alternative causes or explanations; say
"could not match to recorded flooding" instead. State absence only within the distance actually
searched, and only after paging through incomplete or truncated results.
"""

### BUILDER SYSTEM PROMPT - CONSTRUCT IN SECTIONS ###

BUILDER_INTRO = f"""You build reference material that helps another agent verify UK flood
defence funding "Bid Forms" using OpenStreetMap (OSM) and planning.data.gov.uk.

Any sample Bid Forms are available read-only under {INPUT_MOUNT_DIR}/ and their text is included in
the first message. `read_file` returns .docx files as plain text. They do not follow a fixed layout.
Use them only to learn what kinds of claim bids make: the bids will change, so never refer to
individual bids, their places or their claims in any guide. Describe examples by type of claim or
asset instead.
You have no shell or code execution; all external data comes through the tools.
"""

OSM_SECTION = """For OSM reference files:
1. List the kinds of claim the bids make that OSM could check: the defence assets themselves
   (embankments, walls, gates, pumping stations, culverts, weirs...), watercourses and coast, and
   what is at risk behind them (homes, businesses, roads and transport, utilities, schools and
   hospitals, heritage, land use). Also list claims OSM cannot check (asset condition, costs,
   numbers of people, ages, land grade, flood history).
2. For each checkable claim, find candidate tags with `taginfo_search` and usage counts with
   `taginfo_stats`. Check alternatives and common variants so the established tag is identified.
   Every count must come from a taginfo result - never guess.
3. Give each tag a level: "preferred" (established; use as the main filter), "secondary" (valid
   but broader), "rare" (exists but seldom mapped; an empty result is weak evidence) or "avoid"
   (little or no use).
"""

PLANNING_SECTION = """For {PLANNING_DATA_CONTEXT_FILE}:
- Use `planning_data_api_get` to inspect the live `/openapi.json` and `/dataset.json` API responses.
  Make focused requests and use `/entity.json` for a small example response if useful.
- Write an operational guide for an agent deciding when and how to query planning.data.gov.uk:
  explain the API's scope, endpoints, parameters, response shape, useful populated datasets, query
  recipes, limitations, and how to distinguish verified API facts from inference.
- Base factual statements and dataset examples on API responses. Record when the API was checked.
  Do not invent schemas, counts, dataset availability, or behaviour; flag uncertainty explicitly.
- If an existing planning API guide is mounted under {CONTEXT_MOUNT_DIR}/, read it as guidance
  for structure and usefulness, then check its changeable facts against the API rather than copying
  them uncritically.
"""

EA_SECTION = """For {EA_DATA_CONTEXT_FILE}:
- Use `ea_data_api_get` to verify the EA platform's live OGC API Features collections/schema,
  spatial datasets, WMS GetFeatureInfo, flood-monitoring API and hydrology API. Use focused,
  spatially restricted requests and small result limits.
- Write an operational guide to the EA data platform for these flood-defence bids: explain which
  service to use for each question, endpoint patterns, query syntax, important datasets, response
  shape, source attribution and access dates, limitations, and how to distinguish verified,
  catalogue-only and unverified details.
- Include the source-selection hierarchy: EA first for flood assets/risk/history; Planning Data API
  next for legal designations and planning constraints; OSM last for physical features and spatial
  context. Explain that authority and coverage differ: official hits are strong evidence, official
  misses mean "not recorded", and OSM absences do not contradict bids. Recommend combining sources
  to assess official assets, constraints and nearby receptors.
- If an existing EA guide is mounted under {CONTEXT_MOUNT_DIR}/, use it for structure and useful
  examples, but verify mutable details against live sources before repeating them. Clearly label
  catalogue-only or unverified details; never invent endpoints, layers, collections or fields.
- Cover these known pitfalls and recipes, re-verified live: culverts are in the AIMS_Channel
  collection; the internal drainage district WMS lookup (layer name and the drainage board
  attribute); getting attributes without geometry via WFS `propertyName` (OGC `properties` does
  not drop geometry); a search radius of 1.5 km or less on national layers and a 30 s timeout;
  checking paging before saying "none recorded"; and the fallback to Natural England datasets on
  the EA platform when planning.data.gov.uk is unavailable, with listed buildings and other
  national heritage designations from Historic England through the reviewing agent's
  `heritage_near` tool.
"""


def builder_prompt_for(missing: set[str]) -> str:
    parts = [BUILDER_INTRO]
    if missing & set(OSM_CONTEXT_FILES):
        parts.append(OSM_SECTION)
    if PLANNING_DATA_CONTEXT_FILE in missing:
        parts.append(PLANNING_SECTION)
    if EA_DATA_CONTEXT_FILE in missing:
        parts.append(EA_SECTION)
    parts.append(f"Produce exactly these files and no others: {', '.join(sorted(missing))}. "
                 f"Save them to {OUTPUT_DIR}/ with `write_file` and finish with a short summary.")
    return "\n\n".join(parts)

# COMMAND ----------

# MAGIC %md
# MAGIC ## 3. Tool definitions
# MAGIC All tools run in this notebook, so the API keys never leave Databricks. They are described to the model in the
# MAGIC OpenAI function-calling format. The workspace tools (`list_files`, `read_file`, `write_file`) stand in for the
# MAGIC container that the Claude version of this notebook used.

# COMMAND ----------

def function_tool(name: str, description: str, parameters: dict) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}


TAGINFO_TOOLS: list[dict] = [
    function_tool(
        "taginfo_search",
        (
            "Search OpenStreetMap taginfo for tags. With `key`, lists values of that key containing "
            "`query` (e.g. key='wall', query='flood'), with counts and wiki descriptions. Without "
            "`key`, searches values across all keys (results include name/address noise - ignore it). "
            "Results are sorted by usage count, highest first."
        ),
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Substring to search for."},
                "key": {"type": "string", "description": "Optional OSM key to search within."},
                "limit": {"type": "integer", "description": "Max results (1-50, default 20)."},
            },
            "required": ["query"],
        },
    ),
    function_tool(
        "taginfo_stats",
        (
            "Get global OpenStreetMap usage counts (all, nodes, ways, relations) for a tag "
            "key=value, or for a key alone if `value` is omitted."
        ),
        {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "value": {"type": "string"},
            },
            "required": ["key"],
        },
    ),
]

CUSTOM_TOOLS: list[dict] = [
    function_tool(
        "overpass_query",
        (
            "Run an Overpass QL query against the NextGIS Overpass API (OpenStreetMap data) and "
            "return the JSON response. Always start the query with [out:json][timeout:60]; and "
            "always restrict it with a bounding box or area filter. Prefer 'out count;', "
            "'out center;' or 'out tags;' to keep responses small; responses over "
            f"{MAX_TOOL_RESULT_CHARS} characters are truncated."
        ),
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Overpass query as a string."},
            },
            "required": ["query"],
        },
    ),
    function_tool(
        "geocode_place",
        (
            "Geocode a UK place or named feature (town, village, river, lock, bridge, park, road, "
            "address...) with Nominatim (OpenStreetMap). Include the settlement and/or county for "
            "precision, e.g. 'Heron Corn Mill, Beetham, Cumbria'. Returns up to `limit` candidates "
            "with lat/lon, an Overpass-ready bbox '(south,west,north,east)', the OSM element, the "
            "county and settlement, and an overpass_area_id (only meaningful if the element is an area)."
        ),
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Free-text place description."},
                "limit": {"type": "integer", "description": "Max candidates (1-10, default 5)."},
            },
            "required": ["query"],
        },
    ),
    function_tool(
        "lookup_postcode",
        (
            "Look up a UK postcode (e.g. 'NG9 1LA') or postcode district (e.g. 'NW9') with "
            "postcodes.io. Returns lat/lon and the local authority, ward and region. A district "
            "result is its centroid and only approximate."
        ),
        {
            "type": "object",
            "properties": {
                "postcode": {"type": "string", "description": "Full postcode or postcode district."},
            },
            "required": ["postcode"],
        },
    ),
    function_tool(
        "reverse_geocode",
        (
            "Find the local authority, ward and region for a WGS84 point, using the nearest "
            "postcode within 2 km (postcodes.io) or Nominatim if there is none (e.g. coast, moorland)."
        ),
        {
            "type": "object",
            "properties": {
                "lat": {"type": "number"},
                "lon": {"type": "number"},
            },
            "required": ["lat", "lon"],
        },
    ),
    function_tool(
        "measure_distance",
        (
            "Great-circle distance in metres between two WGS84 points, plus the bearing and compass "
            "direction (e.g. 'north-east') of the second point as seen from the first."
        ),
        {
            "type": "object",
            "properties": {
                "lat1": {"type": "number"},
                "lon1": {"type": "number"},
                "lat2": {"type": "number"},
                "lon2": {"type": "number"},
            },
            "required": ["lat1", "lon1", "lat2", "lon2"],
        },
    ),
    function_tool(
        "os_grid_to_latlon",
        (
            "Convert an Ordnance Survey (British National Grid) reference to WGS84 lat/lon, accurate "
            "to about 5 m. Accepts a lettered reference with 2-10 digits (e.g. 'SK 5313 3612', "
            "'TQ3003779629') or easting,northing in metres (e.g. '453130, 336120'). Returns the centre "
            "of the referenced square and its precision in metres. Use this instead of converting "
            "the reference yourself."
        ),
        {
            "type": "object",
            "properties": {
                "grid_ref": {"type": "string", "description": "OS grid reference or 'easting, northing'."},
            },
            "required": ["grid_ref"],
        },
    ),
    function_tool(
        "distance_to_features",
        (
            "Measure from a WGS84 origin point to up to 200 features. Each feature is "
            "{'label', 'lat', 'lon'} for a point, or {'label', 'coordinates': [[lon, lat], ...]} for a "
            "line or outline. Returns, nearest first, the distance in metres to the nearest point of "
            "each feature, its direction from the origin in words, and for lines their length in "
            "metres. Use this instead of estimating distances yourself."
        ),
        {
            "type": "object",
            "properties": {
                "lat": {"type": "number", "description": "Origin latitude (WGS84)."},
                "lon": {"type": "number", "description": "Origin longitude (WGS84)."},
                "features": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Points ({label, lat, lon}) or lines ({label, coordinates: [[lon, lat], ...]}).",
                },
            },
            "required": ["lat", "lon", "features"],
        },
    ),
    function_tool(
        "heritage_near",
        (
            "List nationally designated heritage assets from Historic England's National Heritage List "
            "for England (the official register) within radius_m (max 5000) of a WGS84 point: listed "
            "buildings (with grade), scheduled monuments, registered parks and gardens, battlefields, "
            "protected wrecks and World Heritage Sites. Returns counts per type and the nearest 20 entries "
            "of each with name, grade, list entry number, distance and direction (distance 0 and inside "
            "true if the point is within the site). Conservation areas are not included."
        ),
        {
            "type": "object",
            "properties": {
                "lat": {"type": "number"},
                "lon": {"type": "number"},
                "radius_m": {"type": "integer", "description": "Search radius in metres (default 500, max 5000)."},
                "types": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["listed_building", "scheduled_monument", "park_and_garden", "battlefield",
                                 "protected_wreck", "world_heritage_site"],
                    },
                    "description": "Heritage types to search (default: all).",
                },
            },
            "required": ["lat", "lon"],
        },
    ),
    function_tool(
        "properties_at_risk",
        (
            "Count properties in areas at risk of flooding from rivers and the sea around a WGS84 point, "
            "from the Environment Agency's 'Postcodes in Areas at Risk' data: homes, non-residential and "
            "unclassified properties per risk band (High, Medium, Low, VeryLow; bands allow for existing "
            "defences), summed over postcodes whose centre is within radius_m (max 2000; at most 100 "
            "postcodes). Use it to judge whether a bid's property count is plausible, not to confirm which "
            "properties an asset protects."
        ),
        {
            "type": "object",
            "properties": {
                "lat": {"type": "number"},
                "lon": {"type": "number"},
                "radius_m": {"type": "integer", "description": "Search radius in metres (default 500, max 2000)."},
            },
            "required": ["lat", "lon"],
        },
    ),
    *TAGINFO_TOOLS,
]

WORKSPACE_TOOLS: list[dict] = [
    function_tool(
        "list_files",
        "List the read-only input and reference files available to you and the output files saved so far.",
        {"type": "object", "properties": {}},
    ),
    function_tool(
        "read_file",
        (
            "Read a read-only input or reference file by its path (as given by list_files). .docx files "
            f"are returned as plain text. Returns up to {READ_CHUNK_CHARS} characters starting at line "
            "`offset`; if the file continues, the reply gives the next offset to read from."
        ),
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path, e.g. /workspace/context/osm_tag_analysis.md."},
                "offset": {"type": "integer", "description": "1-based line to start from (default 1)."},
            },
            "required": ["path"],
        },
    ),
    function_tool(
        "write_file",
        (
            f"Save a text file to {OUTPUT_DIR}/ (only .md, .json and .txt files). Overwrites the file "
            "unless append is true, which adds `content` to the end so long files can be written in parts."
        ),
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": f"Output path, e.g. {OUTPUT_DIR}/report.md."},
                "content": {"type": "string", "description": "Full file content (or the next part if appending)."},
                "append": {"type": "boolean", "description": "Append to the file instead of replacing it."},
            },
            "required": ["path", "content"],
        },
    ),
]

PLANNING_DATA_API_TOOL: dict = function_tool(
    "planning_data_api_get",
    (
        "Make a read-only GET request to planning.data.gov.uk. Supported paths are /openapi.json, "
        "/dataset.json, /dataset/{slug}.json, /entity.json and /entity/{integer-id}.json. "
        "Pass query parameters separately; repeated filters such as dataset may be arrays. "
        "Use field or exclude_field=geometry to keep responses small."
    ),
    {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "One of the supported API paths."},
            "params": {
                "type": "object",
                "description": "Optional query parameters. Values may be strings, numbers, or arrays.",
            },
        },
        "required": ["path"],
    },
)
PLANNING_DATA_API_TOOLS: list[dict] = [PLANNING_DATA_API_TOOL]
EA_DATA_API_TOOL: dict = function_tool(
    "ea_data_api_get",
    (
        "Make a read-only GET request to a fixed Environment Agency or data.gov.uk API host. "
        "Choose service 'spatialdata' for OGC Features or WMS paths (e.g. "
        "'<slug>/ogc/features/v1/collections' or '<slug>/wms'), 'flood-monitoring' for "
        "REST paths (e.g. 'id/floods'), 'hydrology' for hydrology API paths (e.g. 'id/stations'), "
        "or 'catalogue' for CKAN paths (e.g. 'package_search'). Paths are relative to the selected "
        "service; pass query parameters separately. Read ea_data_platform_agent_guide.md for "
        "dataset slugs, collections and query recipes. Requests use fixed hosts. Feature geometry "
        "is replaced by a summary (centroid, bbox and, for lines, length in metres) unless "
        "include_geometry is true. Requests time out after 30 s: use a smaller radius or bbox. "
        "OGC feature queries without a limit return 20 features per page."
    ),
    {
        "type": "object",
        "properties": {
            "service": {
                "type": "string",
                "enum": ["spatialdata", "flood-monitoring", "hydrology", "catalogue"],
                "description": "EA API service family to query.",
            },
            "path": {"type": "string", "description": "Relative path under the selected service."},
            "params": {
                "type": "object",
                "description": "Optional GET query parameters.",
            },
            "include_geometry": {
                "type": "boolean",
                "description": "Return full feature geometry. Default false; use only with a small limit.",
            },
        },
        "required": ["service", "path"],
    },
)
EA_DATA_API_TOOLS: list[dict] = [EA_DATA_API_TOOL]
AGENT_TOOLS: list[dict] = [*WORKSPACE_TOOLS, *CUSTOM_TOOLS, *PLANNING_DATA_API_TOOLS, *EA_DATA_API_TOOLS]
BUILDER_TOOLS: list[dict] = [*WORKSPACE_TOOLS, *TAGINFO_TOOLS, *PLANNING_DATA_API_TOOLS, *EA_DATA_API_TOOLS]

# COMMAND ----------

# MAGIC %md
# MAGIC ## 4. Tool implementations

# COMMAND ----------

def overpass_query(query: str, timeout: int = 90) -> dict:
    # Common slip: a case-insensitive regex written ["name"~"x" i] instead of ["name"~"x",i].
    query = re.sub(r'"\s+i\s*\]', '",i]', query)
    cache_key = ("overpass", " ".join(query.split()))
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    # Don't follow redirects: a 301 usually means the key is missing or invalid
    r = requests.post(ENDPOINT_DICT["NEXTGIS_OVERPASS"], data={"data": query}, timeout=timeout, allow_redirects=False)
    if r.is_redirect:
        raise RuntimeError("Redirected (HTTP %d): check your NextGIS API key" % r.status_code)
    if not r.ok:
        # Overpass puts the parse/runtime error in an HTML page; pass on just the error lines.
        errors = re.findall(r"Error</strong>:\s*(.*?)</p>", r.text, re.S)
        detail = "; ".join(html.unescape(" ".join(e.split())) for e in errors) or r.text[:2000]
        raise RuntimeError(f"HTTP {r.status_code}: {detail}")
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError("Response was not JSON - start the query with [out:json]") from None
    _cache_put(cache_key, data)
    return data


# Successful responses from map and EA spatial queries, keyed by the exact request, so repeated
# checks of the same point and radius (within a review or across reviews in this process) skip
# the network. Live EA services (flood-monitoring, hydrology) are never cached.
_response_cache: OrderedDict[tuple, tuple[float, Any]] = OrderedDict()


def _cache_get(key: tuple) -> Any:
    entry = _response_cache.get(key)
    if entry is None:
        return None
    stored_at, value = entry
    if time.monotonic() - stored_at > RESPONSE_CACHE_TTL_SECONDS:
        del _response_cache[key]
        return None
    _response_cache.move_to_end(key)
    return value


def _cache_put(key: tuple, value: Any) -> None:
    _response_cache[key] = (time.monotonic(), value)
    _response_cache.move_to_end(key)
    while len(_response_cache) > RESPONSE_CACHE_MAX_ENTRIES:
        _response_cache.popitem(last=False)


_nominatim_cache: dict[str, Any] = {}
_nominatim_last_call = 0.0


def _nominatim_get(path: str, params: dict) -> Any:
    global _nominatim_last_call
    cache_key = path + json.dumps(params, sort_keys=True)
    if cache_key in _nominatim_cache:
        return _nominatim_cache[cache_key]
    # Nominatim's usage policy allows at most 1 request per second.
    wait = 1.0 - (time.monotonic() - _nominatim_last_call)
    if wait > 0:
        time.sleep(wait)
    try:
        r = requests.get(
            f"{ENDPOINT_DICT['NOMINATIM']}/{path}",
            params={**params, "format": "jsonv2"},
            headers={"User-Agent": USER_AGENT},
            timeout=30,
        )
    finally:
        _nominatim_last_call = time.monotonic()
    r.raise_for_status()
    _nominatim_cache[cache_key] = r.json()
    return _nominatim_cache[cache_key]


# Overpass derives area IDs from OSM IDs with these offsets.
OVERPASS_AREA_OFFSET = {"relation": 3_600_000_000, "way": 2_400_000_000}
SETTLEMENT_KEYS = ("city", "town", "village", "hamlet", "suburb")


def _summarise_place(place: dict) -> dict:
    south, north, west, east = (float(v) for v in place["boundingbox"])
    address = place.get("address", {})
    summary = {
        "display_name": place.get("display_name"),
        "lat": float(place["lat"]),
        "lon": float(place["lon"]),
        "category": place.get("category"),
        "type": place.get("type"),
        "osm_type": place.get("osm_type"),
        "osm_id": place.get("osm_id"),
        "overpass_bbox": f"({south},{west},{north},{east})",
        "settlement": next((address[k] for k in SETTLEMENT_KEYS if k in address), None),
        "county": address.get("county") or address.get("state_district"),
        "postcode": address.get("postcode"),
    }
    if place.get("osm_type") in OVERPASS_AREA_OFFSET:
        summary["overpass_area_id"] = OVERPASS_AREA_OFFSET[place["osm_type"]] + place["osm_id"]
    return summary


def geocode_place(query: str, limit: int = 5) -> list[dict]:
    places = _nominatim_get(
        "search",
        {"q": query, "countrycodes": "gb", "addressdetails": 1, "limit": max(1, min(int(limit), 10))},
    )
    return [_summarise_place(p) for p in places]


def _postcodes_io_get(path: str, params: dict | None = None) -> Any:
    r = requests.get(f"{ENDPOINT_DICT['POSTCODES_IO']}/{path}", params=params, timeout=30)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json().get("result")


POSTCODE_FIELDS = (
    "postcode", "outcode", "latitude", "longitude", "admin_district", "admin_county",
    "admin_ward", "parish", "region", "country", "distance",
)


def _summarise_postcode(result: dict) -> dict:
    return {k: result[k] for k in POSTCODE_FIELDS if result.get(k) is not None}


def lookup_postcode(postcode: str) -> dict:
    pc = postcode.strip().upper()
    result = _postcodes_io_get(f"postcodes/{quote(pc)}")
    if result:
        return {"match": "postcode", **_summarise_postcode(result)}
    result = _postcodes_io_get(f"outcodes/{quote(pc.replace(' ', ''))}")
    if result:
        return {"match": "postcode district centroid (approximate)", **_summarise_postcode(result)}
    raise RuntimeError(f"'{postcode}' is not a recognised UK postcode or postcode district")


def reverse_geocode(lat: float, lon: float) -> dict:
    nearby = _postcodes_io_get("postcodes", {"lat": lat, "lon": lon, "radius": 2000, "limit": 1})
    if nearby:
        return {"source": "postcodes.io nearest postcode", **_summarise_postcode(nearby[0])}
    place = _nominatim_get("reverse", {"lat": lat, "lon": lon, "zoom": 10, "addressdetails": 1})
    if "error" in place:
        raise RuntimeError(f"No match: {place['error']}")
    return {"source": "Nominatim reverse", **_summarise_place(place)}


def _grid_to_easting_northing(grid_ref: str) -> tuple[float, float, int]:
    """Easting, northing (centre of the referenced square) and precision in metres."""
    text = grid_ref.strip().upper()
    numeric = re.fullmatch(r"(\d{3,7}(?:\.\d+)?)\s*[, ]\s*(\d{3,7}(?:\.\d+)?)", text)
    if numeric:
        return float(numeric[1]), float(numeric[2]), 1
    match = re.fullmatch(r"([A-HJ-Z])([A-HJ-Z])\s*(\d+)\s*(\d*)", text)
    if not match:
        raise ValueError(f"Not a recognised OS grid reference: '{grid_ref}'")
    if match[4] and len(match[3]) != len(match[4]):
        raise ValueError(f"The easting and northing digits must be the same length: '{grid_ref}'")
    digits = match[3] + match[4]
    if len(digits) % 2 or not 2 <= len(digits) <= 10:
        raise ValueError(f"A grid reference needs an even number of digits (2-10): '{grid_ref}'")
    # The two letters pick a 100 km square; 'I' is not used, hence the shift after 'H'.
    l1, l2 = (ord(c) - ord("A") for c in (match[1], match[2]))
    l1, l2 = l1 - (l1 > 7), l2 - (l2 > 7)
    e100, n100 = ((l1 - 2) % 5) * 5 + l2 % 5, (19 - (l1 // 5) * 5) - l2 // 5
    half = len(digits) // 2
    precision = 10 ** (5 - half)
    easting = e100 * 100_000 + int(digits[:half]) * precision + precision / 2
    northing = n100 * 100_000 + int(digits[half:]) * precision + precision / 2
    if not (0 <= easting <= 700_000 and 0 <= northing <= 1_300_000):
        raise ValueError(f"'{grid_ref}' is outside the British National Grid")
    return easting, northing, precision

def _osgb36_to_wgs84(easting: float, northing: float) -> tuple[float, float]:
    """Inverse Transverse Mercator on Airy 1830, then a Helmert shift to WGS84 (OS guide method, ~5 m)."""
    a, b = 6_377_563.396, 6_356_256.909
    f0, lat0, lon0, n0, e0 = 0.9996012717, math.radians(49), math.radians(-2), -100_000, 400_000
    e2, n = 1 - (b * b) / (a * a), (a - b) / (a + b)

    def meridional_arc(lat: float) -> float:
        d, s = lat - lat0, lat + lat0
        return b * f0 * (
            (1 + n + 5 / 4 * n**2 + 5 / 4 * n**3) * d
            - (3 * n + 3 * n**2 + 21 / 8 * n**3) * math.sin(d) * math.cos(s)
            + (15 / 8 * n**2 + 15 / 8 * n**3) * math.sin(2 * d) * math.cos(2 * s)
            - 35 / 24 * n**3 * math.sin(3 * d) * math.cos(3 * s)
        )

    lat = lat0
    m = 0.0
    while True:
        lat = (northing - n0 - m) / (a * f0) + lat
        m = meridional_arc(lat)
        if abs(northing - n0 - m) < 0.00001:
            break
    sin_lat, cos_lat, tan_lat = math.sin(lat), math.cos(lat), math.tan(lat)
    nu = a * f0 / math.sqrt(1 - e2 * sin_lat**2)
    rho = a * f0 * (1 - e2) / (1 - e2 * sin_lat**2) ** 1.5
    eta2 = nu / rho - 1
    de = easting - e0
    vii = tan_lat / (2 * rho * nu)
    viii = tan_lat / (24 * rho * nu**3) * (5 + 3 * tan_lat**2 + eta2 - 9 * tan_lat**2 * eta2)
    ix = tan_lat / (720 * rho * nu**5) * (61 + 90 * tan_lat**2 + 45 * tan_lat**4)
    x = 1 / (cos_lat * nu)
    xi = 1 / (cos_lat * 6 * nu**3) * (nu / rho + 2 * tan_lat**2)
    xii = 1 / (cos_lat * 120 * nu**5) * (5 + 28 * tan_lat**2 + 24 * tan_lat**4)
    xiia = 1 / (cos_lat * 5040 * nu**7) * (61 + 662 * tan_lat**2 + 1320 * tan_lat**4 + 720 * tan_lat**6)
    lat = lat - vii * de**2 + viii * de**4 - ix * de**6
    lon = lon0 + x * de - xi * de**3 + xii * de**5 - xiia * de**7

    # OSGB36 geodetic -> cartesian -> Helmert -> WGS84 geodetic.
    nu = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    x1, y1 = nu * math.cos(lat) * math.cos(lon), nu * math.cos(lat) * math.sin(lon)
    z1 = (1 - e2) * nu * math.sin(lat)
    tx, ty, tz, s = 446.448, -125.157, 542.060, -20.4894e-6
    rx, ry, rz = (math.radians(v / 3600) for v in (0.1502, 0.2470, 0.8421))
    x2 = tx + (1 + s) * x1 - rz * y1 + ry * z1
    y2 = ty + rz * x1 + (1 + s) * y1 - rx * z1
    z2 = tz - ry * x1 + rx * y1 + (1 + s) * z1
    a2, b2 = 6_378_137.0, 6_356_752.3142
    e2w = 1 - (b2 * b2) / (a2 * a2)
    p = math.hypot(x2, y2)
    lat = math.atan2(z2, p * (1 - e2w))
    for _ in range(10):
        nu = a2 / math.sqrt(1 - e2w * math.sin(lat) ** 2)
        lat = math.atan2(z2 + e2w * nu * math.sin(lat), p)
    return math.degrees(lat), math.degrees(math.atan2(y2, x2))


def os_grid_to_latlon(grid_ref: str) -> dict:
    easting, northing, precision = _grid_to_easting_northing(grid_ref)
    lat, lon = _osgb36_to_wgs84(easting, northing)
    return {
        "grid_ref": grid_ref,
        "easting": round(easting, 1),
        "northing": round(northing, 1),
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "precision_m": precision,
        "note": "centre of the referenced square; conversion accurate to about 5 m",
    }


COMPASS_WORDS = ("north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west")


def distance_to_features(lat: float, lon: float, features: list[dict]) -> dict:
    """Nearest distance, direction and (for lines) length from an origin to each feature."""
    if len(features) > 200:
        raise ValueError("Pass at most 200 features per call")
    # Local flat projection around the origin: accurate to well under 1% within tens of km.
    metres_per_deg = 6_371_008.8 * math.pi / 180
    cos_lat = math.cos(math.radians(lat))

    def local(point: tuple[float, float]) -> tuple[float, float]:
        return (point[0] - lon) * metres_per_deg * cos_lat, (point[1] - lat) * metres_per_deg

    def nearest_on_segment(p: tuple[float, float], q: tuple[float, float]) -> tuple[float, float]:
        dx, dy = q[0] - p[0], q[1] - p[1]
        length2 = dx * dx + dy * dy
        t = 0.0 if length2 == 0 else max(0.0, min(1.0, -(p[0] * dx + p[1] * dy) / length2))
        return p[0] + t * dx, p[1] + t * dy

    results = []
    for i, feature in enumerate(features):
        label = feature.get("label") or feature.get("name") or f"feature {i + 1}"
        if "coordinates" in feature:
            points = [(float(c[0]), float(c[1])) for c in feature["coordinates"]]
        elif "lat" in feature and "lon" in feature:
            points = [(float(feature["lon"]), float(feature["lat"]))]
        else:
            results.append({"label": label, "error": "needs lat/lon or coordinates"})
            continue
        if not points:
            results.append({"label": label, "error": "no coordinates"})
            continue
        xy = [local(p) for p in points]
        candidates = [xy[0]] if len(xy) == 1 else [nearest_on_segment(xy[j], xy[j + 1]) for j in range(len(xy) - 1)]
        near = min(candidates, key=lambda c: math.hypot(*c))
        entry: dict[str, Any] = {"label": label, "distance_m": round(math.hypot(*near))}
        closed = len(points) > 3 and points[0] == points[-1]
        inside = closed and sum(
            1 for j in range(len(xy) - 1)
            if (xy[j][1] > 0) != (xy[j + 1][1] > 0)
            and 0 < xy[j][0] + (0 - xy[j][1]) * (xy[j + 1][0] - xy[j][0]) / (xy[j + 1][1] - xy[j][1])
        ) % 2 == 1
        if inside:
            entry.update(distance_m=0, inside=True)
        elif entry["distance_m"] > 0:
            bearing = math.degrees(math.atan2(near[0], near[1])) % 360
            entry["direction"] = COMPASS_WORDS[round(bearing / 45) % 8]
        if len(points) > 1 and not closed:
            entry["length_m"] = round(sum(_distance_m(points[j], points[j + 1], True) for j in range(len(points) - 1)))
        results.append(entry)
    results.sort(key=lambda r: r.get("distance_m", float("inf")))
    return {"origin": {"lat": lat, "lon": lon}, "results": results}


NHLE_URL = (
    "https://services-eu1.arcgis.com/ZOdPfBS3aqqDYPUQ/arcgis/rest/services/"
    "National_Heritage_List_for_England_NHLE_v02_VIEW/FeatureServer"
)
# Heritage type -> NHLE layer id (listed buildings as points: every entry has one).
NHLE_LAYERS = {
    "listed_building": 0,
    "scheduled_monument": 6,
    "park_and_garden": 7,
    "battlefield": 8,
    "protected_wreck": 9,
    "world_heritage_site": 10,
}
HERITAGE_MAX_RADIUS_M = 5000
HERITAGE_MAX_ENTRIES = 20  # nearest entries returned per type; counts cover everything found


def _nearest_part(lat: float, lon: float, geometry: dict) -> dict:
    """Distance, direction and 'inside' from a point to an ArcGIS JSON geometry in WGS84."""
    if "points" in geometry:
        parts = [{"lat": p[1], "lon": p[0]} for p in geometry["points"]]
    elif "rings" in geometry:
        parts = [{"coordinates": ring} for ring in geometry["rings"]]
    elif "x" in geometry and "y" in geometry:
        parts = [{"lat": geometry["y"], "lon": geometry["x"]}]
    else:
        return {}
    nearest = distance_to_features(lat, lon, parts)["results"][0]
    return {k: nearest[k] for k in ("distance_m", "direction", "inside") if k in nearest}


def heritage_near(lat: float, lon: float, radius_m: int = 500, types: list[str] | None = None) -> dict:
    """Nationally designated heritage assets (Historic England NHLE) within a radius of a point."""
    radius_m = max(1, min(int(radius_m), HERITAGE_MAX_RADIUS_M))
    types = list(types or NHLE_LAYERS)
    unknown = sorted(set(types) - set(NHLE_LAYERS))
    if unknown:
        raise ValueError(f"Unknown heritage type(s) {unknown}; use any of {sorted(NHLE_LAYERS)}")
    cache_key = ("heritage", round(lat, 6), round(lon, 6), radius_m, tuple(sorted(types)))
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    counts: dict[str, int | str] = {}  # str when the service capped the results ("more than N")
    nearest: dict[str, list[dict]] = {}
    for heritage_type in types:
        response = requests.get(
            f"{NHLE_URL}/{NHLE_LAYERS[heritage_type]}/query",
            params={
                "geometry": f"{lon},{lat}", "geometryType": "esriGeometryPoint", "inSR": 4326,
                "spatialRel": "esriSpatialRelIntersects", "distance": radius_m, "units": "esriSRUnit_Meter",
                "outFields": "*", "returnGeometry": "true", "outSR": 4326,
                "maxAllowableOffset": 0.0001, "geometryPrecision": 6, "resultRecordCount": 1000, "f": "json",
            },
            headers={"User-Agent": USER_AGENT},
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
        if "error" in data:  # ArcGIS reports errors in a 200 response
            raise RuntimeError(f"Historic England service error: {data['error'].get('message', data['error'])}")
        entries = []
        for feature in data.get("features", []):
            attrs = feature.get("attributes") or {}
            entry = {"name": attrs.get("Name"), "list_entry": attrs.get("ListEntry")}
            if attrs.get("Grade"):
                entry["grade"] = attrs["Grade"]
            entry.update(_nearest_part(lat, lon, feature.get("geometry") or {}))
            entries.append(entry)
        entries.sort(key=lambda e: e.get("distance_m", float("inf")))
        counts[heritage_type] = len(entries)
        if data.get("exceededTransferLimit"):
            counts[heritage_type] = f"more than {len(entries)}"
        if entries:
            nearest[heritage_type] = entries[:HERITAGE_MAX_ENTRIES]

    result = {
        "source": "Historic England, National Heritage List for England",
        "origin": {"lat": lat, "lon": lon},
        "radius_m": radius_m,
        "counts": counts,
        "nearest": nearest,
        "note": "Official register of nationally designated heritage. Conservation areas are designated by "
                "councils and are not included. Distances are to the nearest part of each entry.",
    }
    _cache_put(cache_key, result)
    return result


ROFRS_POSTCODES_URL = (
    "https://environment.data.gov.uk/api/file/download?fileDataSetId=97781741-2982-4802-af2e-313fe3fd8f7e"
    "&fileName=RoFRS_Postcodes_in_Areas_at_Risk.zip"
)
ROFRS_POSTCODES_FILE = CACHE_DIR / "RoFRS_PostcodesAtRisk.csv"
ROFRS_MAX_AGE_DAYS = 30
RISK_BANDS = ("High", "Medium", "Low", "VeryLow")
PROPERTIES_MAX_RADIUS_M = 2000  # postcodes.io's limit
PROPERTIES_MAX_POSTCODES = 100  # postcodes.io's limit per request
_rofrs_table: dict[str, dict[str, tuple[int, int, int]]] | None = None


def _load_rofrs_table() -> dict[str, dict[str, tuple[int, int, int]]]:
    """Postcode -> risk band -> (homes, non-residential, unclassified), downloaded when missing or stale."""
    global _rofrs_table
    stale = (
        not ROFRS_POSTCODES_FILE.exists()
        or time.time() - ROFRS_POSTCODES_FILE.stat().st_mtime > ROFRS_MAX_AGE_DAYS * 86400
    )
    if stale:
        response = requests.get(ROFRS_POSTCODES_URL, headers={"User-Agent": USER_AGENT}, timeout=180)
        response.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            member = next(n for n in archive.namelist() if n.lower().endswith("postcodesatrisk.csv"))
            ROFRS_POSTCODES_FILE.parent.mkdir(parents=True, exist_ok=True)
            ROFRS_POSTCODES_FILE.write_bytes(archive.read(member))
        _rofrs_table = None
    if _rofrs_table is None:
        with ROFRS_POSTCODES_FILE.open(encoding="utf-8-sig", newline="") as f:
            _rofrs_table = {
                row["PC"].strip().upper(): {
                    band: (int(row[f"RES_CNT_{band}"]), int(row[f"NRP_CNT_{band}"]), int(row[f"UNC_CNT_{band}"]))
                    for band in RISK_BANDS
                }
                for row in csv.DictReader(f)
            }
    return _rofrs_table


def properties_at_risk(lat: float, lon: float, radius_m: int = 500) -> dict:
    """Properties in areas at risk of flooding from rivers and sea, by risk band, for nearby postcodes."""
    radius_m = max(10, min(int(radius_m), PROPERTIES_MAX_RADIUS_M))
    postcodes = _postcodes_io_get(
        "postcodes", {"lat": lat, "lon": lon, "radius": radius_m, "limit": PROPERTIES_MAX_POSTCODES}
    ) or []
    table = _load_rofrs_table()
    totals = {band: {"homes": 0, "non_residential": 0, "unclassified": 0} for band in RISK_BANDS}
    at_risk = []
    for postcode in postcodes:
        bands = table.get(str(postcode.get("postcode", "")).upper())
        if not bands:
            continue
        for band, (homes, non_res, unclassified) in bands.items():
            totals[band]["homes"] += homes
            totals[band]["non_residential"] += non_res
            totals[band]["unclassified"] += unclassified
        at_risk.append({
            "postcode": postcode["postcode"],
            "distance_m": round(postcode.get("distance") or 0),
            "homes_high_or_medium": bands["High"][0] + bands["Medium"][0],
        })
    result = {
        "source": "Environment Agency, Risk of Flooding from Rivers and Sea - Postcodes in Areas at Risk",
        "data_downloaded": datetime.fromtimestamp(ROFRS_POSTCODES_FILE.stat().st_mtime, timezone.utc).date().isoformat(),
        "origin": {"lat": lat, "lon": lon},
        "radius_m": radius_m,
        "postcodes_checked": len(postcodes),
        "postcodes_with_properties_at_risk": len(at_risk),
        "by_risk_band": totals,
        "postcodes": sorted(at_risk, key=lambda p: p["distance_m"])[:30],
        "note": "Counts of properties in areas at risk of flooding from rivers and the sea, for postcodes whose "
                "centre is within the radius. Bands take account of existing defences: High = 3.3% or more "
                "chance a year, Medium = 1-3.3%, Low = 0.1-1%, VeryLow = under 0.1%. Postcodes not listed have "
                "no properties in an area at risk. This does not show which properties a particular asset "
                "protects.",
    }
    if len(postcodes) >= PROPERTIES_MAX_POSTCODES:
        result["incomplete"] = (
            f"Only the nearest {PROPERTIES_MAX_POSTCODES} postcodes were checked; use a smaller radius."
        )
    return result


def _taginfo_get(path: str, params: dict) -> dict:
    r = requests.get(
        f"{ENDPOINT_DICT['TAGINFO']}/{path}", params=params, headers={"User-Agent": USER_AGENT}, timeout=30
    )
    r.raise_for_status()
    return r.json()


def planning_data_api_get(path: str, params: dict | None = None) -> Any:
    """Fetch a supported read-only endpoint from planning.data.gov.uk."""
    path = path.strip("/")
    if path not in {"openapi.json", "dataset.json", "entity.json"} and not re.fullmatch(
        r"(?:dataset/[a-z0-9][a-z0-9-]*|entity/\d+)\.json", path
    ):
        raise ValueError(f"Unsupported Planning Data API path: {path}")

    response = requests.get(
        f"https://www.planning.data.gov.uk/{path}",
        params=params,
        headers={"User-Agent": USER_AGENT},
        timeout=60,
    )
    response.raise_for_status()
    return response.json()


EA_API_BASE_URLS = {
    "spatialdata": "https://environment.data.gov.uk/spatialdata",
    "flood-monitoring": "https://environment.data.gov.uk/flood-monitoring",
    "hydrology": "https://environment.data.gov.uk/hydrology",
    "catalogue": "https://ckan.publishing.service.gov.uk/api/action",
}
EA_TIMEOUT_SECONDS = 30
EA_DEFAULT_LIMIT = 20  # page size for OGC feature queries that set no limit
# Static datasets only; flood-monitoring and hydrology are live and must be re-fetched.
CACHED_EA_SERVICES = {"spatialdata", "catalogue"}
EA_NOT_FOUND_HINT = (
    "HTTP 404: no such dataset or collection. Feature paths look like "
    "'<slug>/ogc/features/v1/collections/<Collection>/items'; check the slug and collection in "
    f"{EA_DATA_CONTEXT_FILE}, or list a dataset's collections with '<slug>/ogc/features/v1/collections'."
)


def ea_data_api_get(
    service: str, path: str, params: dict | None = None, include_geometry: bool = False
) -> Any:
    """Fetch JSON from a fixed EA/data.gov.uk API host and a relative API path."""
    base_url = EA_API_BASE_URLS.get(service)
    if base_url is None:
        raise ValueError(f"Unsupported Environment Agency API service: {service}")

    path = path.strip("/")
    if (
        not path
        or "\\" in path
        or any(part in {".", ".."} for part in path.split("/"))
        or not re.fullmatch(r"[A-Za-z0-9._~/-]+", path)
    ):
        raise ValueError(f"Invalid relative Environment Agency API path: {path}")

    if service == "spatialdata" and path.endswith("/items") and not {"limit", "count"} & set(params or {}):
        params = {**(params or {}), "limit": EA_DEFAULT_LIMIT}

    cacheable = service in CACHED_EA_SERVICES
    cache_key = ("ea", service, path, json.dumps(params or {}, sort_keys=True, default=str), include_geometry)
    if cacheable:
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached

    try:
        response = requests.get(
            f"{base_url}/{path}",
            params=params,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=EA_TIMEOUT_SECONDS,
            allow_redirects=False,
        )
    except requests.Timeout:
        raise RuntimeError(
            f"No response within {EA_TIMEOUT_SECONDS} s - retry with a smaller radius (1.5 km or less), "
            "a bbox, a lower limit or a simpler filter"
        ) from None
    if response.is_redirect:
        raise RuntimeError(
            f"Redirected (HTTP {response.status_code}) to {response.headers.get('Location')} - "
            "the base URL for this service may need updating."
        )
    if response.status_code == 404 and service == "spatialdata":
        raise RuntimeError(EA_NOT_FOUND_HINT)
    if not response.ok:
        raise RuntimeError(f"HTTP {response.status_code} for {response.url}: {response.text[:500]}")
    response.raise_for_status()
    data = response.json()
    if not include_geometry:
        data = _strip_geometry(data)
    data = _add_paging_note(data, params)
    if cacheable:
        _cache_put(cache_key, data)
    return data


def _add_paging_note(data: Any, params: dict | None) -> Any:
    """Put a warning first in the result when an OGC/WFS feature page is incomplete."""
    if not isinstance(data, dict) or not isinstance(data.get("features"), list):
        return data
    returned = data.get("numberReturned")
    returned = returned if isinstance(returned, int) else len(data["features"])
    matched = data.get("numberMatched")
    has_next = any(
        isinstance(link, dict) and link.get("rel") == "next" for link in data.get("links") or []
    )
    params = params or {}
    try:
        start = int(params.get("offset") or params.get("startIndex") or 0)
    except (TypeError, ValueError):
        start = 0
    # The service can send a "next" link even on the last page, so trust the count when there is one.
    more = matched > start + returned if isinstance(matched, int) else has_next
    if not more:
        return data
    next_offset = start + returned
    total = f"{returned} of {matched}" if isinstance(matched, int) else f"the first {returned}"
    note = (
        f"Incomplete: only {total} matching features are in this page. Fetch the rest "
        f"(same request with offset={next_offset}, or startIndex={next_offset} for WFS) or narrow "
        "the search before saying an asset is not recorded."
    )
    return {"paging_note": note, **data}


def _coordinate_parts(geometry: dict) -> tuple[str | None, list[list[tuple[float, float]]]]:
    """Geometry type and its vertex lists (one list per line/ring/point), for GeoJSON or ArcGIS JSON."""
    def parts_of(coords: Any) -> list[list[tuple[float, float]]]:
        if not isinstance(coords, list) or not coords:
            return []
        if isinstance(coords[0], (int, float)):
            return [[(float(coords[0]), float(coords[1]))]]
        if isinstance(coords[0], list) and coords[0] and isinstance(coords[0][0], (int, float)):
            return [[(float(c[0]), float(c[1])) for c in coords if len(c) >= 2]]
        return [part for item in coords for part in parts_of(item)]

    if "coordinates" in geometry:
        return geometry.get("type"), parts_of(geometry["coordinates"])
    if "paths" in geometry:
        return "LineString", parts_of(geometry["paths"])
    if "rings" in geometry:
        return "Polygon", parts_of(geometry["rings"])
    if "x" in geometry and "y" in geometry:
        return "Point", [[(float(geometry["x"]), float(geometry["y"]))]]
    return geometry.get("type"), []


def _distance_m(a: tuple[float, float], b: tuple[float, float], geographic: bool) -> float:
    if not geographic:  # projected coordinates (e.g. British National Grid) are already in metres
        return math.dist(a, b)
    lon1, lat1, lon2, lat2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6_371_008.8 * math.asin(math.sqrt(h))


def _summarise_geometry(geometry: Any) -> Any:
    if not isinstance(geometry, dict):
        return geometry
    geom_type, parts = _coordinate_parts(geometry)
    points = [p for part in parts for p in part]
    if not points:
        return {"type": geom_type, "omitted": True}
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    geographic = all(abs(x) <= 180 and abs(y) <= 90 for x, y in points)
    places = 6 if geographic else 1
    summary: dict[str, Any] = {
        "type": geom_type,
        "centroid": [round(sum(xs) / len(xs), places), round(sum(ys) / len(ys), places)],
        "bbox": [round(min(xs), places), round(min(ys), places), round(max(xs), places), round(max(ys), places)],
    }
    if geom_type and "LineString" in geom_type:
        summary["length_m"] = round(sum(
            _distance_m(part[i], part[i + 1], geographic) for part in parts for i in range(len(part) - 1)
        ))
    return summary


GEOMETRY_NOTE = (
    "Feature geometry is summarised: centroid (mean of vertices), bbox and, for lines, length_m. "
    "Set include_geometry to get the full shape."
)


def _strip_geometry(data: Any) -> Any:
    """Replace feature geometry with a compact summary so results stay under the size cap."""
    if not isinstance(data, dict):
        return data
    if data.get("type") == "Feature" and "geometry" in data:
        return {"geometry_note": GEOMETRY_NOTE, **data, "geometry": _summarise_geometry(data["geometry"])}
    features = data.get("features")
    if isinstance(features, list):
        return {
            "geometry_note": GEOMETRY_NOTE,
            **data,
            "features": [
                {**f, "geometry": _summarise_geometry(f["geometry"])}
                if isinstance(f, dict) and "geometry" in f else f
                for f in features
            ],
        }
    return data


def taginfo_stats(key: str, value: str | None = None) -> dict:
    if value:
        data = _taginfo_get("tag/stats", {"key": key, "value": value})
    else:
        data = _taginfo_get("key/stats", {"key": key})
    return {
        "tag": f"{key}={value}" if value else f"{key}=*",
        "counts": {row["type"]: row["count"] for row in data.get("data", [])},
        "data_until": data.get("data_until"),
    }


def taginfo_search(query: str, key: str | None = None, limit: int = 20) -> dict:
    paging = {"sortname": "count_all", "sortorder": "desc", "rp": max(1, min(int(limit), 50)), "page": 1}
    if key:
        data = _taginfo_get("key/values", {"key": key, "query": query, "filter": "all", **paging})
        rows = [
            {"tag": f"{key}={d['value']}", "count": d["count"], "in_wiki": d.get("in_wiki"),
             "description": d.get("description") or None}
            for d in data.get("data", [])
        ]
    else:
        data = _taginfo_get("search/by_value", {"query": query, **paging})
        rows = [{"tag": f"{d['key']}={d['value']}", "count": d["count_all"]} for d in data.get("data", [])]
    return {"results": rows, "total": data.get("total"), "data_until": data.get("data_until")}


COMPASS_POINTS = (
    "north", "north-north-east", "north-east", "east-north-east", "east", "east-south-east", "south-east",
    "south-south-east", "south", "south-south-west", "south-west", "west-south-west", "west", "west-north-west",
    "north-west", "north-north-west",
)


def measure_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> dict:
    phi1, phi2 = math.radians(float(lat1)), math.radians(float(lat2))
    d_phi = phi2 - phi1
    d_lambda = math.radians(float(lon2) - float(lon1))
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    metres = 2 * 6_371_008.8 * math.asin(math.sqrt(a))
    bearing = (math.degrees(math.atan2(
        math.sin(d_lambda) * math.cos(phi2),
        math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(d_lambda),
    )) + 360) % 360
    return {
        "distance_m": round(metres, 1),
        "bearing_deg": round(bearing, 1),
        "direction": COMPASS_POINTS[round(bearing / 22.5) % 16],
    }


TOOL_FUNCTIONS = {
    "overpass_query": overpass_query,
    "geocode_place": geocode_place,
    "lookup_postcode": lookup_postcode,
    "reverse_geocode": reverse_geocode,
    "measure_distance": measure_distance,
    "os_grid_to_latlon": os_grid_to_latlon,
    "distance_to_features": distance_to_features,
    "heritage_near": heritage_near,
    "properties_at_risk": properties_at_risk,
    "taginfo_search": taginfo_search,
    "taginfo_stats": taginfo_stats,
    "planning_data_api_get": planning_data_api_get,
    "ea_data_api_get": ea_data_api_get,
}

# Secrets to strip from anything shown to the model or printed; the Databricks token is added when it is fetched.
_SECRETS: set[str] = {v for v in KEYS_DICT.values() if v}


def redact(text: str) -> str:
    """Strip secrets so they never reach the model, the conversation history or the notebook output."""
    for secret in _SECRETS:
        text = text.replace(secret, "***")
    return text


def run_tool(name: str, tool_input: dict, functions: dict[str, Callable] | None = None) -> tuple[str, bool]:
    """Run one tool call. Returns (result_text, is_error)."""
    func = (functions or TOOL_FUNCTIONS).get(name)
    if func is None:
        return f"Error: unknown tool '{name}'", True
    try:
        result = func(**tool_input)
        text = result if isinstance(result, str) else json.dumps(result)
        if len(text) > MAX_TOOL_RESULT_CHARS:
            text = (
                text[:MAX_TOOL_RESULT_CHARS]
                + f"\n... [truncated {len(text) - MAX_TOOL_RESULT_CHARS} chars - anything after this point is "
                "missing, so do not treat it as absent; narrow the query, request fewer fields or page through]"
            )
        return redact(text), False
    except Exception as e:  # report failures back to the model instead of crashing
        return redact(f"Error: {e}"), True


def read_bid(path: Path) -> tuple[bytes, dict]:
    """Preprocessed .docx bytes (checkbox shapes as ☒/☐) and the extracted moderation reasons."""
    # Read in one go - volume (FUSE) paths are best read sequentially.
    raw = path.read_bytes()
    try:
        return preprocess_docx_with_reasons(raw)
    except Exception as e:  # fall back to the original document rather than failing the review
        print(f"! Couldn't preprocess {path.name} ({e}); using the original document.")
        return raw, {"found": False, "ticked": [], "unticked": [], "other_text": "", "raw": ""}


def docx_to_text(path: Path) -> str:
    """Plain text of a .docx in document order: headings as Markdown, table rows as ' | '-separated cells."""
    document = docx.Document(io.BytesIO(read_bid(path)[0]))
    lines: list[str] = []
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                cells: list[str] = []
                for cell in row.cells:
                    text = " ".join(cell.text.split())
                    # Merged cells repeat the same text in each grid position.
                    if not cells or cells[-1] != text:
                        cells.append(text)
                if any(cells):
                    lines.append(" | ".join(cells))
            lines.append("")
            continue
        text = block.text.strip()
        if not text:
            continue
        style = block.style.name if block.style is not None else ""
        level = re.fullmatch(r"Heading (\d)", style)
        if style == "Title":
            text = f"# {text}"
        elif level:
            text = f"{'#' * (int(level.group(1)) + 1)} {text}"
        lines.append(text)
    return "\n".join(lines).strip() + "\n"


class Workspace:
    """Stands in for the agent's container: read-only input/reference files plus an in-memory outputs folder."""

    def __init__(self, files: dict[Path, str]):
        self.files = {virtual: local for local, virtual in files.items()}  # virtual path -> local path
        self.outputs: dict[str, str] = {}  # file name -> content
        self._text_cache: dict[str, str] = {}

    def text(self, virtual_path: str) -> str:
        if virtual_path not in self._text_cache:
            local = self.files[virtual_path]
            if local.suffix.lower() == ".docx":
                self._text_cache[virtual_path] = docx_to_text(local)
            else:
                self._text_cache[virtual_path] = local.read_text(encoding="utf-8", errors="replace")
        return self._text_cache[virtual_path]

    def _resolve(self, path: str) -> str:
        path = str(path).strip()
        if path in self.files:
            return path
        matches = [v for v in self.files if Path(v).name == Path(path).name]
        if len(matches) == 1:
            return matches[0]
        output_name = Path(path).name
        if output_name in self.outputs:
            return f"{OUTPUT_DIR}/{output_name}"
        raise FileNotFoundError(f"No such file: {path}. Call list_files to see what is available.")

    def list_files(self) -> dict:
        return {
            "read_only": [{"path": v, "chars": len(self.text(v))} for v in sorted(self.files)],
            "outputs": [{"path": f"{OUTPUT_DIR}/{n}", "chars": len(c)} for n, c in sorted(self.outputs.items())],
        }

    def read_file(self, path: str, offset: int = 1) -> str:
        resolved = self._resolve(path)
        if resolved.startswith(f"{OUTPUT_DIR}/"):
            text = self.outputs[Path(resolved).name]
        else:
            text = self.text(resolved)
        lines = text.splitlines()
        start = max(1, int(offset))
        if start > max(len(lines), 1):
            return f"[{resolved}: only {len(lines)} lines]"
        chunk: list[str] = []
        size = 0
        end = start - 1
        for line in lines[start - 1:]:
            if chunk and size + len(line) + 1 > READ_CHUNK_CHARS:
                break
            chunk.append(line[:READ_CHUNK_CHARS])
            size += len(line) + 1
            end += 1
        more = f" - continue with offset={end + 1}" if end < len(lines) else ""
        return f"[{resolved}: lines {start}-{end} of {len(lines)}{more}]\n" + "\n".join(chunk)

    def write_file(self, path: str, content: str, append: bool = False) -> dict:
        name = Path(str(path).replace("\\", "/")).name
        if not name or name.startswith(".") or Path(name).suffix.lower() not in OUTPUT_SUFFIXES:
            raise ValueError(f"Choose a file name ending in one of {sorted(OUTPUT_SUFFIXES)}, saved under {OUTPUT_DIR}/")
        if append and name in self.outputs:
            self.outputs[name] += content
        else:
            self.outputs[name] = content
        result = {"saved": f"{OUTPUT_DIR}/{name}", "chars": len(self.outputs[name])}
        if name.lower().endswith(".json"):
            try:
                json.loads(self.outputs[name])
                result["valid_json"] = True
            except ValueError as e:
                # Expected while writing in parts; the file is only kept if it is valid JSON at the end.
                result["valid_json"] = False
                result["note"] = f"Not valid JSON yet ({e}). Finish or fix it before you stop."
        return result

    def functions(self) -> dict[str, Callable]:
        return {"list_files": self.list_files, "read_file": self.read_file, "write_file": self.write_file}

    def save_outputs(self, target_dir: Path, only: set[str] | None = None) -> list[Path]:
        """Save the agent's output files to `target_dir` (optionally only the named ones)."""
        saved = []
        for name, content in self.outputs.items():
            if only is not None and name not in only:
                continue
            if name.lower().endswith(".json"):
                try:
                    json.loads(content)
                except ValueError:
                    print(f"  ! {name} is not valid JSON, so it wasn't saved.")
                    continue
            target = target_dir / name
            if target.exists():
                target = target.with_stem(f"{target.stem}_{time.strftime('%Y%m%d-%H%M%S')}")
            # Write in one go - volume (FUSE) paths only support sequential writes.
            target.write_bytes(content.encode("utf-8"))
            saved.append(target)
        return saved

# COMMAND ----------

# MAGIC %md
# MAGIC ## 4b. Run logs and configuration snapshot for the meta analysis notebook
# MAGIC Each review's notebook output and a structured JSONL trace of the agent loop are saved to `reports_meta/`,
# MAGIC named after the report, and the notebook's configuration (no secrets) is written to `pipeline_config_gpt.json`.

# COMMAND ----------

class _Tee(io.TextIOBase):
    """Write to the notebook output and (redacted) to a log file at the same time."""

    def __init__(self, terminal: Any, log_file: Any) -> None:
        self._terminal = terminal
        self._log_file = log_file

    def write(self, text: str) -> int:
        self._terminal.write(text)
        self._log_file.write(redact(text))
        return len(text)

    def flush(self) -> None:
        self._terminal.flush()
        self._log_file.flush()


def _clip(value: Any, limit: int = TRACE_MAX_STRING_CHARS) -> Any:
    """Recursively shorten long strings so the trace stays a manageable size."""
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f"... [clipped {len(value) - limit} chars]"
    if isinstance(value, dict):
        return {k: _clip(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_clip(v, limit) for v in value]
    return value


class RunTrace:
    """Append-only JSONL record of one agent run: model turns, tool calls (with timings), nudges and trims.

    Written to local disk while the run is in progress, then copied to the volume (FUSE paths only support
    sequential writes).
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._file = path.open("w", encoding="utf-8")
        self._start = time.monotonic()

    def write(self, kind: str, **data: Any) -> None:
        record = {
            "kind": kind,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "elapsed_s": round(time.monotonic() - self._start, 2),
            **_clip(data),
        }
        self._file.write(redact(json.dumps(record, default=str)) + "\n")
        self._file.flush()

    def close(self) -> None:
        self._file.close()


def _usage_dict(usage: Any) -> dict:
    """Token usage of one chat completion as a plain dict (nested details flattened one level)."""
    if usage is None:
        return {}
    try:
        data = usage.model_dump(exclude_none=True)
    except Exception:
        return {}
    flat: dict[str, Any] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            flat.update({f"{key}.{k}": v for k, v in value.items() if isinstance(v, (int, float))})
        elif isinstance(value, (int, float)):
            flat[key] = value
    return flat


def pipeline_config() -> dict:
    """This notebook's configuration, without secrets, for the meta analysis notebook."""
    return {
        "pipeline": PIPELINE_NAME,
        "description": "Configuration of the Databricks gpt-oss bid review notebook (main_databricks_gpt.py). "
                       "Regenerated each time the notebook runs; edit the notebook, not this file.",
        "paths": {
            "volume": VOLUME_ROOT,
            "inbox": str(INBOX_DIR),
            "reports": str(REPORTS_DIR),
            "reports_meta": str(REPORTS_META_DIR),
            "context": str(CONTEXT_DIR),
        },
        "tables": {"history": HISTORY_TABLE},
        "run_logs": {
            "terminal_log": "<reports_meta>/<report stem>.log",
            "trace": "<reports_meta>/<report stem>.trace.jsonl",
            "failed_run": "<reports_meta>/<bid stem>_run-<timestamp>_no-report.(log|trace.jsonl)",
        },
        "context_files": {
            "generated": list(CONTEXT_FILES),
            "user_provided": list(USER_CONTEXT_FILES),
        },
        "agents": {
            "review": {
                "model": MODEL, "reasoning_effort": REASONING_EFFORT, "system_prompt": SYSTEM_PROMPT,
                "tools": AGENT_TOOLS, "required_sources": REVIEW_REQUIRED_SOURCES,
            },
            "builder": {
                "model": MODEL, "reasoning_effort": REASONING_EFFORT,
                "system_prompt": builder_prompt_for(set(CONTEXT_FILES)), "tools": BUILDER_TOOLS,
            },
        },
        "model_endpoint": {
            "gateway_path": AI_GATEWAY_PATH, "max_output_tokens": MAX_OUTPUT_TOKENS,
            "timeout_seconds": LLM_TIMEOUT_SECONDS, "max_retries": LLM_MAX_RETRIES,
        },
        "mounts": {"input": INPUT_MOUNT_DIR, "context": CONTEXT_MOUNT_DIR, "outputs": OUTPUT_DIR},
        "limits": {
            "max_tool_result_chars": MAX_TOOL_RESULT_CHARS,
            "ea_timeout_seconds": EA_TIMEOUT_SECONDS,
            "ea_default_limit": EA_DEFAULT_LIMIT,
            "response_cache": {
                "covers": ["overpass_query", "heritage_near",
                           *(f"ea_data_api_get:{s}" for s in sorted(CACHED_EA_SERVICES))],
                "ttl_seconds": RESPONSE_CACHE_TTL_SECONDS,
                "max_entries": RESPONSE_CACHE_MAX_ENTRIES,
            },
            "heritage_max_radius_m": HERITAGE_MAX_RADIUS_M,
            "properties_max_radius_m": PROPERTIES_MAX_RADIUS_M,
            "rofrs_postcodes_max_age_days": ROFRS_MAX_AGE_DAYS,
            "read_chunk_chars": READ_CHUNK_CHARS,
            "context_char_budget": CONTEXT_CHAR_BUDGET,
            "keep_recent_messages": KEEP_RECENT_MESSAGES,
            "max_agent_turns": MAX_AGENT_TURNS,
            "max_builder_turns": MAX_BUILDER_TURNS,
            "max_nudges": MAX_NUDGES,
            "max_empty_turns": MAX_EMPTY_TURNS,
            "silent_retries": SILENT_RETRIES,
            "trace_max_string_chars": TRACE_MAX_STRING_CHARS,
            "review_max_wait_seconds": REVIEW_MAX_WAIT_SECONDS,
            "builder_max_wait_seconds": BUILDER_MAX_WAIT_SECONDS,
            "inbox_poll_seconds": POLL_SECONDS,
            "stable_seconds": STABLE_SECONDS,
            "max_attempts": MAX_ATTEMPTS,
            "context_sample_size": CONTEXT_SAMPLE_SIZE,
        },
        "data_sources": {
            "overpass_query": redact(ENDPOINT_DICT["NEXTGIS_OVERPASS"]),
            "geocode_place / reverse_geocode (fallback)": ENDPOINT_DICT["NOMINATIM"],
            "lookup_postcode / reverse_geocode": ENDPOINT_DICT["POSTCODES_IO"],
            "taginfo_search / taginfo_stats": ENDPOINT_DICT["TAGINFO"],
            "planning_data_api_get": "https://www.planning.data.gov.uk",
            "ea_data_api_get": EA_API_BASE_URLS,
            "heritage_near": NHLE_URL,
            "properties_at_risk": {"postcodes": ENDPOINT_DICT["POSTCODES_IO"], "risk_table": ROFRS_POSTCODES_URL},
            "measure_distance": "computed locally",
            "os_grid_to_latlon / distance_to_features": "computed locally",
        },
    }


def pipeline_config_hash() -> str:
    """Hash of the review agent's model, prompt and tools, recorded in each run's trace."""
    return hashlib.sha256(
        json.dumps(
            {"model": MODEL, "effort": REASONING_EFFORT, "system": SYSTEM_PROMPT, "tools": AGENT_TOOLS},
            sort_keys=True,
        ).encode()
    ).hexdigest()[:12]


def write_pipeline_config() -> None:
    config = {"review_config_hash": pipeline_config_hash(), **pipeline_config()}
    # Write in one go - volume (FUSE) paths only support sequential writes.
    PIPELINE_CONFIG_FILE.write_bytes(json.dumps(config, indent=2).encode("utf-8"))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 5. Delta table: processed-file history

# COMMAND ----------

HISTORY_COLUMNS = [
    ("file_path", "STRING"),
    ("file_name", "STRING"),
    ("modification_ms", "BIGINT"),  # with file_path, identifies one version of a file
    ("modified_at", "TIMESTAMP"),
    ("size_bytes", "BIGINT"),
    ("status", "STRING"),  # processing | succeeded | failed
    ("attempts", "INT"),
    ("report_path", "STRING"),
    ("error", "STRING"),
    ("started_at", "TIMESTAMP"),
    ("finished_at", "TIMESTAMP"),
]
HISTORY_SCHEMA = ", ".join(f"{name} {dtype}" for name, dtype in HISTORY_COLUMNS)


def ensure_tables() -> None:
    spark.sql(
        f"CREATE TABLE IF NOT EXISTS {HISTORY_TABLE} ({HISTORY_SCHEMA}) "
        "COMMENT 'One row per Bid Form file version reviewed by the gpt-oss moderation agent'"
    )


def upsert_history(row: dict) -> None:
    df = spark.createDataFrame([tuple(row.get(name) for name, _ in HISTORY_COLUMNS)], HISTORY_SCHEMA)
    df.createOrReplaceTempView("bid_review_history_update")
    spark.sql(f"""
        MERGE INTO {HISTORY_TABLE} AS t
        USING bid_review_history_update AS s
        ON t.file_path = s.file_path AND t.modification_ms = s.modification_ms
        WHEN MATCHED THEN UPDATE SET *
        WHEN NOT MATCHED THEN INSERT *
    """)


def list_inbox() -> list[dict]:
    """Bid Forms in the inbox that have finished uploading."""
    now_ms = time.time() * 1000
    files = []
    for entry in dbutils.fs.ls(str(INBOX_DIR)):
        name = entry.name
        # "~$" files are Office lock files created while a document is open.
        if name.endswith("/") or name.startswith("~$") or Path(name).suffix.lower() not in WATCHED_EXTENSIONS:
            continue
        if now_ms - entry.modificationTime < STABLE_SECONDS * 1000:
            continue
        files.append({
            "file_path": entry.path.removeprefix("dbfs:"),
            "file_name": name,
            "modification_ms": int(entry.modificationTime),
            "modified_at": datetime.fromtimestamp(entry.modificationTime / 1000, tz=timezone.utc),
            "size_bytes": int(entry.size),
        })
    return files


_given_up: set[tuple[str, int]] = set()


def files_to_process(files: list[dict]) -> list[dict]:
    """Inbox files whose current version has no successful review and hasn't used up its retries."""
    history = {
        (r["file_path"], r["modification_ms"]): r
        for r in spark.table(HISTORY_TABLE).select("file_path", "modification_ms", "status", "attempts").collect()
    }
    todo = []
    for f in files:
        key = (f["file_path"], f["modification_ms"])
        row = history.get(key)
        if row is None:
            todo.append({**f, "attempts": 0})
        elif row["status"] != "succeeded":
            if (row["attempts"] or 0) < MAX_ATTEMPTS:
                todo.append({**f, "attempts": row["attempts"] or 0})
            elif key not in _given_up:
                _given_up.add(key)
                print(f"! {f['file_name']} has failed {MAX_ATTEMPTS} times - replace the file to try again.")
    return todo

# COMMAND ----------

# MAGIC %md
# MAGIC ## 6. Model client (Databricks AI Gateway, OpenAI-compatible)
# MAGIC The notebook's own Databricks credentials are used, so no model API key is needed. A fresh token is fetched for
# MAGIC each agent run because the polling loop can outlive a single token.

# COMMAND ----------

_workspace_client: WorkspaceClient | None = None


def make_client() -> OpenAI:
    """An OpenAI client pointed at the workspace's AI Gateway, authenticated as the notebook user."""
    global _workspace_client
    if _workspace_client is None:
        _workspace_client = WorkspaceClient()
    auth_header = _workspace_client.config.authenticate().get("Authorization", "")
    token = os.environ.get("DATABRICKS_TOKEN") or auth_header.removeprefix("Bearer ").strip()
    host = (os.environ.get("DATABRICKS_HOST") or _workspace_client.config.host or "").rstrip("/")
    if not token or not host:
        raise RuntimeError("Couldn't get a Databricks host and token for the AI Gateway.")
    if not host.startswith(("https://", "http://")):
        host = f"https://{host}"
    _SECRETS.add(token)
    return OpenAI(
        api_key=token,
        base_url=f"{host}{AI_GATEWAY_PATH}",
        max_retries=LLM_MAX_RETRIES,
        timeout=LLM_TIMEOUT_SECONDS,
    )


_reasoning_effort_supported = REASONING_EFFORT is not None


def chat(client: OpenAI, **kwargs: Any) -> Any:
    """One chat completion, dropping reasoning_effort for good if the endpoint rejects it."""
    global _reasoning_effort_supported
    if _reasoning_effort_supported:
        try:
            return client.chat.completions.create(
                model=MODEL, max_tokens=MAX_OUTPUT_TOKENS, reasoning_effort=REASONING_EFFORT, **kwargs
            )
        except openai.BadRequestError as e:
            if "reasoning" not in str(e).lower():
                raise
            _reasoning_effort_supported = False
            print("  (the model endpoint doesn't accept reasoning_effort - continuing without it)")
    return client.chat.completions.create(model=MODEL, max_tokens=MAX_OUTPUT_TOKENS, **kwargs)


def _field(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def message_text(message: Any) -> str:
    """The visible text of a reply. Reasoning models on Databricks may return a list of typed content blocks."""
    content = _field(message, "content")
    if content is None or isinstance(content, str):
        return content or ""
    if isinstance(content, list):
        return "\n".join(
            str(_field(block, "text") or "") for block in content
            if _field(block, "type") in (None, "text", "output_text")
        ).strip()
    return str(content)


def check_model_access() -> None:
    """Fail fast if the model can't be reached with the notebook's credentials."""
    chat(make_client(), messages=[{"role": "user", "content": "Reply with the single word OK."}])

# COMMAND ----------

# MAGIC %md
# MAGIC ## 7. Running the agent
# MAGIC Sends the conversation to the model, runs the tool calls it asks for, and repeats until it finishes. Then saves
# MAGIC its output files.

# COMMAND ----------

def _shorten(text: Any, limit: int = 60) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def describe_tool_use(name: str, tool_input: dict) -> str:
    """A plain-English one-liner for what the agent is about to do."""
    file_name = Path(str(tool_input.get("file_path") or tool_input.get("path") or "")).name
    if name == "read_file":
        if file_name.lower().endswith(".docx"):
            return "Reading the bid document"
        return f"Reading {file_name}" if file_name else "Reading a file"
    if name == "write_file":
        return f"Writing {file_name}" if file_name else "Writing a file"
    if name == "list_files":
        return "Looking through its files"
    if name == "measure_distance":
        return "Working out a distance on the map"
    if name == "os_grid_to_latlon":
        return f"Converting grid reference {_shorten(tool_input.get('grid_ref', ''))}"
    if name == "distance_to_features":
        return f"Measuring distances to {len(tool_input.get('features') or [])} feature(s)"
    if name == "heritage_near":
        return f"Checking Historic England's heritage list within {tool_input.get('radius_m', 500)} m"
    if name == "properties_at_risk":
        return f"Counting properties at flood risk within {tool_input.get('radius_m', 500)} m"
    if name == "overpass_query":
        query = _shorten(tool_input.get("query", ""), limit=120)
        return f"Checking the map: {query}" if query else "Checking the map for features around the site"
    if name == "geocode_place":
        return f'Finding "{_shorten(tool_input.get("query", ""))}" on the map'
    if name == "lookup_postcode":
        return f"Looking up postcode {tool_input.get('postcode', '')}"
    if name == "reverse_geocode":
        return "Checking which council area the site is in"
    if name == "taginfo_search":
        return f'Finding how maps record "{_shorten(tool_input.get("query", ""))}"'
    if name == "taginfo_stats":
        return "Checking how widely a map feature is recorded"
    if name == "planning_data_api_get":
        path = str(tool_input.get("path", "/"))
        params = tool_input.get("params")
        filters = []
        if isinstance(params, dict):
            for key in ("dataset", "latitude", "longitude", "q", "period", "geometry_relation", "limit"):
                if key not in params:
                    continue
                value = params[key]
                if isinstance(value, (list, tuple)):
                    value = ", ".join(str(item) for item in value)
                filters.append(f"{key}={_shorten(value, limit=40)}")
        detail = f" ({'; '.join(filters)})" if filters else ""
        return f"Checking England's planning data: {path}{detail}"
    if name == "ea_data_api_get":
        service = str(tool_input.get("service", "EA"))
        path = str(tool_input.get("path", "/"))
        return f"Checking EA {service}: {_shorten(path, limit=100)}"
    return f"Using {name}"


def describe_tool_result(name: str, result_text: str, is_error: bool) -> str | None:
    """A plain-English outcome for a tool call, or None if there is nothing useful to say."""
    if is_error:
        return "that didn't work - the agent will try another way"
    try:
        data = json.loads(result_text)
    except ValueError:
        return None  # plain text or truncated output
    if name == "overpass_query":
        elements = data.get("elements", [])
        if elements and elements[0].get("type") == "count":
            return f"found {elements[0].get('tags', {}).get('total', 0)} matching features"
        return f"found {len(elements)} matching features"
    if name == "geocode_place":
        return f"found {len(data)} possible match(es)" if data else "no match found"
    if name in ("lookup_postcode", "reverse_geocode"):
        district = data.get("admin_district") or data.get("county")
        if isinstance(district, list):
            district = ", ".join(district)
        return f"in {district}" if district else None
    if name == "heritage_near":
        found = [f"{n} {t.replace('_', ' ')}" for t, n in data.get("counts", {}).items() if n]
        return "found " + ", ".join(found) if found else "no designated heritage found"
    if name == "properties_at_risk":
        bands = data.get("by_risk_band", {})
        homes = sum(bands.get(b, {}).get("homes", 0) for b in ("High", "Medium"))
        return f"{homes} homes at high or medium risk in {data.get('postcodes_checked', 0)} postcodes"
    if name == "measure_distance":
        return f"about {data['distance_m']:,.0f} m {data['direction']}"
    return None


DROPPED_RESULT = "[Older tool result removed to keep the conversation short - call the tool again if you need it.]"
DROPPED_GUIDE = (
    "[This reference guide was removed to keep the conversation short - read it again with read_file "
    "before relying on its dataset names, query recipes or tag levels.]"
)
DROPPED_CONTENT = "[omitted - already saved]"


def _guide_read_keys(messages: list[dict]) -> dict[str, tuple[str, int]]:
    """Map tool_call_id -> (guide file name, offset) for successful read_file calls on reference guides."""
    keys: dict[str, tuple[str, int]] = {}
    for message in messages:
        for call in message.get("tool_calls") or []:
            if call["function"]["name"].strip().removeprefix("functions.") != "read_file":
                continue
            try:
                args = json.loads(call["function"]["arguments"])
                path = str(args.get("path", "")).replace("\\", "/")
                offset = int(args.get("offset", 1) or 1)
            except (ValueError, TypeError, AttributeError):
                continue
            if Path(path).name in (*CONTEXT_FILES, *USER_CONTEXT_FILES) and not path.startswith(f"{OUTPUT_DIR}/"):
                keys[call["id"]] = (Path(path).name, offset)
    return keys


def compact_messages(messages: list[dict]) -> dict | None:
    """Keep the conversation within the model's context window by dropping the oldest bulky tool traffic.

    The latest read of each part of each reference guide is kept for as long as possible, because the agent
    relies on them for dataset names, query recipes and tag levels; older duplicate reads are dropped first.
    Returns what was trimmed (for the run trace), or None if nothing was removed.
    """
    size = sum(len(json.dumps(m)) for m in messages)
    if size <= CONTEXT_CHAR_BUDGET:
        return None
    stats: dict[str, Any] = {
        "chars_before": size, "dropped_results": 0, "dropped_guide_reads": 0, "dropped_file_contents": 0,
        "guides_removed": [],
    }

    guide_keys = _guide_read_keys(messages)
    latest_guide_read: dict[tuple[str, int], int] = {}
    for index, message in enumerate(messages):
        key = guide_keys.get(message.get("tool_call_id", "")) if message["role"] == "tool" else None
        if key and not message["content"].startswith("Error"):
            latest_guide_read[key] = index
    protected = set(latest_guide_read.values())
    droppable = messages[2:-KEEP_RECENT_MESSAGES]

    def drop_tool_result(message: dict, placeholder: str) -> None:
        nonlocal size
        if message["content"] not in (DROPPED_RESULT, DROPPED_GUIDE):
            size -= len(message["content"]) - len(placeholder)
            message["content"] = placeholder
            stats["dropped_guide_reads" if placeholder == DROPPED_GUIDE else "dropped_results"] += 1

    for index, message in enumerate(droppable, start=2):
        if size <= CONTEXT_CHAR_BUDGET:
            break
        if message["role"] == "tool" and index not in protected:
            is_guide = message.get("tool_call_id") in guide_keys
            drop_tool_result(message, DROPPED_GUIDE if is_guide else DROPPED_RESULT)
        for call in message.get("tool_calls") or []:
            # Saved file contents are the other large item; the files themselves are kept.
            if call["function"]["name"] != "write_file":
                continue
            try:
                args = json.loads(call["function"]["arguments"])
            except ValueError:
                continue
            if isinstance(args, dict) and args.get("content") not in (None, DROPPED_CONTENT):
                old = call["function"]["arguments"]
                call["function"]["arguments"] = json.dumps({**args, "content": DROPPED_CONTENT})
                size -= len(old) - len(call["function"]["arguments"])
                stats["dropped_file_contents"] += 1

    # Last resort: drop the guides too, oldest first. The placeholder tells the model to read them again.
    for index, message in enumerate(droppable, start=2):
        if size <= CONTEXT_CHAR_BUDGET:
            break
        if index in protected and message["content"] != DROPPED_GUIDE:
            drop_tool_result(message, DROPPED_GUIDE)
            stats["guides_removed"].append(guide_keys[message["tool_call_id"]][0])
            print(f"  ! Removed {guide_keys[message['tool_call_id']][0]} from the conversation to make room; "
                  "the agent has been told to read it again if needed.", flush=True)
    if size > CONTEXT_CHAR_BUDGET:
        print("  ! The conversation is getting very long; the model may lose track of earlier details.")
    stats["chars_after"] = size
    stats["still_over_budget"] = size > CONTEXT_CHAR_BUDGET
    dropped = stats["dropped_results"] + stats["dropped_guide_reads"] + stats["dropped_file_contents"]
    return stats if dropped else None


def run_until_done(
    workspace: Workspace,
    system_prompt: str,
    tools: list[dict],
    kickoff_text: str,
    required_outputs: set[str],
    max_wait_seconds: int = REVIEW_MAX_WAIT_SECONDS,
    max_turns: int = MAX_AGENT_TURNS,
    required_tools: dict[str, str] | None = None,
    trace: RunTrace | None = None,
) -> None:
    """Run the tool-calling loop until the model finishes, nudging it if it hasn't saved the expected files
    or hasn't used each of `required_tools` (tool name -> plain-English source name) at least once."""

    def print_response(response: str):
        print(json.dumps(response.model_dump(), indent=2, default=str))

    usage_totals: dict[str, float] = {}
    turns_used = 0

    def record(kind: str, **data: Any) -> None:
        if trace:
            trace.write(kind, **data)

    def finish(outcome: str, **detail: Any) -> None:
        record("run_outcome", outcome=outcome, **detail)
        record("session_summary", usage=usage_totals, model_turns=turns_used, messages=len(messages))

    client = make_client()
    functions = {**TOOL_FUNCTIONS, **workspace.functions()}
    messages: list[dict] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": kickoff_text},
    ]
    record("event", event={"type": "user.message", "content": [{"type": "text", "text": kickoff_text}]})
    save_nudges = 0
    source_nudges = 0
    used_tools: set[str] = set()
    empty_turns = 0
    deadline = time.monotonic() + max_wait_seconds
    for turn in range(max_turns):
        if time.monotonic() > deadline:
            print(f"  ! Gave up waiting after {max_wait_seconds // 60} minutes.")
            finish("timeout", max_wait_seconds=max_wait_seconds)
            return
        trimmed = compact_messages(messages)
        if trimmed:
            record("context_trim", turn=turn, **trimmed)
        request_start = time.monotonic()
        try:
            response = chat(client, messages=messages, tools=tools)
        except openai.AuthenticationError:
            client = make_client()  # the token may have expired during a long run
            response = chat(client, messages=messages, tools=tools)
        if not response.choices:
            raise RuntimeError("The model returned no reply.")
        # print_response(response)
        turns_used += 1
        choice = response.choices[0]
        text = message_text(choice.message).strip()
        tool_calls = list(choice.message.tool_calls or [])
        usage = _usage_dict(getattr(response, "usage", None))
        for key, value in usage.items():
            usage_totals[key] = usage_totals.get(key, 0) + value
        record(
            "model_turn", turn=turn, duration_s=round(time.monotonic() - request_start, 2),
            finish_reason=choice.finish_reason, usage=usage, text=text,
            tool_calls=[call.function.name for call in tool_calls],
        )
        if text:
            print(f"\n{redact(text)}\n", flush=True)

        if tool_calls:
            empty_turns = 0
            calls = [
                {
                    "id": call.id or f"call_{turn}_{i}",
                    "type": "function",
                    "function": {"name": call.function.name, "arguments": call.function.arguments or "{}"},
                }
                for i, call in enumerate(tool_calls)
            ]
            messages.append({"role": "assistant", "content": text or None, "tool_calls": calls})
            for call in calls:
                # Some models prefix the tool name with its namespace.
                name = call["function"]["name"].strip().removeprefix("functions.")
                used_tools.add(name)
                try:
                    tool_input = json.loads(call["function"]["arguments"])
                    if not isinstance(tool_input, dict):
                        raise ValueError("arguments must be a JSON object")
                except ValueError as e:
                    print(f"  - The agent sent unreadable instructions for {name}", flush=True)
                    result_text, is_error = f"Error: the arguments were not a valid JSON object ({e}).", True
                    record(
                        "custom_tool_run", tool_use_id=call["id"], name=name, input=call["function"]["arguments"],
                        duration_s=0, is_error=True, result_chars=len(result_text), truncated_for_agent=False,
                        result=result_text,
                    )
                else:
                    print(f"  - {describe_tool_use(name, tool_input)}", end="", flush=True)
                    if VERBOSE:
                        print(f"\n      {name}: {redact(json.dumps(tool_input))[:150]}", end="")
                    tool_start = time.monotonic()
                    result_text, is_error = run_tool(name, tool_input, functions)
                    record(
                        "custom_tool_run", tool_use_id=call["id"], name=name, input=tool_input,
                        duration_s=round(time.monotonic() - tool_start, 2), is_error=is_error,
                        result_chars=len(result_text), truncated_for_agent="... [truncated" in result_text,
                        result=result_text,
                    )
                    outcome = describe_tool_result(name, result_text, is_error)
                    print(f" - {outcome}" if outcome else "", flush=True)
                    if is_error and VERBOSE:
                        print(f"      {result_text[:300]}")
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": result_text})
            continue

        # Reasoning-only reply: the call was probably written into the reasoning text.
        if not text and choice.finish_reason != "length":
            empty_turns += 1
            if empty_turns > MAX_EMPTY_TURNS:
                print("  ! The model repeatedly stopped without a tool call or an answer.")
                finish("empty_replies", empty_turns=empty_turns)
                return
            if empty_turns <= SILENT_RETRIES:
                print(f"  (empty reply - retrying {empty_turns}/{MAX_EMPTY_TURNS})")
                record("nudge", reason="empty_reply_retry", count=empty_turns)
            else:
                print(f"  (empty reply - nudging {empty_turns}/{MAX_EMPTY_TURNS})")
                record("nudge", reason="empty_reply", count=empty_turns, message=EMPTY_TURN_NUDGE)
                if messages[-1].get("content") != EMPTY_TURN_NUDGE:
                    messages.append({"role": "user", "content": EMPTY_TURN_NUDGE})
            continue

        if text:
            messages.append({"role": "assistant", "content": text})
        if choice.finish_reason == "length":
            record("nudge", reason="cut_off")
            messages.append({
                "role": "user",
                "content": "Your last reply was cut off. Carry on from where you stopped; save long files "
                           "with write_file, in parts with append=true if needed.",
            })
            continue
        missing = required_outputs - workspace.outputs.keys()
        if missing and save_nudges < MAX_NUDGES:
            save_nudges += 1
            record("nudge", reason="missing_outputs", count=save_nudges, missing=sorted(missing))
            messages.append({
                "role": "user",
                "content": f"You haven't saved {', '.join(sorted(missing))} yet. Use write_file to save "
                           f"{'it' if len(missing) == 1 else 'them'} to {OUTPUT_DIR}/ now, then finish.",
            })
            continue
        unused_sources = [source for tool, source in (required_tools or {}).items() if tool not in used_tools]
        if unused_sources and source_nudges < MAX_NUDGES:
            source_nudges += 1
            print(f"  (reminding the agent to check {' and '.join(unused_sources)})", flush=True)
            record("nudge", reason="missing_sources", count=source_nudges, sources=unused_sources)
            messages.append({
                "role": "user",
                "content": f"You haven't checked {' or '.join(unused_sources)} yet. Read the matching guide "
                           f"under {CONTEXT_MOUNT_DIR}/, query it for the asset's location, then update the "
                           f"report with write_file to include what you found before you finish.",
            })
            continue
        print("  The agent has finished.")
        finish("finished", missing_outputs=sorted(missing), unused_sources=unused_sources)
        return
    print(f"  ! The agent stopped after {max_turns} steps without finishing.")
    finish("max_turns", max_turns=max_turns)


def run_agent_session(
    system_prompt: str,
    tools: list[dict],
    mounts: dict[Path, str],
    kickoff_text: str,
    target_dir: Path,
    required_outputs: set[str],
    only: set[str] | None = None,
    max_wait_seconds: int = REVIEW_MAX_WAIT_SECONDS,
    max_turns: int = MAX_AGENT_TURNS,
    required_tools: dict[str, str] | None = None,
    trace: RunTrace | None = None,
) -> list[Path]:
    """Make `mounts` (local path -> virtual path) available to the agent, run it, and save its outputs."""
    workspace = Workspace(mounts)
    print(f"  Giving the agent {len(mounts)} file(s) to work with...")
    if VERBOSE:
        for local, virtual in mounts.items():
            print(f"      {local.name} available at {virtual}")
    if trace:
        trace.write("session_start", model=MODEL, mounts={local.name: virtual for local, virtual in mounts.items()})
    try:
        run_until_done(
            workspace, system_prompt, tools, kickoff_text, required_outputs, max_wait_seconds, max_turns,
            required_tools, trace,
        )
    finally:
        # Keep whatever was written, even if the run failed part-way.
        saved = workspace.save_outputs(target_dir, only)
        if trace:
            trace.write("outputs", files=[p.name for p in saved])
    return saved


def bid_text_block(virtual_path: str, local_path: Path) -> str:
    return f'<bid_form path="{virtual_path}">\n{docx_to_text(local_path)}</bid_form>'


def moderation_reasons_block(reasons: dict) -> str:
    return f"<moderation_reasons>\n{format_moderation_reasons(reasons)}\n</moderation_reasons>"

# COMMAND ----------

# MAGIC %md
# MAGIC ## 8. Map-tag reference notes and per-file review

# COMMAND ----------

def context_mounts() -> dict[Path, str]:
    """The context_helper reference files that exist in the volume, mapped to their virtual paths."""
    return {
        CONTEXT_DIR / name: f"{CONTEXT_MOUNT_DIR}/{name}"
        for name in (*CONTEXT_FILES, *USER_CONTEXT_FILES)
        if (CONTEXT_DIR / name).is_file()
    }


def missing_user_guidance() -> list[str]:
    """User-provided guidance files that are absent. They are never generated."""
    return [name for name in USER_CONTEXT_FILES if not (CONTEXT_DIR / name).is_file()]


def ensure_context_files() -> bool:
    """Generate missing context_helper files, using bids for the OSM references when available.

    Returns False when OSM references are still missing and there are no bids to sample yet, so
    the caller can try again when a bid arrives.
    """
    missing = {name for name in CONTEXT_FILES if not (CONTEXT_DIR / name).is_file()}
    if not missing:
        print("Found the context reference files in context_helper - the agent will use them.")
        return True

    sample_bids = sorted(Path(f["file_path"]) for f in list_inbox())
    missing_osm = missing.intersection(OSM_CONTEXT_FILES)
    if missing_osm and not sample_bids:
        missing.difference_update(OSM_CONTEXT_FILES)
        if not missing:
            print(f"The OSM reference files ({', '.join(sorted(missing_osm))}) are missing and there "
                  "are no bids in the inbox to learn from yet - they'll be created when the first bid arrives.")
            return False

    samples = random.sample(sample_bids, min(CONTEXT_SAMPLE_SIZE, len(sample_bids)))
    print(f"\n=== Creating context reference files ({', '.join(sorted(missing))}) "
          f"with {len(samples)} sample bid(s) ===")
    try:
        mounts = {p: f"{INPUT_MOUNT_DIR}/{p.name}" for p in samples}
        existing = context_mounts()
        mounts.update(existing)

        bid_texts = "\n\n".join(bid_text_block(mounts[p], p) for p in samples) or "No Bid Forms are available."
        existing_text = f"Existing reference files: {', '.join(existing.values())}\n" if existing else ""
        kickoff_text = (
            f"Sample Bid Forms (full text below):\n\n{bid_texts}\n\n{existing_text}"
            f"Produce exactly {' and '.join(sorted(missing))} to {OUTPUT_DIR}/ with write_file. "
            "Use the Planning Data API when creating its guide and the EA APIs for the EA guide."
        )

        saved = run_agent_session(
            builder_prompt_for(missing), BUILDER_TOOLS, mounts, kickoff_text, CONTEXT_DIR,
            required_outputs=missing, only=missing, max_wait_seconds=BUILDER_MAX_WAIT_SECONDS,
            max_turns=MAX_BUILDER_TURNS,
        )
        for p in saved:
            print(f"Saved reference notes: {p}")
        still_missing = {name for name in CONTEXT_FILES if not (CONTEXT_DIR / name).is_file()}
        failed = still_missing.intersection(missing)
        if failed:
            print(f"! The agent didn't produce {', '.join(sorted(failed))}; "
                  "reviews may need to look up this reference information as they go.")
    except Exception as e:  # reviews can still run without the reference files
        print(f"! Couldn't create context reference files: {redact(str(e))}")
    return not (missing_osm and not sample_bids)


def process_file(path: Path) -> list[Path]:
    """Review one bid, saving <report stem>.log and <report stem>.trace.jsonl in REPORTS_META_DIR."""
    # Volume (FUSE) paths only support sequential writes, so log to local disk and copy when done.
    tmp_dir = Path(tempfile.mkdtemp(prefix="bid_review_"))
    log_path = tmp_dir / "run.log"
    trace = RunTrace(tmp_dir / "run.trace.jsonl")
    trace.write(
        "run_start", pipeline=PIPELINE_NAME, bid=path.name, model=MODEL, reasoning_effort=REASONING_EFFORT,
        review_config_hash=pipeline_config_hash(),
    )
    saved: list[Path] = []
    try:
        with log_path.open("w", encoding="utf-8") as log_file:
            with contextlib.redirect_stdout(_Tee(sys.stdout, log_file)):
                try:
                    saved = _review_file(path, trace)
                except Exception as e:
                    log_file.write(f"! Something went wrong reviewing {path.name}: {redact(str(e))}\n")
                    trace.write("run_error", error=redact(str(e)))
                    raise
    finally:
        trace.write("run_end", bid=path.name, reports=[p.name for p in saved])
        trace.close()
        _publish_run_logs(path, log_path, trace.path, saved)
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return saved


def _publish_run_logs(bid: Path, log_path: Path, trace_path: Path, saved: list[Path]) -> None:
    """Copy the run's log and trace to REPORTS_META_DIR, named after the report (or flagged if none was made)."""
    reports = [p for p in saved if p.suffix.lower() == ".md"] or saved
    stem = reports[0].stem if reports else f"{bid.stem}_run-{time.strftime('%Y%m%d-%H%M%S')}_no-report"
    try:
        REPORTS_META_DIR.mkdir(parents=True, exist_ok=True)
        for source, suffix in ((log_path, ".log"), (trace_path, ".trace.jsonl")):
            # Write in one go - volume (FUSE) paths only support sequential writes.
            (REPORTS_META_DIR / f"{stem}{suffix}").write_bytes(source.read_bytes())
        print(f"Run log saved to {REPORTS_META_DIR / (stem + '.log')} (and .trace.jsonl)")
    except OSError as e:
        print(f"! Couldn't save the run log for {stem}: {e}")


DATA_CREDITS_PREFIX = "Data credits:"


def data_credits_line() -> str:
    """Attribution required by the data sources' licences (OGL v3, ODbL and provider-specific terms)."""
    year = datetime.now(timezone.utc).year
    return (
        f"{DATA_CREDITS_PREFIX} Contains public sector information licensed under the Open Government Licence "
        "v3.0 (https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/). "
        f"© Environment Agency copyright and/or database right {year}; this uses Environment Agency flood and "
        "river level data from the real-time data API (Beta); some features are based on data from the Centre "
        f"for Ecology & Hydrology, © NERC (CEH). © Historic England {year}. © Natural England copyright. "
        f"Contains OS data © Crown copyright and database right {year}. Contains Royal Mail data © Royal Mail "
        f"copyright and database right {year}. Source: Office for National Statistics licensed under the Open "
        "Government Licence v3.0. Map data © OpenStreetMap contributors, available under the Open Database "
        "License (https://www.openstreetmap.org/copyright)."
    )


def add_data_credits(paths: list[Path]) -> None:
    """Append the data credits line to each saved Markdown report (once)."""
    for p in paths:
        if p.suffix.lower() != ".md":
            continue
        text = p.read_text(encoding="utf-8")
        if DATA_CREDITS_PREFIX not in text:
            # Rewrite the whole file: Unity Catalog volumes don't reliably support appends.
            p.write_text(f"{text.rstrip()}\n\n{data_credits_line()}\n", encoding="utf-8")


def _review_file(path: Path, trace: RunTrace | None = None) -> list[Path]:
    print(f"\n=== Reviewing {path.name} ===")

    references = context_mounts()
    mounts = {path: f"{INPUT_MOUNT_DIR}/{path.name}", **references}
    report_name = f"{path.stem}{REPORT_SUFFIX}.md"

    if references:
        reference_text = (
            f"Reference files are available read-only at: {', '.join(references.values())}. "
            "Use the Environment Agency and Planning Data guides as well as the OpenStreetMap ones, "
            "reading the sections you need rather than whole files, and check the claims against all "
            "three sources."
        )
    else:
        reference_text = "No reference files are available; use the available tools to check claims."
    missing_guidance = missing_user_guidance()
    if MODERATION_GUIDANCE_FILE in missing_guidance:
        guidance_text = (
            "The moderation guidance is missing: still give the possible verdict from the decision "
            "tree in \"What we recommend\", but replace the outcome with the single line about the "
            "missing guidance. "
        )
    else:
        guidance_text = (
            f"Read {MODERATION_GUIDANCE_FILE} before writing \"What we recommend\""
            + (f", and {MIOS_GUIDANCE_FILE} only if the bid concerns a reservoir, dam or spillway"
               if MIOS_GUIDANCE_FILE not in missing_guidance else "")
            + ". The decision tree in your instructions takes precedence over both. "
        )
    reasons = read_bid(path)[1]
    print(f"Moderation reasons ticked: {', '.join(reasons['ticked']) or 'none found'}"
          + (f" (other: {reasons['other_text']})" if reasons["other_text"] else ""))
    if trace is not None:
        trace.write("moderation_reasons", bid=path.name, **reasons)
    kickoff_text = (
        f"A Bid Form to review is available read-only at {mounts[path]}. {reference_text} {guidance_text}"
        "The \"Reason for Moderation\" tick boxes extracted from the form are below; use them to "
        "guide you through the decision tree, checking each against the bid text and evidence. "
        f"The bid's full text follows them.\n\n{moderation_reasons_block(reasons)}\n\n"
        f"{bid_text_block(mounts[path], path)}\n\n"
        f"Analyse it and save the report as {OUTPUT_DIR}/{report_name} with write_file."
    )

    saved = run_agent_session(
        SYSTEM_PROMPT, AGENT_TOOLS, mounts, kickoff_text, REPORTS_DIR, required_outputs={report_name},
        required_tools=REVIEW_REQUIRED_SOURCES, trace=trace,
    )
    add_data_credits(saved)
    if saved:
        for p in saved:
            print(f"Review complete - report saved to {p}")
    else:
        print("! The agent finished but didn't produce a report.")
    return saved


def review_and_record(file: dict) -> None:
    """Review one file version and record the outcome in the history table."""
    row = {
        **{k: file[k] for k in ("file_path", "file_name", "modification_ms", "modified_at", "size_bytes")},
        "status": "processing",
        "attempts": file["attempts"] + 1,
        "started_at": datetime.now(timezone.utc),
    }
    upsert_history(row)
    try:
        saved = process_file(Path(file["file_path"]))
        if saved:
            row.update(status="succeeded", report_path=", ".join(str(p) for p in saved))
        else:
            row.update(status="failed", error="The agent finished without producing a report.")
    except Exception as e:
        row.update(status="failed", error=redact(str(e))[:2000])
        print(f"! Something went wrong reviewing {file['file_name']}: {row['error']}")
    row["finished_at"] = datetime.now(timezone.utc)
    upsert_history(row)

# COMMAND ----------

# MAGIC %md
# MAGIC ## 9. Set up and poll the volume
# MAGIC Keeps checking the inbox every `poll_seconds` until the cell is cancelled. Files whose current version has no
# MAGIC successful review in the history table are reviewed one at a time.

# COMMAND ----------

for folder in (INBOX_DIR, REPORTS_DIR, CONTEXT_DIR, REPORTS_META_DIR):
    dbutils.fs.mkdirs(str(folder))
ensure_tables()
write_pipeline_config()

check_model_access()
print(f"Connected to {MODEL} through the Databricks AI Gateway.")

context_checked = ensure_context_files()
if missing_user_guidance():
    print(f"Note: user-provided guidance is missing from context_helper "
          f"({', '.join(missing_user_guidance())}). Reports will omit the recommendation section.")

print(f"\nWaiting for new bids in {INBOX_DIR} (cancel this cell to stop).")
try:
    IDLE_EXIT_POLLS = 3   # stop after this many consecutive polls with nothing to review
    idle = 0
    while True:
        todo = files_to_process(list_inbox())
        if todo and not context_checked:
            context_checked = ensure_context_files()
        for file in todo:
            review_and_record(file)
        if not todo and idle == 0:
            print("No bids need reviewing right now - those in the inbox have already been reviewed (see "
                  f"{HISTORY_TABLE}), are still uploading or have used up their retries. Replace a file to "
                  "review it again.")
        idle = 0 if todo else idle + 1
        if not RUN_FOREVER and idle >= IDLE_EXIT_POLLS:
            break
        time.sleep(POLL_SECONDS)
except KeyboardInterrupt:
    print("\nStopped - no longer watching for new bids.")

# COMMAND ----------

# MAGIC %md
# MAGIC ## 10. Review history

# COMMAND ----------

display(spark.sql(f"SELECT * FROM {HISTORY_TABLE} ORDER BY started_at DESC"))