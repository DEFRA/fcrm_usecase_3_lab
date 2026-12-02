# Databricks notebook source
# /// script
# [tool.databricks.environment]
# environment_version = "6"
# dependencies = [
#   "\"openai>=1.60\"",
# ]
# ///
# MAGIC %md
# MAGIC # Meta analysis of bid reviews (Unity Catalog, OpenAI gpt-oss-120b)
# MAGIC
# MAGIC Self-contained Databricks version of `main_meta.py` for the bid review notebooks, using the
# MAGIC `system.ai.gpt-oss-120b` model through the Databricks AI Gateway (no model API key needed). It takes the
# MAGIC `num_reports` most recent reports in the volume's `reports/` folder (whichever notebook produced them) and, for
# MAGIC each, the original Bid Form and the run log (`.log`) and trace (`.trace.jsonl`) that `main_databricks_cld` /
# MAGIC `main_databricks_gpt` saved in `reports_meta/`. Together with the notebooks' configuration snapshots
# MAGIC (`pipeline_config_*.json`) and the reference guides, these are sent to the model in a single request, which
# MAGIC writes one cross-report meta analysis covering:
# MAGIC
# MAGIC 1. the actions the review agent took and how its performance could be improved on a repeat run;
# MAGIC 2. the data sources used, how effectively they verified the bids' assertions, the gaps, and new sources that
# MAGIC    could be used;
# MAGIC 3. when an earlier `meta_analysis_gpt_*.md` exists in `reports_meta/`, a short comparison with the most recent
# MAGIC    one: which of its recommended actions appear to have been applied, and whether the new runs show their effect
# MAGIC    (set the `compare_previous` widget to `no` to skip this).
# MAGIC
# MAGIC The model's context window is about 131k tokens, so the inputs are trimmed harder than in the Claude version and
# MAGIC fewer reports may fit. No data tools or web access are used. The analysis is saved to
# MAGIC `reports_meta/meta_analysis_gpt_<timestamp>.md`, with a hidden first line recording the configuration hashes and
# MAGIC reports it covered, for the next comparison.

# COMMAND ----------

# MAGIC %pip install "openai>=1.60"

# COMMAND ----------

dbutils.library.restartPython()

# COMMAND ----------

# MAGIC %md
# MAGIC ## 1. Configuration
# MAGIC Point the widgets at the same volume as the review notebooks.

# COMMAND ----------

import io
import json
import os
import re
import time
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import openai
from databricks.sdk import WorkspaceClient
from openai import OpenAI

dbutils.widgets.text("catalog", "prd_dash_lab", "Catalog")
dbutils.widgets.text("schema", "ea_fcrm_ai_labs", "Schema")
dbutils.widgets.text("volume", "ai_labs/UC3", "Volume")
dbutils.widgets.text("num_reports", "5", "Number of most recent reports to analyse")
dbutils.widgets.dropdown("compare_previous", "yes", ["yes", "no"], "Compare with the previous meta analysis")

CATALOG = dbutils.widgets.get("catalog")
SCHEMA = dbutils.widgets.get("schema")
VOLUME = dbutils.widgets.get("volume")
NUM_REPORTS = int(dbutils.widgets.get("num_reports"))
COMPARE_PREVIOUS = dbutils.widgets.get("compare_previous") == "yes"

for _name, _value in {"catalog": CATALOG, "schema": SCHEMA, "volume": VOLUME}.items():
    if not _value or _value.startswith("<"):
        raise ValueError(f"Set the '{_name}' widget (or replace its placeholder default) before running.")
if NUM_REPORTS < 1:
    raise ValueError("Set 'num_reports' to at least 1.")

VOLUME_ROOT = Path(f"/Volumes/{CATALOG}/{SCHEMA}/{VOLUME}")
INBOX_DIR = VOLUME_ROOT / "inbox"
REPORTS_DIR = VOLUME_ROOT / "reports"
CONTEXT_DIR = VOLUME_ROOT / "context_helper"
REPORTS_META_DIR = VOLUME_ROOT / "reports_meta"
PIPELINE_CONFIG_GLOB = "pipeline_config_*.json"  # written by the review notebooks each time they run
OUTPUT_PREFIX = "meta_analysis_gpt"

META_MODEL = "system.ai.gpt-oss-120b"
AI_GATEWAY_PATH = "/ai-gateway/mlflow/v1"  # OpenAI-compatible endpoint on the workspace host
REASONING_EFFORT = "medium"  # low | medium | high; set to None to omit (dropped automatically if rejected)
MAX_OUTPUT_TOKENS = 16_384  # per model reply, including reasoning
CONTEXT_TOKENS = 131_072  # the model's context window
CHARS_PER_TOKEN = 3.5  # rough estimate, used to keep follow-up requests inside the context window
# Retries and nudges, similar to the review notebook's agent loop.
LLM_TIMEOUT_SECONDS = 600  # per request; a request taking longer is treated as hung and retried
MAX_REQUEST_RETRIES = 3  # retries of a hung or failed request (timeout, connection error, 429 or 5xx)
RETRY_BACKOFF_SECONDS = 15  # wait before the first retry, doubled after each one
ANALYSIS_DEADLINE_SECONDS = 30 * 60  # wall-clock limit for the whole analysis, including retries
MAX_CONTINUATIONS = 2  # extra replies requested if the analysis is cut off at MAX_OUTPUT_TOKENS
MAX_EMPTY_TURNS = 6  # consecutive replies with no text before giving up
SILENT_RETRIES = 2  # re-ask unchanged first, nudge only after this many empty replies
MAX_SECTION_NUDGES = 2  # reminders to add required sections that are missing from the analysis
# About 70k tokens, leaving room in the ~131k-token window for the analysis and its continuations.
INPUT_CHAR_BUDGET = 250_000
# Smaller than in main_meta.py (20k) because of the smaller context window; counts towards INPUT_CHAR_BUDGET.
MAX_PREVIOUS_META_CHARS = 12_000

# Sections of the previous meta analysis passed on for the comparison (to keep it limited).
PREVIOUS_META_SECTIONS = ("Scope", "Key findings", "Improving a repeat run", "Prioritised action list")
# The first line of each saved analysis: machine-readable details for the next comparison.
META_STAMP_PREFIX = "<!-- meta-analysis:"

