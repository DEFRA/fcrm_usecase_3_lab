# Databricks notebook source
# MAGIC %md
# MAGIC # Create agent review guidance file based on example reviews
# MAGIC
# MAGIC This notebook only needs running once, before running the main agent code.
# MAGIC 1. Ingests the 26/27 review spreadsheet into a UC table and concatenates the review fields into a single `full_review` field
# MAGIC 2. Invokes gpt-oss-120b to condense each review into a narrative summary, written to a separate summaries table
# MAGIC 3. Matches example bid forms to their review summaries by project ID and saves each pair as a `.md` file
# MAGIC 4. Invokes gpt-oss-120b over all examples to generate `example_review_guidance.md` for the agent

# COMMAND ----------

# MAGIC %pip install "python-docx>=1.1" "openai"

# COMMAND ----------

import io
import re
from pathlib import Path

import docx
import pandas as pd
from docx.table import Table
from openai import OpenAI

# COMMAND ----------

# DBTITLE 1,Configuration
EXCEL_PATH = "/Volumes/prd_dash_lab/ea_fcrm_ai_labs/ai_labs/UC3/Sheets/Moderation 26-27 Summary Evidence Form.xlsx"
SHEET_NAME = "New Moderation for review"

N_EXAMPLES = 25
FORMS_DIR = "/Volumes/prd_dash_lab/ea_fcrm_ai_labs/ai_labs/UC3/Forms/"
EXAMPLES_DIR = "/Volumes/prd_dash_lab/ea_fcrm_ai_labs/ai_labs/UC3/example_reviews/"
CONTEXT_DIR = "/Volumes/prd_dash_lab/ea_fcrm_ai_labs/ai_labs/UC3/context_helper/"
SUMMARIES_TABLE = "prd_dash_lab.ea_fcrm_ai_labs.uc3_review_summaries_26_27"

LLM_TOKEN = dbutils.secrets.get(scope="fcrm-labs-uc3", key="LLM_TOKEN")
AI_BASE_URL = dbutils.secrets.get(scope="fcrm-labs-uc3", key="AI_BASE_URL")
MODEL_NAME = "system.ai.gpt-oss-120b"

# Widgets expose the spreadsheet location to the SQL cells as named parameters
dbutils.widgets.text("excel_path", EXCEL_PATH)
dbutils.widgets.text("sheet_name", SHEET_NAME)

# COMMAND ----------

# MAGIC %md
# MAGIC ## Ingest review spreadsheet

# COMMAND ----------

# DBTITLE 1,Load review sheet table
# MAGIC %sql
# MAGIC
# MAGIC CREATE OR REPLACE TABLE prd_dash_lab.ea_fcrm_ai_labs.uc3_review_sheet_26_27
# MAGIC TBLPROPERTIES (
# MAGIC   'delta.columnMapping.mode' = 'name',
# MAGIC   'delta.minReaderVersion' = '2',
# MAGIC   'delta.minWriterVersion' = '5'
# MAGIC )
# MAGIC AS
# MAGIC SELECT * FROM read_files(
# MAGIC   :excel_path,
# MAGIC   format => "excel",
# MAGIC   headerRows => 1,
# MAGIC   dataAddress => :sheet_name,
# MAGIC   schemaEvolutionMode => "none"
# MAGIC )
# MAGIC WHERE `Project ID (default) / NPN` IS NOT NULL
# MAGIC AND LEN(`Project ID (default) / NPN`) > 0
# MAGIC AND regexp_like(`Project ID (default) / NPN`, '.*[0-9].*');

# COMMAND ----------

# MAGIC %md
# MAGIC ## Concatenate review fields into a new full_review field
# MAGIC Empty fields are skipped: `concat` returns NULL if the value is NULL, and `filter` drops it.

# COMMAND ----------

