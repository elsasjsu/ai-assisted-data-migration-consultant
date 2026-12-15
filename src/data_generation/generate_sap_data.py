"""
Generate synthetic SAP ECC-style legacy extracts for an ECC -> S/4HANA migration
covering Controlling (CO), Finance (FI), Project System (PS) and Business Partners.

The data belongs to a fictional client, Cascade Industrial Corp., with three
company codes (1000 US/USD, 2000 DE/EUR, 3000 IN/INR) in one controlling area.

Data-quality defects are injected on purpose. Every injected defect, and every
record that the selection rules should exclude, is written to
data/ground_truth/injected_issues.csv with the functional-spec rule ID it should
trigger (see docs/02_functional_spec.md). Later pipeline stages are measured
against this answer key.

Usage (from the 02-ai-assisted-migration folder):
    python -m src.data_generation.generate_sap_data
    python -m src.data_generation.generate_sap_data --seed 7 --scale 2
"""

from __future__ import annotations

import argparse
import random
import string
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = PROJECT_ROOT / "data" / "raw"
GROUND_TRUTH_DIR = PROJECT_ROOT / "data" / "ground_truth"

# --------------------------------------------------------------------------------------
# Client landscape
# --------------------------------------------------------------------------------------
CUTOVER = date(2026, 12, 31)  # open items and balances are extracted as of this date
EXTRACTED_AT = "2027-01-01T02:00:00"
KOKRS = "A000"  # controlling area
KTOPL = "CAIN"  # chart of accounts

COMPANY_CODES = {
    "1000": {"country": "US", "currency": "USD"},
    "2000": {"country": "DE", "currency": "EUR"},
    "3000": {"country": "IN", "currency": "INR"},
}
HOME_COMPANY_CODE = {"US": "1000", "CA": "1000", "DE": "2000", "IN": "3000"}

# Units of each currency per 1 USD (fixed rates keep the data reproducible).
FX_PER_USD = {"USD": 1.0, "CAD": 1.37, "EUR": 0.92, "INR": 83.0}

AR_RECON, AP_RECON = "140000", "160000"
BANK, CLEARING, RETAINED = "100000", "199999", "300000"

GL_ACCOUNTS = [
    # SAKNR, TXT50, KTOKS, XBILK (balance sheet), MITKZ (recon type), XOPVW (open items)
    (BANK, "Bank - main operating account", "BS", "X", "", ""),
    (AR_RECON, "Trade receivables - domestic", "BS", "X", "D", ""),
    (AP_RECON, "Trade payables - domestic", "BS", "X", "K", ""),
    (CLEARING, "Data migration clearing account", "BS", "X", "", "X"),
    (RETAINED, "Retained earnings", "BS", "X", "", ""),
    ("400000", "Sales revenue - products", "PL", "", "", ""),
    ("500000", "Cost of materials", "PL", "", "", ""),
    ("600000", "Salaries and wages", "PL", "", "", ""),
    ("610000", "Rent and facilities", "PL", "", "", ""),
    ("620000", "Travel expenses", "PL", "", "", ""),
    ("700000", "Depreciation", "PL", "", "", ""),
]

# ECC cost elements (CSKB). In S/4HANA cost elements become GL accounts.
COST_ELEMENTS = [
    # KSTAR, KATYP (category), KTEXT
    ("400000", "11", "Sales revenue - products"),
    ("500000", "1", "Cost of materials"),
    ("600000", "1", "Salaries and wages"),
    ("610000", "1", "Rent and facilities"),
    ("620000", "1", "Travel expenses"),
    ("700000", "1", "Depreciation"),
    ("940000", "42", "Overhead assessment"),
    ("960000", "21", "Internal settlement - WBS"),
]

DEPARTMENTS = [
    # code, name, KOSAR (cost center category)
    ("11", "Finance", "V"), ("12", "Human Resources", "V"), ("13", "IT Services", "H"),
    ("14", "Procurement", "V"), ("15", "Sales", "W"), ("16", "Marketing", "W"),
    ("17", "Engineering", "E"), ("18", "Quality Assurance", "H"), ("19", "Maintenance", "H"),
    ("21", "Machining", "F"), ("22", "Assembly", "F"), ("23", "Foundry", "F"),
    ("24", "Warehouse", "H"), ("25", "Logistics", "H"), ("26", "Management", "L"),
]
PLANTS = ["1", "2"]

LEGACY_PAYMENT_TERMS = ["NT30", "Z030", "NT45", "NT60", "Z010", "0001"]
PAYMENT_TERM_WEIGHTS = [35, 15, 15, 15, 10, 10]
LEGACY_PROJECT_PROFILES = {"ZPS0001": "Capital investment", "ZPS0002": "Customer project",
                           "ZPS0003": "Internal R&D"}

NAME_PREFIXES = [
    "Apex", "Summit", "Pioneer", "Atlas", "Granite", "Harbor", "Northern", "Silver",
    "Redwood", "Eagle", "Meridian", "Blue Ridge", "Ironwood", "Crescent", "Keystone",
    "Liberty", "Sterling", "Pacific", "Orion", "Falcon", "Cedar", "Vertex", "Horizon",
    "Rapid", "Titan", "Coastal", "Prairie", "Union", "Delta", "Evergreen", "Lakeside",
    "Highland", "Phoenix", "Beacon", "Unity", "Prime", "Golden Gate", "Riverbend",
]
NAME_CORES = [
    "Industries", "Supply", "Engineering", "Logistics", "Components", "Systems",
    "Metals", "Hydraulics", "Fasteners", "Castings", "Controls", "Electric",
    "Packaging", "Tooling", "Plastics", "Bearings", "Valves", "Machinery",
]
NAME_MIDDLES = ["", "", "Precision", "Global", "Advanced", "United", "Industrial", "Allied"]
LEGAL_FORMS = {"US": ["Inc.", "LLC", "Corp."], "CA": ["Ltd.", "Inc."],
               "DE": ["GmbH", "AG", "GmbH & Co. KG"], "IN": ["Pvt. Ltd.", "Ltd."]}
