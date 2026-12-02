"""Cross-report meta analysis of the bid reviews produced by main.py.

Takes the NUM_REPORTS most recent reports from main.py's reports folder and, for each, the original
Bid Form and the run log (.log) and trace (.trace.jsonl) that main.py saved in its reports_meta
folder. Together with main.py's configuration snapshot (pipeline_config.json) and the reference
guides, these are sent in a single Messages API request. The model writes one meta analysis that
covers:
  1. the actions the review agent took and how its performance could be improved on a repeat run;
  2. the data sources used, how effectively they verified the bids' assertions, the gaps, and new
     sources that could be used;
  3. when an earlier meta analysis exists in reports_meta, a short comparison with it: which of its
     recommended actions appear to have been applied, and whether the new runs show their effect.
No data tools or web access are used: the analysis rests entirely on the files above.

Usage:
    python main_meta.py              # analyse the NUM_REPORTS most recent reports
    python main_meta.py 8            # analyse the 8 most recent reports
    python main_meta.py --dry-run    # build the request and save it, without calling the API
    python main_meta.py --no-compare # skip the comparison with the previous meta analysis
"""
import argparse
import json
import os
import sys
import time
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import truststore

truststore.inject_into_ssl()  # use the Windows certificate store (Netskope); must run before anthropic/httpx

import anthropic
from dotenv import load_dotenv

load_dotenv()

NUM_REPORTS = 5  # how many of the most recent reports to analyse (override on the command line)
META_MODEL = "claude-sonnet-5-5"  # strong long-document reasoning at a fraction of Opus's cost
MAX_OUTPUT_TOKENS = 64_000
REQUEST_TIMEOUT_SECONDS = 1800  # one non-streaming request (streaming is held back by Netskope)

# Size limits for what is sent to the model, to keep the request (and its cost) bounded.
MAX_LOG_CHARS = 15_000
MAX_BID_CHARS = 40_000
MAX_TIMELINE_STEPS = 300
SNIPPET_CHARS = 300
MAX_PREVIOUS_META_CHARS = 20_000

# Sections of the previous meta analysis passed on for the comparison (to keep it limited).
PREVIOUS_META_SECTIONS = ("Scope", "Key findings", "Improving a repeat run", "Prioritised action list")
# The first line of each saved analysis: machine-readable details for the next comparison.
META_STAMP_PREFIX = "<!-- meta-analysis:"

BASE_DIR = Path(__file__).parent
PIPELINE_CONFIG_FILE = BASE_DIR / "pipeline_config.json"  # written by main.py each time it starts
# Used only if pipeline_config.json has not been written yet.
DEFAULT_PATHS = {
    "inbox": "drop_folder/inbox",
    "reports": "drop_folder/reports",
    "reports_meta": "drop_folder/reports_meta",
    "context": "context_helper",
}

# Which data source each of main.py's custom tools belongs to.
TOOL_SOURCES = {
    "ea_data_api_get": "Environment Agency",
    "planning_data_api_get": "Planning Data",
    "overpass_query": "OpenStreetMap",
    "taginfo_search": "OpenStreetMap",
    "taginfo_stats": "OpenStreetMap",
    "geocode_place": "Geocoding (Nominatim)",
    "reverse_geocode": "Geocoding (postcodes.io/Nominatim)",
    "lookup_postcode": "Geocoding (postcodes.io)",
    "os_grid_to_latlon": "Local helper (grid conversion)",
    "distance_to_features": "Local helper (distances)",
    "heritage_near": "Historic England",
    "properties_at_risk": "Environment Agency (properties at risk)",
}

