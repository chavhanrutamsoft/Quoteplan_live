# RAG Doc Format Rules (QuotePlan Chatbot)

## Goal

**Same content as `final_Doc.docx`** — only fix structure for ingest. Do **not** invent new headings or rewrite meaning.

## Allowed changes

1. Apply real Word styles: **Heading 1 / 2 / 3** (not Bold-as-heading)
2. Delete **empty** headings (`:`, blank)
3. Move video lines into section body: `Title - https://...`
4. Fix list numbering so each procedure starts at **1.** (never 12, 13… continuing from previous section)
5. Optional: demote H5→H3 if too deep — **keep the same title text**

## Not allowed

- New headings like “Modules at a glance” if they were not in the source
- Renaming “4. Create Lead Notes / Notes Management” → “How to Add Lead Notes”
- Dropping steps, field names, error messages, or rules
- Auto-continuing Word numbered lists across sections

## Heading levels

| Style | Use for |
|-------|---------|
| Heading 1 | Module (`Module: Lead Management OR CRM`) |
| Heading 2 | Feature from source (`2. How to Create a Lead`) |
| Heading 3 | Sub-topic from source (`6.1 Lead View Permission`) |
| Heading 4+ | Prefer map to H3; keep original title |

## Numbered steps and bullets

**Best for RAG + Word:** put markers in the paragraph text itself (`1.` / `-`), not Word auto-list.

```
Steps to Add Notes
1. Open the required Lead.
2. Navigate to the Notes tab.
3. Click Add and choose one of the following:
- Notes
- Sub-notes
4. Enter the required details.
5. Click Save.
```

Why: ingest reads `paragraph.text` only. Word visual bullets without `1.`/`-` in text ≈ **no bullets in Qdrant**. Auto List Number also causes 12, 13… bugs.

Plain lines (no numbers) still retrieve OK if order is kept, but are harder for humans and for step-order answers.

## Sample file

`RAG_FORMAT_SAMPLE.docx` = Overview + AI + Lead from `final_Doc.docx`: same titles/body, empty `:` headings removed, list markers written as text `1.` / `-`.