CITIES = {
    "US": ["Chicago", "Houston", "Cleveland", "Denver", "Atlanta", "Seattle", "Phoenix"],
    "CA": ["Toronto", "Calgary", "Vancouver", "Montreal"],
    "DE": ["Stuttgart", "Munich", "Hamburg", "Cologne", "Dortmund", "Leipzig"],
    "IN": ["Pune", "Chennai", "Bengaluru", "Ahmedabad", "Hyderabad", "Coimbatore"],
}
FIRST_NAMES = ["Anna", "Raj", "Maria", "John", "Priya", "Lukas", "Sarah", "Arjun",
               "Emily", "Jonas", "Kavya", "David", "Laura", "Vikram", "Mia", "Thomas"]
LAST_NAMES = ["Miller", "Sharma", "Schmidt", "Johnson", "Iyer", "Weber", "Brown",
              "Nair", "Fischer", "Davis", "Patel", "Becker", "Wilson", "Rao"]

# Number of each injected defect, per object. Volumes scale with --scale; defect
# counts do not. Rule IDs match docs/02_functional_spec.md.
CO_GL_DEFECTS = {"CC-001": 2, "CC-002": 3, "CC-003": 2, "CC-005": 4, "GL-003": 2}
CUSTOMER_DEFECTS = {"BP-001": 3, "BP-002": 4, "BP-003": 6, "BP-004": 4, "BP-005": 4,
                    "BP-006": 2, "BP-007": 2, "BP-008": 1, "BP-009": 4, "GL-002": 3}
VENDOR_DEFECTS = {"BP-001": 2, "BP-002": 4, "BP-003": 4, "BP-004": 3, "BP-005": 3,
                  "BP-006": 2, "BP-007": 2, "BP-009": 3, "BP-010": 4, "GL-002": 2}
AR_DEFECTS = {"OI-001": 4, "OI-002": 3, "OI-003": 2, "OI-004": 3, "OI-005": 2, "OI-006": 2}
AP_DEFECTS = {"OI-001": 3, "OI-002": 3, "OI-003": 2, "OI-004": 3, "OI-005": 2}
PS_DEFECTS = {"PS-001": 2, "PS-002": 3, "PS-003": 3, "PS-004": 4, "PS-005": 3,
              "PS-006": 3, "PS-007": 3, "PS-008": 1}
# Injected once each in build_gl_balances / inject_co_gl_defects.
FIXED_DEFECTS = {"GL-001": 1, "GL-004": 1, "TB-001": 1, "TB-002": 1}


def total_defect_counts() -> dict[str, int]:
    """Expected number of injected defects per rule ID (CC-004 is derived, see PS)."""
    total: dict[str, int] = {}
    for d in (CO_GL_DEFECTS, CUSTOMER_DEFECTS, VENDOR_DEFECTS, AR_DEFECTS, AP_DEFECTS,
              PS_DEFECTS, FIXED_DEFECTS):
        for rule, n in d.items():
            total[rule] = total.get(rule, 0) + n
    return total


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------
@dataclass
class IssueLog:
    """Answer key: every injected defect and every expected exclusion."""

    rows: list[dict] = field(default_factory=list)

    def add(self, rule_id: str, obj: str, table: str, key: str, fld: str,
            description: str, category: str = "DEFECT") -> None:
        self.rows.append({
            "CATEGORY": category, "RULE_ID": rule_id, "OBJECT": obj,
            "SOURCE_TABLE": table, "RECORD_KEY": key, "FIELD": fld,
            "DESCRIPTION": description,
        })

    def frame(self) -> pd.DataFrame:
        cols = ["CATEGORY", "RULE_ID", "OBJECT", "SOURCE_TABLE", "RECORD_KEY", "FIELD",
                "DESCRIPTION"]
        df = pd.DataFrame(self.rows, columns=cols)
        df.insert(0, "ISSUE_ID", [f"ISS-{i:05d}" for i in range(1, len(df) + 1)])
        return df


class Picker:
    """Hands out distinct row labels so two defects never land on the same record."""

    def __init__(self, rng: random.Random, labels) -> None:
        self.rng = rng
        self.pool = list(labels)

    def take(self, n: int, where=None) -> list:
        candidates = [i for i in self.pool if where is None or where(i)]
        if len(candidates) < n:
            raise ValueError(f"Need {n} eligible records, only {len(candidates)} available")
        chosen = self.rng.sample(candidates, n)
        for c in chosen:
            self.pool.remove(c)
        return chosen


def _rand_date(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, (end - start).days))


def _iso(d: date | None) -> str:
    return d.isoformat() if d else ""


def valid_postal_code(rng: random.Random, country: str) -> str:
    if country == "US":
        return f"{rng.randint(10001, 99950):05d}"
    if country == "DE":
        return f"{rng.randint(1067, 99998):05d}"
    if country == "IN":
        return str(rng.randint(110001, 855126))
    if country == "CA":
        letters = "ABCEGHJKLMNPRSTVXY"
        return (f"{rng.choice(letters)}{rng.randint(0, 9)}{rng.choice(letters)} "
                f"{rng.randint(0, 9)}{rng.choice(letters)}{rng.randint(0, 9)}")
    raise ValueError(country)


def invalid_postal_code(rng: random.Random, country: str) -> str:
    # Typical legacy errors: a digit missing, or the wrong country's format.
    return {"US": f"{rng.randint(1000, 9999)}", "DE": f"{rng.randint(100, 9999)}",
            "IN": f"{rng.randint(10000, 99999)}", "CA": f"{rng.randint(10000, 99999)}"}[country]


def tax_number(rng: random.Random, country: str) -> str:
    if country == "US":
        return f"{rng.randint(10, 99)}-{rng.randint(1000000, 9999999)}"
    if country == "DE":
        return f"DE{rng.randint(100000000, 999999999)}"
    if country == "IN":  # GSTIN-style: state, PAN (5 letters, 4 digits, letter), entity, Z, check
        pan = ("".join(rng.choices(string.ascii_uppercase, k=5))
               + f"{rng.randint(1000, 9999)}" + rng.choice(string.ascii_uppercase))
        return f"{rng.randint(1, 37):02d}{pan}1Z{rng.choice(string.digits + string.ascii_uppercase)}"
    return f"{rng.randint(100000000, 999999999)}"


