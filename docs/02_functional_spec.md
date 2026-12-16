# Functional Specification – Data Quality, Selection and Transformation Rules

**Project:** AI-Assisted Data Migration – ECC → S/4HANA (FI, CO, PS, Business Partner)
**Client:** Cascade Industrial Corp. *(fictional)*
**Document version:** 0.1 (Draft)
**Author:** Elsa Rose
**Date:** 14 Dec 2026
**Related documents:** `01_requirements.md` (requirements), `03_target_design.md` (to follow)

> All data is synthetic. Table and field names follow standard, publicly documented
> SAP structures.

---

## 1. Purpose

This specification turns the requirements in `01_requirements.md` into numbered,
testable rules. Every rule has an ID (for example `PS-006`) that is used in:

- the validation code (each check reports the rule ID it enforces),
- the remediation reports sent to business data owners,
- the tests, and
- the synthetic answer key (`data/ground_truth/injected_issues.csv`), so detection
  can be measured.

## 2. Change request CR-001 – scope extension to CO and PS

| Item | Detail |
|---|---|
| Requested by | Finance Controller (fictional) |
| Reason | WBS elements and settlement rules reference cost centers, and AR/AP must reconcile to the GL. Migrating BP and open items alone would leave these links untested. |
| Change | Add cost centers, cost elements, GL accounts, GL balances, projects, WBS elements and settlement rules to scope. |
| Impact | New objects OBJ-05 to OBJ-10 (below); load sequence updated; `01_requirements.md` section 3 to be updated in v0.2. |
| Status | Approved for Mock 1 |

## 3. Objects and load sequence

Objects are loaded in dependency order. An object can only load once everything it
references is in the target.

| Seq | ID | Object | Source extract | Depends on |
|---|---|---|---|---|
| 1 | OBJ-05 | Cost centers | `CSKS_cost_centers` | Company codes, profit centers (configuration) |
| 2 | OBJ-06 | GL accounts (incl. former cost elements) | `SKB1_gl_accounts`, `CSKB_cost_elements` | Chart of accounts (configuration) |
| 3 | OBJ-01 | Customers → Business Partner | `KNA1_customers`, `KNB1_customer_company_codes` | GL reconciliation accounts |
| 4 | OBJ-02 | Vendors → Business Partner | `LFA1_vendors`, `LFB1_vendor_company_codes` | GL reconciliation accounts |
| 5 | OBJ-07 | Projects | `PROJ_projects` | Project profiles (configuration) |
| 6 | OBJ-08 | WBS elements | `PRPS_wbs_elements` | Projects, cost centers |
| 7 | OBJ-09 | Settlement rules | `COBRB_settlement_rules` | WBS elements, cost centers |
| 8 | OBJ-03 | Open AR items | `BSID_ar_open_items` | Customers (BP), GL accounts |
| 9 | OBJ-04 | Open AP items | `BSIK_ap_open_items` | Vendors (BP), GL accounts |
| 10 | OBJ-10 | GL balances (reconciliation only – not loaded) | `GL_BALANCES_cutover` | – |

**S/4HANA note:** cost elements no longer exist as a separate master in S/4HANA.
Primary and secondary cost elements become GL accounts with a GL account type
(primary costs/revenue or secondary costs). Rule GL-004 checks this.

## 4. Severity and action definitions

| Severity | Meaning (from REQ-036) |
|---|---|
| **Critical** | The record cannot be loaded, or it would load wrong financial data. Must be fixed before the mock load. |
| **High** | The record loads but must be fixed before go-live. |
| **Low** | Accepted risk or cosmetic; fixed automatically where possible. |

| Action | Meaning |
|---|---|
| **AUTO-FIX** | The pipeline corrects the value and logs the before/after value. |
| **REMEDIATE** | The business data owner corrects the record in the source system (listed in the remediation report). |
| **REVIEW** | A business decision is needed (e.g. merge duplicates, migrate or not). |
| **EXCLUDE** | The record is not migrated; it appears in the exclusion report for sign-off. |

## 5. Selection rules

| ID | Rule | Objects | Requirement |
|---|---|---|---|
| SEL-001 | Accounts in one-time account groups (CPD) are not created as Business Partners. | Customers, vendors | REQ-020, REQ-042 |
| SEL-002 | Accounts flagged for deletion (`LOEVM = X`) **with no open items** are excluded. With open items, see BP-007. | Customers, vendors | REQ-021 |
| SEL-003 | Accounts with no posting in the 24 months before cutover (`ZZ_LAST_POSTING`) and no open items are excluded. | Customers, vendors | REQ-020 |
| SEL-004 | Cost centers whose validity ended before cutover (`DATBI` < cutover date) are excluded, unless still referenced (see CC-004). | Cost centers | CR-001 |
| SEL-005 | Only open, uncleared items as of the cutover date are migrated. Special G/L items are out of scope. | AR/AP open items | REQ-023 |

`ZZ_LAST_POSTING` is a derived field added during extraction (latest posting date
for the account across all company codes).

