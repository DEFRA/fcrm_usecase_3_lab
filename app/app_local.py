"""Local version of app.py: reads bid forms and reports straight from disk (no Databricks).

Run with:  streamlit run app_local.py   (or simply: python app_local.py)
Defaults to <repo>/drop_folder; override with the LOCAL_DATA_DIR environment variable.
"""
import os
import sys
import re
import html as html_lib
from pathlib import Path
import streamlit as st
from dotenv import load_dotenv
import mammoth

# Started with plain `python app_local.py`: relaunch under the Streamlit server instead
if __name__ == "__main__":
    from streamlit import runtime

    if not runtime.exists():
        from streamlit.web import cli as stcli

        sys.argv = ["streamlit", "run", os.path.abspath(__file__), *sys.argv[1:]]
        sys.exit(stcli.main())

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_DATA_DIR = os.environ.get("LOCAL_DATA_DIR") or str(REPO_ROOT / "drop_folder")
FORMS_PATH = os.path.join(LOCAL_DATA_DIR, "inbox")
REPORTS_PATH = os.path.join(LOCAL_DATA_DIR, "reports")

# Height (px) of the side-by-side document / review panes
# Each pane scrolls independently once its content exceeds this height
PANE_HEIGHT = 700
LOGO_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "ea_logo.png")

# Page config
st.set_page_config(
    layout="wide",
    page_title="PROTOTYPE - FCRM Moderation Agent"
)
st.title("FCRM Moderation Agent Prototype")

