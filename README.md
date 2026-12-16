# AI-Assisted SAP Data Migration (FI / CO / PS / Business Partner)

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
pip install -r requirements.txt
make data      # generate the legacy extracts   (python -m src.data_generation.generate_sap_data)
make profile   # profile them, write the report (python -m src.profiling.run_profiling)
make validate  # cleanse, validate, remediation workbook (python -m src.validation.run_validation)
make reconcile # build load files and reconcile them     (python -m src.reconciliation.run_reconciliation)
make test      # run all tests                  (python -m pytest -q)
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

## Data profiling (`reports/profiling/`)

![Profiling report](docs/images/profiling_report.png)

`make profile` reads all 13 extracts and writes
[`profiling_report.html`](reports/profiling/profiling_report.html) (download and open in a
browser), plus CSV and JSON outputs.

| Part | What it does |
|---|---|
| Extract completeness | Compares record counts with the extraction manifest (REQ-002) |
| Field profiles | Fill rate, distinct values, min/max, top values and character patterns per column (e.g. postal codes `99999` vs `A9A 9A9`) |
| 36 SQL checks (DuckDB) | Duplicate keys, links between objects (WBS → project → cost center, settlement → cost center, open item → partner, cost element → GL account), value-map coverage, formats – each tied to a functional-spec rule ID |
| Financial checks | Trial balance per company code; AR/AP reconciliation accounts vs open-item totals |
| Selection preview | Records the selection rules will exclude, for business sign-off |
| Answer-key comparison | Detects **132 of 132** injected defects and **194 of 194** expected exclusions |

**Privacy:** names, e-mails, tax numbers, cities and postal codes are masked in the
report – only counts, lengths and patterns are shown. `profile_summary.json` holds
metadata only; it is the input the AI assistant will receive later (REQ-070).

## Cleansing and validation (`reports/validation/`)

![Validation report](docs/images/validation_report.png)

`make validate` takes the raw extracts (never modified), applies the automatic fixes
from the functional spec, re-runs every check, and gives each record a load-readiness
status.

| Result | Value |
|---|---|
| Automatic corrections (logged with before/after values) | 25 – duplicate rows removed, names trimmed, GL texts filled, baseline dates defaulted |
| Findings before → after cleansing | 136 → 111 (Critical 49 → 42) |
| In-scope records loadable | 95.8% (3,324 of 3,468) – passes the Mock 1 gate (≥ 85%) |
| Not ready | 144, of which 103 are blocked by a dependency (e.g. open items of a blocked customer, WBS elements under a blocked parent or with a missing cost center) |
| Financial blockers | 3 – trial balance out of balance (3000), AR recon difference (2000), balance on a missing GL account |
| Injected defects handled | 132 of 132 – auto-fixed or listed in the workbook |

**Outputs**

- [`remediation_workbook.xlsx`](reports/validation/remediation_workbook.xlsx) – what a
  client's data owners receive: one sheet per area (BP, CO/GL, PS, open items, financial)
  with rule ID, severity, owner and suggested fix; yellow columns for Status, Corrected
  value and Comment (with drop-downs); an exclusion sign-off sheet; the auto-fix log; and
  a Summary sheet whose formulas update as owners close findings.
- [`validation_report.html`](reports/validation/validation_report.html) – mock-load gates,
  readiness by object, remaining findings, financial blockers.
- `record_status.csv`, `change_log.csv`, `metrics.json`.

## Load files and reconciliation (`data/load/`, `reports/reconciliation/`)

`make reconcile` builds Migration Cockpit-style load files from the validated data and
reconciles them against the source extracts. The load files stand in for the S/4HANA
target.

**Load files** – 11 files in load order (cost centers → GL accounts → Business Partners →
projects → WBS → settlement rules → open items), 4,210 records:

- Only READY and READY WITH ISSUES records; 144 rejected records listed with the reason
- 811 legacy customers/vendors → new Business Partner numbers (`xref_business_partners.csv`)
- Value maps applied (payment terms, BP grouping and roles, project profiles)
- Cost elements merged into GL accounts as in S/4HANA (primary → type P, secondary → type S)
- Open items posted at cutover against the migration clearing account 199999

**Reconciliation** – [`reconciliation_report.html`](reports/reconciliation/reconciliation_report.html)

| Check | Result |
|---|---|
| RC-001 Record counts: extracted = loaded + rejected + excluded + duplicates removed | ✓ 10 of 10 objects |
| RC-002 Keys and references resolve (BP cross-reference, WBS → project/parent/cost center, …) | ✓ 12 of 12 checks |
| RC-003 Loaded field values equal the source after mapping (every record) | ✓ 26 of 26 fields |
| RC-004 Loaded AR/AP totals vs GL reconciliation accounts, per company code | ✕ 5 explained by rejected items, 1 unexplained (2000 AR: 1,250.00 EUR already different in ECC) |
| RC-005 Migration clearing account 199999 nets to zero | ✕ fully explained: open items not loaded + incomplete trial balance in 3000 |

