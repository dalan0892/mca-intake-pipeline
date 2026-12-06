# Domain packs

A pack is configuration for one kind of application; the core in `src/mca_intake/` must not
contain domain-specific logic. Every pack has the same files:

| File              | Purpose                                                      |
|-------------------|--------------------------------------------------------------|
| `doc_types.yaml`  | document types the classifier may assign                     |
| `schemas/*.json`  | JSON schema per document type for extraction                 |
| `rules.yaml`      | completeness and business rules                              |
| `checks.py`       | rule checks computed in code (money only with `Decimal`)     |
| `templates/`      | follow-up email templates                                    |
| `crm_map.yaml`    | mapping from extracted fields to CRM properties              |
| `SKILL.md`        | domain notes for the prompts                                 |

- `mca/`: merchant cash advance applications, the first pack.
- `construction/`: the example second pack, which keeps the core honest.

The pack folders are empty for now; each file is added by the step that uses it.