# Successively smaller input settings, tried in order until the request fits INPUT_CHAR_BUDGET.
TRIM_LEVELS = [
    {"timeline_steps": 200, "snippet": 200, "bid_chars": 20_000, "log_chars": 6_000, "guides": "full", "config": "full"},
    {"timeline_steps": 150, "snippet": 160, "bid_chars": 15_000, "log_chars": 4_000, "guides": "outline", "config": "full"},
    {"timeline_steps": 100, "snippet": 120, "bid_chars": 12_000, "log_chars": 2_000, "guides": "outline", "config": "compact"},
    {"timeline_steps": 60, "snippet": 100, "bid_chars": 8_000, "log_chars": 0, "guides": "outline", "config": "compact"},
    {"timeline_steps": 40, "snippet": 80, "bid_chars": 6_000, "log_chars": 0, "guides": "none", "config": "compact"},
]

print(f"Volume: {VOLUME_ROOT}")
print(f"Meta model: {META_MODEL}; reports to analyse: {NUM_REPORTS}; "
      f"compare with the previous meta analysis: {'yes' if COMPARE_PREVIOUS else 'no'}")

# COMMAND ----------

# MAGIC %md
# MAGIC ## 2. Meta analyst instructions

# COMMAND ----------

META_SYSTEM_PROMPT = """You are a meta analyst evaluating an AI review pipeline. The pipeline reviews UK
flood-defence funding Bid Forms and writes a short briefing report for a Technical Moderation
Reviewer. It runs as Databricks notebooks in two variants that write to the same reports folder:
- databricks_cld (main_databricks_cld.py): a Claude agent run as an Anthropic Managed Agent session,
  with a container and built-in tools (bash, read, write...) plus custom data tools that the
  notebook runs.
- databricks_gpt (main_databricks_gpt.py): gpt-oss-120b through the Databricks AI Gateway, in a
  tool-calling loop run by the notebook. It has no shell: it reads and saves files with
  list_files / read_file / write_file and has a local measure_distance tool. The notebook trims old
  tool results when the conversation gets long, retries or nudges empty replies, and reminds the
  agent if it has not saved the report or used the required sources.
Both variants check each bid's claims with the same data tools: Environment Agency APIs
(`ea_data_api_get`), planning.data.gov.uk (`planning_data_api_get`), OpenStreetMap via Overpass
(`overpass_query`), Nominatim (`geocode_place`), postcodes.io (`lookup_postcode`, `reverse_geocode`),
OSM taginfo (`taginfo_search`, `taginfo_stats`), Historic England's National Heritage List
(`heritage_near`), the EA's counts of properties in areas at risk by postcode (`properties_at_risk`),
and local helpers for OS grid conversion (`os_grid_to_latlon`) and distances (`distance_to_features`).

Write ONE cross-report meta analysis of the reports in the user message. It is read by the
developers of the pipeline, so technical detail (tool names, datasets, query syntax, prompt
wording) is welcome, unlike in the reports themselves.

The user message contains:
- <pipeline_config pipeline="...">: each variant's current configuration, including the review
  agent's model, system prompt, tool definitions, limits and data-source endpoints, and
  review_config_hash. Each trace records the hash it ran with; if they differ, the report was
  produced with an older configuration, so say so and take care when attributing behaviour to the
  current prompt.
- <guides>: the reference guides and moderation guidance the review agent was given.
- One <report_bundle name="..." pipeline="..."> per report, containing:
  - <report>: the report. The last line names the model that wrote it.
  - <bid>: the text of the original Bid Form (tables flattened to lines), if found.
  - <run_log>: the notebook output of the run, if available.
  - <trace_summary>: a summary computed from the run's trace: outcome, timings, token usage and
    cost, per-tool and per-source call statistics, repeated calls, files read, nudges, context
    trims or compactions, and a chronological timeline. In the timeline, "TOOL" lines are tool
    calls with their input, outcome, size and a snippet of the result; results the agent received
    truncated are marked TRUNCATED. "NUDGE", "CONTEXT TRIMMED", "REPLY CUT OFF" and "EMPTY REPLY"
    lines come from the databricks_gpt loop. Snippets and long inputs are clipped. Reports produced
    before logging was added have no run log or trace.
- <previous_meta_analysis>: if one exists, excerpts (scope, key findings, recommended changes and
  prioritised actions) of the most recent earlier meta analysis, with the config hash of each
  pipeline it analysed (if recorded), the current hashes, and any reports it also covered.
  Otherwise "None available."
Inputs may have been shortened to fit the request; a note at the top says so if they were.

Method:
1. For each report, list the bid's material assertions (location, asset type and condition,
   beneficiaries, receptors, flood history, designations, ownership, costs...) and map each to the
   report's verdict and the evidence it cites.
2. Where a trace exists, reconstruct what the agent did: the order of the steps; how it located the
   asset; calls per tool and per source; failed, repeated or redundant calls and how it recovered;
   truncated results; guide reads and re-reads; context compactions or trims; nudges; time and token
   cost; whether it followed the mandated EA -> Planning Data -> OSM order and the report format.
   Check that the report's statements are consistent with what the tools returned (as far as the
   snippets show). Where no trace exists, say so and infer only what the report shows, labelled as
   inferred. Where both variants are present, compare them, especially on the same bid.
3. Judge whether each "Could not check" or "not recorded" result looks like a genuine data gap or a
   usage problem (wrong dataset, radius, tag or parameter, or a source not tried), using the trace
   and the guides. You cannot run queries, so say how confident you are and how to confirm it.
4. Suggest new relevant data sources from your own knowledge (e.g. national flood risk and asset
   datasets, LIDAR and terrain, heritage and nature designations, address and property counts,
   reservoir registers, river flow and rainfall records, road and utility networks). You cannot
   check them, so mark each as unverified and give the details that need confirming before use
   (endpoint, licence, coverage, any key needed). Do not suggest sources the pipeline already
   queries (the tools listed above and in <pipeline_config>), and name only
   datasets you are confident exist under that name.
5. If a previous meta analysis is given, compare with it, briefly:
   - For each action in its prioritised list, judge whether it appears in the current pipeline
     configuration or guides (Applied, Partly applied, Not applied, Cannot tell), citing the prompt
     wording, tool definition, limit or guide section that shows it.
   - For applied actions, say whether the new runs show the intended effect (Improved, No change,
     Worse, Not yet observable). It is not yet observable if the runs used an older config hash
     than the one containing the change, or if the relevant situation did not arise. Reports also
     covered by the previous analysis are not new evidence.
   - Compare the headline measures that both analyses report (e.g. run time, tool calls, errors,
     timeouts, truncated results, verdict breakdown), and only those.
   - Note new problems and regressions not in the previous analysis.
   Keep it short: the rest of the analysis stands on its own and must not depend on it.

Write the analysis in Markdown, structured as:
1. "# Meta analysis of bid reviews" with the date, the number of reports and the meta model.
2. "## Scope": a table of Report, Bid, Pipeline, Model, Run log (yes/no), Config
   (current/older/unknown).
3. "## Key findings": five to eight bullets, plus the five most valuable actions.
4. "## Comparison with the previous meta analysis" (only if one was given; otherwise omit it):
   one sentence naming the previous analysis and whether the runs are new; a table of Previous
   action, Status, Evidence and Effect; a short table of headline measures, previous vs now; and up
   to five bullets on new problems or regressions. Aim for under a page.
5. "## Part 1 - Agent actions and performance"
   - "### What the agent did": a per-report table (tool calls by source, errors, repeats, truncated
     results, compactions or trims, nudges, duration, tokens/cost, whether it followed the order and
     format), then a short narrative of the typical workflow and how it varied between reports,
     models and pipelines.
   - "### Problems observed": recurring problems, each with the reports it affects and evidence
     (timeline step, tool input or report quote).
   - "### Improving a repeat run": ranked, concrete changes, such as edits to the review system
     prompt (quote the wording to change and propose new wording), tool behaviour or descriptions,
     the guides, limits (tool result size, context budget, turns, wait times), the model choice or
     pre-computed inputs. Say which pipeline each applies to, and give the expected benefit
     (accuracy, cost, time, reliability) and effort.
6. "## Part 2 - Data sources"
   - "### Effectiveness of the sources used": per source and dataset, a table of the reports that
     used it, the assertion types it verified, a verdict breakdown, strengths and weaknesses.
   - "### Verification of assertions": by assertion type, how well the sources verified it; where
     the verdicts were or were not justified by the evidence (incl. over- or under-claiming and
     disagreement between models on the same bid); and an evidence-traceability check (Data Annex
     completeness, citations that resolve).
   - "### Gaps": assertions that could not be verified, split into likely data gaps and likely
     usage or query gaps, with the evidence for each.
   - "### New sources to consider": a table of Source, Publisher, Assertions it would verify,
     Likely access route, What to confirm, and Priority. Label the table as unverified suggestions.
7. "## Prioritised action list": a single numbered list combining both parts, most valuable first.
8. "## Method and limitations": inputs used (and any shortening) and what could not be assessed.
9. "## Appendix - per-report notes": a short paragraph per report.

Rules: base every statement on the inputs and cite them (report name, timeline step or quote).
Separate what was observed from what was inferred. Never invent statistics, tool results or
quotes. Output only the Markdown analysis.
"""

