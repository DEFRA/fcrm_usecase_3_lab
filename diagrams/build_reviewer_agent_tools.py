"""Build a Transform-style slide showing how the reviewer agent in main_databricks_gpt.py uses its tools.

Usage: py build_reviewer_agent_tools.py <out.pptx>

Each tool row carries an owner badge. If a logo file exists at logos/<owner key>.png (or .jpg), it is
used in place of the text badge; see OWNERS below for the keys.
"""
import sys
from pathlib import Path

from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_CONNECTOR
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.oxml.ns import qn
from lxml import etree

OUT = sys.argv[1]
LOGO_DIR = Path(__file__).parent / "logos"

GREY = RGBColor(0x33, 0x33, 0x33)
ORANGE = RGBColor(0xEB, 0x67, 0x1B)
NAVY = RGBColor(0x21, 0x3D, 0x59)
PURPLE = RGBColor(0x67, 0x3D, 0x8A)
TEAL = RGBColor(0x3E, 0x70, 0x70)
SKY = RGBColor(0x61, 0x9C, 0xBA)
STONE = RGBColor(0xCC, 0xC8, 0xC4)
MIST = RGBColor(0xCB, 0xD9, 0xDA)
HAIR = RGBColor(0xE6, 0xE3, 0xDF)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
FONT = "Open Sans"

# Owner key -> label shown when no logo file is present.
OWNERS = {
    "ours": "Our code",
    "databricks": "Databricks",
    "openai": "OpenAI",
    "postcodes_io": "postcodes.io",
    "nominatim": "Nominatim",
    "environment_agency": "Environment Agency",
    "planning_data": "Planning Data",
    "historic_england": "Historic England",
    "nextgis": "NextGIS",
    "openstreetmap": "OpenStreetMap",
}

prs = Presentation()
prs.slide_width = Emu(12192000)
prs.slide_height = Emu(6858000)
slide = prs.slides.add_slide(prs.slide_layouts[6])  # blank


def no_shadow(shape):
    sppr = shape._element.spPr
    if sppr.find(qn("a:effectLst")) is None:
        etree.SubElement(sppr, qn("a:effectLst"))


def box(x, y, w, h, fill=None, line=None, shape=MSO_SHAPE.RECTANGLE, line_w=1.0):
    s = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    if fill is None:
        s.fill.background()
    else:
        s.fill.solid()
        s.fill.fore_color.rgb = fill
    if line is None:
        s.line.fill.background()
    else:
        s.line.color.rgb = line
        s.line.width = Pt(line_w)
    no_shadow(s)
    s.text_frame.text = ""
    return s


def text(x, y, w, h, runs, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, spacing=None):
    """runs: list of paragraphs; each paragraph is a list of (text, size, bold, color)."""
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(0)
    tf.margin_top = tf.margin_bottom = Inches(0)
    tf.vertical_anchor = anchor
    for i, para in enumerate(runs):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        if spacing:
            p.space_after = Pt(spacing)
        for t, size, bold, color in para:
            r = p.add_run()
            r.text = t
            r.font.name = FONT
            r.font.size = Pt(size)
            r.font.bold = bold
            r.font.color.rgb = color
    return tb


def arrow(x1, y1, x2, y2, color=GREY, width=1.75):
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    c.line.color.rgb = color
    c.line.width = Pt(width)
    tail = etree.SubElement(c.line._get_or_add_ln(), qn("a:tailEnd"))
    tail.set("type", "triangle")
    tail.set("w", "med")
    tail.set("len", "med")
    return c


def number_dot(x, y, n, d=0.3):
    s = box(x, y, d, d, fill=GREY, shape=MSO_SHAPE.OVAL)
    tf = s.text_frame
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = str(n)
    r.font.name = FONT
    r.font.size = Pt(12)
    r.font.bold = True
    r.font.color.rgb = WHITE


def logo_file(key):
    for ext in (".png", ".jpg", ".jpeg"):
        f = LOGO_DIR / f"{key}{ext}"
        if f.is_file():
            return f
    return None


BADGE_W, BADGE_H = 1.2, 0.3