# MAGIC %sql
# MAGIC ALTER TABLE prd_dash_lab.ea_fcrm_ai_labs.uc3_review_sheet_26_27 ADD COLUMNS (full_review STRING);
# MAGIC
# MAGIC UPDATE prd_dash_lab.ea_fcrm_ai_labs.uc3_review_sheet_26_27
# MAGIC SET full_review = concat_ws(
# MAGIC     '\n\n',
# MAGIC     filter(
# MAGIC       array(
# MAGIC         concat('National PAD Team initial review (RB): ', nullif(trim(cast(`National PAD Team initial review (RB)` as string)), '')),
# MAGIC         concat('Lead reviewer comments (Dave C): ', nullif(trim(cast(`Lead reviewer comments (Dave C)` as string)), '')),
# MAGIC         concat('Recommendation from Lead Reviewer (Approve / Reject): ', nullif(trim(cast(`Recommendation from Lead Reviewer (Approve / Reject)` as string)), '')),
# MAGIC         concat('Lead reviewer Recommendation decision reasoning: ', nullif(trim(cast(` Lead reviewer Recommendation decision reasoning` as string)), '')),
# MAGIC         concat('Lead reviewer Reservoir & MIOS (Phil Welton) Initial Comments on project: ', nullif(trim(cast(`Lead reviewer Reservoir & MIOS (Phil Welton) Initial Comments on project` as string)), '')),
# MAGIC         concat('National Reservoir & MIOS (Phil Welton) Comments & queries to area: ', nullif(trim(cast(`National Reservoir & MIOS (Phil Welton) Comments & queries to area` as string)), '')),
# MAGIC         concat('Recommendation from Lead Reviewer (Approve / Unapprove) [Reservoir & MIOS]: ', nullif(trim(cast(`Recommendation from Lead Reviewer (Approve / Unapprove)2` as string)), '')),
# MAGIC         concat('Lead reviewer Recommendation decision reasoning [Reservoir & MIOS]: ', nullif(trim(cast(` Lead reviewer Recommendation decision reasoning3` as string)), '')),
# MAGIC         concat('Drew Comments: ', nullif(trim(cast(`Drew Comments` as string)), '')),
# MAGIC         concat('RAG colour key: ', nullif(trim(cast(`RAG colour key` as string)), '')),
# MAGIC         concat('PMO Final Decision: ', nullif(trim(cast(`PMO Final Decision` as string)), '')),
# MAGIC         concat('Comments to area: ', nullif(trim(cast(`Comments to area` as string)), '')),
# MAGIC         concat('Yes/No based on RAG: ', nullif(trim(cast(`Yes/No based on RAG` as string)), ''))
# MAGIC       ),
# MAGIC       x -> x IS NOT NULL
# MAGIC     )
# MAGIC   );

# COMMAND ----------

# MAGIC %md
# MAGIC ## Generate LLM summaries of review narratives; write to summaries table

# COMMAND ----------

# DBTITLE 1,Write LLM summaries of review narratives
# MAGIC %sql
# MAGIC CREATE OR REPLACE TABLE prd_dash_lab.ea_fcrm_ai_labs.uc3_review_summaries_26_27 (
# MAGIC   `Project ID (default) / NPN` STRING,
# MAGIC   review_summary STRING
# MAGIC )
# MAGIC TBLPROPERTIES (
# MAGIC   'delta.columnMapping.mode' = 'name',
# MAGIC   'delta.minReaderVersion' = '2',
# MAGIC   'delta.minWriterVersion' = '5'
# MAGIC );
# MAGIC
# MAGIC INSERT OVERWRITE prd_dash_lab.ea_fcrm_ai_labs.uc3_review_summaries_26_27
# MAGIC SELECT
# MAGIC   `Project ID (default) / NPN`,
# MAGIC   ai_query(
# MAGIC     'system.ai.gpt-oss-120b',
# MAGIC     CONCAT(
# MAGIC       'The following text is a single-row concatenation of several fields from a spreadsheet, delimited by each field header. '
# MAGIC       'The spreadsheet concerns project bids for Flood and Coastal [Erosion] Risk Management (FC[E]RM) projects within the UK Environment Agency (EA). '
# MAGIC       'The concatenated fields are review fields which have been completed by different people across a few teams. '
# MAGIC       'Summarise the text in at most 200 words, constructing a narrative for the review. '
# MAGIC       'Begin your summary with the review verdict (i.e. "Review verdict: [Approved/Refused]"). '
# MAGIC       'Keep key facts, numbers and decisions. '
# MAGIC       'Important terms and acronyms:\n'
# MAGIC       '- Section 10 (S10) report: a safety & security report produced on an asset by site inspectors (usually contractors for EA/Defra) \n '
# MAGIC       '- MIOS (Measures in Interest Of Safety): recommendations made by site inspectors as part of the S10 report \n '
# MAGIC       '- Gateway 0-6 (G0-6): tracks project status. G0 is inception; G3 is an investment decision; G6 is completion \n '
# MAGIC       '- WLC (Whole-Life Cost/Carbon): the total cost/carbon impact of maintaining an asset over its lifetime \n '
# MAGIC       '- WLB (Whole-Life Benefit): the total cost of potential damages avoided by investing in an asset \n '
# MAGIC       '- H&S: Health & Safety \n '
# MAGIC       '- VFM: Value For Money \n '
# MAGIC       '- NPV: Net Present Value \n '
# MAGIC       '- BCR: Benefit-Cost Ratio \n '
# MAGIC       '- OBC: Outline Business Case \n '
# MAGIC       '- IROPI: Imperative Reasons of Overriding Public Interest \n '
# MAGIC       '- LPRG (Large Project Review Group): an approvals board responsible for scrutinising major FCRM infrastructure projects \n '
# MAGIC       '- FSR: Flood Study Report \n '
# MAGIC       '- FRS: Flood Risk Services \n '
# MAGIC       '- ESA: Environmentally Sensitive Area \n '
# MAGIC       '- WLMA: Water Level Management Alliance \n '
# MAGIC       '- RMA: Risk Management Authority \n '
# MAGIC       '- GiA (Grant-in-Aid): additional funding provided by Defra for certain projects \n '
# MAGIC       '- PF: Partnership Funding \n '
# MAGIC       'Return only the summary narrative, with no other text. Do not retain the field headers.\n\nTEXT:\n',
# MAGIC       full_review
# MAGIC     ),
# MAGIC     modelParameters => named_struct('max_tokens', 1024, 'temperature', 0.0)
# MAGIC   ) AS review_summary
# MAGIC FROM prd_dash_lab.ea_fcrm_ai_labs.uc3_review_sheet_26_27
# MAGIC WHERE full_review IS NOT NULL
# MAGIC   AND `Project ID (default) / NPN` IS NOT NULL
# MAGIC   AND length(trim(`Project ID (default) / NPN`)) > 0;