def _person(rng: random.Random) -> str:
    return f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"


# --------------------------------------------------------------------------------------
# CO: cost centers and cost elements
# --------------------------------------------------------------------------------------
def build_cost_centers(rng: random.Random) -> pd.DataFrame:
    rows = []
    for bukrs in COMPANY_CODES:
        expired = set(rng.sample(range(len(DEPARTMENTS) * len(PLANTS)), 3))
        n = 0
        for plant in PLANTS:
            for code, name, category in DEPARTMENTS:
                kostl = f"{bukrs}{plant}{code}0"
                datbi = date(2024, 12, 31) if n in expired else date(9999, 12, 31)
                rows.append({
                    "KOKRS": KOKRS, "KOSTL": kostl, "DATAB": "2015-01-01",
                    "DATBI": _iso(datbi), "BUKRS": bukrs,
                    "PRCTR": f"{bukrs}PC{rng.randint(1, 4):02d}", "KOSAR": category,
                    "VERAK": _person(rng), "KTEXT": f"{name} - Plant {plant}",
                })
                n += 1
    return pd.DataFrame(rows)


def build_cost_elements() -> pd.DataFrame:
    return pd.DataFrame([
        {"KOKRS": KOKRS, "KSTAR": k, "DATAB": "2015-01-01", "DATBI": "9999-12-31",
         "KATYP": t, "KTEXT": txt} for k, t, txt in COST_ELEMENTS
    ])


def build_gl_accounts() -> pd.DataFrame:
    rows = []
    for bukrs, cc in COMPANY_CODES.items():
        for saknr, txt, ktoks, xbilk, mitkz, xopvw in GL_ACCOUNTS:
            rows.append({"KTOPL": KTOPL, "SAKNR": saknr, "BUKRS": bukrs, "TXT50": txt,
                         "KTOKS": ktoks, "XBILK": xbilk, "MITKZ": mitkz, "XOPVW": xopvw,
                         "WAERS": cc["currency"]})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------------------
# Business partners (customers / vendors)
# --------------------------------------------------------------------------------------
def build_partners(rng: random.Random, kind: str, n: int, used_names: set[str]):
    """Return (general data, company code data, status dict) for customers or vendors."""
    is_cust = kind == "customer"
    key_col = "KUNNR" if is_cust else "LIFNR"
    base = 100000 if is_cust else 200000
    countries = ["US", "CA", "DE", "IN"] if is_cust else ["US", "DE", "IN"]
    weights = [38, 7, 28, 27] if is_cust else [35, 33, 32]
    general, company, status = [], [], {}

    for i in range(n):
        key = f"{base + i + 1:010d}"
        country = rng.choices(countries, weights)[0]
        bukrs = HOME_COMPANY_CODE[country]
        cpd = rng.random() < 0.04
        if cpd:
            group = "CPD"
        elif is_cust:
            group = "Z002" if country == "CA" else "Z001"
        else:
            group = "Z100"

        while True:
            middle = rng.choice(NAME_MIDDLES)
            core = f"{rng.choice(NAME_PREFIXES)} {middle + ' ' if middle else ''}{rng.choice(NAME_CORES)}"
            name = f"{core} {rng.choice(LEGAL_FORMS[country])}"
            if core not in used_names:
                used_names.add(core)
                break
        slug = core.lower().replace(" ", "")

        active = cpd or rng.random() > 0.12
        if active:
            last_posting = _rand_date(rng, CUTOVER - timedelta(days=700), CUTOVER - timedelta(days=5))
            erdat = _rand_date(rng, date(2012, 1, 1), last_posting)
        else:
            last_posting = _rand_date(rng, date(2016, 1, 1), CUTOVER - timedelta(days=760))
            erdat = _rand_date(rng, date(2012, 1, 1), last_posting)
        deleted = (not active) and rng.random() < 0.3

        row = {
            key_col: key, "NAME1": name, "LAND1": country,
            "PSTLZ": valid_postal_code(rng, country), "ORT01": rng.choice(CITIES[country]),
            "SMTP_ADDR": f"{'billing' if is_cust else 'accounts.payable'}@{slug}.example.com",
        }
        if not is_cust:
            row["STCD1"] = tax_number(rng, country)
        row.update({
            "KTOKD" if is_cust else "KTOKK": group, "ERDAT": _iso(erdat),
            "LOEVM": "X" if deleted else "",
            "SPERR": "X" if active and not cpd and rng.random() < 0.03 else "",
            "ZZ_LAST_POSTING": _iso(last_posting),
        })
        general.append(row)

        company_codes = [bukrs]
        if not cpd and rng.random() < 0.10:
            company_codes.append(rng.choice([c for c in COMPANY_CODES if c != bukrs]))
        for cc in company_codes:
            company.append({
                key_col: key, "BUKRS": cc, "AKONT": AR_RECON if is_cust else AP_RECON,
                "ZTERM": rng.choices(LEGACY_PAYMENT_TERMS, PAYMENT_TERM_WEIGHTS)[0],
            })
        status[key] = {"active": active, "cpd": cpd, "deleted": deleted,
                       "country": country, "company_codes": company_codes}

    return pd.DataFrame(general), pd.DataFrame(company), status