META_SYSTEM_PROMPT = """You are a meta analyst evaluating an AI review pipeline. The pipeline
(main.py) runs a "Moderation Form Helper" agent that reviews UK flood-defence funding Bid Forms and
writes a short briefing report for a Technical Moderation Reviewer. The review agent checks each
bid's claims with custom data tools: Environment Agency APIs (`ea_data_api_get`),
planning.data.gov.uk (`planning_data_api_get`), OpenStreetMap via Overpass (`overpass_query`),
Nominatim (`geocode_place`), postcodes.io (`lookup_postcode`, `reverse_geocode`), OSM taginfo
(`taginfo_search`, `taginfo_stats`), Historic England's National Heritage List (`heritage_near`),
the EA's counts of properties in areas at risk by postcode (`properties_at_risk`), and local
helpers for OS grid conversion (`os_grid_to_latlon`) and distances (`distance_to_features`).

Write ONE cross-report meta analysis of the reports in the user message. It is read by the
developers of the pipeline, so technical detail (tool names, datasets, query syntax, prompt
wording) is welcome, unlike in the reports themselves.

The user message contains:
- <pipeline_config>: main.py's current configuration, including the review agent's model, system
  prompt, tool definitions, limits and data-source endpoints, and review_config_hash. Each trace
  records the hash it ran with; if they differ, the report was produced with an older
  configuration, so say so and take care when attributing behaviour to the current prompt.
- <guides>: the reference guides and moderation guidance the review agent was given.
- One <report_bundle> per report, containing:
  - <report>: the report.
  - <bid>: the text of the original Bid Form (tables flattened to lines), if found.
  - <run_log>: the terminal output of the run, if available.
  - <trace_summary>: a summary computed from the run's trace: outcome, timings, token usage and
    cost, per-tool and per-source call statistics, repeated calls, files read, and a chronological
    timeline. In the timeline, "TOOL" lines are data-tool calls with their input, outcome, size and a
    snippet of the result; results the agent received truncated are marked TRUNCATED. Snippets and
    long inputs are clipped. Reports produced before logging was added have no run log or trace.
- <previous_meta_analysis>: if one exists, excerpts (scope, key findings, recommended changes and
  prioritised actions) of the most recent earlier meta analysis, with the config hash it analysed
  (if recorded), the current hash, and any reports it also covered. Otherwise "None available."

Method:
1. For each report, list the bid's material assertions (location, asset type and condition,
   beneficiaries, receptors, flood history, designations, ownership, costs...) and map each to the
   report's verdict and the evidence it cites.
2. Where a trace exists, reconstruct what the agent did: the order of the steps; how it located the
   asset; calls per tool and per source; failed, repeated or redundant calls and how it recovered;
   truncated results; guide reads and re-reads; context compactions; time and token cost; whether it
   followed the mandated EA -> Planning Data -> OSM order and the report format. Check that the
   report's statements are consistent with what the tools returned (as far as the snippets show).
   Where no trace exists, say so and infer only what the report shows, labelled as inferred.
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
2. "## Scope": a table of Report, Bid, Model, Run log (yes/no), Config (current/older/unknown).
3. "## Key findings": five to eight bullets, plus the five most valuable actions.
4. "## Comparison with the previous meta analysis" (only if one was given; otherwise omit it):
   one sentence naming the previous analysis and whether the runs are new; a table of Previous
   action, Status, Evidence and Effect; a short table of headline measures, previous vs now; and up
   to five bullets on new problems or regressions. Aim for under a page.
5. "## Part 1 - Agent actions and performance"
   - "### What the agent did": a per-report table (tool calls by source, errors, repeats, truncated
     results, compactions, duration, tokens/cost, whether it followed the order and format), then a
     short narrative of the typical workflow and how it varied between reports and models.
   - "### Problems observed": recurring problems, each with the reports it affects and evidence
     (timeline step, tool input or report quote).
   - "### Improving a repeat run": ranked, concrete changes, such as edits to the review system
     prompt (quote the wording to change and propose new wording), tool behaviour or descriptions,
     the guides, limits (max_tool_result_chars, wait times), caching, the model choice or
     pre-computed inputs. Give the expected benefit (accuracy, cost, time, reliability) and effort.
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
8. "## Method and limitations": inputs used and what could not be assessed.
9. "## Appendix - per-report notes": a short paragraph per report.

Rules: base every statement on the inputs and cite them (report name, timeline step or quote).
Separate what was observed from what was inferred. Never invent statistics, tool results or
quotes. Output only the Markdown analysis.
"""


# ---------------------------------------------------------------------------
# Configuration and file discovery
# ---------------------------------------------------------------------------

def load_pipeline_config() -> dict | None:
    if not PIPELINE_CONFIG_FILE.is_file():
        return None
    return json.loads(PIPELINE_CONFIG_FILE.read_text(encoding="utf-8"))


