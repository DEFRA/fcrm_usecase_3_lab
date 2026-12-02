"""Build a Transform-style slide of the solution architecture behind main_databricks_gpt.py.

Usage: py build_solution_architecture.py <out.pptx> [underline_x underline_w]
"""
import sys

from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.enum.shapes import MSO_SHAPE, MSO_CONNECTOR
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.oxml.ns import qn
from lxml import etree

OUT = sys.argv[1]
UL_X = float(sys.argv[2]) if len(sys.argv) > 2 else 5.38
UL_W = float(sys.argv[3]) if len(sys.argv) > 3 else 1.46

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

prs = Presentation()
prs.slide_width = Emu(12192000)
prs.slide_height = Emu(6858000)
slide = prs.slides.add_slide(prs.slide_layouts[6])  # blank


def no_shadow(shape):
    sppr = shape._element.spPr
    if sppr.find(qn("a:effectLst")) is None:
        etree.SubElement(sppr, qn("a:effectLst"))


def box(x, y, w, h, fill=None, line=None, shape=MSO_SHAPE.RECTANGLE, dash=False, line_w=1.0):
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
        if dash:
            s.line.dash_style = MSO_LINE_DASH_STYLE.DASH
    no_shadow(s)
    s.text_frame.text = ""
    return s


def text(x, y, w, h, runs, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, spacing=None):
    """runs: list of paragraphs; each paragraph is a list of (text, size, bold, color)."""
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Inches(0)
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


def line(x1, y1, x2, y2, color=GREY, width=1.75, head=True, dash=False):
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    c.line.color.rgb = color
    c.line.width = Pt(width)
    if dash:
        c.line.dash_style = MSO_LINE_DASH_STYLE.DASH
    if head:
        tail = etree.SubElement(c.line._get_or_add_ln(), qn("a:tailEnd"))
        tail.set("type", "triangle")
        tail.set("w", "med")
        tail.set("len", "med")
    return c


def card(x, y, w, h, title, body, accent=GREY, dash=False):
    """White card with a coloured left bar, a bold title and a short body."""
    box(x, y, w, h, fill=WHITE, line=STONE if dash else HAIR, dash=dash, line_w=1.25 if dash else 1.0)
    box(x, y, 0.09, h, fill=accent)
    paras = [[(title, 13, True, GREY)]]
    if isinstance(body, str):
        body = [body]
    paras += [[(b, 11, False, GREY)] for b in body]
    text(x + 0.22, y + 0.12, w - 0.32, h - 0.18, paras, spacing=2)


def dark(x, y, w, h, fill, title, body):
    box(x, y, w, h, fill=fill)
    paras = [[(title, 14, True, WHITE)]]
    for b in body:
        if isinstance(b, tuple):  # (text, colour)
            paras.append([(b[0], 11, False, b[1])])
        else:
            paras.append([(b, 11, False, WHITE)])
    text(x + 0.2, y + 0.17, w - 0.36, h - 0.25, paras, spacing=3)


def zone(x, w, label):
    text(x, TOP, w, 0.3, [[(label.upper(), 11, True, GREY)]])
    box(x, TOP + 0.28, w, 0.02, fill=STONE)


# ---- decorative brand circle (orange is only ever a circle) ----
box(11.55, -1.15, 2.6, 2.6, fill=ORANGE, shape=MSO_SHAPE.OVAL)

# ---- headline with a single orange underline word ----
text(0.6, 0.45, 10.6, 0.6, [[("How a bid becomes a ", 32, True, GREY), ("review", 32, True, GREY)]])
box(UL_X, 1.02, UL_W, 0.07, fill=ORANGE)
text(0.6, 1.25, 10.8, 0.35, [[(
    "Databricks notebooks prepare the inputs and run two agents. A Databricks app shows the results.",
    15, False, GREY)]])

TOP = 1.78
R1, R2, R3 = 2.2, 3.75, 5.3   # row tops
RH = 1.3                      # row height
BOTTOM = R3 + RH              # 6.6

C1X, C1W = 0.6, 1.75     # inputs
C2X, C2W = 2.75, 1.85    # prepare
C3X, C3W = 5.05, 2.2     # agents
C4X, C4W = 7.7, 1.95     # agent resources
FX, FW = 10.0, 2.73      # frontend

zone(C1X, C4X + C4W - C1X, "Backend · Databricks notebooks")
zone(FX, FW, "Frontend · Databricks app")

# ---- inputs in the Unity Catalog volume ----
card(C1X, R1, C1W, RH, "Reviews spreadsheet", "26/27 moderation reviews")
card(C1X, R2, C1W, RH, "Guidance PDFs", "Moderation and MIOS guidance")
card(C1X, R3, C1W, RH, "Bid forms", ".docx files in the volume inbox")

# ---- preparation ----
card(C2X, R1, C2W, RH, "Excel conversion", ["Writes example review guidance", ("Not yet read by the agent")],
     accent=STONE, dash=True)