# --------------------------------------------------------------------------------------
# FI: open items
# --------------------------------------------------------------------------------------
def build_open_items(rng: random.Random, kind: str, status: dict, company: pd.DataFrame,
                     share_with_items: float) -> pd.DataFrame:
    is_ar = kind == "customer"
    key_col = "KUNNR" if is_ar else "LIFNR"
    doc_start = 1800000000 if is_ar else 5100000000
    counters = {cc: doc_start for cc in COMPANY_CODES}
    terms = {(r[key_col], r["BUKRS"]): (r["AKONT"], r["ZTERM"]) for _, r in company.iterrows()}
    rows = []

    for key, st in status.items():
        if not st["active"] or st["cpd"] or rng.random() > share_with_items:
            continue
        for _ in range(rng.randint(1, 8)):
            bukrs = rng.choice(st["company_codes"])
            local = COMPANY_CODES[bukrs]["currency"]
            if st["country"] == "CA":
                doc_cur = "CAD"
            elif bukrs != "1000" and rng.random() < 0.10:
                doc_cur = "USD"
            else:
                doc_cur = local
            is_invoice = rng.random() < 0.90
            usd = rng.lognormvariate(8.3, 1.0) * (1 if is_invoice else 0.3)
            wrbtr = round(usd * FX_PER_USD[doc_cur], 2)
            dmbtr = round(wrbtr / FX_PER_USD[doc_cur] * FX_PER_USD[local], 2)
            budat = _rand_date(rng, CUTOVER - timedelta(days=365), CUTOVER)
            bldat = budat - timedelta(days=rng.randint(0, 5))
            counters[bukrs] += 1
            akont, zterm = terms[(key, bukrs)]
            if is_ar:
                shkzg = "S" if is_invoice else "H"
            else:
                shkzg = "H" if is_invoice else "S"
            rows.append({
                "BUKRS": bukrs, key_col: key, "BELNR": str(counters[bukrs]),
                "GJAHR": str(budat.year), "BUZEI": "001", "BLDAT": _iso(bldat),
                "BUDAT": _iso(budat), "ZFBDT": _iso(bldat), "ZTERM": zterm,
                "WAERS": doc_cur, "WRBTR": wrbtr, "DMBTR": dmbtr, "SHKZG": shkzg,
                "HKONT": akont,
                "SGTXT": ("Invoice" if is_invoice else "Credit memo") if is_ar
                else ("Vendor invoice" if is_invoice else "Debit memo"),
            })
    return pd.DataFrame(rows)


def _sync_last_posting(general: pd.DataFrame, items: pd.DataFrame, key_col: str) -> pd.DataFrame:
    """The derived last-posting date can never be earlier than the latest open item."""
    latest = items.groupby(key_col)["BUDAT"].max()
    general = general.copy()
    general["ZZ_LAST_POSTING"] = [
        max(lp, latest.get(k, lp)) for k, lp in zip(general[key_col], general["ZZ_LAST_POSTING"])
    ]
    return general


def signed_local(items: pd.DataFrame) -> pd.Series:
    """Debit (S) positive, credit (H) negative, in local currency."""
    return items["DMBTR"].where(items["SHKZG"] == "S", -items["DMBTR"])


# --------------------------------------------------------------------------------------
# PS: projects, WBS elements, settlement rules
# --------------------------------------------------------------------------------------
def build_projects(rng: random.Random, cost_centers: pd.DataFrame, scale: float):
    projects, wbs, settlement = [], [], []
    per_cc = {"1000": 10, "2000": 8, "3000": 7}
    active_cc = cost_centers[cost_centers["DATBI"] == "9999-12-31"]

    for bukrs, count in per_cc.items():
        ccs = active_cc[active_cc["BUKRS"] == bukrs]
        for p in range(1, max(2, round(count * scale)) + 1):
            pspid = f"P-{bukrs}-{p:03d}"
            profile = rng.choices(list(LEGACY_PROJECT_PROFILES), [40, 35, 25])[0]
            start = _rand_date(rng, date(2024, 1, 1), date(2026, 9, 30))
            purpose = {"ZPS0001": "Plant upgrade", "ZPS0002": "Customer order",
                       "ZPS0003": "Product development"}[profile]
            projects.append({
                "PSPID": pspid, "POST1": f"{purpose} {p:03d}", "VBUKR": bukrs,
                "PROFL": profile, "VERNR": _person(rng), "PLFAZ": _iso(start),
                "PLSEZ": _iso(start + timedelta(days=rng.randint(180, 900))),
            })

            def add_wbs(posid, parent, level, text, is_leaf):
                cc_row = ccs.sample(1, random_state=rng.randint(0, 10**6)).iloc[0]
                wbs.append({
                    "POSID": posid, "PSPHI": pspid, "POST1": text, "STUFE": level,
                    "PARENT": parent, "PBUKR": bukrs, "PRCTR": cc_row["PRCTR"],
                    "FKSTL": cc_row["KOSTL"], "PLAKZ": "X",
                    "BELKZ": "X" if is_leaf else "",
                    "FAKKZ": "X" if profile == "ZPS0002" and level == 1 else "",
                })
                if is_leaf:
                    receivers = ccs.sample(rng.choice([1, 1, 2]),
                                           random_state=rng.randint(0, 10**6))
                    splits = [100] if len(receivers) == 1 else rng.choice(
                        [[60, 40], [50, 50], [70, 30]])
                    for seq, ((_, rcv), pct) in enumerate(zip(receivers.iterrows(), splits), 1):
                        settlement.append({"POSID": posid, "LFDNR": f"{seq:03d}",
                                           "KONTY": "KS", "KOSTL": rcv["KOSTL"],
                                           "PROZS": float(pct), "PERBZ": "PER"})

            root = f"{pspid}.1"
            children = rng.randint(2, 4)
            add_wbs(root, "", 1, "Overall project", False)
            for c in range(1, children + 1):
                child = f"{root}.{c}"
                grandchildren = rng.choice([0, 0, 2, 3])
                add_wbs(child, root, 2, f"Phase {c}", grandchildren == 0)
                for g in range(1, grandchildren + 1):
                    add_wbs(f"{child}.{g}", child, 3, f"Work package {c}.{g}", True)

    return pd.DataFrame(projects), pd.DataFrame(wbs), pd.DataFrame(settlement)