def pipeline_paths(config: dict | None) -> dict[str, Path]:
    paths = {**DEFAULT_PATHS, **((config or {}).get("paths") or {})}
    return {key: BASE_DIR / value for key, value in paths.items()}


def latest_reports(reports_dir: Path, count: int) -> list[Path]:
    """The `count` most recently modified reports, newest first."""
    reports = [p for p in reports_dir.glob("*.md") if p.is_file()]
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


def find_run_logs(report: Path, logs_dir: Path) -> tuple[Path | None, Path | None]:
    """The .log and .trace.jsonl main.py saved for this report (matched by name, then by trace content)."""
    log = logs_dir / f"{report.stem}.log"
    trace = logs_dir / f"{report.stem}.trace.jsonl"
    if trace.is_file():
        return (log if log.is_file() else None), trace
    # Fall back to the report name recorded in the trace, in case the report was renamed later.
    for candidate in logs_dir.glob("*.trace.jsonl"):
        for record in read_trace(candidate):
            if record.get("kind") == "run_end" and report.name in record.get("reports", []):
                log = candidate.with_name(candidate.name.removesuffix(".trace.jsonl") + ".log")
                return (log if log.is_file() else None), candidate
    return None, None


def find_bid(report: Path, trace_records: list[dict], inbox_dir: Path) -> Path | None:
    """The Bid Form behind a report: named in its trace, else the inbox file whose name prefixes the report's."""
    for record in trace_records:
        if record.get("kind") == "run_start":
            bid = inbox_dir / str(record.get("bid", ""))
            if bid.is_file():
                return bid
    candidates = [p for p in inbox_dir.glob("*.docx") if report.stem.startswith(p.stem)]
    return max(candidates, key=lambda p: len(p.stem)) if candidates else None


# ---------------------------------------------------------------------------
# Input preparation
# ---------------------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_text(path: Path) -> str:
    """Plain text of a .docx (paragraphs and table cells, one per line), using only the standard library."""
    with zipfile.ZipFile(path) as z:
        root = ElementTree.fromstring(z.read("word/document.xml"))
    lines = []
    for paragraph in root.iter(f"{_W}p"):
        text = "".join(node.text or "" for node in paragraph.iter() if node.tag in (f"{_W}t", f"{_W}tab"))
        if text.strip():
            lines.append(text.strip())
    return "\n".join(lines)


