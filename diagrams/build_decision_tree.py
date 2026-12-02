"""Build a Transform-style slide of the moderation decision tree (context_helper/moderation_decision_tree.md).

Usage: py build_decision_tree.py <out.pptx> [underline_x underline_w]
"""
import sys

from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_CONNECTOR
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.oxml.ns import qn
from lxml import etree

OUT = sys.argv[1]
UL_X = float(sys.argv[2]) if len(sys.argv) > 2 else 5.13
UL_W = float(sys.argv[3]) if len(sys.argv) > 3 else 1.54

GREY = RGBColor(0x33, 0x33, 0x33)
ORANGE = RGBColor(0xEB, 0x67, 0x1B)
TEAL = RGBColor(0x3E, 0x70, 0x70)
STONE = RGBColor(0xCC, 0xC8, 0xC4)
HAIR = RGBColor(0xE6, 0xE3, 0xDF)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
FONT = "Open Sans"
APPROVE, REJECT = TEAL, GREY

prs = Presentation()
prs.slide_width = Emu(12192000)
prs.slide_height = Emu(6858000)
slide = prs.slides.add_slide(prs.slide_layouts[6])  # blank


def no_shadow(shape):
    sppr = shape._element.spPr
    if sppr.find(qn("a:effectLst")) is None:
        etree.SubElement(sppr, qn("a:effectLst"))


def box(x, y, w, h, fill=None, line=None, shape=MSO_SHAPE.RECTANGLE):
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
        s.line.width = Pt(1)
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


def seg(x1, y1, x2, y2, head=False):
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    c.line.color.rgb = GREY
    c.line.width = Pt(1.5)
    if head:
        tail = etree.SubElement(c.line._get_or_add_ln(), qn("a:tailEnd"))
        tail.set("type", "triangle")
        tail.set("w", "med")
        tail.set("len", "med")
    return c


def path(points):
    """Polyline through (x, y) points with an arrowhead on the last segment."""
    for i in range(len(points) - 1):
        seg(*points[i], *points[i + 1], head=i == len(points) - 2)


def label(x, y, word, align=PP_ALIGN.LEFT, w=0.4):
    left = x if align == PP_ALIGN.LEFT else x - w / 2
    text(left, y, w, 0.22, [[(word, 11, True, GREY)]], align=align)


def dot(x, y, d=0.1):
    box(x - d / 2, y - d / 2, d, d, fill=GREY, shape=MSO_SHAPE.OVAL)


def step_dot(x, y, n, d=0.32):
    s = box(x, y, d, d, fill=GREY, shape=MSO_SHAPE.OVAL)
    tf = s.text_frame
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.word_wrap = False
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = n
    r.font.name = FONT
    r.font.size = Pt(11)
    r.font.bold = True
    r.font.color.rgb = WHITE


# ---- grid ----
COLS = 8
CW, GAP = 1.25, 0.3
X0 = 0.6


def cx(col):
    return X0 + col * (CW + GAP)


RA, RB, RC = 2.3, 3.95, 5.6     # row tops: main questions, follow-up questions, verdicts
QH, VH = 1.3, 1.0
MID_A = RA + QH / 2


def question(col, row_y, step, q):
    x = cx(col)
    box(x, row_y, CW, QH, fill=WHITE, line=STONE)
    step_dot(x + 0.1, row_y + 0.1, step)
    text(x + 0.1, row_y + 0.5, CW - 0.16, QH - 0.55, [[(q, 11, False, GREY)]])


def verdict(col, row_y, v, approve, h=VH):
    x = cx(col)
    box(x, row_y, CW, h, fill=APPROVE if approve else REJECT)
    text(x + 0.1, row_y + 0.08, CW - 0.18, h - 0.14, [[(v, 11, True, WHITE)]], anchor=MSO_ANCHOR.MIDDLE)


def centre(col):
    return cx(col) + CW / 2


def left(col):
    return cx(col)


def right(col):
    return cx(col) + CW


# ---- decorative brand circle (orange is only ever a circle) ----
box(11.55, -1.15, 2.6, 2.6, fill=ORANGE, shape=MSO_SHAPE.OVAL)

# ---- headline ----
text(0.6, 0.45, 10.6, 0.6, [[("How a bid reaches a ", 32, True, GREY), ("verdict", 32, True, GREY)]])
box(UL_X, 1.02, UL_W, 0.07, fill=ORANGE)
text(0.6, 1.25, 10.8, 0.35, [[(
    "The agent works through the moderation decision tree from step 1 and stops at the first verdict.",
    15, False, GREY)]])

# ---- part headers and legend ----
TOP = 1.78


def zone(x, w, lab):
    text(x, TOP, w, 0.3, [[(lab.upper(), 11, True, GREY)]])
    box(x, TOP + 0.28, w, 0.02, fill=STONE)


