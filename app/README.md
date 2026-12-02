# FCRM Moderation Agent – Prototype App

A Streamlit app, deployable as a Databricks App, for browsing Bid Forms and their AI-generated reviews.

## Features

- Downloads the `UC3/inbox` (Bid Forms) and `UC3/reports` (reviews) folders from the Unity Catalog volume and lists every `.docx` Bid Form as cards.
- Shows the selected Bid Form (converted to HTML with `mammoth`) next to its AI-generated review in side-by-side panes that fill the window and scroll independently, with Previous and Next buttons to move between forms.
- **Report versions**: reports saved as `<bid>_report_<LOW|MEDIUM|HIGH>.md` (or legacy `<bid>_report.md`) are grouped per bid, and a selector switches between reasoning-effort versions.
- **Verdict summary**: counts the `Verdict` column of the claims table and shows a badge strip (Supported / Partly supported / Not supported / Could not check).
- **Agent recommendation**: the outcome from the "What we recommend" section is shown as a coloured headline box (green = recommend, amber = subject to clarification, red = do not recommend, blue = no recommendation).
- **Claim highlighting**: each claim in the claims table links to the passage of the bid it came from (using the agent's hidden `Bid text` column, falling back to the claim quote with fuzzy matching). Clicking a claim highlights the passage in the Bid Form pane (pure CSS, no JavaScript).
- **Data Annex references**: the annex is normalised into a proper table, and `[n]` evidence references link to their annex row with a hover tooltip showing the source and data used.
- **Checkbox clean-up**: Bid Form checkboxes (floating Wingdings shapes) are converted to inline ☒ / ☐ before rendering, so the selected options are clear.
- A refresh button that downloads the volume contents again.

## Structure

| File | Purpose |
| --- | --- |
| `app.py` | Streamlit entry point: page layout, file list view, document/review view, report parsing (verdicts, recommendation, Data Annex) and claim highlighting |
| `app_local.py` | Local version of the front end that reads Bid Forms and reports straight from disk (default `<repo>/drop_folder`, override with `LOCAL_DATA_DIR`); no Databricks needed |
| `app.yaml` | Databricks App config: start command and environment variables mapped from app resources and secrets |
| `requirements.txt` | Python dependencies for the deployed app |
| `.streamlit/config.toml` | Streamlit server settings |
| `static/ea_logo.png` | Environment Agency logo |
| `backend_helpers/utils.py` | Creates the Databricks `WorkspaceClient` (OAuth service principal when deployed, PAT when run locally) and copies UC volume folders/files to a local temp directory |
| `backend_helpers/docx_preprocess.py` | Rewrites a `.docx`'s `word/document.xml` before `mammoth` conversion: replaces checkbox shapes with inline ☒ / ☐ and maps symbol-font characters to Unicode |
| `frontend_helpers/utils.py` | Streamlit helpers (password check) |

## Environment variables

| Variable | Description | Source | Token scope(s) |
| --- | --- | --- | --- | 
| `UC_VOLUME` | Base UC volume path (forms are read from `<UC_VOLUME>/UC3/inbox`, reports from `<UC_VOLUME>/UC3/reports`) | Databricks | N/A |
| `LOCAL_DATA_DIR` | Data folder for `app_local.py` (optional, defaults to `drop_folder`) | Local | N/A |
| `AI_BASE_URL` | AI Gateway endpoint | Databricks developer settings | N/A |
| `LLM_TOKEN` | AI Gateway token | Databricks developer settings | `ai-gateway` |
| `DATABRICKS_HOST` | Workspace URL | Databricks | N/A |
| `DATABRICKS_TOKEN` | Personal access token (local runs only) | Databricks developer settings | `all-apis` |

## Running locally (on AVD machine)

Put the variables above in a `.env` file, then run from repo-level directory:

```bash
source .venv/Scripts/activate
streamlit run app/app.py
```

To browse local files without Databricks (reads `drop_folder/inbox` and `drop_folder/reports`):

```bash
python app/app_local.py
```

## Deployed execution

Deployed as a Databricks App. `app.yaml` supplies the start command and environment variables.
