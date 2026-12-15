# 02 – AI-Assisted SAP Data Migration (FI / CO / PS / Business Partner)

A simulated ECC → S/4HANA data migration for a fictional manufacturer, built the way
a real migration project is delivered: requirements → functional spec → synthetic
legacy extracts → profiling → cleansing → validation → load files → reconciliation
→ readiness report, with AI-suggested mappings that a consultant approves.

## Scenario

**Cascade Industrial Corp.** *(fictional)* runs SAP ECC 6.0 in three company codes
and one controlling area:

| Company code | Country | Currency |
|---|---|---|
| 1000 | United States (also serves Canada) | USD |
| 2000 | Germany | EUR |
| 3000 | India | INR |

In scope: cost centers, GL accounts and cost elements, customers and vendors
(→ Business Partner), projects, WBS elements, settlement rules, open AR/AP items,
and GL balances for reconciliation.

## Quick start

```bash
cd 02-ai-assisted-migration
pip install -r requirements.txt
make data     # or: python -m src.data_generation.generate_sap_data
make test     # or: python -m pytest -q
```

Options: `--seed 7` for a different but reproducible dataset, `--scale 2` for double
the volume (defect counts stay the same).

## Synthetic legacy extracts (`data/raw/`)

About 4,800 records across 13 SAP-style extracts, using standard field names:

| Area | Extract | Key fields |
|---|---|---|
| CO | `CSKS_cost_centers` | KOKRS, KOSTL, DATAB/DATBI, BUKRS, PRCTR, KOSAR, VERAK |
| CO/FI | `CSKB_cost_elements` | KSTAR, KATYP (primary/secondary) |
| FI | `SKB1_gl_accounts` | SAKNR, BUKRS, MITKZ (reconciliation account type), XOPVW |
| BP | `KNA1_customers`, `KNB1_customer_company_codes` | KUNNR, NAME1, LAND1, PSTLZ, KTOKD, LOEVM / AKONT, ZTERM |
| BP | `LFA1_vendors`, `LFB1_vendor_company_codes` | LIFNR, STCD1 (tax number), KTOKK / AKONT, ZTERM |
| PS | `PROJ_projects` | PSPID, VBUKR, PROFL (project profile) |
| PS | `PRPS_wbs_elements` | POSID, PSPHI, PARENT, STUFE, FKSTL, BELKZ, FAKKZ |
| PS/CO | `COBRB_settlement_rules` | POSID, KONTY, KOSTL (receiver), PROZS (%) |
| FI | `BSID_ar_open_items`, `BSIK_ap_open_items` | BUKRS, BELNR, GJAHR, BUZEI, BUDAT, ZFBDT, WAERS, WRBTR, DMBTR, SHKZG, HKONT |
| FI | `GL_BALANCES_cutover` | RBUKRS, RACCT, HSLVT (trial balance at cutover) |

`extract_manifest.csv` records the row count and extraction timestamp of each file,
so completeness can be checked before processing.

## Answer key (`data/ground_truth/injected_issues.csv`)

The generator injects realistic legacy-data problems and logs each one with the
functional-spec rule it should trigger. This makes it possible to **measure** how
well the validation rules and the AI assistant detect problems, instead of just
claiming it.

| Area | Injected defects | Examples |
|---|---|---|
| Business Partner | 57 | Exact and fuzzy duplicates, invalid postal codes, missing payment terms, unmapped payment terms, wrong reconciliation account, missing tax numbers |
| Open items | 29 | Orphan items, posting after cutover, missing currency or baseline date, duplicate document keys |
| Project System | 22 | WBS without project, hierarchy loop, settlement not 100%, expired or missing cost centers, unmapped project profile |
| Cost centers | 13 | Duplicate key, missing profit center, out-of-scope company code, expired but still referenced |
| GL / trial balance | 11 | Account missing from master, cost element without GL account, trial balance not zero, recon account ≠ subledger |

Plus 194 expected **exclusions** (one-time accounts, deletion flags, inactive accounts,
expired cost centers) to test the selection rules.

## Documents

| Document | Purpose |
|---|---|
| [01_requirements.md](docs/01_requirements.md) | Scope, selection, data-quality, reconciliation, AI and privacy requirements |
| [02_functional_spec.md](docs/02_functional_spec.md) | Numbered rules (CC, GL, TB, BP, PS, OI, SEL, TR, RC), severities, actions, load sequence, value maps |
| `config/value_maps/` | Payment terms, account group → BP grouping/roles, project profiles |

## Folder structure

```
02-ai-assisted-migration/
├── config/value_maps/        # business-approved value mappings
├── data/
│   ├── raw/                  # synthetic ECC extracts + manifest
│   └── ground_truth/         # injected_issues.csv (answer key)
├── docs/                     # requirements, functional spec
├── src/data_generation/      # generate_sap_data.py
├── tests/                    # pytest tests
├── Makefile
└── requirements.txt
```

## Progress

- [x] Requirements document
- [x] Functional spec with numbered rules (CR-001: scope extended to CO and PS)
- [x] SAP-style synthetic extracts with answer key and tests
- [ ] Data profiling report
- [ ] Cleansing (auto-fix rules) with before/after metrics
- [ ] Validation engine and remediation reports
- [ ] Load files in dependency order
- [ ] Reconciliation (counts, keys, AR/AP/GL totals by company code)
- [ ] AI-suggested mappings with consultant approval and audit log
- [ ] Mock 1 → 3 simulation, readiness report, demo video

## Disclaimer

All data is synthetic and the client is fictional. Table and field names follow
standard, publicly documented SAP structures. No client data or proprietary
software from any employer or vendor is used or reproduced.
