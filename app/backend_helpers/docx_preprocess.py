"""
Pre-process a .docx before mammoth converts it to HTML.

Bid forms draw checkboxes as small floating rectangle shapes (text boxes) with a Wingdings
tick inside. Mammoth drops the shape and emits the tick as a stray "ü" somewhere near the
label, so it's unclear which option was chosen. This module rewrites word/document.xml so:

- each checkbox shape is removed and replaced by an inline "☒" (ticked) or "☐" (empty)
  placed directly before the label it sits next to;
- remaining symbol-font characters (Wingdings ticks/crosses, <w:sym> elements) become
  their Unicode equivalents.

Other text boxes (e.g. free-text "If other please specify" boxes) are left alone, so
mammoth still extracts their text.

The "Reason for Moderation" tick boxes are also read from the preprocessed XML
(extract_moderation_reasons / preprocess_docx_with_reasons), so the ticked reasons can be
recorded and passed to the review agent alongside the form.
"""
from __future__ import annotations

import io
import re
import zipfile
from xml.etree import ElementTree as ET

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
V_NS = "urn:schemas-microsoft-com:vml"
W = f"{{{W_NS}}}"

CHECKED, UNCHECKED = "☒", "☐"
# Largest shape (EMU) treated as a checkbox: ~0.6 inch. Bigger boxes are real text boxes.
MAX_BOX_EMU = 550_000
EMU_PER_TWIP = 635
EMU_PER_PT = 12_700
DEFAULT_TEXT_WIDTH_EMU = 5_760_720  # ~6 inches, used outside tables

# Symbol-font private characters -> Unicode
SYMBOL_MAP = {
    "wingdings": {
        "\u00fc": "✓", "\u00fb": "✗", "\u00fd": "☒", "\u00fe": "☑",
        "\u00a8": "☐", "\u006f": "☐", "\u0078": "☒",
    },
    "wingdings 2": {"\u0050": "✓", "\u004f": "✗", "\u0053": "☒", "\u0054": "☒", "\u00a3": "☐"},
    "symbol": {"\u00d6": "√"},
}
TICK_TEXT = {"✓", "✔", "☑", "☒", "x", "X", "×", "✗", "✘", "\u00fc", "\u00fb", "\u00fd", "\u00fe"}
_LABEL_RE = re.compile(r"\S+(?: \S+)*")  # words separated by single spaces


def _run_font(run: ET.Element) -> str:
    f = run.find(f"{W}rPr/{W}rFonts")
    if f is None:
        return ""
    return " ".join(f.attrib.values()).lower()


def _symbol_table(font: str) -> dict[str, str] | None:
    for name in ("wingdings 2", "wingdings", "symbol"):  # longest name first
        if name in font:
            return SYMBOL_MAP[name]
    return None


def _box_text(shape_root: ET.Element) -> str:
    return "".join(t.text or "" for t in shape_root.iter(f"{W}t")).strip()


def _checkbox_info(run: ET.Element) -> tuple[float, bool] | None:
    """If the run holds a checkbox shape, return (x offset in EMU, checked)."""
    alt = run.find(f"{{{MC_NS}}}AlternateContent")
    if alt is not None:
        choice = alt.find(f"{{{MC_NS}}}Choice")
        anchor = next(choice.iter(f"{{{WP_NS}}}anchor"), None) if choice is not None else None
        if anchor is None:
            anchor = next(choice.iter(f"{{{WP_NS}}}inline"), None) if choice is not None else None
        if anchor is None:
            return None
        ext = anchor.find(f"{{{WP_NS}}}extent")
        if ext is None or int(ext.get("cx", "0")) > MAX_BOX_EMU or int(ext.get("cy", "0")) > MAX_BOX_EMU:
            return None
        if next(choice.iter(f"{W}txbxContent"), None) is None:
            return None
        text = _box_text(choice)
        pos = anchor.find(f"{{{WP_NS}}}positionH/{{{WP_NS}}}posOffset")
        x = float(pos.text) if pos is not None and pos.text else 0.0
    else:  # legacy VML-only shape
        pict = run.find(f"{W}pict")
        if pict is None or next(pict.iter(f"{W}txbxContent"), None) is None:
            return None
        shape = next((el for el in pict if el.tag.startswith(f"{{{V_NS}}}")), None)
        style = shape.get("style", "") if shape is not None else ""
        dims = dict(re.findall(r"(width|height|margin-left):(-?[\d.]+)pt", style))
        if float(dims.get("width", 999)) * EMU_PER_PT > MAX_BOX_EMU or \
                float(dims.get("height", 999)) * EMU_PER_PT > MAX_BOX_EMU:
            return None
        text = _box_text(pict)
        x = float(dims.get("margin-left", 0)) * EMU_PER_PT
    if text and text not in TICK_TEXT:
        return None  # a real text box with content
    return x, bool(text)