card(C2X, R2, C2W, RH, "PDF conversion", "Turns the PDFs into guidance the agent reads", accent=SKY)
card(C2X, R3, C2W, RH, "Bid form preprocessing", "Reads the tick boxes and reasons for moderation",
     accent=SKY)

for r in (R1, R2, R3):
    line(C1X + C1W, r + RH / 2, C2X, r + RH / 2)

# ---- agents ----
REV_Y, REV_H = R1, R2 + RH - R1
dark(C3X, REV_Y, C3W, REV_H, GREY, "Reviewer agent", [
    "gpt-oss-120b through the Databricks AI Gateway",
    "",
    "Reads the bid, guidance and API guides, checks each claim with the data APIs, then works "
    "through the decision tree to a recommendation",
    "",
    ("Runs for each new or changed bid", STONE),
])
dark(C3X, R3, C3W, RH, NAVY, "Context builder agent", [
    "Writes the API guides from sample bids",
    ("Only if guides are missing", STONE),
])

line(C2X + C2W, R1 + RH / 2, C3X, R1 + RH / 2, color=STONE, dash=True)       # example reviews: unused
line(C2X + C2W, R2 + RH / 2, C3X, R2 + RH / 2)                               # guidance
line(C2X + C2W, R3 + 0.35, C3X, REV_Y + REV_H - 0.3)                          # processed bid -> reviewer
line(C2X + C2W, R3 + 0.9, C3X, R3 + 0.9)                                      # sample bids -> builder
line(C3X + C3W / 2, R3, C3X + C3W / 2, REV_Y + REV_H)                         # API guides -> reviewer
text(C3X + C3W / 2 + 0.08, REV_Y + REV_H + 0.01, 1.0, 0.24, [[("API guides", 11, False, GREY)]])

# ---- agent resources ----
DT_H = 1.0
card(C4X, R1, C4W, DT_H, "Decision tree", "Built into the agent's instructions", accent=PURPLE)
line(C4X, R1 + DT_H / 2, C3X + C3W, R1 + DT_H / 2)

API_Y, API_H = 3.5, 2.05
card(C4X, API_Y, C4W, API_H, "External APIs", [
    "Environment Agency", "Planning Data", "Historic England",
    "OpenStreetMap: Overpass, Nominatim, Taginfo", "postcodes.io",
], accent=TEAL)
line(C3X + C3W, 4.1, C4X, 4.1)          # tool call
line(C4X, 4.4, C3X + C3W, 4.4)          # result
text(C3X + C3W, 3.86, C4X - C3X - C3W, 0.22, [[("call", 11, False, GREY)]], align=PP_ALIGN.CENTER)
text(C3X + C3W, 4.43, C4X - C3X - C3W, 0.22, [[("result", 11, False, GREY)]], align=PP_ALIGN.CENTER)
line(C3X + C3W, R3 + 0.3, C4X, R3 + 0.3)  # builder researches the APIs

HIST_Y = API_Y + API_H + 0.15
card(C4X, HIST_Y, C4W, BOTTOM - HIST_Y, "History table", "Logs every run; failures retry")

# ---- frontend ----
REP_Y = R1
card(FX, REP_Y, FW, RH, "Review reports", "Verdicts, recommendation and data credits", accent=SKY)
REPORT_ARROW_Y = 3.35
line(C3X + C3W, REPORT_ARROW_Y, FX, REPORT_ARROW_Y)

box(FX, R2, FW, RH, fill=MIST)
text(FX + 0.22, R2 + 0.15, FW - 0.4, RH - 0.25, [[(
    "Reviewers read each report beside its bid, with the claims highlighted", 11, False, GREY)]])

card(FX, R3, FW, RH, "Bid forms", "Read from the volume and preprocessed by the app", accent=SKY)

# original bid forms reach the app straight from the volume (routed under everything)
ROUTE_Y = BOTTOM + 0.25
line(C1X + C1W / 2, BOTTOM, C1X + C1W / 2, ROUTE_Y, head=False)
line(C1X + C1W / 2, ROUTE_Y, FX + FW / 2, ROUTE_Y, head=False)
line(FX + FW / 2, ROUTE_Y, FX + FW / 2, BOTTOM)

slide.notes_slide.notes_text_frame.text = (
    "Checked against main_databricks_gpt.py, supporting_notebooks/ and app/app.py. Guidance PDFs are converted by "
    "supporting_notebooks/convert_guidance_docs.py (ai_parse_document). The spreadsheet is converted by "
    "generate_review_guidance.py into example_review_guidance.md, which no main_* pipeline reads yet. Bid forms are "
    "preprocessed with app/backend_helpers/docx_preprocess.py. The decision tree text is embedded in the reviewer's "
    "system prompt. The context builder agent runs only when the OSM, EA or Planning Data guides are missing and "
    "also calls the APIs (Taginfo, EA, Planning Data). The app reads reports and the original bid forms from the "
    "volume and runs the same preprocessing itself."
)

prs.save(OUT)
print("saved", OUT)