# Headings the analysis must contain; the model is reminded (up to MAX_SECTION_NUDGES times) to add missing ones.
REQUIRED_SECTIONS = [
    "# Meta analysis of bid reviews",
    "## Scope",
    "## Key findings",
    "## Part 1 - Agent actions and performance",
    "### What the agent did",
    "### Problems observed",
    "### Improving a repeat run",
    "## Part 2 - Data sources",
    "### Effectiveness of the sources used",
    "### Verification of assertions",
    "### Gaps",
    "### New sources to consider",
    "## Prioritised action list",
    "## Method and limitations",
    "## Appendix - per-report notes",
]

EMPTY_TURN_NUDGE = (
    "Your last reply contained no analysis text, so nothing was produced. Write the meta analysis now as "
    "Markdown in your reply, starting with the \"# Meta analysis of bid reviews\" heading. Keep your reasoning brief."
)
CUT_OFF_NUDGE = "Your reply was cut off. Continue exactly where you stopped, without repeating anything."
REASONING_CUT_OFF_NUDGE = (
    "Your reasoning used up the whole reply, so no analysis was produced. Write the analysis now, keeping each "
    "section concise."
)


def section_nudge(missing: list[str]) -> str:
    return (
        f"Your analysis is missing these sections: {'; '.join(missing)}. Write only the missing sections now, in "
        "Markdown with exactly these headings, so they can be added to the end of the analysis. Do not repeat "
        "sections you have already written."
    )


def _normalise_heading(line: str) -> str:
    text = re.sub(r"[\u2010-\u2015]", "-", line.strip().lstrip("#").strip().lower())
    return re.sub(r"\s+", " ", text).rstrip(":")


def missing_sections(analysis: str) -> list[str]:
    """Required headings that don't appear in the analysis (any heading level, dash style or suffix)."""
    present = [_normalise_heading(line) for line in analysis.splitlines() if line.lstrip().startswith("#")]
    return [s for s in REQUIRED_SECTIONS if not any(h.startswith(_normalise_heading(s)) for h in present)]


def add_user_message(messages: list[dict], text: str) -> None:
    """Add a user message, merging it into the last one if that is also from the user."""
    if messages[-1]["role"] == "user":
        if not messages[-1]["content"].endswith(text):
            messages[-1]["content"] += f"\n\n{text}"
    else:
        messages.append({"role": "user", "content": text})


def fits_context(messages: list[dict], system: str = "") -> bool:
    """Whether another reply of MAX_OUTPUT_TOKENS still fits the model's context window (rough estimate)."""
    chars = len(system) + sum(len(str(m["content"])) for m in messages)
    return chars / CHARS_PER_TOKEN + MAX_OUTPUT_TOKENS <= CONTEXT_TOKENS


def warning_banner(problems: list[str]) -> str:
    lines = "".join(f"> - {p}\n" for p in problems)
    return f"> **Warning: this analysis may be incomplete.**\n{lines}\n"

# COMMAND ----------

# MAGIC %md
# MAGIC ## 3. Finding the reports, bids, run logs and configurations

# COMMAND ----------

# Which data source each of the review notebooks' tools belongs to.
TOOL_SOURCES = {
    "ea_data_api_get": "Environment Agency",
    "planning_data_api_get": "Planning Data",
    "overpass_query": "OpenStreetMap",
    "taginfo_search": "OpenStreetMap",
    "taginfo_stats": "OpenStreetMap",
    "geocode_place": "Geocoding (Nominatim)",
    "reverse_geocode": "Geocoding (postcodes.io/Nominatim)",
    "lookup_postcode": "Geocoding (postcodes.io)",
    "measure_distance": "Local calculation",
    "os_grid_to_latlon": "Local calculation",
    "distance_to_features": "Local calculation",
    "heritage_near": "Historic England",
    "properties_at_risk": "Environment Agency (properties at risk)",
    "list_files": "Workspace",
    "read_file": "Workspace",
    "write_file": "Workspace",
}
NON_DATA_SOURCES = {"Local calculation", "Workspace"}