# COMMAND ----------

# MAGIC %md
# MAGIC ## Match example bids to previous reviews and save as .md files

# COMMAND ----------

def docx_to_text(path: Path) -> str:
    """Plain text of a .docx in document order: headings as Markdown, table rows as ' | '-separated cells."""
    # Read in one go - volume (FUSE) paths are best read sequentially.
    document = docx.Document(io.BytesIO(path.read_bytes()))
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

# COMMAND ----------

# DBTITLE 1,Discover forms and project IDs
forms_dir = Path(FORMS_DIR)
examples_dir = Path(EXAMPLES_DIR)
examples_dir.mkdir(parents=True, exist_ok=True)

# Form preamble ends with this sentence; everything after it is bid content
BID_SPLITTER = "before completing this form."
# Project IDs are either e.g. ABC123D/456E/789F or e.g. 2026/27-123456
PROJ_ID_PATTERN = re.compile(r"[A-Z]{3}[0-9]{3}[A-Z]/[0-9]{3}[A-Z]/[0-9]{3}[A-Z]|[0-9]{4}/[0-9]{2}-[0-9]{6}")

form_paths = sorted(forms_dir.glob("*.docx"))
if not form_paths:
    raise FileNotFoundError(f"No .docx files found in {forms_dir}")

records: list[dict[str, str | None]] = []
for form_path in form_paths:
    bid_content = docx_to_text(form_path)
    _, sep, after = bid_content.partition(BID_SPLITTER)
    if sep:
        bid_content = after.strip() + "\n"
    matches = PROJ_ID_PATTERN.findall(bid_content)
    records.append(
        {
            "form_path": str(form_path),
            "output_path": str(examples_dir / f"{form_path.stem}.md"),
            "proj_id": matches[0] if matches else None,
            "bid_content": bid_content,
        }
    )

batch_df = pd.DataFrame(records)
display(batch_df)

# COMMAND ----------

# DBTITLE 1,Fetch matching reviews
# Project IDs come from a strict regex, so inlining them in SQL is safe
valid_proj_ids = sorted(set(batch_df["proj_id"].dropna()))
if valid_proj_ids:
    proj_ids_sql = ", ".join(f"'{proj_id}'" for proj_id in valid_proj_ids)
    reviews_df = spark.sql(f"""
        SELECT `Project ID (default) / NPN`, review_summary
        FROM {SUMMARIES_TABLE}
        WHERE `Project ID (default) / NPN` IN ({proj_ids_sql})
    """).toPandas()
    # Guard against duplicate spreadsheet rows multiplying examples in the merge
    reviews_df = reviews_df.drop_duplicates(subset="Project ID (default) / NPN")