def _own_texts(p: ET.Element) -> list[ET.Element]:
    """<w:t> elements of a paragraph, excluding those inside text boxes."""
    inside = {id(t) for tx in p.iter(f"{W}txbxContent") for t in tx.iter(f"{W}t")}
    return [t for t in p.iter(f"{W}t") if id(t) not in inside]


def _insert_symbols(p: ET.Element, boxes: list[tuple[float, bool]], width_emu: float) -> None:
    """Insert ☒/☐ before the labels in paragraph p, matching boxes by horizontal position."""
    texts = _own_texts(p)
    full = "".join(t.text or "" for t in texts)
    labels = [m.start() for m in _LABEL_RE.finditer(full)]
    boxes = sorted(boxes)
    if not labels:
        # Nowhere sensible to put them: prepend all to the paragraph
        targets = [(0, b) for b in boxes]
    elif len(boxes) == len(labels):
        targets = list(zip(labels, boxes))
    else:
        # Estimate each label's x from its character position; pair greedily by distance
        n = max(len(full), 1)
        pairs = sorted(
            (abs(start / n * width_emu - x), li, bi)
            for li, start in enumerate(labels)
            for bi, (x, _) in enumerate(boxes)
        )
        used_l, used_b, targets = set(), set(), []
        for _, li, bi in pairs:
            if li not in used_l and bi not in used_b:
                used_l.add(li), used_b.add(bi)
                targets.append((labels[li], boxes[bi]))

    # Insert from the end so earlier offsets stay valid
    for offset, (_, checked) in sorted(targets, key=lambda t: t[0], reverse=True):
        symbol = (CHECKED if checked else UNCHECKED) + " "
        if not texts:
            r = ET.SubElement(p, f"{W}r")
            t = ET.SubElement(r, f"{W}t")
            t.text = symbol
            texts = [t]
            continue
        pos = 0
        for t in texts:
            length = len(t.text or "")
            if offset <= pos + length:
                i = offset - pos
                t.text = (t.text or "")[:i] + symbol + (t.text or "")[i:]
                t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                break
            pos += length


def _break_before_labels(p: ET.Element) -> None:
    """Put each label group of a checkbox line on its own line.

    Labels are runs of words separated by 2+ spaces (Word layout padding). A <w:br/>
    is inserted before every label except the first; mammoth renders it as <br />.
    """
    texts = _own_texts(p)
    full = "".join(t.text or "" for t in texts)
    starts = [m.start() for m in _LABEL_RE.finditer(full)][1:]
    if not starts:
        return
    parent = {c: r for r in p.iter(f"{W}r") for c in r}
    for offset in reversed(starts):
        pos = 0
        for t in texts:
            text = t.text or ""
            if pos <= offset < pos + len(text):
                run = parent.get(t)
                if run is None:
                    break
                i = offset - pos
                idx = list(run).index(t)
                before, after = text[:i].rstrip(), text[i:]
                t.text = after
                br = ET.Element(f"{W}br")
                run.insert(idx, br)
                if before:
                    t_before = ET.Element(f"{W}t")
                    t_before.text = before
                    t_before.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    run.insert(idx, t_before)
                break
            pos += len(text)


def _cell_width(p: ET.Element, parents: dict) -> float:
    node = p
    while node is not None and node.tag != f"{W}tc":
        node = parents.get(node)
    if node is not None:
        w = node.find(f"{W}tcPr/{W}tcW")
        if w is not None and w.get(f"{W}type", "dxa") == "dxa":
            try:
                return float(w.get(f"{W}w")) * EMU_PER_TWIP
            except (TypeError, ValueError):
                pass
    return DEFAULT_TEXT_WIDTH_EMU