def load_pipeline_configs() -> dict[str, dict]:
    """Configuration snapshots written by the review notebooks, keyed by pipeline name."""
    configs = {}
    for path in sorted(VOLUME_ROOT.glob(PIPELINE_CONFIG_GLOB)):
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"! Couldn't read {path.name}: {e}")
            continue
        configs[config.get("pipeline") or path.stem.removeprefix("pipeline_config_")] = config
    return configs


def latest_reports(count: int) -> list[Path]:
    """The `count` most recently modified reports, newest first."""
    reports = [p for p in REPORTS_DIR.glob("*.md") if p.is_file()]
    return sorted(reports, key=lambda p: p.stat().st_mtime, reverse=True)[:count]


def read_trace(trace_path: Path) -> list[dict]:
    records = []
    with trace_path.open(encoding="utf-8") as f:
        for line in f:
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    return records


def find_run_logs(report: Path) -> tuple[Path | None, Path | None]:
    """The .log and .trace.jsonl saved for this report (matched by name, then by trace content)."""
    log = REPORTS_META_DIR / f"{report.stem}.log"
    trace = REPORTS_META_DIR / f"{report.stem}.trace.jsonl"
    if trace.is_file():
        return (log if log.is_file() else None), trace
    # Fall back to the report name recorded in the trace, in case the report was renamed later.
    for candidate in REPORTS_META_DIR.glob("*.trace.jsonl"):
        for record in read_trace(candidate):
            if record.get("kind") == "run_end" and report.name in record.get("reports", []):
                log = candidate.with_name(candidate.name.removesuffix(".trace.jsonl") + ".log")
                return (log if log.is_file() else None), candidate
    return None, None


def find_bid(report: Path, trace_records: list[dict]) -> Path | None:
    """The Bid Form behind a report: named in its trace, else the inbox file whose name prefixes the report's."""
    for record in trace_records:
        if record.get("kind") == "run_start":
            bid = INBOX_DIR / str(record.get("bid", ""))
            if bid.is_file():
                return bid
    candidates = [p for p in INBOX_DIR.glob("*.docx") if report.stem.startswith(p.stem)]
    return max(candidates, key=lambda p: len(p.stem)) if candidates else None


def pipeline_of(report_text: str, trace_records: list[dict]) -> str:
    """Which review notebook produced a report: from its trace, else from its "Model used" line."""
    for record in trace_records:
        if record.get("kind") == "run_start" and record.get("pipeline"):
            return str(record["pipeline"])
    models = re.findall(r"Model used:\s*(.+)", report_text)
    model = models[-1].lower() if models else ""
    if "claude" in model:
        return "databricks_cld"
    if "gpt" in model:
        return "databricks_gpt"
    return "unknown"

# COMMAND ----------

# MAGIC %md
# MAGIC ## 4. Preparing the inputs
# MAGIC Bids are converted to text, traces are summarised into statistics and a timeline, and everything is trimmed
# MAGIC step by step (see `TRIM_LEVELS`) until the request fits `INPUT_CHAR_BUDGET`.

# COMMAND ----------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_text(path: Path) -> str:
    """Plain text of a .docx (paragraphs and table cells, one per line), using only the standard library."""
    # Read in one go - volume (FUSE) paths are best read sequentially.
    with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as z:
        root = ElementTree.fromstring(z.read("word/document.xml"))
    lines = []
    for paragraph in root.iter(f"{_W}p"):
        text = "".join(node.text or "" for node in paragraph.iter() if node.tag in (f"{_W}t", f"{_W}tab"))
        if text.strip():
            lines.append(text.strip())
    return "\n".join(lines)


def _clip(text: Any, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: max(limit - 3, 0)] + "..."


