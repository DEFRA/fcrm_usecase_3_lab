# Databricks notebook source
# /// script
# [tool.databricks.environment]
# environment_version = "6"
# ///
# MAGIC %md
# MAGIC # Convert guidance PDFs in file volume to markdown
# MAGIC
# MAGIC This notebook only needs running once, before the main agent code.
# MAGIC 1. Parses the guidance PDFs using `ai_parse_document()`
# MAGIC 2. Converts the parsed elements (including HTML tables) to markdown
# MAGIC 3. Saves each document as markdown in the context directory, ready to give to the agent

# COMMAND ----------

from pathlib import Path

# COMMAND ----------

# DBTITLE 1,Configuration
PDF_DIR = "/Volumes/prd_dash_lab/ea_fcrm_ai_labs/ai_labs/UC3/Guidance/"
OUTPUT_DIR = "/Volumes/prd_dash_lab/ea_fcrm_ai_labs/ai_labs/UC3/context_helper/"

# Source PDF filename -> output markdown filename
OUTPUT_FILENAMES = {
    "Moderation_27-28_Guidance.pdf": "moderation_guidance.md",
    "Measures in Interest of Safety (MIOS) Guidance.pdf": "mios_guidance.md",
}

# Widget exposes the PDF location to the SQL cell as a named parameter
dbutils.widgets.text("pdf_dir", PDF_DIR)

# COMMAND ----------

# MAGIC %md
# MAGIC ## Parse docs

# COMMAND ----------

# MAGIC %sql
# MAGIC
# MAGIC WITH corpus AS (
# MAGIC   SELECT
# MAGIC     path,
# MAGIC     ai_parse_document(content) AS parsed
# MAGIC   FROM READ_FILES(:pdf_dir, format => 'binaryFile', pathGlobFilter => '*.pdf')
# MAGIC ),
# MAGIC
# MAGIC elements AS (
# MAGIC   SELECT
# MAGIC     path,
# MAGIC     CAST(variant_get(e, '$.id') AS INT)         AS id,
# MAGIC     CAST(variant_get(e, '$.type') AS STRING)    AS type,
# MAGIC     CAST(variant_get(e, '$.content') AS STRING) AS content
# MAGIC   FROM corpus
# MAGIC   LATERAL VIEW explode(
# MAGIC     CAST(variant_get(parsed, '$.document.elements') AS ARRAY<VARIANT>)
# MAGIC   ) ex AS e
# MAGIC   WHERE CAST(variant_get(e, '$.type') AS STRING)
# MAGIC         NOT IN ('figure', 'page_header', 'page_footer', 'page_number')
# MAGIC ),
# MAGIC
# MAGIC -- Step 1-2: mark cell starts (chr(1)) and row ends (chr(2)), strip other tags, clean text
# MAGIC table_flat AS (
# MAGIC   SELECT
# MAGIC     path,
# MAGIC     id,
# MAGIC     content,
# MAGIC     regexp_replace(
# MAGIC       replace(replace(replace(replace(replace(          -- decode entities, escape pipes
# MAGIC         regexp_replace(                                 -- strip all remaining tags
# MAGIC           regexp_replace(                               -- row end -> marker
# MAGIC             regexp_replace(                             -- cell start -> marker
# MAGIC               regexp_replace(content, '(?is)<br\\s*/?>', ' '),
# MAGIC               '(?is)<t[hd](\\s[^>]*)?>', chr(1)),
# MAGIC             '(?is)</tr>', chr(2)),
# MAGIC           '(?s)<[^>]+>', ''),
# MAGIC         '&nbsp;', ' '), '&lt;', '<'), '&gt;', '>'), '&amp;', '&'), '|', '\\|'),
# MAGIC       '\\s+', ' ') AS marked
# MAGIC   FROM elements
# MAGIC   WHERE type = 'table'
# MAGIC ),
# MAGIC
# MAGIC -- Step 3: one string per row (only rows that contain at least one cell)
# MAGIC table_rows AS (
# MAGIC   SELECT
# MAGIC     path,
# MAGIC     id,
# MAGIC     content,
# MAGIC     filter(split(marked, chr(2)), r -> instr(r, chr(1)) > 0) AS rows
# MAGIC   FROM table_flat
# MAGIC ),
# MAGIC
# MAGIC -- Step 4: render markdown table
# MAGIC table_md AS (
# MAGIC   SELECT
# MAGIC     path,
# MAGIC     id,
# MAGIC     CASE
# MAGIC       WHEN size(rows) > 0 THEN
# MAGIC         concat_ws('\n',
# MAGIC           concat(
# MAGIC             array(
# MAGIC               concat(trim(regexp_replace(replace(rows[0], chr(1), ' | '), '\\s+', ' ')), ' |'),
# MAGIC               concat('|', repeat(' --- |', length(rows[0]) - length(replace(rows[0], chr(1), ''))))
# MAGIC             ),
# MAGIC             transform(
# MAGIC               slice(rows, 2, size(rows)),
# MAGIC               r -> concat(trim(regexp_replace(replace(r, chr(1), ' | '), '\\s+', ' ')), ' |')
# MAGIC             )
# MAGIC           )
# MAGIC         )
# MAGIC       ELSE content   -- fallback: keep raw content if nothing could be parsed
# MAGIC     END AS md
# MAGIC   FROM table_rows
# MAGIC ),
# MAGIC
# MAGIC md_elements AS (
# MAGIC   SELECT
# MAGIC     path,
# MAGIC     id,
# MAGIC     CASE
# MAGIC       WHEN type = 'title'          THEN concat('# ', content)
# MAGIC       WHEN type = 'section_header' THEN concat('## ', content)
# MAGIC       ELSE content
# MAGIC     END AS md
# MAGIC   FROM elements
# MAGIC   WHERE type <> 'table'
# MAGIC
# MAGIC   UNION ALL
# MAGIC
# MAGIC   SELECT path, id, md FROM table_md
# MAGIC )
# MAGIC
# MAGIC SELECT
# MAGIC   path,
# MAGIC   concat_ws(
# MAGIC     '\n\n',
# MAGIC     transform(
# MAGIC       array_sort(collect_list(struct(id, md))),
# MAGIC       x -> x.md
# MAGIC     )
# MAGIC   ) AS markdown_content
# MAGIC FROM md_elements
# MAGIC WHERE md IS NOT NULL AND trim(md) <> ''
# MAGIC GROUP BY path

# COMMAND ----------

# MAGIC %md
# MAGIC ## Save markdown files to volume

# COMMAND ----------

parsed_df = _sqldf.toPandas()

output_dir = Path(OUTPUT_DIR)
output_dir.mkdir(parents=True, exist_ok=True)

found = {Path(path).name for path in parsed_df["path"]}
missing = set(OUTPUT_FILENAMES) - found
unexpected = found - set(OUTPUT_FILENAMES)
if missing or unexpected:
    raise ValueError(f"PDFs do not match OUTPUT_FILENAMES. Missing: {sorted(missing)}; unexpected: {sorted(unexpected)}")

for row in parsed_df.itertuples(index=False):
    output_path = output_dir / OUTPUT_FILENAMES[Path(row.path).name]
    output_path.write_text(row.markdown_content.strip() + "\n", encoding="utf-8")
    print(f"Wrote {output_path}")