def _clip(text: Any, limit: int = SNIPPET_CHARS) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _clip_block(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n... [{len(text) - limit} characters omitted] ...\n{text[-half:]}"


def latest_meta_analysis(meta_dir: Path) -> Path | None:
    """The most recent meta_analysis_<timestamp>.md, if any."""
    analyses = sorted(meta_dir.glob("meta_analysis_*.md"))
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
    lines = markdown.splitlines()
    picked: list[str] = []
    level = 0  # heading level of the section being copied; 0 when not copying
    for line in lines:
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


def previous_meta_block(meta_dir: Path, current_hash: str | None, reports: list[Path]) -> tuple[str, Path | None]:
    """The <previous_meta_analysis> part of the request, or a note that there is none."""
    previous = latest_meta_analysis(meta_dir)
    if previous is None:
        return "<previous_meta_analysis>None available.</previous_meta_analysis>", None
    text = previous.read_text(encoding="utf-8", errors="replace")
    stamp = read_meta_stamp(text)
    excerpt = extract_sections(text, PREVIOUS_META_SECTIONS) or text
    previous_reports = set(stamp.get("reports") or [])
    overlap = sorted(previous_reports.intersection(r.name for r in reports))
    details = [
        f'file="{previous.name}"',
        f'review_config_hash="{stamp.get("review_config_hash", "unknown")}"',
        f'current_review_config_hash="{current_hash or "unknown"}"',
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


def _fmt_input(tool_input: Any) -> str:
    return _clip(json.dumps(tool_input, ensure_ascii=False), SNIPPET_CHARS)


def summarise_trace(records: list[dict], current_hash: str | None) -> str:
    """Compact statistics and a chronological timeline from one run's trace."""
    header: dict[str, Any] = {}
    tool_stats: dict[str, Counter] = defaultdict(Counter)
    tool_seconds: Counter = Counter()
    tool_chars: Counter = Counter()
    builtin_counts: Counter = Counter()
    files_read: Counter = Counter()
    call_signatures: Counter = Counter()
    first_source_use: dict[str, float] = {}
    model_usage: dict[str, float] = defaultdict(float)
    builtin_uses: dict[str, tuple[str, str]] = {}
    compactions = model_requests = 0
    timeline: list[str] = []

    for record in records:
        kind = record.get("kind")
        t = f"[{record.get('elapsed_s', 0):>7.1f}s]"
        if kind == "run_start":
            header.update(bid=record.get("bid"), model=record.get("model"),
                          config_hash=record.get("review_config_hash"), started=record.get("at"))
        elif kind == "run_outcome":
            header["outcome"] = record.get("outcome")
            header["stop_reason"] = record.get("stop_reason")
        elif kind == "run_error":
            header["error"] = record.get("error")
            timeline.append(f"{t} RUN ERROR: {_clip(record.get('error'))}")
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
            signature = name + json.dumps(record.get("input"), sort_keys=True)
            call_signatures[signature] += 1
            if call_signatures[signature] > 1:
                stats["repeats"] += 1
            source = TOOL_SOURCES.get(name) or name
            first_source_use.setdefault(source, record.get("elapsed_s", 0))
            if record.get("is_error"):
                outcome = "ERROR"
            elif record.get("truncated_for_agent"):
                outcome = "ok, TRUNCATED"
            else:
                outcome = "ok"
            repeat = " (REPEAT of an identical earlier call)" if call_signatures[signature] > 1 else ""
            timeline.append(
                f"{t} TOOL {name} {_fmt_input(record.get('input'))} -> {outcome}, "
                f"{record.get('result_chars', 0)} chars, {record.get('duration_s', 0)}s{repeat}: "
                f"{_clip(record.get('result', ''))}"
            )
        elif kind == "event":
            event = record.get("event") or {}
            etype = event.get("type")
            if etype == "user.message":
                timeline.append(f"{t} KICKOFF: {_clip(_text_of(event.get('content')), 600)}")
            elif etype == "agent.message":
                text = _text_of(event.get("content"))
                if text.strip():
                    timeline.append(f"{t} AGENT SAYS: {_clip(text)}")
            elif etype == "agent.tool_use":
                name = event.get("name", "?")
                tool_input = event.get("input") or {}
                builtin_counts[name] += 1
                if name == "read":
                    target = str(tool_input.get("file_path") or tool_input.get("path") or "?")
                    files_read[target] += 1
                    detail = target
                elif name == "bash":
                    detail = _clip(tool_input.get("command", ""))
                else:
                    detail = _fmt_input(tool_input)
                builtin_uses[event.get("id", "")] = (name, detail)
                timeline.append(f"{t} {name.upper()}: {detail}")
            elif etype == "agent.tool_result" and event.get("is_error"):
                name, detail = builtin_uses.get(event.get("tool_use_id", ""), ("?", ""))
                builtin_counts[f"{name} errors"] += 1
                timeline.append(f"{t} {name.upper()} FAILED: {_clip(_text_of(event.get('content')))}")
            elif etype == "agent.thread_context_compacted":
                compactions += 1
                timeline.append(f"{t} CONTEXT COMPACTED (earlier detail summarised)")
            elif etype == "span.model_request_end":
                model_requests += 1
                for key, value in (event.get("model_usage") or {}).items():
                    if isinstance(value, (int, float)):
                        model_usage[key] += value
            elif etype == "session.error":
                timeline.append(f"{t} SESSION ERROR: {_clip(event.get('error', event))}")
            elif etype == "session.status_terminated":
                timeline.append(f"{t} SESSION TERMINATED")

    duration = records[-1].get("elapsed_s") if records else None
    if not current_hash or not header.get("config_hash"):
        config_status = "unknown"
    else:
        config_status = "current" if header["config_hash"] == current_hash else "older"

    lines = [
        f"Bid: {header.get('bid')}; model: {header.get('model')}; started: {header.get('started')}",
        f"Config: {config_status} (trace hash {header.get('config_hash')}, current {current_hash})",
        f"Outcome: {header.get('outcome')} (stop reason: {header.get('stop_reason')}); "
        f"wall time: {duration}s; outputs: {header.get('outputs')}",
    ]
    if header.get("error"):
        lines.append(f"Run error: {_clip(header['error'])}")
    if header.get("usage"):
        lines.append(f"Session usage: {json.dumps(header['usage'])}")
    if header.get("stats"):
        lines.append(f"Session stats: {json.dumps(header['stats'])}")
    lines.append(f"Model requests: {model_requests}; summed usage: {json.dumps(dict(model_usage))}; "
                 f"context compactions: {compactions}")
    lines.append("Data-tool calls (calls / errors / truncated / identical repeats / total s / avg result chars):")
    for name, stats in sorted(tool_stats.items(), key=lambda item: -item[1]["calls"]):
        avg = tool_chars[name] // max(stats["calls"], 1)
        lines.append(f"  - {name} [{TOOL_SOURCES.get(name, '?')}]: {stats['calls']} / {stats['errors']} / "
                     f"{stats['truncated']} / {stats['repeats']} / {tool_seconds[name]:.1f} / {avg}")
    order = sorted(first_source_use.items(), key=lambda item: item[1])
    lines.append("First use of each source: " + ", ".join(f"{s} at {e}s" for s, e in order))
    lines.append(f"Built-in tool calls: {json.dumps(dict(builtin_counts))}")
    lines.append("Files read (times): " + (", ".join(f"{p} ({n})" for p, n in files_read.items()) or "none"))
    if len(timeline) > MAX_TIMELINE_STEPS:
        half = MAX_TIMELINE_STEPS // 2
        omitted = len(timeline) - MAX_TIMELINE_STEPS
        timeline = [*timeline[:half], f"... [{omitted} timeline steps omitted] ...", *timeline[-half:]]
    lines.append("Timeline:")
    lines.extend(timeline)
    return "\n".join(lines)


def build_request(count: int, compare: bool = True) -> tuple[str, list[dict], Path, Path | None]:
    """Assemble the user message for the `count` most recent reports.

    Returns (message, manifest, reports_meta dir, previous meta analysis used for the comparison).
    """
    config = load_pipeline_config()
    paths = pipeline_paths(config)
    if config is None:
        print(f"Note: {PIPELINE_CONFIG_FILE.name} not found - run main.py once to create it. "
              "Using the default folders, without the pipeline configuration.")
    current_hash = (config or {}).get("review_config_hash")

    reports = latest_reports(paths["reports"], count)
    manifest = []
    bundles = []
    for report in reports:
        log, trace = find_run_logs(report, paths["reports_meta"])
        records = read_trace(trace) if trace else []
        bid = find_bid(report, records, paths["inbox"])
        manifest.append({"report": report.name, "bid": bid.name if bid else None,
                         "run_log": log.name if log else None, "trace": trace.name if trace else None})

        parts = [f'<report_bundle name="{report.name}">',
                 f"<report>\n{report.read_text(encoding='utf-8', errors='replace')}\n</report>"]
        if bid:
            try:
                parts.append(f'<bid file="{bid.name}">\n{_clip_block(docx_text(bid), MAX_BID_CHARS)}\n</bid>')
            except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as e:
                parts.append(f'<bid file="{bid.name}">Could not read the bid: {e}</bid>')
        else:
            parts.append("<bid>Not found.</bid>")
        if log:
            log_text = log.read_text(encoding="utf-8", errors="replace")
            parts.append(f"<run_log>\n{_clip_block(log_text, MAX_LOG_CHARS)}\n</run_log>")
        else:
            parts.append("<run_log>Not available.</run_log>")
        if records:
            parts.append(f"<trace_summary>\n{summarise_trace(records, current_hash)}\n</trace_summary>")
        else:
            parts.append("<trace_summary>Not available (no trace for this report).</trace_summary>")
        parts.append("</report_bundle>")
        bundles.append("\n".join(parts))

    if config:
        # The builder agent only creates the guides, which are included separately.
        review_config = {k: v for k, v in config.items() if k != "agents"}
        review_config["review_agent"] = (config.get("agents") or {}).get("review")
        config_text = json.dumps(review_config, indent=1)
    else:
        config_text = "Not available."

    guide_names = (config or {}).get("context_files") or {}
    guides = [*guide_names.get("generated", []), *guide_names.get("user_provided", [])] or sorted(
        p.name for p in paths["context"].glob("*") if p.is_file()
    )
    guide_parts = [
        f'<guide file="{name}">\n{(paths["context"] / name).read_text(encoding="utf-8", errors="replace")}\n</guide>'
        for name in guides if (paths["context"] / name).is_file()
    ]

    if compare:
        previous_text, previous = previous_meta_block(paths["reports_meta"], current_hash, reports)
    else:
        previous_text, previous = "<previous_meta_analysis>None available.</previous_meta_analysis>", None

    message = "\n\n".join([
        f"Today is {datetime.now():%d %B %Y}. The meta model is {META_MODEL}. "
        f"Analyse these {len(reports)} report(s), newest first: "
        f"{', '.join(r.name for r in reports)}.",
        f"<pipeline_config>\n{config_text}\n</pipeline_config>",
        "<guides>\n" + ("\n".join(guide_parts) or "None available.") + "\n</guides>",
        *bundles,
        previous_text,
        "Write the meta analysis now.",
    ])
    return message, manifest, paths["reports_meta"], previous


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

def run_meta_analysis(count: int = NUM_REPORTS, dry_run: bool = False, compare: bool = True) -> Path | None:
    message, manifest, out_dir, previous = build_request(count, compare)
    review_config_hash = (load_pipeline_config() or {}).get("review_config_hash")
    if not manifest:
        print("No reports found - run main.py first.")
        return None

    print(f"\n=== Meta analysis of the {len(manifest)} most recent report(s) ===")
    for entry in manifest:
        has_logs = "with run log" if entry["trace"] else "no run log"
        has_bid = "bid found" if entry["bid"] else "bid missing"
        print(f"  - {entry['report']} ({has_logs}, {has_bid})")
    if previous:
        print(f"  Comparing with the previous meta analysis: {previous.name}")
    print(f"  Request size: about {len(message) // 4:,} tokens of input.")

    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if dry_run:
        target = out_dir / f"meta_request_{stamp}.txt"
        target.write_text(f"=== SYSTEM ===\n{META_SYSTEM_PROMPT}\n=== USER ===\n{message}", encoding="utf-8")
        print(f"Dry run - request saved to {target}")
        return target

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    print(f"  Asking {META_MODEL} for the analysis (this can take several minutes)...")
    started = time.monotonic()
    response = client.messages.create(
        model=META_MODEL,
        max_tokens=MAX_OUTPUT_TOKENS,
        system=META_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": message}],
        thinking={"type": "adaptive"},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    analysis = "\n".join(block.text for block in response.content if block.type == "text").strip()
    usage = response.usage
    print(f"  Done in {time.monotonic() - started:.0f}s: {usage.input_tokens:,} input and "
          f"{usage.output_tokens:,} output tokens.")
    if response.stop_reason == "max_tokens":
        print(f"! The analysis hit the {MAX_OUTPUT_TOKENS:,}-token output limit and may be cut short.")
    if not analysis:
        print("! The model returned no analysis.")
        return None

    target = out_dir / f"meta_analysis_{stamp}.md"
    # A hidden first line recording what this analysis covered, read by the next comparison.
    meta_stamp = json.dumps({
        "review_config_hash": review_config_hash,
        "reports": [entry["report"] for entry in manifest],
        "previous": previous.name if previous else None,
    })
    target.write_text(f"{META_STAMP_PREFIX} {meta_stamp} -->\n{analysis}\n", encoding="utf-8")
    print(f"Meta analysis saved to {target}")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "count", nargs="?", type=int, default=NUM_REPORTS,
        help=f"number of most recent reports to analyse (default {NUM_REPORTS})",
    )
    parser.add_argument("--dry-run", action="store_true", help="save the request to a file instead of calling the API")
    parser.add_argument(
        "--no-compare", action="store_true", help="don't compare with the previous meta analysis"
    )
    args = parser.parse_args()
    if args.count < 1:
        parser.error("count must be at least 1")
    try:
        run_meta_analysis(args.count, args.dry_run, compare=not args.no_compare)
    except anthropic.APIError as e:
        print(f"! Meta analysis failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