# --------------------------------------------------------------------------------------
# FI: GL balances at cutover (trial balance)
# --------------------------------------------------------------------------------------
def build_gl_balances(rng: random.Random, ar: pd.DataFrame, ap: pd.DataFrame,
                      log: IssueLog) -> pd.DataFrame:
    rows = []
    ar_tb2_cc = "2000"
    for bukrs, cc in COMPANY_CODES.items():
        fx = FX_PER_USD[cc["currency"]]
        bal = {
            BANK: rng.uniform(2e6, 6e6) * fx,
            AR_RECON: signed_local(ar[ar["BUKRS"] == bukrs]).sum(),
            AP_RECON: signed_local(ap[ap["BUKRS"] == bukrs]).sum(),
            CLEARING: 0.0,
            "400000": -rng.uniform(20e6, 40e6) * fx,
            "500000": rng.uniform(8e6, 15e6) * fx,
            "600000": rng.uniform(5e6, 9e6) * fx,
            "610000": rng.uniform(1e6, 2e6) * fx,
            "620000": rng.uniform(2e5, 6e5) * fx,
            "700000": rng.uniform(1e6, 3e6) * fx,
        }
        if bukrs == ar_tb2_cc:  # TB-002: recon account differs from the open-item subledger
            bal[AR_RECON] += 1250.00
            log.add("TB-002", "GL Balance", "GL_BALANCES", f"{bukrs}/{AR_RECON}", "HSLVT",
                    "AR reconciliation account balance is 1,250.00 higher than the sum of "
                    "open AR items for this company code")
        if bukrs == "2000":  # GL-001: balance on an account missing from the GL master
            bal["620500"] = rng.uniform(1e4, 5e4) * fx
            log.add("GL-001", "GL Balance", "GL_BALANCES", f"{bukrs}/620500", "RACCT",
                    "Balance posted on account 620500, which is not in the GL account master")
        bal = {k: round(v, 2) for k, v in bal.items()}
        bal[RETAINED] = round(-sum(bal.values()), 2)  # SAP ledgers always balance
        for racct, amount in bal.items():
            rows.append({"RBUKRS": bukrs, "RACCT": racct, "RYEAR": str(CUTOVER.year),
                         "RTCUR": cc["currency"], "HSLVT": amount})

    df = pd.DataFrame(rows)
    # TB-001: one balance row lost in the extract, so company code 3000 no longer balances.
    drop = df[(df["RBUKRS"] == "3000") & (df["RACCT"] == "610000")].index
    df = df.drop(index=drop).reset_index(drop=True)
    log.add("TB-001", "GL Balance", "GL_BALANCES", "3000", "HSLVT",
            "Trial balance for company code 3000 does not net to zero: the balance row "
            "for account 610000 is missing from the extract")
    return df


# --------------------------------------------------------------------------------------
# Defect injection
# --------------------------------------------------------------------------------------
def _name_variant(rng: random.Random, name: str) -> str:
    options = [
        name.upper(),
        name.replace(".", "").replace(",", ""),
        name.replace(" ", "  ", 1),
        name.replace("Inc.", "Incorporated").replace("Ltd.", "Limited").replace("GmbH", "G.m.b.H."),
    ]
    variants = [v for v in options if v != name]
    return rng.choice(variants)


def inject_partner_defects(rng, kind, general, company, status, items, log, counts):
    is_cust = kind == "customer"
    key_col = "KUNNR" if is_cust else "LIFNR"
    obj = "Customer" if is_cust else "Vendor"
    gen_tab, cc_tab = ("KNA1", "KNB1") if is_cust else ("LFA1", "LFB1")
    with_items = set(items[key_col]) if len(items) else set()

    def in_scope(k):
        s = status[k]
        return s["active"] and not s["cpd"]

    g_pick = Picker(rng, general.index)
    c_pick = Picker(rng, company.index)
    eligible = lambda i: in_scope(general.at[i, key_col])  # noqa: E731
    c_eligible = lambda i: in_scope(company.at[i, key_col])  # noqa: E731

    for i in g_pick.take(counts["BP-003"], eligible):
        country = general.at[i, "LAND1"]
        general.at[i, "PSTLZ"] = invalid_postal_code(rng, country)
        log.add("BP-003", obj, gen_tab, general.at[i, key_col], "PSTLZ",
                f"Postal code '{general.at[i, 'PSTLZ']}' does not match the {country} format")
    for i in g_pick.take(counts["BP-004"], eligible):
        bad = rng.choice(["accounts-at-example.com", "billing@", "ap@@example.com", "n/a"])
        general.at[i, "SMTP_ADDR"] = bad
        log.add("BP-004", obj, gen_tab, general.at[i, key_col], "SMTP_ADDR",
                f"E-mail address '{bad}' is not well formed")
    for i in g_pick.take(counts["BP-009"], eligible):
        name = general.at[i, "NAME1"]
        general.at[i, "NAME1"] = rng.choice([f"  {name}", f"{name}  ", name.replace(" ", "   ", 1)])
        log.add("BP-009", obj, gen_tab, general.at[i, key_col], "NAME1",
                "Name has leading, trailing or repeated spaces")
    for i in g_pick.take(counts["BP-007"], lambda i: eligible(i) and general.at[i, key_col] in with_items):
        general.at[i, "LOEVM"] = "X"
        log.add("BP-007", obj, gen_tab, general.at[i, key_col], "LOEVM",
                "Flagged for deletion but still has open items - business decision needed")
    group_col = "KTOKD" if is_cust else "KTOKK"
    for i in g_pick.take(counts.get("BP-008", 0), eligible):
        general.at[i, group_col] = "Z999"
        log.add("BP-008", obj, gen_tab, general.at[i, key_col], group_col,
                "Account group Z999 has no entry in the account-group value map")
    if not is_cust:
        for i in g_pick.take(counts["BP-010"], lambda i: eligible(i) and general.at[i, "LAND1"] in ("DE", "IN")):
            general.at[i, "STCD1"] = ""
            log.add("BP-010", obj, gen_tab, general.at[i, key_col], "STCD1",
                    f"Tax number missing for {general.at[i, 'LAND1']} vendor")

    # Company code data
    for i in c_pick.take(counts["BP-005"], c_eligible):
        company.at[i, "ZTERM"] = ""
        log.add("BP-005", obj, cc_tab, f"{company.at[i, key_col]}/{company.at[i, 'BUKRS']}",
                "ZTERM", "Payment terms missing in company code data")
    for i in c_pick.take(counts["BP-006"], c_eligible):
        company.at[i, "ZTERM"] = "X99"
        log.add("BP-006", obj, cc_tab, f"{company.at[i, key_col]}/{company.at[i, 'BUKRS']}",
                "ZTERM", "Legacy payment terms 'X99' have no entry in the payment-terms value map")
    for i in c_pick.take(counts["GL-002"], c_eligible):
        wrong = BANK if is_cust else AR_RECON
        company.at[i, "AKONT"] = wrong
        log.add("GL-002", obj, cc_tab, f"{company.at[i, key_col]}/{company.at[i, 'BUKRS']}",
                "AKONT", f"Reconciliation account {wrong} is not a "
                f"{'customer' if is_cust else 'vendor'} reconciliation account")

    # Duplicates are appended last so they are not picked for other defects.
    n_dup = counts["BP-001"]
    exact = g_pick.take(n_dup, eligible)
    near = g_pick.take(counts["BP-002"], eligible)
    extra_g, extra_c = [general.loc[exact]], []
    for i in exact:
        log.add("BP-001", obj, gen_tab, general.at[i, key_col], key_col,
                "Exact duplicate row in the extract (same key and data)")
    next_key = int(general[key_col].max()) + 1
    for i in near:
        orig = general.loc[i].copy()
        new_key = f"{next_key:010d}"
        next_key += 1
        orig[key_col] = new_key
        orig["NAME1"] = _name_variant(rng, orig["NAME1"])
        orig["SMTP_ADDR"] = orig["SMTP_ADDR"].replace("@", ".dup@") if "@" in orig["SMTP_ADDR"] else orig["SMTP_ADDR"]
        extra_g.append(orig.to_frame().T)
        src = company[company[key_col] == general.at[i, key_col]].head(1).copy()
        src[key_col] = new_key
        extra_c.append(src)
        status[new_key] = dict(status[general.at[i, key_col]])
        log.add("BP-002", obj, gen_tab, new_key, "NAME1",
                f"Possible duplicate of {general.at[i, key_col]} (similar name, same "
                f"postal code and country)")
    general = pd.concat([general, *extra_g], ignore_index=True)
    if extra_c:
        company = pd.concat([company, *extra_c], ignore_index=True)
    return general, company


