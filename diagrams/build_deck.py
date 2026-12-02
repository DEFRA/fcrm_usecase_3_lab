"""Merge the three diagram slides into one deck, with edits so they read as one story.

The original .pptx files are only read, never changed. Usage:
    py build_deck.py <out.pptx>

Order: solution architecture (the whole system) -> reviewer agent tools (a closer look at the
reviewer agent) -> decision tree (how the agent reaches its possible verdict).
"""
import copy
import io
import sys
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches

HERE = Path(__file__).parent
OUT = sys.argv[1]
ORANGE = RGBColor(0xEB, 0x67, 0x1B)
R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"


def replace(slide, old, new):
    """Replace the text of the one run whose whole text is `old`."""
    hits = [r for sh in slide.shapes if sh.has_text_frame
            for p in sh.text_frame.paragraphs for r in p.runs if r.text == old]
    assert len(hits) >= 1, f"text not found: {old!r}"
    for r in hits:
        r.text = new


def widen_subtitle(slide, starts_with, width_in=12.1):
    for sh in slide.shapes:
        if sh.has_text_frame and sh.text_frame.text.startswith(starts_with):
            sh.width = Inches(width_in)
            return
    raise AssertionError(f"subtitle not found: {starts_with!r}")


def drop_orange(slide):
    """Remove the decorative orange circle and the headline underline (both are orange-filled shapes)."""
    for sh in list(slide.shapes):
        try:
            orange = sh.fill.type == 1 and sh.fill.fore_color.rgb == ORANGE
        except (AttributeError, TypeError):
            orange = False
        if orange:
            sh._element.getparent().remove(sh._element)


# ---- 1. Solution architecture: keeps the headline underline and the brand circle ----
arch = Presentation(HERE / "solution_architecture.pptx")
s = arch.slides[0]
replace(s, "Reads the bid, guidance and API guides, checks each claim with the data APIs, then works "
           "through the decision tree to a recommendation",
        "Reads the bid, guidance and API guides, checks each claim with the data APIs, then works "
        "through the decision tree to a possible verdict")
replace(s, "Verdicts, recommendation and data credits", "Claim checks, recommendation and data credits")

# ---- 2. Reviewer agent tools: drop what slide 1 already says, keep names consistent ----
tools = Presentation(HERE / "reviewer_agent_tools.pptx")
s = tools.slides[0]
drop_orange(s)
replace(s, "A model on Databricks reads the bid. Our notebook runs every tool, so API keys stay with us.",
        "A closer look at the reviewer agent. Our notebook runs every tool it asks for, so API keys stay with us.")
widen_subtitle(s, "A closer look")
replace(s, "UNITY CATALOG VOLUME", "READS AND WRITES")
replace(s, "A .docx in the inbox folder; its text goes to the agent",
        "Preprocessed text, with the ticked reasons for moderation")
replace(s, "Data guides, OSM tag catalogue, moderation guidance and decision tree",
        "API guides, plus the moderation and MIOS guidance")
replace(s, "Saved to reports and logged in a history table. Code adds data credits",
        "Claim checks with evidence, a recommendation and a possible verdict")
replace(s, "gpt-oss-120b through the Databricks AI Gateway", "Asks for tools; the notebook runs them")
replace(s, "Recommend an outcome from our guidance", "Recommend an outcome and a possible verdict")

# ---- 3. Decision tree: tie it to the report ----
tree = Presentation(HERE / "decision_tree.pptx")
s = tree.slides[0]
drop_orange(s)
replace(s, "The agent works through the moderation decision tree from step 1 and stops at the first verdict.",
        "The report's possible verdict comes from this tree: start at step 1, stop at the first verdict.")
widen_subtitle(s, "The report's possible verdict")


# ---- merge into the first presentation ----
def append_slide(dest, src_slide):
    new = dest.slides.add_slide(dest.slide_layouts[6])  # blank
    tree_el = new.shapes._spTree
    for el in src_slide.shapes._spTree.iterchildren():
        if el.tag.endswith("}nvGrpSpPr") or el.tag.endswith("}grpSpPr"):
            continue
        el = copy.deepcopy(el)
        for blip in el.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip"):
            image_part = src_slide.part.related_part(blip.get(R_EMBED))
            _, rid = new.part.get_or_add_image_part(io.BytesIO(image_part.blob))
            blip.set(R_EMBED, rid)
        tree_el.append(el)
    if src_slide.has_notes_slide:
        new.notes_slide.notes_text_frame.text = src_slide.notes_slide.notes_text_frame.text
    return new


append_slide(arch, tools.slides[0])
append_slide(arch, tree.slides[0])
arch.save(OUT)
print("saved", OUT, "with", len(arch.slides), "slides")
