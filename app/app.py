"""
Streamlit frontend for displaying FCRM moderation reports against corresponding bid forms.
Files are read from a Databricks Unity Catalog volume.
"""

import os
import io
import re
import html as html_lib
from difflib import SequenceMatcher
import streamlit as st
from dotenv import load_dotenv
import mammoth
from backend_helpers.utils import download_volume_tree
from backend_helpers.docx_preprocess import preprocess_docx


load_dotenv()

UC_VOLUME = os.environ["UC_VOLUME"]
FORMS_PATH = f"{UC_VOLUME}/UC3/inbox_2"
REPORTS_PATH = f"{UC_VOLUME}/UC3/reports_2"

# Fallback height (px) of side-by-side document / review panes. CSS below
# overrides this so panes fill viewport; each pane scrolls independently
PANE_HEIGHT = 700
# Vertical space (px) taken by everything above/below panes (title, nav, summary, footer)
PANE_VIEWPORT_OFFSET = 360
PANE_MIN_HEIGHT = 400
LOGO_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "ea_logo.png")

# Page config
st.set_page_config(
    layout="wide",
    page_title="PROTOTYPE - FCRM Moderation Agent"
)
st.title("FCRM Moderation Agent Prototype")

# Global styles + fixed footer
st.markdown(
    """
    <style>
        /* Panes fill viewport instead of a fixed pixel height */
        .st-key-pane_doc, .st-key-pane_review {
            height: max(__MIN_H__px, calc(100vh - __OFFSET__px)) !important;
        }
        .ref-tip {
            color: #1c64f2;
            cursor: help;
            border-bottom: 1px dotted #1c64f2;
        }
        .block-container { padding-bottom: 4rem; }
        .card-title {
            font-weight: 600;
            line-height: 1.4em;
            height: 4.2em;              /* exactly 3 lines */
            overflow: hidden;
            display: -webkit-box;
            -webkit-line-clamp: 3;
            -webkit-box-orient: vertical;
            word-break: break-word;
        }
        .custom-footer {
            position: fixed;
            bottom: 0;
            left: 0;
            width: 100%;
            background-color: #e0e0e0;
            color: #808080;
            text-align: center;
            padding: 10px 0;
            font-size: 13px;
            z-index: 9999;
            border-top: 1px solid #ddd;
        }
    </style>
    <div class="custom-footer">
        This tool uses AI. Always verify AI-generated information.
    </div>
    """.replace("__MIN_H__", str(PANE_MIN_HEIGHT)).replace("__OFFSET__", str(PANE_VIEWPORT_OFFSET)),
    unsafe_allow_html=True,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def list_docx_files(root: str) -> list[str]:
    """Return all .docx files under root as relative paths, in a stable order.

    This single ordered list drives BOTH file list view and
    Next/Previous navigation, so the two always agree.
    """
    files = []
    for current, dirs, names in os.walk(root):
        dirs.sort(key=str.casefold)  # in-place sort controls walk order
        for name in sorted(names, key=str.casefold):
            # skip Word lock/temp files such as "~$form.docx"
            if name.lower().endswith(".docx") and not name.startswith("~$"):
                files.append(os.path.relpath(os.path.join(current, name), root))
    return files


@st.cache_data(show_spinner=False)
def docx_to_html(path: str) -> str:
    """Convert a .docx file to an HTML string (cached per path)."""
    with open(path, "rb") as docx_file:
        data = docx_file.read()
    try:
        # Turn floating checkbox shapes / Wingdings ticks into inline ☒ / ☐ / ✓
        data = preprocess_docx(data)
    except Exception:
        pass  # fall back to the unmodified document
    result = mammoth.convert_to_html(io.BytesIO(data))
    html_str = result.value
    # Remove preamble where possible
    split_str = "before completing this form."
    if split_str in html_str:
        html_str = html_str.split(split_str, 1)[1]
        # Drop leftover inline/paragraph closers from removed preamble
        html_str = re.sub(r"^(\s*</(?:a|p|strong|em|span)>)+", "", html_str)
        # If cut landed inside a table, its opening tags were removed too;
        # restore them so remaining cells/rows still render as a bordered table
        deficit = len(re.findall(r"</table>", html_str)) - len(re.findall(r"<table\b", html_str))
        if deficit > 0:
            html_str = "<table><tbody><tr><td>" * deficit + html_str
    return html_str.strip()


EFFORT_ORDER = ["LOW", "MEDIUM", "HIGH"]
DEFAULT_EFFORT = "STANDARD"  # label for reports saved without an effort suffix

# Matches "<stem>_report_<EFFORT>.md" and legacy "<stem>_report.md" with no effort suffix)
_REPORT_RE = re.compile(
    r"^(?P<stem>.+?)(?:_(?P<e1>low|medium|high))?_report(?:_(?P<e2>low|medium|high))?$",
    re.IGNORECASE,
)


def _effort_sort_key(effort: str) -> int:
    return EFFORT_ORDER.index(effort) if effort in EFFORT_ORDER else -1


def index_reports(root: str) -> dict[str, dict[str, str]]:
    """Map a bid's file stem (lower-cased) to {effort level: absolute report path}."""
    reports: dict[str, dict[str, str]] = {}
    for current, _dirs, names in os.walk(root):
        for name in names:
            stem, ext = os.path.splitext(name)
            if ext.lower() != ".md":
                continue
            m = _REPORT_RE.match(stem)
            if not m:
                continue
            effort = (m.group("e1") or m.group("e2") or DEFAULT_EFFORT).upper()
            reports.setdefault(m.group("stem").casefold(), {})[effort] = os.path.join(current, name)
    # Order versions LOW -> MEDIUM -> HIGH
    return {
        k: dict(sorted(v.items(), key=lambda kv: _effort_sort_key(kv[0])))
        for k, v in reports.items()
    }


def find_report(rel_path: str) -> dict[str, str] | None:
    """Return {effort level: report path} for a bid form, or None if no reports exist."""
    stem = os.path.splitext(os.path.basename(rel_path))[0].casefold()
    return st.session_state.get("reports", {}).get(stem)


_HEADER_RE = re.compile(r"^(\s{0,3})(#{1,5})(?=\s)")


def demote_headers(markdown: str, levels: int = 1) -> str:
    """
    Add `levels` extra '#' to every ATX header (capped at h6), skipping fenced code blocks.
    Ensures report headers are displayed at an appropriate size on frontend.
    """
    out, in_fence = [], False
    for line in markdown.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        elif not in_fence:
            line = _HEADER_RE.sub(
                lambda m: m.group(1) + "#" * min(len(m.group(2)) + levels, 6), line, count=1
            )
        out.append(line)
    return "\n".join(out)


# --- Report parsing (verdict summary, Data Annex) ---------------------------
# Verdict label -> Streamlit badge colour
VERDICTS = {
    "Supported": "green",
    "Partly supported": "orange",
    "Not supported": "red",
    "Could not check": "gray",
}
_VERDICT_LOOKUP = {v.casefold(): v for v in VERDICTS}
_TAG_RE = re.compile(r"<[^>]+>")
_ANNEX_HEADER_RE = re.compile(r"^#{1,6}\s*Data Annex\b.*$", re.IGNORECASE | re.MULTILINE)
_REF_LINK_RE = re.compile(r"\[\[(\d+)\]\]\(#ref-\d+\)")


def _plain(cell: str) -> str:
    """Strip HTML tags and markdown emphasis from a table cell."""
    return _TAG_RE.sub("", cell).replace("*", "").replace("_", " ").strip()


def _split_row(line: str) -> list[str]:
    """Split a stripped markdown table line ('| a | b |') into trimmed cells."""
    return [c.strip() for c in line.strip("|").split("|")]


def _is_separator(cells: list[str]) -> bool:
    """True for a markdown table separator row such as '| --- | :-: |'."""
    return all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c)


