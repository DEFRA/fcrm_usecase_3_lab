# Overview
These bid forms are **moderation requests** used by the Environment Agency (EA) to secure Grant‑in‑Aid (GiA) or other funding for projects that address statutory, health‑and‑safety, legal‑agreement or time‑constrained obligations.  
Each form tells a concise story: **what the asset is, why it must be acted on now, how the work will be done, what alternatives were considered, how much it will cost and what will happen if funding is not approved**. The tone is formal, objective and risk‑focused, while still highlighting reputational and stakeholder impacts.

---

# Common structure and patterns
- **Header block (identifiers)**
  - `EA Unique Project Reference:` – unique code, often a fiscal‑year range plus a numeric suffix.  
  - `Asset ID Number:` – one or more IDs (may be blank for non‑EA assets).  
  - `Project Name:` – short, descriptive title.  
  - `RFCC:` – regional flood‑ and coastal‑committee designation (e.g., “Yorkshire”, “Anglian (Northern)”).  
  - `Project Type:` – usually “CM DEF PLP” (Capital Maintenance / Defence / Project Lifecycle) and occasionally an additional flag.  
  - `Risk Management Authority:` – EA plus the relevant partner or Council.  

- **Reason for Moderation**
  - Standard checklist of tick‑boxes (Statutory Requirement, Time‑Constrained, Contribution, Legal Agreement, Health & Safety, Other – with free‑text).  
  - The form records which boxes are ticked; the “Other” box is often used for bespoke drivers.

- **Evidence/Justification for Moderation**
  - Begins with **Background** (asset description, ownership, historic context, regulatory status).  
  - May contain a paragraph on recent events, failures, inspections, or legal notices that trigger the need for action.

- **Requirement to Undertake Works**
  - Structured prompt asking the author to explain the **immediacy**, **legal/contractual basis**, **health‑and‑safety implications**, and whether the work is a **MIOS** (Measure in the Interest of Safety).

- **Project Approach and Rational**
  - Narrative of the proposed delivery model (e.g., collaborative delivery framework, CDF partners, internal teams).  
  - Highlights the **least‑cost/least‑risk** principle and any “strategic” rationale (e.g., flood‑risk reduction, habitat protection).

- **Options**
  - A list of **alternative courses of action** (Do Nothing, Do Minimum, Do Something, specific engineering options).  
  - Often includes a short justification why the preferred option is the most cost‑effective or compliance‑driven.

- **Funding Position**
  - Statement of whether other funding streams have been explored.  
  - Summary of **previous GiA, partnership, local levy or other contributions**.  
  - Detailed cost breakdown (sometimes split by financial year or project‑gate).  
  - Reference to a **Partnership Funding Calculator** (PF score, BCR) when applicable.

- **Implications if not approved**
  - Bulleted risks: statutory breach, increased flood risk, reputational damage, possible legal action, loss of partner funding, delay to critical works.

- **Summary**
  - One‑paragraph recap of the need, preferred solution, funding request and key consequences of non‑approval.

- **Additional note for Awareness**
  - Optional free‑text or list of supporting artefacts (e.g., appendix references, photos, model outputs).

**Optional / variable elements**
- Some forms contain **tables** (cost tables, timeline tables, benefit‑benefit tables).  
- A few include **appendix references** or **maps/figures**.  
- In legacy forms the “Reason for Moderation” tick‑box line may be malformed or missing a few options.  
- The “Project Type” field can be blank or contain just “CM”.  

**Formatting conventions**
- All headings are capitalised and often followed by a colon.  
- Paragraphs are plain text; options and implications are presented as bullet lists.  
- Monetary values are written as “£X,XXX” with commas; years are expressed as “2025/26”.  
- Technical jargon (e.g., “MIOS”, “S10 inspection”, “PF score”) appears frequently.  

---