zone(cx(0), CW, "Initial screen")
zone(cx(1), right(7) - cx(1), "Moderation reasons")
for i, (lab, colr) in enumerate((("Approve", APPROVE), ("Reject", REJECT))):
    lx = right(7) - 2.05 + i * 1.05
    box(lx, TOP + 0.04, 0.18, 0.18, fill=colr, shape=MSO_SHAPE.OVAL)
    text(lx + 0.25, TOP, 0.8, 0.25, [[(lab, 11, False, GREY)]])

# ---- questions ----
question(0, RA, "1", "Is it a debris screen?")
question(1, RA, "2", "Is it a MIOS bid?")
question(3, RA, "3", "Another legal duty, or legal advice, to act?")
question(4, RA, "4", "Is it a health and safety issue?")
question(6, RA, "5", "Is it a time-constrained contribution?")

question(1, RB, "2a", "Has the S10 report been received?")
question(2, RB, "2b", "Do the works address the MIOS?")
question(4, RB, "4a", "Significant risk of harm or injury?")
question(5, RB, "4b", "Significant risk to nearby property or farmland?")
question(6, RB, "5a", "Does the business case justify funding?")

# ---- verdicts ----
verdict(7, RA, "Reject: no moderation reason given", False, h=QH)
verdict(0, RC, "Reject: submit to the debris screen programme", False)
verdict(1, RC, "Reject: S10 report required", False)
verdict(2, RC, "Approve or descope, depending on cost", True)
verdict(4, RC, "Approve, subject to sufficient evidence", True)
verdict(5, RC, "Approve, subject to evidence from geodata", True)
verdict(6, RC, "Approve, subject to sufficient evidence", True)
verdict(7, RC, "Reject or descope", False)

# ---- main row: NO moves right ----
for a, b in ((0, 1), (1, 3), (3, 4), (4, 6), (6, 7)):
    path([(right(a), MID_A), (left(b), MID_A)])
    label((right(a) + left(a + 1)) / 2, MID_A - 0.27, "NO", align=PP_ALIGN.CENTER)

# YES from the main row
for col, target_y in ((0, RC), (1, RB), (4, RB), (6, RB)):
    path([(centre(col), RA + QH), (centre(col), target_y)])
    label(centre(col) + 0.06, (RA + QH + target_y) / 2 - 0.11, "YES")

# Step 3 YES -> approve or descope (shared with 2b)
V3_MID = RC + VH / 2
path([(centre(3), RA + QH), (centre(3), V3_MID), (right(2), V3_MID)])
label(centre(3) + 0.06, (RA + QH + V3_MID) / 2 - 0.11, "YES")

# 2a: NO -> S10 verdict, YES -> 2b
path([(centre(1), RB + QH), (centre(1), RC)])
label(centre(1) + 0.06, RB + QH + 0.1, "NO")
MID_B = RB + QH / 2
path([(right(1), MID_B), (left(2), MID_B)])
label((right(1) + left(2)) / 2, MID_B - 0.27, "YES", align=PP_ALIGN.CENTER, w=0.5)

# 2b: YES -> approve/descope, NO -> back up to step 3
path([(centre(2), RB + QH), (centre(2), RC)])
label(centre(2) + 0.06, RB + QH + 0.1, "YES")
seg(centre(2), RB, centre(2), MID_A)
dot(centre(2), MID_A)
label(centre(2) + 0.06, (RB + MID_A) / 2 - 0.11, "NO")

# 4a: YES -> approve, NO -> 4b
path([(centre(4), RB + QH), (centre(4), RC)])
label(centre(4) + 0.06, RB + QH + 0.1, "YES")
path([(right(4), MID_B), (left(5), MID_B)])
label((right(4) + left(5)) / 2, MID_B - 0.27, "NO", align=PP_ALIGN.CENTER)

# 4b: YES -> geodata approve, NO -> back up to step 5
path([(centre(5), RB + QH), (centre(5), RC)])
label(centre(5) + 0.06, RB + QH + 0.1, "YES")
seg(centre(5), RB, centre(5), MID_A)
dot(centre(5), MID_A)
label(centre(5) + 0.06, (RB + MID_A) / 2 - 0.11, "NO")

# 5a: YES -> approve, NO -> reject or descope
path([(centre(6), RB + QH), (centre(6), RC)])
label(centre(6) + 0.06, RB + QH + 0.1, "YES")
path([(right(6), MID_B), (centre(7), MID_B), (centre(7), RC)])
label((right(6) + left(7)) / 2, MID_B - 0.27, "NO", align=PP_ALIGN.CENTER)

slide.notes_slide.notes_text_frame.text = (
    "Source: context_helper/moderation_decision_tree.md (also embedded in main_databricks_gpt.py as "
    "DECISION_TREE_TEXT). The agent answers each question from the bid text and the evidence it gathered, "
    "explains its path in plain words, and gives the verdict as advice to the Technical Moderation Reviewer, "
    "who makes the final decision. 'Subject to sufficient evidence' means the applicant or the review must "
    "confirm the evidence; 'depending on cost' means checking the cost is proportionate to the obligation."
)

prs.save(OUT)
print("saved", OUT)