def _fix_symbol_fonts(root: ET.Element) -> None:
    """Map Wingdings/Symbol characters and <w:sym> elements to Unicode."""
    for run in root.iter(f"{W}r"):
        table = _symbol_table(_run_font(run))
        if table:
            for t in run.iter(f"{W}t"):
                if t.text:
                    t.text = "".join(table.get(c, c) for c in t.text)
        for sym in list(run.findall(f"{W}sym")):
            font = (sym.get(f"{W}font") or "").lower()
            code = int(sym.get(f"{W}char", "0"), 16)
            ch = chr(code - 0xF000 if code >= 0xF000 else code)
            table = _symbol_table(font) or {}
            idx = list(run).index(sym)
            run.remove(sym)
            t = ET.Element(f"{W}t")
            t.text = table.get(ch, ch)
            run.insert(idx, t)


def preprocess_document_xml(xml: bytes) -> bytes:
    # Keep the original namespace prefixes when re-serialising
    for _, (prefix, uri) in ET.iterparse(io.BytesIO(xml), events=("start-ns",)):
        try:
            ET.register_namespace(prefix, uri)
        except ValueError:
            pass
    root = ET.fromstring(xml)
    parents = {c: p for p in root.iter() for c in p}

    in_txbx = {id(p) for tx in root.iter(f"{W}txbxContent") for p in tx.iter(f"{W}p")}
    paras = [p for p in root.iter(f"{W}p") if id(p) not in in_txbx]

    for i, p in enumerate(paras):
        boxes = []
        for run in [r for r in p if r.tag == f"{W}r"]:
            info = _checkbox_info(run)
            if info is not None:
                boxes.append(info)
                p.remove(run)
        if not boxes:
            continue
        # Boxes are anchored either in the label's own paragraph or in the (empty)
        # paragraph just above it; place them in the first paragraph with label text
        target = p
        if not "".join(t.text or "" for t in _own_texts(p)).strip():
            for nxt in paras[i + 1:i + 3]:
                if "".join(t.text or "" for t in _own_texts(nxt)).strip():
                    target = nxt
                    break
        _insert_symbols(target, boxes, _cell_width(target, parents))
        _break_before_labels(target)

    _fix_symbol_fonts(root)
    return ET.tostring(root, encoding="UTF-8", xml_declaration=True)


def preprocess_docx(data: bytes) -> bytes:
    """Return a copy of the .docx bytes with checkboxes and symbol fonts converted."""
    return preprocess_docx_with_reasons(data)[0]


def preprocess_docx_with_reasons(data: bytes) -> tuple[bytes, dict]:
    """Preprocess the .docx and extract its "Reason for Moderation" tick boxes in one pass.

    Returns (preprocessed .docx bytes, moderation reasons as returned by extract_moderation_reasons).
    """
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    reasons: dict = _empty_reasons()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            content = src.read(item.filename)
            if item.filename == "word/document.xml":
                content = preprocess_document_xml(content)
                reasons = extract_moderation_reasons_from_xml(content)
            dst.writestr(item, content)
    return out.getvalue(), reasons


# --- Reason for Moderation extraction -------------------------------------------------------

# Canonical tick-box options on the Bid Form, matched loosely against the label text.
MODERATION_REASONS = {
    "Statutory Requirement": re.compile(r"statutory", re.I),
    "Time Constrained": re.compile(r"time[\s\-‑]*constrain", re.I),
    "Contribution": re.compile(r"contribution", re.I),
    "Legal Agreement": re.compile(r"legal\s+agreement", re.I),
    "Health & Safety": re.compile(r"health\s*(&|and)\s*safety|h\s*&\s*s\b", re.I),
    "Other": re.compile(r"\bother\b", re.I),
}
_SECTION_START_RE = re.compile(r"reasons?\s+for\s+moderation", re.I)
_SECTION_END_RE = re.compile(r"evidence|justification|requirement\s+to\s+undertake|background", re.I)
_SECTION_MAX_LINES = 20
_BOX_RE = re.compile(r"([☒☑✓✔☐])\s*([^☒☑✓✔☐\n]*)")
_TICKED = {"☒", "☑", "✓", "✔"}
_OTHER_TEXT_RE = re.compile(r"(?:please\s+)?specify\)?\s*[:\-]?\s*(.+)", re.I)


def _empty_reasons() -> dict:
    return {"found": False, "ticked": [], "unticked": [], "other_text": "", "raw": ""}