def inject_open_item_defects(rng, kind, items, log, counts):
    is_ar = kind == "customer"
    key_col = "KUNNR" if is_ar else "LIFNR"
    obj = "AR Open Item" if is_ar else "AP Open Item"
    tab = "BSID" if is_ar else "BSIK"
    pick = Picker(rng, items.index)

    def k(i):
        return f"{items.at[i, 'BUKRS']}/{items.at[i, 'BELNR']}/{items.at[i, 'GJAHR']}/{items.at[i, 'BUZEI']}"

    base = 199900 if is_ar else 299900
    for n, i in enumerate(pick.take(counts["OI-001"])):
        missing = f"{base + n:010d}"
        items.at[i, key_col] = missing
        log.add("OI-001", obj, tab, k(i), key_col,
                f"Open item refers to {'customer' if is_ar else 'vendor'} {missing}, "
                "which is not in the master data extract")
    for i in pick.take(counts["OI-002"]):
        new = CUTOVER + timedelta(days=rng.randint(1, 20))
        items.at[i, "BUDAT"] = _iso(new)
        log.add("OI-002", obj, tab, k(i), "BUDAT", f"Posting date {new} is after the cutover date")
    for i in pick.take(counts["OI-003"]):
        items.at[i, "WAERS"] = ""
        log.add("OI-003", obj, tab, k(i), "WAERS", "Document currency is missing")
    for i in pick.take(counts["OI-004"]):
        items.at[i, "ZFBDT"] = ""
        log.add("OI-004", obj, tab, k(i), "ZFBDT", "Baseline date for payment is missing")
    for i in pick.take(counts["OI-005"]):
        items.at[i, "HKONT"] = BANK
        log.add("OI-005", obj, tab, k(i), "HKONT",
                "Item reconciliation account differs from the account in the master data")
    for i in pick.take(counts.get("OI-006", 0)):
        same = items[(items["BUKRS"] == items.at[i, "BUKRS"])
                      & (items["GJAHR"] == items.at[i, "GJAHR"]) & (items.index != i)
                      & items.index.isin(pick.pool)]
        j = rng.choice(list(same.index))
        pick.pool.remove(j)
        items.at[i, "BELNR"] = items.at[j, "BELNR"]
        log.add("OI-006", obj, tab, k(i), "BELNR",
                "Document key (company code, document number, year, line) is not unique")
    return items


def inject_co_gl_defects(rng, cost_centers, gl, cost_elements, log, counts):
    active = cost_centers[cost_centers["DATBI"] == "9999-12-31"].index
    pick = Picker(rng, active)
    for i in pick.take(counts["CC-002"]):
        cost_centers.at[i, "PRCTR"] = ""
        log.add("CC-002", "Cost Center", "CSKS", cost_centers.at[i, "KOSTL"], "PRCTR",
                "Profit center not assigned")
    for i in pick.take(counts["CC-003"]):
        cost_centers.at[i, "BUKRS"] = "9000"
        log.add("CC-003", "Cost Center", "CSKS", cost_centers.at[i, "KOSTL"], "BUKRS",
                "Company code 9000 is not in migration scope")
    for i in pick.take(counts["CC-005"]):
        cost_centers.at[i, "VERAK"] = ""
        log.add("CC-005", "Cost Center", "CSKS", cost_centers.at[i, "KOSTL"], "VERAK",
                "Person responsible is missing")
    dups = pick.take(counts["CC-001"])
    for i in dups:
        log.add("CC-001", "Cost Center", "CSKS", cost_centers.at[i, "KOSTL"], "KOSTL",
                "Cost center appears twice in the extract")
    cost_centers = pd.concat([cost_centers, cost_centers.loc[dups]], ignore_index=True)

    gl_pick = Picker(rng, gl.index)
    for i in gl_pick.take(counts["GL-003"], lambda i: gl.at[i, "SAKNR"] not in (AR_RECON, AP_RECON)):
        gl.at[i, "TXT50"] = ""
        log.add("GL-003", "GL Account", "SKB1", f"{gl.at[i, 'BUKRS']}/{gl.at[i, 'SAKNR']}",
                "TXT50", "Account description is missing")

    cost_elements = pd.concat([cost_elements, pd.DataFrame([{
        "KOKRS": KOKRS, "KSTAR": "630000", "DATAB": "2020-01-01", "DATBI": "9999-12-31",
        "KATYP": "1", "KTEXT": "Training and education"}])], ignore_index=True)
    log.add("GL-004", "Cost Element", "CSKB", "630000", "KSTAR",
            "Primary cost element has no matching GL account in the GL master")
    return cost_centers, gl, cost_elements