## 6. Data-quality rules

### 6.1 Cost centers (CSKS)

| ID | Rule | Severity | Action |
|---|---|---|---|
| CC-001 | Cost center key (controlling area + cost center) is unique in the extract. | Critical | AUTO-FIX (drop exact duplicate rows) |
| CC-002 | A profit center is assigned. | High | REMEDIATE |
| CC-003 | Company code is one of the in-scope company codes (1000, 2000, 3000). | Critical | REVIEW |
| CC-004 | An expired cost center is not referenced by any WBS element or settlement rule. | High | REVIEW (extend validity or change the reference) |
| CC-005 | Person responsible (`VERAK`) is filled. | Low | REMEDIATE |

### 6.2 GL accounts and cost elements (SKB1, CSKB)

| ID | Rule | Severity | Action |
|---|---|---|---|
| GL-001 | Every account with a balance or open items exists in the GL account master for that company code. | Critical | REMEDIATE |
| GL-002 | The reconciliation account in customer/vendor company code data is a reconciliation account of the right type (`MITKZ = D` for customers, `K` for vendors). | Critical | REMEDIATE |
| GL-003 | Account description (`TXT50`) is filled. | Low | AUTO-FIX (copy from chart of accounts) |
| GL-004 | Every primary cost element has a matching GL account (S/4HANA merges the two). Secondary cost elements are created as GL accounts of type "secondary costs". | Critical | REMEDIATE |

### 6.3 Trial balance (GL balances)

| ID | Rule | Severity | Action |
|---|---|---|---|
| TB-001 | GL balances per company code net to zero (debits = credits). An imbalance means the extract is incomplete. | Critical | REVIEW (re-extract) |
| TB-002 | The balance of each AR/AP reconciliation account equals the sum of open items for that company code (local currency, zero tolerance). | Critical | REVIEW with Finance |

### 6.4 Business Partners – customers and vendors (KNA1/KNB1, LFA1/LFB1)

| ID | Rule | Severity | Action |
|---|---|---|---|
| BP-001 | No exact duplicate rows (same account number) in the extract. | Critical | AUTO-FIX (drop duplicate rows) |
| BP-002 | No likely duplicates: similar name (fuzzy score ≥ 90 after normalizing case, punctuation, spaces and legal form) **and** same country and postal code. | High | REVIEW (merge decision) |
| BP-003 | Postal code matches the country format: US `NNNNN`, DE `NNNNN`, IN `NNNNNN`, CA `A1A 1A1`. | High | REMEDIATE |
| BP-004 | E-mail address, if filled, is well formed (`name@domain.tld`). | Low | REMEDIATE |
| BP-005 | Payment terms are filled in each company code. | High | REMEDIATE |
| BP-006 | Legacy payment terms exist in the payment-terms value map. | Critical | REVIEW (extend the value map) |
| BP-007 | An account flagged for deletion that still has open items is sent to the business for a decision. | High | REVIEW |
| BP-008 | The account group exists in the account-group value map (BP grouping and roles). | Critical | REVIEW |
| BP-009 | Names have no leading, trailing or repeated spaces. | Low | AUTO-FIX (trim) |
| BP-010 | German and Indian vendors have a tax number (`STCD1`). *(Answers open question Q2 in the requirements.)* | High | REMEDIATE |

### 6.5 Projects, WBS elements and settlement rules (PROJ, PRPS, COBRB)

| ID | Rule | Severity | Action |
|---|---|---|---|
| PS-001 | Every WBS element belongs to a project in the extract. | Critical | REMEDIATE |
| PS-002 | Every WBS parent exists in the same project, and the hierarchy has no loops. | Critical | REMEDIATE |
| PS-003 | WBS company code equals the project's company code. | High | REMEDIATE |
| PS-004 | The responsible cost center (`FKSTL`) exists and is valid at cutover. | High | REMEDIATE |
| PS-005 | Each settlement receiver cost center exists and is valid at cutover. | Critical | REMEDIATE |
| PS-006 | Settlement percentages per WBS element total exactly 100%. | Critical | REMEDIATE |
| PS-007 | Every account-assignment WBS element (`BELKZ = X`) has a settlement rule. | High | REMEDIATE |
| PS-008 | The legacy project profile exists in the project-profile value map. | Critical | REVIEW (extend the value map) |

### 6.6 Open AR/AP items (BSID, BSIK)

| ID | Rule | Severity | Action |
|---|---|---|---|
| OI-001 | The customer/vendor exists in the master data extract and is in migration scope (no orphan items). | Critical | REVIEW with Finance |
| OI-002 | Posting date is on or before the cutover date. | High | REVIEW (likely extract selection error) |
| OI-003 | Document currency (`WAERS`) is filled. | Critical | REMEDIATE |
| OI-004 | Baseline date for payment (`ZFBDT`) is filled. | High | AUTO-FIX (use document date) and report |
| OI-005 | The item's reconciliation account (`HKONT`) matches the account in the customer/vendor master. | High | REVIEW |
| OI-006 | Document key (company code, document number, fiscal year, line item) is unique. | Critical | REVIEW |