def _clip_block(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n... [{len(text) - limit} characters omitted] ...\n{text[-half:]}"


def latest_meta_analysis() -> Path | None:
    """The most recent meta analysis written by this notebook (OUTPUT_PREFIX_<timestamp>.md), if any."""
    analyses = sorted(REPORTS_META_DIR.glob(f"{OUTPUT_PREFIX}_*.md"))
    return analyses[-1] if analyses else None


def read_meta_stamp(text: str) -> dict:
    """The details stamped on the first line of a saved analysis (absent in older analyses)."""
    first_line = text.split("\n", 1)[0].strip()
    if not first_line.startswith(META_STAMP_PREFIX):
        return {}
    try:
        return json.loads(first_line.removeprefix(META_STAMP_PREFIX).removesuffix("-->"))
    except ValueError:
        return {}


def extract_sections(markdown: str, titles: tuple[str, ...]) -> str:
    """The Markdown sections whose heading text starts with one of `titles`, each up to the next
    heading of the same or a higher level."""
    picked: list[str] = []
    level = 0  # heading level of the section being copied; 0 when not copying
    for line in markdown.splitlines():
        stripped = line.lstrip()
        hashes = len(stripped) - len(stripped.lstrip("#"))
        is_heading = 0 < hashes <= 6 and stripped[hashes:hashes + 1] == " "
        if is_heading and level and hashes <= level:
            level = 0
        if is_heading and not level and stripped[hashes:].strip().startswith(titles):
            level = hashes
        if level:
            picked.append(line)
    return "\n".join(picked).strip()


def _format_hashes(hashes: dict | str | None) -> str:
    if isinstance(hashes, dict):
        return ", ".join(f"{p}={h or 'unknown'}" for p, h in sorted(hashes.items())) or "unknown"
    return hashes or "unknown"


def previous_meta_block(current_hashes: dict[str, str | None], reports: list[Path]) -> tuple[str, Path | None]:
    """The <previous_meta_analysis> part of the request, or a note that there is none."""
    previous = latest_meta_analysis()
    if previous is None:
        return "<previous_meta_analysis>None available.</previous_meta_analysis>", None
    text = previous.read_text(encoding="utf-8", errors="replace")
    stamp = read_meta_stamp(text)
    excerpt = extract_sections(text, PREVIOUS_META_SECTIONS) or text
    previous_reports = set(stamp.get("reports") or [])
    overlap = sorted(previous_reports.intersection(r.name for r in reports))
    details = [
        f'file="{previous.name}"',
        f'review_config_hashes="{_format_hashes(stamp.get("review_config_hashes"))}"',
        f'current_review_config_hashes="{_format_hashes(current_hashes)}"',
    ]
    if previous_reports:
        details.append(f'reports_also_analysed_now="{", ".join(overlap) or "none"}"')
    return (
        f"<previous_meta_analysis {' '.join(details)}>\n"
        f"{_clip_block(excerpt, MAX_PREVIOUS_META_CHARS)}\n</previous_meta_analysis>",
        previous,
    )


def _text_of(content: Any) -> str:
    """Text from a list of content blocks (or anything else)."""
    if isinstance(content, list):
        return " ".join(str(block.get("text", "")) for block in content if isinstance(block, dict))
    return "" if content is None else str(content)


def summarise_trace(records: list[dict], current_hash: str | None, max_steps: int, snippet: int) -> str:
    """Compact statistics and a chronological timeline from one run's trace (either review notebook)."""
    header: dict[str, Any] = {}
    tool_stats: dict[str, Counter] = defaultdict(Counter)
    tool_seconds: Counter = Counter()
    tool_chars: Counter = Counter()
    builtin_counts: Counter = Counter()
    files_read: Counter = Counter()
    call_signatures: Counter = Counter()
    nudges: Counter = Counter()
    first_source_use: dict[str, float] = {}
    model_usage: dict[str, float] = defaultdict(float)
    builtin_uses: dict[str, tuple[str, str]] = {}
    compactions = model_requests = 0
    timeline: list[str] = []

    def fmt_input(value: Any) -> str:
        return _clip(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), snippet)

    for record in records:
        kind = record.get("kind")
        t = f"[{record.get('elapsed_s', 0):>7.1f}s]"
        if kind == "run_start":
            header.update(bid=record.get("bid"), model=record.get("model"), pipeline=record.get("pipeline"),
                          effort=record.get("reasoning_effort"), config_hash=record.get("review_config_hash"),
                          started=record.get("at"))
        elif kind == "run_outcome":
            header["outcome"] = {k: v for k, v in record.items() if k not in ("kind", "at", "elapsed_s")}
        elif kind == "run_error":
            header["error"] = record.get("error")
            timeline.append(f"{t} RUN ERROR: {_clip(record.get('error'), snippet)}")
        elif kind == "session_summary":
            header["usage"] = record.get("usage")
            header["stats"] = record.get("stats")
        elif kind == "outputs":
            header["outputs"] = record.get("files")
        elif kind == "custom_tool_run":
            name = str(record.get("name") or "?")
            stats = tool_stats[name]
            stats["calls"] += 1
            stats["errors"] += bool(record.get("is_error"))
            stats["truncated"] += bool(record.get("truncated_for_agent"))
            tool_seconds[name] += record.get("duration_s") or 0
            tool_chars[name] += record.get("result_chars") or 0
            tool_input = record.get("input")
            signature = name + json.dumps(tool_input, sort_keys=True)
            call_signatures[signature] += 1
            if call_signatures[signature] > 1:
                stats["repeats"] += 1
            source = TOOL_SOURCES.get(name) or name
            if source not in NON_DATA_SOURCES:
                first_source_use.setdefault(source, record.get("elapsed_s", 0))
            if name == "read_file" and isinstance(tool_input, dict):
                files_read[f"{tool_input.get('path')} (offset {tool_input.get('offset', 1)})"] += 1
            if record.get("is_error"):
                outcome = "ERROR"
            elif record.get("truncated_for_agent"):
                outcome = "ok, TRUNCATED"
            else:
                outcome = "ok"
            repeat = " (REPEAT of an identical earlier call)" if call_signatures[signature] > 1 else ""
            timeline.append(
                f"{t} TOOL {name} {fmt_input(tool_input)} -> {outcome}, {record.get('result_chars', 0)} chars, "
                f"{record.get('duration_s', 0)}s{repeat}: {_clip(record.get('result', ''), snippet)}"
            )
        elif kind == "model_turn":  # databricks_gpt
            model_requests += 1
            for key, value in (record.get("usage") or {}).items():
                if isinstance(value, (int, float)):
                    model_usage[key] += value
            text = str(record.get("text") or "")
            if text.strip():
                timeline.append(f"{t} AGENT SAYS: {_clip(text, snippet)}")
            if record.get("finish_reason") == "length":
                timeline.append(f"{t} REPLY CUT OFF (output token limit)")
            elif not text.strip() and not record.get("tool_calls"):
                timeline.append(f"{t} EMPTY REPLY (no text, no tool call)")
        elif kind == "nudge":  # databricks_gpt
            reason = str(record.get("reason"))
            nudges[reason] += 1
            detail = {k: v for k, v in record.items() if k not in ("kind", "at", "elapsed_s", "reason", "message")}
            timeline.append(f"{t} NUDGE {reason} {_clip(json.dumps(detail), snippet)}")
        elif kind == "context_trim":  # databricks_gpt
            compactions += 1
            timeline.append(
                f"{t} CONTEXT TRIMMED: {record.get('chars_before')} -> {record.get('chars_after')} chars; dropped "
                f"{record.get('dropped_results')} results, {record.get('dropped_guide_reads')} guide reads, "
                f"{record.get('dropped_file_contents')} saved-file contents; guides removed: "
                f"{record.get('guides_removed') or 'none'}"
                + ("; STILL OVER BUDGET" if record.get("still_over_budget") else "")
            )
        elif kind == "event":
            event = record.get("event") or {}
            etype = event.get("type")
            if etype == "user.message":
                timeline.append(f"{t} KICKOFF: {_clip(_text_of(event.get('content')), 600)}")
            elif etype == "agent.message":
                text = _text_of(event.get("content"))
                if text.strip():
                    timeline.append(f"{t} AGENT SAYS: {_clip(text, snippet)}")
            elif etype == "agent.tool_use":
                name = event.get("name", "?")
                tool_input = event.get("input") or {}
                builtin_counts[name] += 1
                if name == "read":
                    target = str(tool_input.get("file_path") or tool_input.get("path") or "?")
                    files_read[target] += 1
                    detail = target
                elif name == "bash":
                    detail = _clip(tool_input.get("command", ""), snippet)
                else:
                    detail = fmt_input(tool_input)
                builtin_uses[event.get("id", "")] = (name, detail)
                timeline.append(f"{t} {name.upper()}: {detail}")
            elif etype == "agent.tool_result" and event.get("is_error"):
                name, _ = builtin_uses.get(event.get("tool_use_id", ""), ("?", ""))
                builtin_counts[f"{name} errors"] += 1
                timeline.append(f"{t} {name.upper()} FAILED: {_clip(_text_of(event.get('content')), snippet)}")
            elif etype == "agent.thread_context_compacted":
                compactions += 1
                timeline.append(f"{t} CONTEXT COMPACTED (earlier detail summarised)")
            elif etype == "span.model_request_end":
                model_requests += 1
                for key, value in (event.get("model_usage") or {}).items():
                    if isinstance(value, (int, float)):
                        model_usage[key] += value
            elif etype == "session.error":
                timeline.append(f"{t} SESSION ERROR: {_clip(event.get('error', event), snippet)}")
            elif etype == "session.status_terminated":
                timeline.append(f"{t} SESSION TERMINATED")

    duration = records[-1].get("elapsed_s") if records else None
    if not current_hash or not header.get("config_hash"):
        config_status = "unknown"
    else:
        config_status = "current" if header["config_hash"] == current_hash else "older"

    effort = f" (reasoning effort {header['effort']})" if header.get("effort") else ""
    lines = [
        f"Pipeline: {header.get('pipeline')}; bid: {header.get('bid')}; model: {header.get('model')}{effort}; "
        f"started: {header.get('started')}",
        f"Config: {config_status} (trace hash {header.get('config_hash')}, current {current_hash})",
        f"Outcome: {json.dumps(header.get('outcome'))}; wall time: {duration}s; outputs: {header.get('outputs')}",
    ]
    if header.get("error"):
        lines.append(f"Run error: {_clip(header['error'], snippet)}")
    if header.get("usage"):
        lines.append(f"Session usage: {json.dumps(header['usage'])}")
    if header.get("stats"):
        lines.append(f"Session stats: {json.dumps(header['stats'])}")
    lines.append(f"Model requests: {model_requests}; summed usage: {json.dumps(dict(model_usage))}; "
                 f"context compactions/trims: {compactions}; nudges: {json.dumps(dict(nudges)) if nudges else 'none'}")
    lines.append("Tool calls (calls / errors / truncated / identical repeats / total s / avg result chars):")
    for name, stats in sorted(tool_stats.items(), key=lambda item: -item[1]["calls"]):
        avg = tool_chars[name] // max(stats["calls"], 1)
        lines.append(f"  - {name} [{TOOL_SOURCES.get(name, '?')}]: {stats['calls']} / {stats['errors']} / "
                     f"{stats['truncated']} / {stats['repeats']} / {tool_seconds[name]:.1f} / {avg}")
    order = sorted(first_source_use.items(), key=lambda item: item[1])
    lines.append("First use of each data source: " + (", ".join(f"{s} at {e}s" for s, e in order) or "none"))
    if builtin_counts:
        lines.append(f"Built-in tool calls: {json.dumps(dict(builtin_counts))}")
    lines.append("Files read (times): " + (", ".join(f"{p} ({n})" for p, n in files_read.items()) or "none"))
    if len(timeline) > max_steps:
        half = max_steps // 2
        omitted = len(timeline) - max_steps
        timeline = [*timeline[:half], f"... [{omitted} timeline steps omitted] ...", *timeline[-half:]]
    lines.append("Timeline:")
    lines.extend(timeline)
    return "\n".join(lines)