def inject_ps_defects(rng, projects, wbs, settlement, cost_centers, log, counts):
    pick = Picker(rng, wbs.index)
    expired = cost_centers[cost_centers["DATBI"] != "9999-12-31"]
    referenced_expired: set[str] = set()

    for n, i in enumerate(pick.take(counts["PS-001"], lambda i: wbs.at[i, "STUFE"] == 3)):
        ghost = f"P-{wbs.at[i, 'PBUKR']}-9{n:02d}"
        wbs.at[i, "PSPHI"] = ghost
        log.add("PS-001", "WBS Element", "PRPS", wbs.at[i, "POSID"], "PSPHI",
                f"WBS element belongs to project {ghost}, which does not exist")

    # PS-002: two missing parents and one loop (a level-2 element pointing to its own child)
    for i in pick.take(counts["PS-002"] - 1, lambda i: wbs.at[i, "STUFE"] == 3):
        wbs.at[i, "PARENT"] = wbs.at[i, "PARENT"] + "9"
        log.add("PS-002", "WBS Element", "PRPS", wbs.at[i, "POSID"], "PARENT",
                f"Parent WBS element {wbs.at[i, 'PARENT']} does not exist")
    loop_child = pick.take(1, lambda i: wbs.at[i, "STUFE"] == 3
                           and wbs.index[wbs["POSID"] == wbs.at[i, "PARENT"]].isin(pick.pool).all())[0]
    parent_idx = wbs.index[wbs["POSID"] == wbs.at[loop_child, "PARENT"]][0]
    pick.pool.remove(parent_idx)
    wbs.at[parent_idx, "PARENT"] = wbs.at[loop_child, "POSID"]
    log.add("PS-002", "WBS Element", "PRPS", wbs.at[parent_idx, "POSID"], "PARENT",
            f"Hierarchy loop: {wbs.at[parent_idx, 'POSID']} and "
            f"{wbs.at[loop_child, 'POSID']} are each other's parent")

    for i in pick.take(counts["PS-003"]):
        wrong = rng.choice([c for c in COMPANY_CODES if c != wbs.at[i, "PBUKR"]])
        wbs.at[i, "PBUKR"] = wrong
        log.add("PS-003", "WBS Element", "PRPS", wbs.at[i, "POSID"], "PBUKR",
                f"WBS company code {wrong} differs from its project's company code")

    for n, i in enumerate(pick.take(counts["PS-004"])):
        if n < 2:
            wbs.at[i, "FKSTL"] = f"{wbs.at[i, 'PBUKR']}9990"
            desc = "does not exist"
        else:
            pool = expired[expired["BUKRS"] == wbs.at[i, "PBUKR"]]
            wbs.at[i, "FKSTL"] = pool.iloc[0]["KOSTL"]
            referenced_expired.add(pool.iloc[0]["KOSTL"])
            desc = "expired on 2024-12-31"
        log.add("PS-004", "WBS Element", "PRPS", wbs.at[i, "POSID"], "FKSTL",
                f"Responsible cost center {wbs.at[i, 'FKSTL']} {desc}")

    leaves = set(settlement["POSID"])
    s_pick = Picker(rng, settlement.index)
    used_posids: set[str] = set()

    def leaf_ok(i):
        return settlement.at[i, "POSID"] not in used_posids and \
            settlement.at[i, "POSID"] in set(wbs.loc[pick.pool, "POSID"])

    for n, i in enumerate(s_pick.take(counts["PS-005"], leaf_ok)):
        used_posids.add(settlement.at[i, "POSID"])
        bukrs = settlement.at[i, "KOSTL"][:4]
        if n < 2:
            settlement.at[i, "KOSTL"] = f"{bukrs}9991"
            desc = "does not exist"
        else:
            kostl = expired[expired["BUKRS"] == bukrs].iloc[-1]["KOSTL"]
            settlement.at[i, "KOSTL"] = kostl
            referenced_expired.add(kostl)
            desc = "expired on 2024-12-31"
        log.add("PS-005", "Settlement Rule", "COBRB",
                f"{settlement.at[i, 'POSID']}/{settlement.at[i, 'LFDNR']}", "KOSTL",
                f"Settlement receiver cost center {settlement.at[i, 'KOSTL']} {desc}")

    for i in s_pick.take(counts["PS-006"], leaf_ok):
        posid = settlement.at[i, "POSID"]
        used_posids.add(posid)
        settlement.at[i, "PROZS"] = settlement.at[i, "PROZS"] - 10.0
        total = settlement.loc[settlement["POSID"] == posid, "PROZS"].sum()
        log.add("PS-006", "Settlement Rule", "COBRB", posid, "PROZS",
                f"Settlement percentages add up to {total:.0f}%, not 100%")

    no_rule = rng.sample(sorted(p for p in leaves if p not in used_posids
                                and p in set(wbs.loc[pick.pool, "POSID"])), counts["PS-007"])
    settlement = settlement[~settlement["POSID"].isin(no_rule)].reset_index(drop=True)
    for posid in no_rule:
        log.add("PS-007", "WBS Element", "PRPS", posid, "BELKZ",
                "Account-assignment WBS element has no settlement rule")

    p = rng.randrange(len(projects))
    projects.at[p, "PROFL"] = "ZPS0099"
    log.add("PS-008", "Project", "PROJ", projects.at[p, "PSPID"], "PROFL",
            "Legacy project profile ZPS0099 has no entry in the project-profile value map")

    for kostl in sorted(referenced_expired):
        log.add("CC-004", "Cost Center", "CSKS", kostl, "DATBI",
                "Expired cost center is still referenced by a WBS element or settlement rule")
    return projects, wbs, settlement, referenced_expired