**Finance sign-off: not ready** – the report lists every open point with its amount and
cause. Reconciliation also caught a gap in the validation logic: WBS elements whose
responsible cost center does not exist were rated "loads with issues", but S/4HANA would
reject them. They are now blocked as a dependency.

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
├── config/mapping/           # source dictionary, target fields, answer key, decisions, approved mappings
├── data/
│   ├── raw/                  # synthetic ECC extracts + manifest
│   ├── ground_truth/         # injected_issues.csv (answer key)
│   └── load/                 # load files, BP cross-reference, rejected records
├── docs/                     # requirements, functional spec
├── reports/profiling/        # profiling report (HTML) + CSV/JSON outputs
├── reports/validation/       # remediation workbook (Excel), validation report
├── reports/reconciliation/   # reconciliation report (HTML) + CSV results
├── reports/mapping/          # review queue, answer-key check, audit log
├── src/data_generation/      # generate_sap_data.py
├── src/profiling/            # loader, field profiling, SQL checks, report
├── src/cleansing/            # automatic fixes with change log
├── src/validation/           # readiness status, remediation workbook, report
├── src/load/                 # cross-reference and load files
├── src/reconciliation/       # RC-001 – RC-005 and report
├── src/mapping/              # AI-suggested mappings, guardrail, consultant review, audit log
├── tests/                    # pytest tests
├── Makefile
└── requirements.txt
```

## AI-assisted mapping (`reports/mapping/`)

The assistant proposes which legacy field feeds which load-file field. A consultant approves each one. Nothing in the load changes until it is approved, and every decision is recorded.

- **Input is metadata only:** field names, SAP short texts, types and value shapes. Top values are never sent, and personal-data columns carry no shapes either. A test checks that customer names and e-mail addresses never reach the prompt.
- **Two suggesters, one guardrail.** A rule-based baseline is always available and is the default. A local model (Ollama, `MAPPING_PROVIDER=ollama`) is optional. If the model is unreachable or answers badly, the run falls back to the baseline and records why. Every suggestion must name a known source and target field and the same business object (a vendor field never goes into a customer file).
- **Human decision.** `reports/mapping/review_queue.csv` lists every in-scope field. The consultant records APPROVE, CHANGE, REJECT or blank (pending) in `config/mapping/decisions.csv`, with a named reviewer. `make mapping-apply` refuses the whole file if any row is invalid, then writes `config/mapping/approved_mappings.csv`.
- **Audit log.** `reports/mapping/audit_log.jsonl` is append-only. Each line carries the hash of the line before it, so editing or deleting any entry breaks the chain, and the apply step checks this.

| Measure (synthetic answer key, 103 fields) | Result |
|---|---|
| Rule-based baseline, correct | 81 of 103 (78.6%) |
| Wrong target / suggested where none belongs | 12 / 10 |
| Guardrail rejections | 0 |

The 22 errors are listed in the answer-key check (`answer_key_check.csv`). Ten are fields that should not be loaded but get a target, and twelve are wrong targets. These are the cases the consultant has to see. The local-model path is built and tested with a stub; no model has been run against this data yet.

```bash
make mapping          # suggestions, review queue, metrics, audit entry
make mapping-apply    # after the consultant has filled config/mapping/decisions.csv
```

## Approved mappings drive the load (`data/load/mapping_coverage.csv`)

Every value copied into a load file is read from its **effective source field**. That is the consultant's approved mapping if one exists, otherwise the declared default. Each column is checked and given a status:

| Status | Meaning | Effect |
|---|---|---|
| APPROVED | Approved source from the same SAP table, and the only approval | Value read from the approved field |
| NOT APPROVED | No approval for this column | Declared default used; flagged; blocks strict mode |
| CONFLICT | More than one approved source for the same column | Default used; flagged; blocks strict mode |
| KEY MISMATCH | Record-identity column (legacy number, cost center, WBS, project, GL account, settlement sequence) approved from another field | Key stays fixed, because the cross-reference and validation depend on it; blocks strict mode |
| VALUE MAP | Passed through a business-approved value map (spec section 7) | No field-level approval needed |
| RULE | Generated by a spec rule (BP numbers, cutover posting date, clearing account) | No approval needed |

- `make load` (default, `LOAD_MAPPING_GATE=report`) writes the files and flags what is not approved.
- `make load-strict` writes nothing while any column is NOT APPROVED, CONFLICT or KEY MISMATCH, and lists every blocked column.
- RC-003 checks the loaded values against the same effective source, so an approved change is reconciled rather than reported as an error.

Declared lineage is in `src/load/lineage.py`, and a test checks it against the columns the load really produces. The mapping dictionary covers all copied source fields (SKB1, KNB1, LFB1, BSIK and COBRB were added in this step).

**Current state:** 82 copied columns are not approved, because `approved_mappings.csv` is empty. Strict mode will pass once the consultant has approved each of them in `decisions.csv`, and `make mapping-apply` has been run.

## Progress

- [x] Requirements document
- [x] Functional spec with numbered rules (CR-001: scope extended to CO and PS)
- [x] SAP-style synthetic extracts with answer key and tests
- [x] Data profiling report – 36 SQL checks, financial checks, HTML report
- [x] Cleansing (auto-fix rules) with before/after metrics
- [x] Validation, record readiness with dependencies, remediation workbook
- [x] Load files in dependency order, Business Partner cross-reference
- [x] Reconciliation RC-001 – RC-005 with finance sign-off report
- [x] AI-suggested mappings with consultant approval and audit log
- [ ] Mock 1 → 3 simulation, readiness report, demo video

## Disclaimer

All data is synthetic and the client is fictional. Table and field names follow
standard, publicly documented SAP structures. No client data or proprietary
software from any employer or vendor is used or reproduced.