# Footer
st.markdown(
    """
    <style>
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
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def list_docx_files(root: str) -> list[str]:
    """Return all .docx files under root as relative paths, in a stable order.

    This single ordered list drives BOTH the file list view and the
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
        result = mammoth.convert_to_html(docx_file)
    html_str = result.value
    # Remove preamble where possible
    split_str = "before completing this form."
    if split_str in html_str:
        html_str = html_str.split(split_str, 1)[1]
        # Drop leftover inline/paragraph closers from the removed preamble
        html_str = re.sub(r"^(\s*</(?:a|p|strong|em|span)>)+", "", html_str)
        # If the cut landed inside a table, its opening tags were removed too;
        # restore them so the remaining cells/rows still render as a bordered table
        deficit = len(re.findall(r"</table>", html_str)) - len(re.findall(r"<table\b", html_str))
        if deficit > 0:
            html_str = "<table><tbody><tr><td>" * deficit + html_str
    return html_str.strip()


EFFORT_ORDER = ["LOW", "MEDIUM", "HIGH"]
DEFAULT_EFFORT = "STANDARD"  # label for reports saved without a version suffix


def _version_label(suffix: str) -> str:
    """Turn the part of a report name after the bid stem into a version label.

    e.g. "_report" -> STANDARD, "_report_low" -> LOW, "_report-haiku" -> HAIKU,
    "_new_report_20261112-113006" -> NEW 20261112-113006, "_opus" -> OPUS.
    """
    tokens = [t for t in re.split(r"[_\s]+|(?<=report)-", suffix) if t]
    tokens = [t for t in tokens if t.casefold() != "report"]
    return " ".join(tokens).upper() or DEFAULT_EFFORT


def _version_sort_key(label: str) -> tuple[int, str]:
    if label == DEFAULT_EFFORT:
        return (0, "")
    if label in EFFORT_ORDER:
        return (1 + EFFORT_ORDER.index(label), "")
    return (len(EFFORT_ORDER) + 1, label)


def format_version(label: str) -> str:
    return f"{label.title()} effort" if label in EFFORT_ORDER else label.title()


def index_reports(root: str, bid_stems: list[str]) -> dict[str, dict[str, str]]:
    """Map a bid's file stem (lower-cased) to {version label: absolute report path}.

    A report belongs to the bid whose stem is the longest prefix of the report name,
    so variants such as "<stem>_new_report.md" or "<stem>_report-opus.md" are picked up.
    """
    stems = sorted({s.casefold() for s in bid_stems}, key=len, reverse=True)
    reports: dict[str, dict[str, str]] = {}
    for current, _dirs, names in os.walk(root):
        for name in names:
            stem, ext = os.path.splitext(name)
            if ext.lower() != ".md":
                continue
            folded = stem.casefold()
            bid = next(
                (s for s in stems if folded == s or folded.startswith(s + "_")), None
            )
            if bid is None:
                continue
            label = _version_label(stem[len(bid):])
            reports.setdefault(bid, {})[label] = os.path.join(current, name)
    return {
        k: dict(sorted(v.items(), key=lambda kv: _version_sort_key(kv[0])))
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
    Ensures report headers are displayed at an appropriate size on the frontend.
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


def load_files(force: bool = False) -> None:
    """Scan the local forms and reports folders once per session and cache the file lists."""
    if force:
        st.session_state.pop("local_root", None)
        st.session_state.pop("files", None)
        st.session_state.pop("reports", None)
        st.session_state.current_index = None
        docx_to_html.clear()  # paths don't change locally, so drop cached HTML of edited files
    if "local_root" not in st.session_state:
        if not os.path.isdir(FORMS_PATH):
            raise FileNotFoundError(f"Bid forms folder not found: {FORMS_PATH}")
        st.session_state.local_root = FORMS_PATH
        st.session_state.files = list_docx_files(FORMS_PATH)
    if "reports" not in st.session_state:
        if os.path.isdir(REPORTS_PATH):
            bid_stems = [
                os.path.splitext(os.path.basename(f))[0] for f in st.session_state.files
            ]
            st.session_state.reports = index_reports(REPORTS_PATH, bid_stems)
        else:  # missing reports folder shouldn't block the app
            st.session_state.reports = {}
            st.warning(f"Reports folder not found: {REPORTS_PATH}")


def open_file(index: int) -> None:
    st.session_state.current_index = index


def go_previous() -> None:
    st.session_state.current_index -= 1


def go_next() -> None:
    st.session_state.current_index += 1


def go_back() -> None:
    st.session_state.current_index = None


def nav_bar(position: str, index: int, total: int):
    """Back / Previous / Next buttons. `position` keeps widget keys unique.

    Returns the right-most (spare) column so callers can place extra controls inline.
    """
    back_col, prev_col, next_col, _, extra_col = st.columns([1.2, 1, 1, 3, 3])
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
    if st.session_state.current_index is not None:
        st.button("Back to list", key="back_sidebar", on_click=go_back, use_container_width=True)

# ---------------------------------------------------------------------------
# Document view
# ---------------------------------------------------------------------------
index = st.session_state.current_index
if index is not None and 0 <= index < len(files):
    rel_path = files[index]

    st.header(os.path.basename(rel_path).replace('.docx', '').replace('_', ' '))
    st.caption(f"{rel_path}  ·  file {index + 1} of {len(files)}")
    version_col = nav_bar("top", index, len(files))

    # Report version selector, inline with the navigation buttons
    versions = find_report(rel_path)
    report_path = None
    if versions:
        options = list(versions.keys())
        # Keep the user's last choice when navigating, if this bid has that version
        previous = st.session_state.get("effort_choice")
        default = options.index(previous) if previous in options else len(options) - 1
        with version_col:
            choice = st.selectbox(
                "Report version",
                options,
                index=default,
                format_func=format_version,
                key=f"effort_select_{index}",
                label_visibility="collapsed",
            )
        st.session_state.effort_choice = choice
        report_path = versions[choice]

    doc_col, review_col = st.columns(2, gap="medium")

    # Each column gets its own fixed-height, independently scrollable container
    with doc_col:
        with st.container(height=PANE_HEIGHT, border=True):
            st.subheader("Moderation Bid Form", )
            try:
                html = docx_to_html(os.path.join(local_root, rel_path))
                # Minimal styling so tables render sensibly; st.html renders the
                # HTML properly (unlike st.markdown, which mangles block-level HTML)
                st.html(
                    """
                    <style>
                        .docx-view table { border-collapse: collapse; margin: 0.5rem 0; }
                        .docx-view td, .docx-view th { border: 1px solid #888; padding: 4px 8px; }
                        .docx-view img { max-width: 100%; }
                    </style>
                    <div class="docx-view">""" + html + "</div>"
                )
            except Exception as e:
                st.error(f"Could not display this document: {e}")

    with review_col:
        with st.container(height=PANE_HEIGHT, border=True):
            st.subheader("AI-Generated Review")
            if report_path is None:
                st.info("No AI  review is available for this bid form yet.")
            else:
                try:
                    with open(report_path, encoding="utf-8") as f:
                        # Use unsafe_allow_html so the Data Annex anchors (<a id="ref-1">) render
                        st.markdown(demote_headers(f.read()), unsafe_allow_html=True)
                except Exception as e:
                    st.error(f"Could not display this review: {e}")

    st.divider()
    nav_bar("bottom", index, len(files))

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

        # Group files by folder, preserving the navigation order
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
                            # Fixed-height title (up to 3 lines) so every card is the same height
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