## 7. Value mapping

Value maps are maintained in `config/value_maps/` and approved by the business
data owner. A legacy value missing from a map is a Critical defect (BP-006, BP-008,
PS-008).

| Value map | File | Example |
|---|---|---|
| Payment terms | `payment_terms.csv` | `Z030` → `NT30` (legacy duplicate of net 30 consolidated) |
| Account group → BP grouping and roles | `account_groups.csv` | Customer `Z001` → grouping `BP01`, roles `FLCU00;FLCU01` |
| Project profile | `project_profiles.csv` | `ZPS0001` → `ZCAPEX` |

## 8. Standard transformations (AUTO-FIX)

| ID | Transformation |
|---|---|
| TR-001 | Trim leading/trailing spaces and collapse repeated spaces in names and texts. |
| TR-002 | Convert all dates to `YYYY-MM-DD`. |
| TR-003 | Replace legacy customer/vendor numbers with new BP numbers using the cross-reference table (REQ-012). |
| TR-004 | Apply value maps (section 7). |
| TR-005 | Default a missing baseline date to the document date (OI-004) and report it. |

## 9. Reconciliation checks

Run after every mock load (REQ-050 to REQ-055).

| ID | Check | Tolerance |
|---|---|---|
| RC-001 | Records extracted = loaded + rejected + excluded, per object and company code. | 0 |
| RC-002 | Every in-scope legacy key is found in the target via the cross-reference table. | 0 |
| RC-003 | Key fields (name, country, payment terms, cost center, amounts) match between source and target for all records. | 0 |
| RC-004 | Open AR/AP totals per company code, currency and reconciliation account match between source and target. | 0.00 |
| RC-005 | Migration clearing account `199999` balance is zero after the open-item loads and the GL balance load of all other accounts (the GL balance load is simulated in this project). | 0.00 |

## 10. Traceability

| Requirement | Rules |
|---|---|
| REQ-020 / REQ-021 / REQ-023 | SEL-001 – SEL-005, BP-007 |
| REQ-030 (completeness) | CC-002, CC-005, GL-003, BP-005, BP-010, OI-003, OI-004 |
| REQ-031 (validity) | BP-003, BP-004, CC-003, OI-002 |
| REQ-032 (uniqueness) | CC-001, BP-001, BP-002, OI-006 |
| REQ-033 (consistency) | CC-004, GL-001, GL-002, GL-004, PS-001 – PS-007, OI-001, OI-005 |
| REQ-034 (accuracy) | TB-001, TB-002, RC-003, RC-004 |
| REQ-040 – REQ-045 (transformation) | TR-001 – TR-005, BP-006, BP-008, PS-008 |
| REQ-050 – REQ-055 (reconciliation) | RC-001 – RC-005 |

## 11. Synthetic answer key

`src/data_generation/generate_sap_data.py` injects defects for the rules above and
writes each one to `data/ground_truth/injected_issues.csv` with:

| Column | Meaning |
|---|---|
| `CATEGORY` | `DEFECT` (should be caught by a rule) or `EXCLUSION` (should be excluded by a selection rule) |
| `RULE_ID` | Rule from this specification |
| `OBJECT`, `SOURCE_TABLE`, `RECORD_KEY`, `FIELD` | Where the problem is |
| `DESCRIPTION` | What was injected |

The validation stage will be scored against this file (detection rate per rule).

## 12. Record readiness status

After cleansing, every record in scope gets one status. The status follows the
severity definitions in section 4 and the load sequence in section 3.

| Status | Meaning |
|---|---|
| READY | No findings, or only Low (accepted) findings. |
| READY WITH ISSUES | Has a High finding: loads, but must be fixed before go-live. |
| NOT READY | Has a Critical finding: cannot be loaded. |
| NOT READY (DEPENDENCY) | Clean itself, but a record it depends on is not ready, excluded or missing (e.g. open items of a blocked customer; WBS elements of a blocked project, under a blocked parent, or whose responsible cost center does not exist; settlement rules of a blocked WBS element or receiver cost center). |
| EXCLUDED | Removed by a selection rule (section 5); listed for business sign-off. |

Findings with severity and action are sent to business owners in the remediation
workbook (`reports/validation/remediation_workbook.xlsx`), one sheet per area.

## 13. Load files and cross-reference

Load files are written to `data/load/` in the sequence of section 3, one file per
object (Business Partners split into general and company code data). Only records
with status READY or READY WITH ISSUES are included.

| Item | Rule |
|---|---|
| Business Partner numbers | New internal numbers from 1000000001, assigned to loaded customers first, then vendors. Kept in `xref_business_partners.csv` (REQ-012). |
| Cost elements | Primary cost elements become GL account type P on the existing GL account; secondary cost elements are created as GL accounts of type S in every company code. |
| Open items | Posting date = cutover date, original document date kept, offset account `199999` (REQ-013), legacy document key kept as reference. |
| Rejected records | Listed with the reason in `rejected_records.csv`. |