def badge(x, y, key, w=BADGE_W, h=BADGE_H, on_dark=False, with_label=True):
    """Owner logo fitted into a w x h slot, or a text pill when no logo is saved.

    Logos sit right-aligned on light cards; on a dark background they get a white pill behind them.
    A near-square logo (an icon with no wordmark) gets the owner's name beside it when with_label is set.
    """
    f = logo_file(key)
    if f is not None:
        if on_dark:
            pill = box(x, y, w, h, fill=WHITE, shape=MSO_SHAPE.ROUNDED_RECTANGLE)
            pill.adjustments[0] = 0.5
            x, y, w, h = x + 0.1, y + 0.05, w - 0.2, h - 0.1
        pic = slide.shapes.add_picture(str(f), Inches(x), Inches(y))
        ratio = pic.width / pic.height
        pic.name = f"Logo: {OWNERS[key]}"
        pic._element.nvPicPr.cNvPr.set("descr", f"{OWNERS[key]} logo")
        if ratio < 1.6 and with_label:
            ph = h
            pic.width, pic.height = Inches(ph * ratio), Inches(ph)
            pic.left, pic.top = Inches(x), Inches(y)
            label = text(x + ph * ratio + 0.05, y, w - ph * ratio - 0.05, h,
                         [[(OWNERS[key], 11, False, GREY)]], anchor=MSO_ANCHOR.MIDDLE)
            label.text_frame.word_wrap = False
            return pic
        if ratio >= w / h:
            pw, ph = w, w / ratio
        else:
            pw, ph = h * ratio, h
        pic.width, pic.height = Inches(pw), Inches(ph)
        left = x + (w - pw) / 2 if on_dark else x + w - pw
        pic.left, pic.top = Inches(left), Inches(y + (h - ph) / 2)
        return pic
    s = box(x, y, w, h, fill=MIST if key == "ours" else WHITE, line=None if key == "ours" else STONE,
            shape=MSO_SHAPE.ROUNDED_RECTANGLE)
    s.adjustments[0] = 0.5
    tf = s.text_frame
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.word_wrap = False
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = OWNERS[key]
    r.font.name = FONT
    r.font.size = Pt(11)
    r.font.bold = False
    r.font.color.rgb = GREY
    s.name = f"Badge: {OWNERS[key]}"
    return s


TOOL_ROW = 0.46


def tool_card(x, y, w, title, accent, tools, number=None, owner=None, badge_w=BADGE_W):
    """White card with a coloured left bar, a title line and one row per tool (name, purpose, owner).

    `owner` is the organisation behind the whole card: its logo sits on the title line when a logo file
    is saved (the title already names it otherwise). A row's own owner gets a badge on that row; None
    means the card owner.
    """
    h = 0.42 + TOOL_ROW * len(tools) + 0.1
    box(x, y, w, h, fill=WHITE, line=HAIR)
    box(x, y, 0.09, h, fill=accent)
    tx = x + 0.24
    if number is not None:
        number_dot(tx, y + 0.1, number)
        tx += 0.4
    text(tx, y + 0.11, w - (tx - x) - 0.1, 0.3, [[(title, 13, True, accent)]], anchor=MSO_ANCHOR.MIDDLE)
    if owner and logo_file(owner):
        badge(x + w - 0.12 - badge_w, y + 0.11, owner, w=badge_w, h=0.32, with_label=False)
    ty = y + 0.5
    for name, desc, row_owner in tools:
        text_w = w - 0.34 - ((badge_w + 0.08) if row_owner else 0)
        text(x + 0.24, ty, text_w, TOOL_ROW, [[(name, 11, True, GREY)], [(desc, 11, False, GREY)]])
        if row_owner:
            badge(x + w - 0.12 - badge_w, ty + 0.06, row_owner, w=badge_w)
        ty += TOOL_ROW
    return h


# ---- decorative brand circle (orange is only ever a circle) ----
box(11.55, -1.15, 2.6, 2.6, fill=ORANGE, shape=MSO_SHAPE.OVAL)

# ---- headline with a single orange underline word ----
text(0.6, 0.45, 10.6, 0.6, [[("How the agent ", 32, True, GREY), ("checks", 32, True, GREY),
                              (" a bid", 32, True, GREY)]])
box(3.96, 1.02, 1.49, 0.07, fill=ORANGE)  # under "checks"
text(0.6, 1.25, 10.8, 0.35, [[(
    "A model on Databricks reads the bid. Our notebook runs every tool, so API keys stay with us.",
    15, False, GREY)]])

TOP = 1.78  # column headers
CARD_TOP = 2.2
BOTTOM = 6.75

AX, AW = 0.6, 2.0
BX, BW = 3.0, 2.3
C1X, C1W = 5.85, 3.3
C2X, C2W = 9.3, 3.43


def header(x, w, label):
    text(x, TOP, w, 0.3, [[(label.upper(), 11, True, GREY)]])
    box(x, TOP + 0.28, w, 0.02, fill=STONE)


header(AX, AW, "Unity Catalog volume")
header(BX, BW, "Databricks notebook")
header(C1X, C2X + C2W - C1X, "Data tools the notebook runs for the agent")


def io_card(y, h, title, body, accent=GREY):
    box(AX, y, AW, h, fill=WHITE, line=HAIR)
    box(AX, y, 0.09, h, fill=accent)
    text(AX + 0.22, y + 0.12, AW - 0.3, h - 0.2,
         [[(title, 13, True, GREY)], [(body, 11, False, GREY)]], spacing=2)