def log_exclusions(log, kind, general, status, items, cost_centers, referenced_expired):
    is_cust = kind == "customer"
    key_col = "KUNNR" if is_cust else "LIFNR"
    obj = "Customer" if is_cust else "Vendor"
    tab = "KNA1" if is_cust else "LFA1"
    with_items = set(items[key_col])
    for key in general[key_col].drop_duplicates():
        st = status[key]
        if st["cpd"]:
            log.add("SEL-001", obj, tab, key, "", "One-time account (CPD) - not created as a "
                    "Business Partner", category="EXCLUSION")
        elif st["deleted"] and key not in with_items:
            log.add("SEL-002", obj, tab, key, "", "Flagged for deletion and no open items",
                    category="EXCLUSION")
        elif not st["active"] and key not in with_items:
            log.add("SEL-003", obj, tab, key, "", "No postings in the last 24 months and no "
                    "open items", category="EXCLUSION")
    if cost_centers is not None:
        for kostl in cost_centers.loc[cost_centers["DATBI"] != "9999-12-31", "KOSTL"]:
            if kostl not in referenced_expired:
                log.add("SEL-004", "Cost Center", "CSKS", kostl, "", "Cost center expired "
                        "before cutover and not referenced", category="EXCLUSION")


# --------------------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------------------
def generate(seed: int = 42, scale: float = 1.0):
    """Build all extracts in memory. Returns (dict of DataFrames, issue log DataFrame)."""
    rng = random.Random(seed)
    log = IssueLog()
    used_names: set[str] = set()

    cost_centers = build_cost_centers(rng)
    cost_elements = build_cost_elements()
    gl = build_gl_accounts()

    kna1, knb1, cust_status = build_partners(rng, "customer", round(600 * scale), used_names)
    lfa1, lfb1, vend_status = build_partners(rng, "vendor", round(400 * scale), used_names)
    bsid = build_open_items(rng, "customer", cust_status, knb1, 0.55)
    bsik = build_open_items(rng, "vendor", vend_status, lfb1, 0.60)
    kna1 = _sync_last_posting(kna1, bsid, "KUNNR")
    lfa1 = _sync_last_posting(lfa1, bsik, "LIFNR")
    proj, prps, cobrb = build_projects(rng, cost_centers, scale)

    # GL balances are computed from the clean subledgers, before item-level defects.
    balances = build_gl_balances(rng, bsid, bsik, log)

    cost_centers, gl, cost_elements = inject_co_gl_defects(
        rng, cost_centers, gl, cost_elements, log, CO_GL_DEFECTS)
    kna1, knb1 = inject_partner_defects(rng, "customer", kna1, knb1, cust_status, bsid, log,
                                        CUSTOMER_DEFECTS)
    lfa1, lfb1 = inject_partner_defects(rng, "vendor", lfa1, lfb1, vend_status, bsik, log,
                                        VENDOR_DEFECTS)
    bsid = inject_open_item_defects(rng, "customer", bsid, log, AR_DEFECTS)
    bsik = inject_open_item_defects(rng, "vendor", bsik, log, AP_DEFECTS)
    proj, prps, cobrb, referenced_expired = inject_ps_defects(
        rng, proj, prps, cobrb, cost_centers, log, PS_DEFECTS)

    log_exclusions(log, "customer", kna1, cust_status, bsid, cost_centers, referenced_expired)
    log_exclusions(log, "vendor", lfa1, vend_status, bsik, None, set())

    tables = {
        "CSKS_cost_centers": cost_centers,
        "CSKB_cost_elements": cost_elements,
        "SKB1_gl_accounts": gl,
        "KNA1_customers": kna1,
        "KNB1_customer_company_codes": knb1,
        "LFA1_vendors": lfa1,
        "LFB1_vendor_company_codes": lfb1,
        "PROJ_projects": proj,
        "PRPS_wbs_elements": prps,
        "COBRB_settlement_rules": cobrb,
        "BSID_ar_open_items": bsid,
        "BSIK_ap_open_items": bsik,
        "GL_BALANCES_cutover": balances,
    }
    return tables, log.frame()


def write(tables: dict, issues: pd.DataFrame, raw_dir: Path = RAW_DIR,
          truth_dir: Path = GROUND_TRUTH_DIR) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    truth_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    for name, df in tables.items():
        df.to_csv(raw_dir / f"{name}.csv", index=False)
        manifest.append({"FILE": f"{name}.csv", "RECORD_COUNT": len(df),
                         "EXTRACTED_AT": EXTRACTED_AT, "CUTOVER_DATE": CUTOVER.isoformat()})
    pd.DataFrame(manifest).to_csv(raw_dir / "extract_manifest.csv", index=False)
    issues.to_csv(truth_dir / "injected_issues.csv", index=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--scale", type=float, default=1.0,
                        help="Multiply record volumes (defect counts stay fixed)")
    args = parser.parse_args()

    tables, issues = generate(args.seed, args.scale)
    write(tables, issues)

    print(f"Extracts written to {RAW_DIR.relative_to(PROJECT_ROOT)}/")
    for name, df in tables.items():
        print(f"  {name + '.csv':<38}{len(df):>6,} records")
    defects = issues[issues["CATEGORY"] == "DEFECT"]
    exclusions = issues[issues["CATEGORY"] == "EXCLUSION"]
    print(f"Answer key: {len(defects)} injected defects, {len(exclusions)} expected "
          f"exclusions -> {GROUND_TRUTH_DIR.relative_to(PROJECT_ROOT)}/injected_issues.csv")


if __name__ == "__main__":
    main()