# Template form
```markdown
## EA Unique Project Reference: [PROJECT REF]
### Asset ID Number: [ASSET ID]            (optional)
### Project Name: [PROJECT TITLE]
### RFCC: [REGIONAL COMMITTEE]  
### Project Type: CM DEF PLP               (or modify as required)
### Risk Management Authority: [AUTHORITY]  

## Reason for Moderation  
Please tick all relevant boxes.  
- ☐ Statutory Requirement  
- ☐ Time Constrained  
- ☐ Contribution  
- ☐ Legal Agreement  
- ☐ Health & Safety  
- ☐ Other (please specify): [FREE TEXT]

## Evidence/Justification for Moderation  
**Background**  
[Brief description of the asset, ownership, historic context, regulatory status, recent events or inspections that have triggered the need for action.]

## Requirement to Undertake Works  
[Explain the immediacy of the risk, the statutory or contractual obligation, any health‑and‑safety concerns, and state whether the works are a MIOS, citing any supporting engineering or safety reports.]

## Project Approach and Rational  
[Describe the delivery model (e.g., CDF partners, internal team, procurement route) and the overarching rationale (risk reduction, compliance, strategic objectives).]

## Options  
- **Do Nothing** – [short rationale why this is not acceptable].  
- **Do Minimum** – [brief description].  
- **Do Something / Preferred Option** – [concise description of the chosen engineering solution].  
- **Alternative Option 1** – [optional].  
- **Alternative Option 2** – [optional].  

## Funding Position  
- **Funding sources explored:** [list – GiA, partnership, local levy, other].  
- **Previous moderation funding:** [yes/no – amount and year, if any].  
- **Cost breakdown (by year/gate):**  
  | Year / Gate | Description | Amount (£) |
  |-------------|-------------|-----------|
  | [FY]        | [Item]      | [£X,XXX] |
  | …           | …           | …         |
- **Partnership Funding Calculator:** PF score = [XX] % ; BCR = [X.X]:1 (if applicable).  

## What are the implications of this project not being approved for Moderation?  
- [Risk 1 – statutory breach / legal penalty]  
- [Risk 2 – increased flood/health‑and‑safety risk]  
- [Risk 3 – reputational damage / stakeholder impact]  
- [Risk 4 – loss of partner funding or future contributions]  
- [Any further specific consequence]

## Summary  
[One‑paragraph recap of the need, preferred option, total funding request, and the key consequences of non‑approval.]

## Additional note for Awareness:  
[Optional – list of supporting documents, appendices, maps, photos, or modelling outputs.]
```

---

# Notes for synthetic generation
1. **Maintain the fixed section order** – header → reason → evidence → requirement → approach → options → funding → implications → summary → note. Changing the order will break downstream parsing.  
2. **Use placeholders** exactly as shown (`[PROJECT REF]`, `[PROJECT TITLE]`, etc.) so an AI can replace them reliably.  
3. **Keep language formal and concise**; avoid flowery prose or overly casual phrasing.  
4. **Do not insert real project‑specific data** (locations, monetary amounts, dates, asset IDs). Replace with neutral placeholders or generic ranges (e.g., “£X‑£Y”, “FY 20YY/YY”).  
5. **When tables are needed**, use the simple markdown table syntax shown; keep column headings generic.  
6. **Option lists** should always contain at least “Do Nothing”, “Do Minimum”, and one “Do Something” (the preferred option). Optional extra options may be added but must follow the same bullet style.  
7. **Implication bullets** must reference at least three distinct impact categories (legal, safety, reputation, funding).  
8. **PF score and BCR** are optional – include only if the fictional scenario mentions a partnership funding calculation.  
9. **Avoid copying long explanatory paragraphs** from the source forms; instead summarise the intent in a sentence or two.  
10. **Preserve the “Other note for Awareness” line** (even if left empty) to keep the template identical to source forms.  
11. **Consistent formatting** – headings as `##` for top‑level sections, sub‑headings as `###` where appropriate, bullet points with `-`, tables with pipes.  
12. **Spell out acronyms on first use** (e.g., “Measure in the Interest of Safety (MIOS)”).  

Following these rules will produce synthetic moderation bid forms that look authentic, are easy to populate with fictitious data, and will be processed correctly by downstream tools.