else:
    reviews_df = pd.DataFrame(columns=["Project ID (default) / NPN", "review_summary"])

batch_df = (
    batch_df.merge(
        reviews_df,
        how="inner",
        left_on="proj_id",
        right_on="Project ID (default) / NPN",
    )
    .drop(columns=["Project ID (default) / NPN"])
    .dropna(subset=["review_summary"])
    .head(N_EXAMPLES)
    .copy()
)
display(batch_df[["form_path", "proj_id", "review_summary"]])

# COMMAND ----------

# DBTITLE 1,Build examples
batch_df["example"] = batch_df.apply(
    lambda row: (
        f"BID FORM CONTENT:\n\n{row['bid_content'].strip()}\n\n"
        f"---\n\n"
        f"REVIEW CONTENT:\n\n{row['review_summary'].strip()}\n"
    ),
    axis=1,
)

display(batch_df[["form_path", "output_path", "example"]].head())

# COMMAND ----------

# DBTITLE 1,Write markdown files
for row in batch_df.itertuples(index=False):
    Path(row.output_path).write_text(row.example, encoding="utf-8")

written_files_df = batch_df[["form_path", "proj_id", "output_path", "example"]].copy()
written_files_df["bytes_written"] = written_files_df["output_path"].map(
    lambda output_path: Path(output_path).stat().st_size
)
display(written_files_df)

# COMMAND ----------

# MAGIC %md
# MAGIC ## Generate guidance file based on examples

# COMMAND ----------

# DBTITLE 1,Build guidance prompt
# Collect examples together
examples_in_order = written_files_df["example"].tolist()
if not examples_in_order:
    raise ValueError("No examples were built. Check that forms matched review summaries upstream.")
examples_text = "\n\n".join(
    f"## Example {idx + 1}\n\n{example}"
    for idx, example in enumerate(examples_in_order)
)

prompt = f"""
You are creating a guidance file for an agent that must write moderation review reports for project bids.
The project bids concern flood risk management in the UK (e.g. proposals to repair flood defences, maintain
reservoirs, etc).

Use all of the examples below, in order, to infer the report-writing pattern, required sections, tone,
reasoning style, level of evidence, and decision-making approach.

Each example consists of the raw text from a bid form, followed by a summarised review narrative which has
been generated from the full corresponding review.

Write a markdown document named `example_review_guidance.md`.
The document must help an agent generate a new review from future bid form content and related inputs.

**Important**: when the agent reviews a future bid form, it will not have access to any review content. Therefore,
avoid writing instructions like "Summarise the lead reviewer's assessment". The agent will be generating a
first-pass report which the review team can use as a template.

Requirements for the guidance:
- Explain the purpose of the reviews and the task the agent is performing.
- Extract the common structure used in the example reviews.
- Describe what evidence from the bid form should be noticed and carried into the review.
- Explain how to summarise statutory need, value for money, risks, dependencies, and recommendations.
- Explain how approval / moderation decisions are framed.
- Include a step-by-step process the agent should follow.
- Include a checklist for quality control before finalising a review.
- Include explicit instructions to avoid inventing facts that are not supported by the input.
- Keep the output concise, practical, and reusable.
- Return markdown only, with no code fences and no other text.

Here are the ordered examples:

{examples_text}
""".strip()

# COMMAND ----------

# DBTITLE 1,Generate guidance markdown
context_dir = Path(CONTEXT_DIR)
context_dir.mkdir(parents=True, exist_ok=True)
guidance_path = context_dir / "example_review_guidance.md"

client = OpenAI(
    api_key=LLM_TOKEN,
    base_url=AI_BASE_URL,
)

response = client.responses.create(
    model=MODEL_NAME,
    max_output_tokens=16000,
    input=[
        {
            "role": "system",
            "content": [
                {
                    "type": "input_text",
                    "text": "Produce high-quality markdown guidance for another agent. Base the guidance only on the provided examples and instructions.",
                }
            ],
        },
        {
            "role": "user",
            "content": [{"type": "input_text", "text": prompt}],
        },
    ],
)

guidance_markdown = response.output_text.strip()
if not guidance_markdown:
    raise RuntimeError("Model returned no text - check whether max_output_tokens was exhausted by reasoning.")
guidance_path.write_text(guidance_markdown + "\n", encoding="utf-8")

print(f"Saved guidance to: {guidance_path}")