def _table_rows(markdown: str):
    """Yield cells of every markdown table row (separator rows skipped)."""
    for line in markdown.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = _split_row(line)
        if _is_separator(cells):
            continue
        yield cells


# Leading verdict label, tolerating trailing commentary such as
# "Partly supported (risk exists, figure not confirmed)". Longer labels come first
# so "Not supported" / "Partly supported" aren't matched as plain "Supported".
_VERDICT_PREFIX_RE = re.compile(
    r"^\W*(" + "|".join(re.escape(v) for v in sorted(VERDICTS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


def parse_verdict(cell: str) -> str | None:
    """Return canonical verdict a cell starts with, or None."""
    m = _VERDICT_PREFIX_RE.match(_plain(cell))
    return _VERDICT_LOOKUP[m.group(1).casefold()] if m else None


def count_verdicts(markdown: str) -> dict[str, int]:
    """Count claim verdicts in report's tables, in VERDICTS order.

    Only tables with a "Verdict" header column are counted, and only that
    column is read, so free text elsewhere (e.g. "Supported by ...", or the
    Data Annex) isn't miscounted.
    """
    counts = dict.fromkeys(VERDICTS, 0)
    verdict_col: int | None = None
    in_table = False
    for line in markdown.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            in_table, verdict_col = False, None
            continue
        cells = _split_row(stripped)
        if _is_separator(cells):
            continue  # separator row
        if not in_table:  # header row of a new table
            in_table = True
            headers = [_plain(c).casefold() for c in cells]
            verdict_col = headers.index("verdict") if "verdict" in headers else None
            continue
        if verdict_col is None or verdict_col >= len(cells):
            continue
        verdict = parse_verdict(cells[verdict_col])
        if verdict:
            counts[verdict] += 1
    return counts


def split_annex(markdown: str) -> tuple[str, str | None]:
    """Split report into (body, Data Annex section). Annex is None if absent."""
    m = _ANNEX_HEADER_RE.search(markdown)
    if not m:
        return markdown, None
    return markdown[: m.start()].rstrip(), markdown[m.end():].strip()


ANNEX_HEADERS = ["Ref", "Source", "Data used"]
_SEPARATOR_RE = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$")


def normalise_annex(annex: str) -> str:
    """Turn the agent's Data Annex into a valid markdown table.

    The agent often writes bare rows such as
    '<a id="ref-1"></a>1 | Source | Data used' with no outer pipes, header or
    separator row, which st.markdown won't render as a table. Lines containing
    a pipe become table rows; a header/separator is added if missing. Any other
    lines (e.g. "Model used: ...") are kept below the table.
    """
    rows, other = [], []
    has_separator = False
    for line in annex.splitlines():
        s = line.strip()
        if not s:
            continue
        if "|" not in s:
            other.append(s)
            continue
        if _SEPARATOR_RE.match(s):
            has_separator = True
            continue
        cells = _split_row(s)
        rows.append(cells)

    if not rows:
        return annex

    # Keep an existing header row only if the agent supplied a separator
    if has_separator:
        header, rows = rows[0], rows[1:]
    else:
        header = ANNEX_HEADERS
    n_cols = max(len(header), *(len(r) for r in rows)) if rows else len(header)
    header = header + [""] * (n_cols - len(header))

    def fmt(cells: list[str]) -> str:
        cells = cells + [""] * (n_cols - len(cells))
        return "| " + " | ".join(cells) + " |"

    table = [fmt(header), "| " + " | ".join(["---"] * n_cols) + " |"]
    table += [fmt(r) for r in rows]
    return "\n".join(table) + ("\n\n" + "\n\n".join(other) if other else "")


def parse_annex(annex: str) -> dict[str, str]:
    """Map reference number -> 'Source — data used' tooltip text.

    Expects the output of normalise_annex.
    """
    refs = {}
    for cells in _table_rows(annex):
        if len(cells) < 2:
            continue
        num = re.search(r"(\d+)\s*$", _plain(cells[0]))
        if num:
            refs[num.group(1)] = " — ".join(_plain(c) for c in cells[1:3] if _plain(c))
    return refs


def link_refs(body: str, refs: dict[str, str]) -> str:
    """Make [[n]](#ref-n) links jump to the annex row, with a hover tooltip."""
    def repl(m: re.Match) -> str:
        n = m.group(1)
        tip = html_lib.escape(refs.get(n, "See Data Annex"), quote=True).replace("|", "&#124;")
        return f'<a class="ref-tip" href="#ref-{n}" title="{tip}">[{n}]</a>'
    return _REF_LINK_RE.sub(repl, body)


def verdict_summary(counts: dict[str, int]) -> str:
    """Markdown badge strip summarising verdict counts."""
    total = sum(counts.values())
    if not total:
        return ""
    badges = [f"**{total} claims checked**"]
    badges += [f":{VERDICTS[v]}-badge[{v}: {n}]" for v, n in counts.items() if n]
    return " &nbsp; ".join(badges)


# --- Agent recommendation ----------------------------------------------------
_RECOMMEND_HEADER_RE = re.compile(r"^#{1,6}\s*What we recommend\b.*$", re.IGNORECASE | re.MULTILINE)
_NEXT_HEADER_RE = re.compile(r"^#{1,6}\s", re.MULTILINE)
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__", re.DOTALL)
_NO_GUIDANCE_RE = re.compile(r"recommendation has not been provided", re.IGNORECASE)
# "**Possible verdict:** <verdict>. <reasons>" - the decision-tree verdict, up to the next paragraph
_POSSIBLE_VERDICT_RE = re.compile(
    r"(?:\*\*|__)?\s*Possible verdict\s*:?\s*(?:\*\*|__)?\s*:?\s*(.+?)(?:\n\s*\n|\Z)",
    re.IGNORECASE | re.DOTALL,
)
# Verdicts from the moderation decision tree, longest first so prefixes don't match early
TREE_VERDICTS = sorted([
    "Reject; submit to the debris screen programme",
    "Reject: S10 report required",
    "Approve or descope, depending on cost",
    "Approve, subject to sufficient evidence (from geodata)",
    "Approve, subject to sufficient evidence",
    "Reject or descope",
    "Reject: no moderation reason given",
], key=len, reverse=True)


def parse_recommendation(markdown: str) -> tuple[str, str, str] | None:
    """Extract the agent's recommendation from the "What we recommend" section.

    Returns (outcome, reasons, level) where level is "positive", "conditional",
    "negative" or "none", or None if the report has no recommendation at all.
    """
    m = _RECOMMEND_HEADER_RE.search(markdown)
    if not m:
        if _NO_GUIDANCE_RE.search(markdown):
            return "No recommendation", "The moderation guidance was not available to this review.", "none"
        return None
    rest = markdown[m.end():]
    nxt = _NEXT_HEADER_RE.search(rest)
    section = rest[: nxt.start()].strip() if nxt else rest.strip()
    if not section:
        return None

    bold = _BOLD_RE.search(section)
    verdict = _POSSIBLE_VERDICT_RE.search(section)
    if verdict:  # decision-tree verdict, e.g. "**Possible verdict:** Reject: S10 report required."
        text = re.sub(r"\s+", " ", _plain(verdict.group(1)))
        known = next((v for v in TREE_VERDICTS if text.casefold().startswith(v.casefold())), None)
        if known:
            outcome, reasons = known, text[len(known):]
        else:
            outcome, _, reasons = text.partition(". ")
    elif bold:
        outcome = (bold.group(1) or bold.group(2)).strip().rstrip(".:")
        reasons = section[bold.end():]
    else:  # no bold: fall back to the first sentence
        first, _, reasons = section.partition(".")
        outcome = first
    outcome = _plain(outcome).strip(" -–—").rstrip(".")
    reasons = re.sub(r"\s+", " ", _plain(reasons)).lstrip(" .:-–—").strip()

    o = outcome.casefold()
    if "not recommend" in o or "reject" in o or "refus" in o:
        level = "negative"
    elif any(k in o for k in ("subject to", "clarification", "condition", "descope")):
        level = "conditional"
    elif "recommend" in o or "approv" in o:
        level = "positive"
    else:
        level = "none"
    return outcome, reasons, level


def show_recommendation(rec: tuple[str, str, str]) -> None:
    """Render the recommendation as a coloured headline box."""
    outcome, reasons, level = rec
    text = f"**Agent recommendation: {outcome}**"
    if reasons:
        # Keep the headline short: first sentence of the reasoning only
        first = re.split(r"(?<=[.!?])\s", reasons, maxsplit=1)[0]
        text += f"  \n{first}"
    box = {"positive": st.success, "conditional": st.warning, "negative": st.error}.get(level, st.info)
    box(text)


# --- Claim -> bid form highlighting -----------------------------------------
# The agent adds a "Bid text" column with the verbatim passage each claim came from.
# We locate that passage in the bid's HTML, wrap it in <mark class="claim-N"> with an
# anchor id="claim-N", hide the column, and turn the Claim cell into a link to #claim-N.
# CSS :target / :has() then highlights the passage when the link is clicked - no JS needed.
_HTML_TOKEN_RE = re.compile(r"(<[^>]+>)")
_ELLIPSIS_RE = re.compile(r"…|\.\.\.")
MIN_MATCH_CHARS = 15  # normalised (alphanumeric-only) characters


def _norm_chars(text: str) -> str:
    """Lower-case alphanumerics only, so quotes, dashes, spacing and punctuation don't matter."""
    return "".join(c for c in text.lower() if c.isalnum())


class BidIndex:
    """Searchable normalised text of a bid's HTML, mapped back to the HTML text nodes."""

    def __init__(self, html: str):
        self.parts = _HTML_TOKEN_RE.split(html)  # even indexes: text, odd: tags
        self.plain: dict[int, str] = {}
        norm, self.index = [], []  # index[i] -> (part index, char index) of norm[i]
        for pi in range(0, len(self.parts), 2):
            plain = html_lib.unescape(self.parts[pi])
            self.plain[pi] = plain
            for ci, ch in enumerate(plain):
                c = ch.lower()
                if len(c) == 1 and c.isalnum():
                    norm.append(c)
                    self.index.append((pi, ci))
        self.norm = "".join(norm)
        self.labels: dict[int, list[set[int]]] = {}
        self.anchors: dict[tuple[int, int], list[int]] = {}

    def find(self, text: str) -> tuple[int, int] | None:
        """Return a (start, end) span in self.norm for text, or None.

        Tries an exact (normalised) match, then the longest ellipsis-separated fragment,
        then the longest common run if it covers at least 60% of the text.
        """
        q = _norm_chars(text)
        if len(q) < MIN_MATCH_CHARS:
            return None
        pos = self.norm.find(q)
        if pos >= 0:
            return pos, pos + len(q)
        frags = sorted((_norm_chars(f) for f in _ELLIPSIS_RE.split(text)), key=len, reverse=True)
        for frag in frags:
            if len(frag) >= MIN_MATCH_CHARS and (pos := self.norm.find(frag)) >= 0:
                return pos, pos + len(frag)
        m = SequenceMatcher(None, self.norm, q, autojunk=False).find_longest_match(
            0, len(self.norm), 0, len(q)
        )
        if m.size >= max(MIN_MATCH_CHARS, 0.6 * len(q)):
            return m.a, m.a + m.size
        return None

    def mark(self, claim_id: int, span: tuple[int, int]) -> None:
        """Label the HTML characters covered by span with claim_id."""
        start, end = span
        self.anchors.setdefault(self.index[start], []).append(claim_id)
        # Per text node, label everything between the first and last matched char
        by_part: dict[int, list[int]] = {}
        for pi, ci in self.index[start:end]:
            by_part.setdefault(pi, []).append(ci)
        for pi, cis in by_part.items():
            labels = self.labels.setdefault(pi, [set() for _ in self.plain[pi]])
            for ci in range(min(cis), max(cis) + 1):
                labels[ci].add(claim_id)

    def render(self) -> str:
        """Rebuild the HTML with <mark> highlights and claim anchors inserted."""
        out = list(self.parts)
        for pi, plain in self.plain.items():
            labels = self.labels.get(pi)
            anchors = {ci: ids for (p, ci), ids in self.anchors.items() if p == pi}
            if not labels and not anchors:
                continue
            labels = labels or [set() for _ in plain]
            pieces, ci = [], 0
            while ci < len(plain):
                for cid in anchors.get(ci, []):
                    pieces.append(f'<span id="claim-{cid}" class="claim-anchor"></span>')
                cur = labels[ci]
                end = ci + 1
                while end < len(plain) and labels[end] == cur and end not in anchors:
                    end += 1
                seg = html_lib.escape(plain[ci:end], quote=False)
                if cur:
                    classes = " ".join(f"claim-{c}" for c in sorted(cur))
                    seg = f'<mark class="claim-hl {classes}">{seg}</mark>'
                pieces.append(seg)
                ci = end
            out[pi] = "".join(pieces)
        return "".join(out)


def _claim_source(cell: str) -> str:
    """Text to search for when there is no Bid text column: the claim quote itself."""
    return _plain(cell).strip(" \"'“”‘’")


def link_claims(body: str, bid_html: str) -> tuple[str, str, list[int]]:
    """Link claims-table rows to their passages in the bid.

    Returns (report body with the Bid text column removed and Claim cells linked,
    bid HTML with highlights, list of claim ids that were found).
    """
    bid = BidIndex(bid_html)
    out, found = [], []
    in_table, claim_col, bid_col = False, None, None
    claim_id = 0
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            in_table, claim_col, bid_col = False, None, None
            out.append(line)
            continue
        cells = _split_row(stripped)
        is_sep = _is_separator(cells)
        if not in_table:  # header row
            in_table = True
            headers = [_plain(c).casefold() for c in cells]
            claim_col = next((i for i, h in enumerate(headers) if h.startswith("claim")), None)
            bid_col = headers.index("bid text") if "bid text" in headers else None
        elif claim_col is not None and not is_sep and claim_col < len(cells):
            source = cells[bid_col] if bid_col is not None and bid_col < len(cells) else ""
            span = bid.find(source) if source else None
            if span is None:  # older reports, or the verbatim text wasn't found
                span = bid.find(_claim_source(cells[claim_col]))
            if span is not None:
                claim_id += 1
                bid.mark(claim_id, span)
                found.append(claim_id)
                cells[claim_col] = (
                    f'<a class="claim-link" href="#claim-{claim_id}" '
                    f'title="Show in bid form">{cells[claim_col]}</a>'
                )
        if bid_col is not None and bid_col < len(cells):
            del cells[bid_col]
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out), bid.render(), found


def claim_highlight_css(claim_ids: list[int]) -> str:
    """CSS that highlights a claim's passage while its anchor is the URL target."""
    rules = [
        f".docx-view:has(#claim-{c}:target) mark.claim-{c} "
        "{ background: #ffd54f; box-shadow: 0 0 0 2px #ffb300; }"
        for c in claim_ids
    ]
    return "\n".join(rules)


def load_files(force: bool = False) -> None:
    """Download forms and reports once per session and cache file lists."""
    if force:
        st.session_state.pop("local_root", None)
        st.session_state.pop("files", None)
        st.session_state.pop("reports", None)
        st.session_state.current_index = None
    if "local_root" not in st.session_state:
        with st.spinner("Fetching bid form content..."):
            root = download_volume_tree(FORMS_PATH)
            st.session_state.local_root = root
            st.session_state.files = list_docx_files(root)
    if "reports" not in st.session_state:
        with st.spinner("Fetching reports..."):
            try:
                st.session_state.reports = index_reports(download_volume_tree(REPORTS_PATH))
            except Exception as e:  # reports folder missing/unreadable shouldn't block app
                st.session_state.reports = {}
                st.warning(f"Could not fetch reports: {e}")


def open_file(index: int) -> None:
    st.session_state.current_index = index


def go_previous() -> None:
    st.session_state.current_index -= 1


def go_next() -> None:
    st.session_state.current_index += 1


def go_back() -> None:
    st.session_state.current_index = None


def nav_bar(position: str, index: int, total: int, show_back: bool = True):
    """Back / Previous / Next buttons. `position` keeps widget keys unique.

    Returns right-most (spare) column so callers can place extra controls inline.
    """
    back_col, prev_col, next_col, _, extra_col = st.columns([1.2, 1, 1, 3, 3])
    if show_back:
        back_col.button("Back to list", key=f"back_{position}", on_click=go_back)
    prev_col.button(
        "Previous",
        key=f"prev_{position}",
        on_click=go_previous,
        disabled=index <= 0,
    )
    next_col.button(
        "Next",
        key=f"next_{position}",
        on_click=go_next,
        disabled=index >= total - 1,
    )
    return extra_col


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
if "current_index" not in st.session_state:
    st.session_state.current_index = None

try:
    load_files()
except Exception as e:
    st.error(f"An error occurred while fetching the file structure: {e}")
    st.stop()

files: list[str] = st.session_state.files
local_root: str = st.session_state.local_root

# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------
with st.sidebar:
    st.image(LOGO_PATH, use_container_width=True)
    st.divider()
    st.metric("Bid forms", len(files))
    n_reports = sum(find_report(f) is not None for f in files)
    st.metric("AI reviews available", n_reports)
    st.divider()
    st.button(
        "Refresh files",
        on_click=load_files,
        kwargs={"force": True},
        use_container_width=True,
    )

# ---------------------------------------------------------------------------
# Document view
# ---------------------------------------------------------------------------
index = st.session_state.current_index
if index is not None and 0 <= index < len(files):
    rel_path = files[index]

    st.header(os.path.basename(rel_path).replace('.docx', '').replace('_', ' '))
    # Filled once the report is loaded, so the recommendation sits just below the title
    recommendation_slot = st.container()
    st.caption(f"{rel_path}  ·  file {index + 1} of {len(files)}")
    version_col = nav_bar("top", index, len(files))

    # Report version selector, inline with navigation buttons
    versions = find_report(rel_path)
    report_path = None
    if versions:
        options = list(versions.keys())
        # Keep user's last choice when navigating, if this bid has that version
        previous = st.session_state.get("effort_choice")
        default = options.index(previous) if previous in options else len(options) - 1
        with version_col:
            choice = st.selectbox(
                "Report version (agent effort level)",
                options,
                index=default,
                format_func=lambda o: f"{o.title()} effort",
                key=f"effort_select_{index}",
                label_visibility="collapsed",
            )
        st.session_state.effort_choice = choice
        report_path = versions[choice]

    # Load report up front so verdict summary can sit above panes
    report_md, report_error = None, None
    if report_path is not None:
        try:
            with open(report_path, encoding="utf-8") as f:
                report_md = f.read()
        except Exception as e:
            report_error = e

    if report_md:
        rec = parse_recommendation(report_md)
        if rec:
            with recommendation_slot:
                show_recommendation(rec)

    # Convert the bid, then link report claims to passages in it (highlights both panes)
    bid_html, bid_error = None, None
    try:
        bid_html = docx_to_html(os.path.join(local_root, rel_path))
    except Exception as e:
        bid_error = e

    report_body, annex, refs, claim_ids = None, None, {}, []
    if report_md:
        report_body, annex = split_annex(report_md)
        annex = normalise_annex(annex) if annex else None
        refs = parse_annex(annex) if annex else {}
        if bid_html is not None:
            try:
                report_body, bid_html, claim_ids = link_claims(report_body, bid_html)
            except Exception:
                pass  # highlighting is best-effort; fall back to the unlinked report

    doc_col, review_col = st.columns(2, gap="medium")

    # One line above each pane (same height) so the two panes stay vertically aligned
    summary = verdict_summary(count_verdicts(report_md)) if report_md else ""
    with doc_col:
        st.markdown(
            "Click a claim in the review to highlight it in the form."
            if claim_ids else "&nbsp;",
            unsafe_allow_html=True,
        )
    with review_col:
        st.markdown(summary or "&nbsp;", unsafe_allow_html=True)

    # Each column gets its own independently scrollable container (height set by CSS)
    with doc_col:
        with st.container(height=PANE_HEIGHT, border=True, key="pane_doc"):
            st.subheader("Moderation Bid Form")
            if bid_error is not None:
                st.error(f"Could not display this document: {bid_error}")
            else:
                # Minimal styling so tables render sensibly; st.html renders the
                # HTML properly (unlike st.markdown, which mangles block-level HTML)
                st.html(
                    """
                    <style>
                        .docx-view table { border-collapse: collapse; margin: 0.5rem 0; }
                        .docx-view td, .docx-view th { border: 1px solid #888; padding: 4px 8px; }
                        .docx-view img { max-width: 100%; }
                        .docx-view mark.claim-hl {
                            background: transparent;
                            border-bottom: 2px dotted #ffb300;
                            padding: 0;
                            transition: background 0.3s;
                        }
                        .docx-view .claim-anchor { scroll-margin-top: 4rem; }
                    """ + claim_highlight_css(claim_ids) + """
                    </style>
                    <div class="docx-view">""" + bid_html + "</div>"
                )

    with review_col:
        with st.container(height=PANE_HEIGHT, border=True, key="pane_review"):
            st.subheader("AI-Generated Review")
            if report_error is not None:
                st.error(f"Could not display this review: {report_error}")
            elif report_md is None:
                st.info("No AI review is available for this bid form yet.")
            else:
                try:
                    body = report_body
                    if annex:
                        body += "\n\n# Data Annex\n\n" + annex
                    # unsafe_allow_html so claim/ref links and annex anchors (<a id="ref-1">) render
                    st.markdown(demote_headers(link_refs(body, refs)), unsafe_allow_html=True)
                except Exception as e:
                    st.error(f"Could not display this review: {e}")

    st.divider()
    nav_bar("bottom", index, len(files), show_back=False)

# ---------------------------------------------------------------------------
# File list view
# ---------------------------------------------------------------------------
else:
    st.session_state.current_index = None
    st.header("Bid Forms")

    if not files:
        st.info("No .docx files found in this folder.")
    else:
        st.info("Please select a form to view.")

        # Group files by folder, preserving navigation order
        groups: dict[str, list[tuple[int, str]]] = {}
        for i, rel_path in enumerate(files):
            groups.setdefault(os.path.dirname(rel_path), []).append((i, rel_path))

        N_COLS = 3
        for folder, items in groups.items():
            if folder:
                st.subheader(f"{folder.replace(os.sep, ' / ')}")
            # One st.columns call per row so cards line up horizontally
            for row_start in range(0, len(items), N_COLS):
                cols = st.columns(N_COLS, gap="medium")
                for col, (i, rel_path) in zip(cols, items[row_start : row_start + N_COLS]):
                    stem = os.path.splitext(os.path.basename(rel_path))[0]
                    has_report = find_report(rel_path) is not None
                    with col:
                        with st.container(border=True):
                            # Fixed-height title (up to 3 lines) so every card is same height
                            st.markdown(
                                f'<div class="card-title" title="{html_lib.escape(stem)}">'
                                f"{html_lib.escape(stem)}</div>",
                                unsafe_allow_html=True,
                            )
                            st.caption("AI review available" if has_report else "No AI review yet")
                            st.button(
                                "Open",
                                key=f"open_{i}",
                                on_click=open_file,
                                args=(i,),
                                type="primary" if has_report else "secondary",
                                use_container_width=True,
                            )