def _tool_brief(tool: dict) -> dict:
    """Name and short description of a tool definition (Anthropic or OpenAI format)."""
    function: dict = tool["function"] if isinstance(tool.get("function"), dict) else tool
    return {"name": function.get("name") or tool.get("type"), "description": _clip(function.get("description", ""), 200)}


def config_text(config: dict, mode: str) -> str:
    """A pipeline's configuration for the prompt: the review agent only (the builder just makes the guides)."""
    data = {k: v for k, v in config.items() if k != "agents"}
    review = dict((config.get("agents") or {}).get("review") or {})
    if mode == "compact":
        review["tools"] = [_tool_brief(t) for t in review.get("tools", []) if isinstance(t, dict)]
        data.pop("data_sources", None)
    data["review_agent"] = review
    return json.dumps(data, indent=1)


def guide_outline(name: str, text: str) -> str:
    """Headings of a Markdown guide, or the top-level structure of a JSON one."""
    if name.endswith(".json"):
        try:
            data = json.loads(text)
        except ValueError:
            return "(not valid JSON)"
        outline = [f"keys: {', '.join(data)}"] if isinstance(data, dict) else []
        if isinstance(data, dict) and isinstance(data.get("categories"), dict):
            outline.append(f"categories: {', '.join(data['categories'])}")
        return "\n".join(outline)
    return "\n".join(line for line in text.splitlines() if line.startswith("#"))


def prepare_bundle(report: Path) -> dict:
    """Read everything about one report once; it is formatted (and trimmed) later."""
    log, trace = find_run_logs(report)
    records = read_trace(trace) if trace else []
    bid = find_bid(report, records)
    report_text = report.read_text(encoding="utf-8", errors="replace")
    bid_text = None
    if bid:
        try:
            bid_text = docx_text(bid)
        except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as e:
            bid_text = f"Could not read the bid: {e}"
    return {
        "report": report, "report_text": report_text, "bid": bid, "bid_text": bid_text,
        "log": log, "log_text": log.read_text(encoding="utf-8", errors="replace") if log else None,
        "trace": trace, "records": records, "pipeline": pipeline_of(report_text, records),
    }


def format_bundle(bundle: dict, configs: dict[str, dict], level: dict) -> str:
    name = bundle["report"].name
    parts = [f'<report_bundle name="{name}" pipeline="{bundle["pipeline"]}">',
             f"<report>\n{bundle['report_text']}\n</report>"]
    if bundle["bid"]:
        parts.append(f'<bid file="{bundle["bid"].name}">\n{_clip_block(bundle["bid_text"], level["bid_chars"])}\n</bid>')
    else:
        parts.append("<bid>Not found.</bid>")
    if bundle["log_text"] is None:
        parts.append("<run_log>Not available.</run_log>")
    elif level["log_chars"] > 0:
        parts.append(f"<run_log>\n{_clip_block(bundle['log_text'], level['log_chars'])}\n</run_log>")
    else:
        parts.append("<run_log>Omitted to fit the request; the trace summary covers the same run.</run_log>")
    if bundle["records"]:
        current_hash = (configs.get(bundle["pipeline"]) or {}).get("review_config_hash")
        summary = summarise_trace(bundle["records"], current_hash, level["timeline_steps"], level["snippet"])
        parts.append(f"<trace_summary>\n{summary}\n</trace_summary>")
    else:
        parts.append("<trace_summary>Not available (no trace for this report).</trace_summary>")
    parts.append("</report_bundle>")
    return "\n".join(parts)


