# Supporting notebooks

Databricks notebooks that prepare the context files used by the moderation agent (`main_databricks_*.py`) and by other agents. Each one only needs running **once**, or again when its source documents change. Run them **before** the main agent notebooks.

All paths are under the Unity Catalog volume `/Volumes/prd_dash_lab/ea_fcrm_ai_labs/ai_labs/UC3/`. Outputs go to `UC3/context_helper/`. Copy them to the repo's `context_helper/` folder if you need them for local runs.

| Notebook | Inputs | Outputs | Model |
| --- | --- | --- | --- |
| `convert_guidance_docs.py` | Guidance PDFs in `UC3/Guidance/` | `moderation_guidance.md`, `mios_guidance.md` | `ai_parse_document()` (SQL) |
| `generate_review_guidance.py` | 26/27 review spreadsheet in `UC3/Sheets/`, Bid Forms in `UC3/Forms/` | UC tables, `UC3/example_reviews/*.md`, `example_review_guidance.md` | `system.ai.gpt-oss-120b` |
| `analyse_form_structure.ipynb` | Bid Forms in `UC3/Forms/` | `UC3/Forms/_raw/*` (raw text), `bid_form_structure_summary.md` | `system.ai.gpt-oss-120b` |

## `convert_guidance_docs.py`

Converts the guidance PDFs to markdown so they can be given to the agent.

1. Parses every PDF in `pdf_dir` (widget, default `UC3/Guidance/`) with `ai_parse_document()`.
2. Converts the parsed elements to markdown in SQL. HTML tables become markdown tables.
3. Writes one markdown file per PDF to `context_helper/`:
   - `Moderation_27-28_Guidance.pdf` → `moderation_guidance.md`
   - `Measures in Interest of Safety (MIOS) Guidance.pdf` → `mios_guidance.md`

The agent uses these files to write its "What we recommend" section. To add another PDF, add an entry to `OUTPUT_FILENAMES`.

## `generate_review_guidance.py`

Builds guidance for the agent from previous human moderation reviews.

1. Loads the sheet `Moderation 26-27 Summary Evidence Form.xlsx` (widgets `excel_path`, `sheet_name`) into `prd_dash_lab.ea_fcrm_ai_labs.uc3_review_sheet_26_27`. It keeps only rows with a valid project ID.
2. Joins the non-empty review fields into a single `full_review` column.
3. Uses `gpt-oss-120b` (through `ai_query`) to summarise each review. The summaries go to `uc3_review_summaries_26_27`.
4. Matches the example Bid Forms in `UC3/Forms/` to their review summaries by project ID. Each pair is saved as `UC3/example_reviews/<form>.md`.
5. Sends all the examples to `gpt-oss-120b` and saves the result as `context_helper/example_review_guidance.md`.

## `analyse_form_structure.ipynb`

Analyses the layout and writing patterns of real Bid Forms. The output guides the creation of synthetic forms, such as those in `drop_folder/inbox/`.

1. Reads every `.docx` in `UC3/Forms/` and converts it to plain text, with table rows as ` | `-separated cells.
2. Removes the form preamble (everything up to "before completing this form.") and extracts the project ID.
3. Saves the raw bid text to `UC3/Forms/_raw/`.
4. Sends all the forms to `gpt-oss-120b` (Responses API) and saves the result as `context_helper/bid_form_structure_summary.md`. The output covers the common structure, essential fields and a template form.

## Prerequisites

- A Databricks workspace with access to the `prd_dash_lab.ea_fcrm_ai_labs` schema and the `ai_labs` volume.
- The secret scope `fcrm-labs-uc3` with the keys `LLM_TOKEN` and `AI_BASE_URL`, used by `analyse_form_structure.ipynb`.
- Each notebook installs its own Python dependencies (`python-docx`, `openai`) with `%pip`.