def _paragraph_lines(p: ET.Element) -> tuple[str, list[str]]:
    """Text of a paragraph (with <w:br/> as newlines and form checkboxes as symbols), plus the
    text of any non-checkbox text boxes it contains."""
    inside = {id(el) for tx in p.iter(f"{W}txbxContent") for el in tx.iter()}
    parts: list[str] = []
    for el in p.iter():
        if id(el) in inside:
            continue
        if el.tag == f"{W}t":
            parts.append(el.text or "")
        elif el.tag in (f"{W}br", f"{W}cr"):
            parts.append("\n")
        elif el.tag == f"{W}tab":
            parts.append(" ")
        elif el.tag == f"{W}checkBox":  # legacy form-field checkbox
            val = el.find(f"{W}checked")
            if val is None:
                val = el.find(f"{W}default")
            ticked = val is not None and val.get(f"{W}val", "1") not in ("0", "false")
            parts.append(CHECKED if ticked else UNCHECKED)
    boxes = []
    for tx in p.iter(f"{W}txbxContent"):
        text = " ".join("".join(t.text or "" for t in q.iter(f"{W}t")).strip() for q in tx.iter(f"{W}p")).strip()
        if text and text not in TICK_TEXT:
            boxes.append(" ".join(text.split()))
    return "".join(parts), list(dict.fromkeys(boxes))  # text boxes may repeat (mc:Choice/Fallback)


def extract_moderation_reasons_from_xml(xml: bytes) -> dict:
    """Read the "Reason for Moderation" tick boxes from a *preprocessed* word/document.xml.

    Returns {"found": bool, "ticked": [...], "unticked": [...], "other_text": str, "raw": str},
    where ticked/unticked hold canonical option names (see MODERATION_REASONS) and raw is the
    section text as it appears in the form.
    """
    root = ET.fromstring(xml)
    in_txbx = {id(p) for tx in root.iter(f"{W}txbxContent") for p in tx.iter(f"{W}p")}
    paras = [p for p in root.iter(f"{W}p") if id(p) not in in_txbx]
    lines = [_paragraph_lines(p) for p in paras]

    start = next((i for i, (text, _) in enumerate(lines) if _SECTION_START_RE.search(text)), None)
    result = _empty_reasons()
    if start is None:
        return result
    result["found"] = True

    section: list[str] = []
    box_texts: list[str] = []
    for i, (text, boxes) in enumerate(lines[start:start + _SECTION_MAX_LINES]):
        # The heading may share a line with the boxes, so only stop on later paragraphs.
        if i > 0 and _SECTION_END_RE.search(text) and not _BOX_RE.search(text):
            break
        if text.strip():
            section.append(text.strip())
        box_texts.extend(boxes)
    result["raw"] = "\n".join(section)

    ticked: list[str] = []
    unticked: list[str] = []
    other_text = ""
    for symbol, label in _BOX_RE.findall(result["raw"]):
        label = " ".join(label.split())
        name = next((n for n, rx in MODERATION_REASONS.items() if rx.search(label)), label or "Unlabelled")
        (ticked if symbol in _TICKED else unticked).append(name)
        if name == "Other":
            m = _OTHER_TEXT_RE.search(label)
            if m and not re.fullmatch(r"[\s_.\[\]]*", m.group(1)):
                other_text = m.group(1).strip()
    if not other_text and box_texts:
        other_text = " ".join(box_texts)

    result["ticked"] = list(dict.fromkeys(ticked))
    result["unticked"] = [n for n in dict.fromkeys(unticked) if n not in result["ticked"]]
    result["other_text"] = other_text
    return result


def extract_moderation_reasons(data: bytes) -> dict:
    """Moderation reasons ticked on a .docx Bid Form (see extract_moderation_reasons_from_xml)."""
    return preprocess_docx_with_reasons(data)[1]


def format_moderation_reasons(reasons: dict) -> str:
    """Plain-text summary of extracted moderation reasons, for an LLM prompt."""
    if not reasons.get("found"):
        return ("No \"Reason for Moderation\" section was found in the form; work out the reasons "
                "from the bid text.")
    ticked = ", ".join(reasons["ticked"]) or "none detected"
    lines = [f"Ticked: {ticked}."]
    if reasons["unticked"]:
        lines.append(f"Not ticked: {', '.join(reasons['unticked'])}.")
    if reasons["other_text"]:
        lines.append(f"\"Other\" text: \"{reasons['other_text']}\".")
    if not reasons["ticked"]:
        lines.append("No ticked box could be read; check the section text below and the bid itself.")
    lines.append(f"Section as extracted:\n{reasons['raw']}")
    return "\n".join(lines)