def assemble_message(bundles: list[dict], configs: dict[str, dict], level: dict, total_reports: int,
                     previous_text: str) -> str:
    pipelines = sorted({b["pipeline"] for b in bundles})
    config_parts = [
        f'<pipeline_config pipeline="{p}">\n{config_text(configs[p], level["config"])}\n</pipeline_config>'
        for p in pipelines if p in configs
    ] or ["<pipeline_config>Not available - run the review notebooks once to create them.</pipeline_config>"]

    guide_parts = []
    if level["guides"] != "none":
        names: list[str] = []
        for config in configs.values():
            files = config.get("context_files") or {}
            names += [n for n in (*files.get("generated", []), *files.get("user_provided", [])) if n not in names]
        if not names:
            names = sorted(p.name for p in CONTEXT_DIR.glob("*") if p.is_file())
        for name in names:
            path = CONTEXT_DIR / name
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if level["guides"] == "outline":
                guide_parts.append(f'<guide file="{name}" shortened="outline only">\n{guide_outline(name, text)}\n</guide>')
            else:
                guide_parts.append(f'<guide file="{name}">\n{text}\n</guide>')

    notes = []
    if level is not TRIM_LEVELS[0]:
        notes.append("Inputs were shortened to fit the request (fewer timeline steps, shorter snippets, bids and "
                     f"logs; guides: {level['guides']}; tool definitions: {level['config']}).")
    if len(bundles) < total_reports:
        notes.append(f"Only the {len(bundles)} most recent of the {total_reports} requested reports fitted.")
    return "\n\n".join([
        f"Today is {datetime.now():%d %B %Y}. The meta model is {META_MODEL}. "
        f"Analyse these {len(bundles)} report(s), newest first: {', '.join(b['report'].name for b in bundles)}.",
        *(f"Note: {n}" for n in notes),
        *config_parts,
        "<guides>\n" + ("\n".join(guide_parts) or "Not included.") + "\n</guides>",
        *(format_bundle(b, configs, level) for b in bundles),
        previous_text,
        "Write the meta analysis now.",
    ])


def current_config_hashes(configs: dict[str, dict]) -> dict[str, str | None]:
    return {pipeline: config.get("review_config_hash") for pipeline, config in configs.items()}


def build_request(count: int, compare: bool = True) -> tuple[str, list[dict], Path | None, dict[str, str | None]]:
    """The user message for the `count` most recent reports, trimmed to fit INPUT_CHAR_BUDGET.

    Returns (message, bundles, previous meta analysis used for the comparison, current review_config_hash of each
    pipeline).
    """
    configs = load_pipeline_configs()
    if not configs:
        print(f"Note: no {PIPELINE_CONFIG_GLOB} found in {VOLUME_ROOT} - run the review notebooks once to "
              "create them. Continuing without the pipeline configuration.")
    hashes = current_config_hashes(configs)
    bundles = [prepare_bundle(report) for report in latest_reports(count)]
    if not bundles:
        return "", [], None, hashes

    def previous_part(selected: list[dict]) -> tuple[str, Path | None]:
        if not compare:
            return "<previous_meta_analysis>None available.</previous_meta_analysis>", None
        return previous_meta_block(hashes, [b["report"] for b in selected])

    total = len(bundles)
    previous_text, previous = previous_part(bundles)
    for level in TRIM_LEVELS:
        message = assemble_message(bundles, configs, level, total, previous_text)
        if len(message) <= INPUT_CHAR_BUDGET:
            if level is not TRIM_LEVELS[0]:
                print(f"  Inputs shortened (level {TRIM_LEVELS.index(level)}) to fit the request.")
            return message, bundles, previous, hashes
    while len(bundles) > 1:
        bundles = bundles[:-1]  # drop the oldest report
        previous_text, previous = previous_part(bundles)
        message = assemble_message(bundles, configs, TRIM_LEVELS[-1], total, previous_text)
        if len(message) <= INPUT_CHAR_BUDGET:
            print(f"! Only the {len(bundles)} most recent report(s) fit the request.")
            return message, bundles, previous, hashes
    print("! The request is over budget even for one report; sending it anyway.")
    return message, bundles, previous, hashes

# COMMAND ----------

# MAGIC %md
# MAGIC ## 5. Run the meta analysis
# MAGIC The notebook's own Databricks credentials are used for the AI Gateway. Like the review notebook's agent loop, the
# MAGIC request is supervised: hung or failed requests are retried with backoff (`LLM_TIMEOUT_SECONDS`,
# MAGIC `MAX_REQUEST_RETRIES`), cut-off replies are continued (`MAX_CONTINUATIONS`), empty replies are re-asked and then
# MAGIC nudged (`SILENT_RETRIES`, `MAX_EMPTY_TURNS`), and the model is reminded to add any missing required sections
# MAGIC (`MAX_SECTION_NUDGES`), all within `ANALYSIS_DEADLINE_SECONDS`. If it still doesn't complete, whatever was
# MAGIC produced is saved with a warning at the top.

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
    return OpenAI(
        api_key=token,
        base_url=f"{host}{AI_GATEWAY_PATH}",
        max_retries=0,  # retries are handled by request_reply, within the analysis deadline
        timeout=LLM_TIMEOUT_SECONDS,
    )


_reasoning_effort_supported = REASONING_EFFORT is not None


def chat(client: OpenAI, **kwargs: Any) -> Any:
    """One chat completion, dropping reasoning_effort for good if the endpoint rejects it."""
    global _reasoning_effort_supported
    if _reasoning_effort_supported:
        try:
            return client.chat.completions.create(
                model=META_MODEL, max_tokens=MAX_OUTPUT_TOKENS, reasoning_effort=REASONING_EFFORT, **kwargs
            )
        except openai.BadRequestError as e:
            if "reasoning" not in str(e).lower():
                raise
            _reasoning_effort_supported = False
            print("  (the model endpoint doesn't accept reasoning_effort - continuing without it)")
    return client.chat.completions.create(model=META_MODEL, max_tokens=MAX_OUTPUT_TOKENS, **kwargs)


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


RETRYABLE_ERRORS = (openai.APITimeoutError, openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError)