io_card(CARD_TOP, 1.1, "Bid form", "A .docx in the inbox folder; its text goes to the agent")
io_card(CARD_TOP + 1.3, 1.75, "Reference guides",
        "Data guides, OSM tag catalogue, moderation guidance and decision tree")
REPORT_Y = CARD_TOP + 3.25
io_card(REPORT_Y, BOTTOM - REPORT_Y, "Review report",
        "Saved to reports and logged in a history table. Code adds data credits", accent=SKY)

# ---- the agent ----
box(BX, CARD_TOP, BW, BOTTOM - CARD_TOP, fill=GREY)
IX, IW = BX + 0.22, BW - 0.4
text(IX, CARD_TOP + 0.2, IW, 0.9, [
    [("Reviewer agent", 16, True, WHITE)],
    [("gpt-oss-120b through the Databricks AI Gateway", 11, False, WHITE)],
], spacing=2)
badge(IX, CARD_TOP + 0.95, "openai", w=0.88, h=0.38, on_dark=True)
badge(IX + IW - 0.88, CARD_TOP + 0.95, "databricks", w=0.88, h=0.38, on_dark=True)
text(IX, CARD_TOP + 1.5, IW, BOTTOM - CARD_TOP - 1.6, [
    [("Workspace tools", 12, True, WHITE)],
    [("list_files, read_file, write_file", 11, False, WHITE)],
    [("Read the guides, save the report", 11, False, WHITE)],
    [("", 4, False, WHITE)],
    [("Its job", 12, True, WHITE)],
    [("Find the asset", 11, False, WHITE)],
    [("Check claims with EA, Planning Data, then OSM", 11, False, WHITE)],
    [("Recommend an outcome from our guidance", 11, False, WHITE)],
    [("", 4, False, WHITE)],
    [("Prompted again if it skips EA or Planning Data", 11, False, STONE)],
], spacing=2)

arrow(AX + AW, CARD_TOP + 0.55, BX, CARD_TOP + 0.55)
arrow(AX + AW, CARD_TOP + 2.15, BX, CARD_TOP + 2.15)
arrow(BX, REPORT_Y + 0.65, AX + AW, REPORT_Y + 0.65)

# ---- data tools ----
arrow(BX + BW, 3.55, C1X, 3.55)
arrow(C1X, 3.85, BX + BW, 3.85)
text(BX + BW, 3.1, C1X - BX - BW, 0.4, [[("call", 11, False, GREY)]], align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.BOTTOM)
text(BX + BW, 3.9, C1X - BX - BW, 0.3, [[("result", 11, False, GREY)]], align=PP_ALIGN.CENTER)

y = CARD_TOP
y += tool_card(C1X, y, C1W, "Locate and measure", SKY, [
    ("os_grid_to_latlon", "Grid ref to map point", "ours"),
    ("lookup_postcode", "Postcode to location", "postcodes_io"),
    ("geocode_place", "Finds named places", "nominatim"),
    ("reverse_geocode", "Checks council area", "postcodes_io"),
    ("distance_to_features", "Distance to features", "ours"),
    ("measure_distance", "Point to point", "ours"),
], badge_w=1.15) + 0.15
box(C1X, y, C1W, BOTTOM - y, fill=MIST)
text(C1X + 0.22, y + 0.12, C1W - 0.4, BOTTOM - y - 0.2, [
    [("If a source is down", 12, True, GREY)],
    [("The agent retries twice, then uses another source and flags it", 11, False, GREY)],
], spacing=2)

y = CARD_TOP
y += tool_card(C2X, y, C2W, "Environment Agency", NAVY, [
    ("ea_data_api_get", "Flood defences, zones and past floods", None),
    ("properties_at_risk", "Homes at flood risk nearby", None),
], number=1, owner="environment_agency") + 0.12
y += tool_card(C2X, y, C2W, "Planning designations", TEAL, [
    ("planning_data_api_get", "Planning constraints", "planning_data"),
    ("heritage_near", "Listed buildings", "historic_england"),
], number=2, badge_w=1.3) + 0.12
y += tool_card(C2X, y, C2W, "OpenStreetMap", PURPLE, [
    ("overpass_query", "Features near the asset", "nextgis"),
    ("taginfo_search, taginfo_stats", "Picks the right map tags", None),
], number=3, owner="openstreetmap")

slide.notes_slide.notes_text_frame.text = (
    "Source: main_databricks_gpt.py (AGENT_TOOLS, TOOL_FUNCTIONS, SYSTEM_PROMPT) and tools-about.md. The reviewer "
    "agent runs in a Databricks notebook: the notebook calls gpt-oss-120b through the Databricks AI Gateway and runs "
    "every tool the model asks for, including list_files, read_file and write_file over the Unity Catalog volume. "
    "API keys come from a Databricks secret scope. The builder agent that writes the reference guides is not shown."
)

prs.save(OUT)
print("saved", OUT)