def request_reply(client: OpenAI, messages: list[dict], deadline: float) -> tuple[Any, OpenAI]:
    """One chat completion, retrying hung or failed requests with backoff (within the deadline)."""
    for attempt in range(MAX_REQUEST_RETRIES + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"the {ANALYSIS_DEADLINE_SECONDS // 60}-minute limit for the analysis was reached")
        try:
            return chat(client, messages=messages, timeout=min(LLM_TIMEOUT_SECONDS, remaining)), client
        except openai.AuthenticationError:
            if attempt == MAX_REQUEST_RETRIES:
                raise
            client = make_client()  # the token may have expired during a long run
        except RETRYABLE_ERRORS as e:
            if attempt == MAX_REQUEST_RETRIES:
                raise
            problem = "timed out" if isinstance(e, openai.APITimeoutError) else f"failed ({type(e).__name__})"
            wait = min(RETRY_BACKOFF_SECONDS * 2 ** attempt, max(deadline - time.monotonic(), 0))
            print(f"  (the request {problem} - retrying in {wait:.0f}s, {attempt + 1}/{MAX_REQUEST_RETRIES})")
            time.sleep(wait)
    raise RuntimeError("unreachable")


def ask_for_analysis(message: str) -> tuple[str, list[str]]:
    """Ask for the analysis, continuing cut-off replies, retrying or nudging empty ones and asking for missing
    sections. Returns (analysis, problems); problems is empty if the analysis completed normally."""
    deadline = time.monotonic() + ANALYSIS_DEADLINE_SECONDS
    client = make_client()
    messages: list[dict] = [
        {"role": "system", "content": META_SYSTEM_PROMPT},
        {"role": "user", "content": message},
    ]
    analysis = ""
    separator = ""  # put before the next reply: "" when continuing a cut-off reply, a blank line for new sections
    problems: list[str] = []
    totals: Counter = Counter()
    continuations = empty_turns = section_nudges = 0
    started = time.monotonic()
    while True:
        if not fits_context(messages):
            problems.append("The conversation grew too long for the model's context window to ask for more.")
            break
        try:
            response, client = request_reply(client, messages, deadline)
        except (TimeoutError, openai.APIError) as e:
            problems.append(f"The model request failed: {e}")
            break
        usage = getattr(response, "usage", None)
        totals["prompt_tokens"] += getattr(usage, "prompt_tokens", 0) or 0
        totals["completion_tokens"] += getattr(usage, "completion_tokens", 0) or 0
        choice = response.choices[0] if response.choices else None
        text = message_text(choice.message) if choice else ""
        finish_reason = choice.finish_reason if choice else None

        if finish_reason == "length":
            if text.strip():
                analysis += separator + text
                separator = ""
            if continuations >= MAX_CONTINUATIONS:
                problems.append(f"The analysis was still cut off after {MAX_CONTINUATIONS} continuation(s).")
                break
            continuations += 1
            print(f"  (the reply was cut off - asking the model to continue {continuations}/{MAX_CONTINUATIONS})")
            if text.strip():
                messages.append({"role": "assistant", "content": text})
                add_user_message(messages, CUT_OFF_NUDGE)
            else:
                add_user_message(messages, REASONING_CUT_OFF_NUDGE)
            continue

        # Reasoning-only (or missing) reply: re-ask unchanged first, then nudge.
        if not text.strip():
            empty_turns += 1
            if empty_turns > MAX_EMPTY_TURNS:
                problems.append("The model repeatedly returned empty replies.")
                break
            if empty_turns <= SILENT_RETRIES:
                print(f"  (empty reply - retrying {empty_turns}/{MAX_EMPTY_TURNS})")
            else:
                print(f"  (empty reply - nudging {empty_turns}/{MAX_EMPTY_TURNS})")
                add_user_message(messages, EMPTY_TURN_NUDGE)
            continue
        empty_turns = 0

        analysis += separator + text
        missing = missing_sections(analysis)
        if missing and section_nudges < MAX_SECTION_NUDGES:
            section_nudges += 1
            print(f"  (the analysis is missing {len(missing)} section(s) - asking for them "
                  f"{section_nudges}/{MAX_SECTION_NUDGES})")
            messages.append({"role": "assistant", "content": text})
            add_user_message(messages, section_nudge(missing))
            separator = "\n\n"
            continue
        if missing:
            problems.append(f"Still missing after {MAX_SECTION_NUDGES} reminder(s): {'; '.join(missing)}.")
        break
    print(f"  Done in {time.monotonic() - started:.0f}s: {totals['prompt_tokens']:,} input and "
          f"{totals['completion_tokens']:,} output tokens.")
    return analysis.strip(), problems


message, bundles, previous, review_config_hashes = build_request(NUM_REPORTS, COMPARE_PREVIOUS)
if not bundles:
    print(f"No reports found in {REPORTS_DIR} - run a review notebook first.")
else:
    print(f"\n=== Meta analysis of the {len(bundles)} most recent report(s) ===")
    for bundle in bundles:
        has_logs = "with run log" if bundle["trace"] else "no run log"
        has_bid = "bid found" if bundle["bid"] else "bid missing"
        print(f"  - {bundle['report'].name} [{bundle['pipeline']}] ({has_logs}, {has_bid})")
    if previous:
        print(f"  Comparing with the previous meta analysis: {previous.name}")
    print(f"  Request size: about {len(message) // 4:,} tokens of input.")
    print(f"  Asking {META_MODEL} for the analysis (this can take several minutes)...")
    analysis, problems = ask_for_analysis(message)
    for problem in problems:
        print(f"! {problem}")
    if analysis:
        if problems:
            analysis = warning_banner(problems) + analysis
        REPORTS_META_DIR.mkdir(parents=True, exist_ok=True)
        target = REPORTS_META_DIR / f"{OUTPUT_PREFIX}_{time.strftime('%Y%m%d-%H%M%S')}.md"
        # A hidden first line recording what this analysis covered, read by the next comparison.
        meta_stamp = json.dumps({
            "review_config_hashes": review_config_hashes,
            "reports": [bundle["report"].name for bundle in bundles],
            "previous": previous.name if previous else None,
        })
        # Write in one go - volume (FUSE) paths only support sequential writes.
        target.write_bytes(f"{META_STAMP_PREFIX} {meta_stamp} -->\n{analysis}\n".encode("utf-8"))
        status = "Partial meta analysis (see the warning at the top)" if problems else "Meta analysis"
        print(f"{status} saved to {target}\n")
        print(analysis)
    else:
        print("! The model returned no analysis, so nothing was saved.")
