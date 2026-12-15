"""Cross-field, cross-object and financial checks run in SQL (DuckDB).

Each check is tied to a rule ID in docs/02_functional_spec.md and returns the
failing record keys, in the same key format as the answer key. Profiling reports
counts and samples; the validation stage will turn these into record-level
remediation reports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

import duckdb
import pandas as pd

CUTOVER = "2026-12-31"
INACTIVE_BEFORE = "2024-12-31"  # 24 months before cutover (REQ-020)
IN_SCOPE_COMPANY_CODES = ("1000", "2000", "3000")

# Severity per rule, as defined in the functional spec.
SEVERITY = {
    "CC-001": "Critical", "CC-002": "High", "CC-003": "Critical", "CC-004": "High",
    "CC-005": "Low", "GL-001": "Critical", "GL-002": "Critical", "GL-003": "Low",
    "GL-004": "Critical", "TB-001": "Critical", "TB-002": "Critical",
    "BP-001": "Critical", "BP-002": "High", "BP-003": "High", "BP-004": "Low",
    "BP-005": "High", "BP-006": "Critical", "BP-007": "High", "BP-008": "Critical",
    "BP-009": "Low", "BP-010": "High", "PS-001": "Critical", "PS-002": "Critical",
    "PS-003": "High", "PS-004": "High", "PS-005": "Critical", "PS-006": "Critical",
    "PS-007": "High", "PS-008": "Critical", "OI-001": "Critical", "OI-002": "High",
    "OI-003": "Critical", "OI-004": "High", "OI-005": "High", "OI-006": "Critical",
}
SEVERITY_ORDER = {"Critical": 0, "High": 1, "Low": 2}


@dataclass
class Check:
    rule_id: str
    title: str
    obj: str
    population: str  # SQL returning the number of records checked
    sql: str | None = None  # SQL returning RECORD_KEY, DETAIL
    func: Callable[[dict], pd.DataFrame] | None = None


def _signed(alias: str = "") -> str:
    p = f"{alias}." if alias else ""
    return f"CASE WHEN {p}SHKZG = 'S' THEN {p}DMBTR ELSE -{p}DMBTR END"


# ----------------------------------------------------------------------------------
# Checks that are easier in Python
# ----------------------------------------------------------------------------------
LEGAL_FORMS = {"INC", "INCORPORATED", "LLC", "CORP", "LTD", "LIMITED", "GMBH", "AG",
               "CO", "KG", "PVT"}


def normalize_name(name: str) -> str:
    """Upper case, no punctuation, no legal form, single spaces."""
    text = re.sub(r"[^A-Z0-9 ]", "", name.upper().replace("&", " "))
    return " ".join(t for t in text.split() if t not in LEGAL_FORMS)


def near_duplicates(tables: dict) -> pd.DataFrame:
    rows = []
    for short, key in (("kna1", "KUNNR"), ("lfa1", "LIFNR")):
        df = tables[short].drop_duplicates(key).copy()
        df["MATCH"] = (df["NAME1"].map(normalize_name) + "|" + df["LAND1"] + "|"
                       + df["PSTLZ"])
        for _, group in df.groupby("MATCH"):
            keys = sorted(group[key])
            for k in keys[1:]:
                rows.append({"RECORD_KEY": k, "DETAIL": f"Possible duplicate of {keys[0]}"})
    return pd.DataFrame(rows, columns=["RECORD_KEY", "DETAIL"])


def wbs_loops(tables: dict) -> pd.DataFrame:
    prps = tables["prps"]
    parent = dict(zip(prps["POSID"], prps["PARENT"]))
    in_loop = set()
    for start in parent:
        path, node = [], start
        while node in parent and parent[node] and node not in path:
            path.append(node)
            node = parent[node]
        if node in path:
            in_loop.update(path[path.index(node):])
    rows = [{"RECORD_KEY": p, "DETAIL": "WBS element is part of a hierarchy loop"}
            for p in sorted(in_loop)]
    return pd.DataFrame(rows, columns=["RECORD_KEY", "DETAIL"])


# ----------------------------------------------------------------------------------
# Check catalog
# ----------------------------------------------------------------------------------
def build_checks() -> list[Check]:
    c = CUTOVER
    scope = ", ".join(f"'{x}'" for x in IN_SCOPE_COMPANY_CODES)
    valid_cc = f"SELECT KOSTL FROM csks WHERE DATBI >= '{c}'"
    postal = """
        CASE LAND1
          WHEN 'US' THEN regexp_matches(PSTLZ, '^[0-9]{5}$')
          WHEN 'DE' THEN regexp_matches(PSTLZ, '^[0-9]{5}$')
          WHEN 'IN' THEN regexp_matches(PSTLZ, '^[0-9]{6}$')
          WHEN 'CA' THEN regexp_matches(PSTLZ, '^[A-Z][0-9][A-Z] [0-9][A-Z][0-9]$')
          ELSE TRUE END"""
    email_ok = r"regexp_matches(SMTP_ADDR, '^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$')"

    return [
        # ---- Cost centers -------------------------------------------------------
        Check("CC-001", "Duplicate cost center keys", "Cost Center",
              "SELECT COUNT(*) FROM csks",
              "SELECT KOSTL AS RECORD_KEY, COUNT(*) || ' rows' AS DETAIL FROM csks "
              "GROUP BY KOKRS, KOSTL HAVING COUNT(*) > 1"),
        Check("CC-002", "Cost center without profit center", "Cost Center",
              "SELECT COUNT(*) FROM csks",
              "SELECT KOSTL, 'PRCTR is blank' FROM csks WHERE PRCTR = ''"),
        Check("CC-003", "Cost center in an out-of-scope company code", "Cost Center",
              "SELECT COUNT(*) FROM csks",
              f"SELECT KOSTL, 'Company code ' || BUKRS FROM csks WHERE BUKRS NOT IN ({scope})"),
        Check("CC-004", "Expired cost center still referenced", "Cost Center",
              "SELECT COUNT(*) FROM csks",
              f"SELECT DISTINCT KOSTL, 'Expired ' || DATBI FROM csks WHERE DATBI < '{c}' "
              "AND (KOSTL IN (SELECT FKSTL FROM prps) OR KOSTL IN (SELECT KOSTL FROM cobrb))"),
        Check("CC-005", "Cost center without person responsible", "Cost Center",
              "SELECT COUNT(*) FROM csks",
              "SELECT KOSTL, 'VERAK is blank' FROM csks WHERE VERAK = ''"),
        # ---- GL and cost elements -----------------------------------------------
        Check("GL-001", "Balance on an account missing from the GL master", "GL Balance",
              "SELECT COUNT(*) FROM glbal",
              "SELECT g.RBUKRS || '/' || g.RACCT, 'Balance ' || g.HSLVT FROM glbal g "
              "LEFT JOIN skb1 s ON s.BUKRS = g.RBUKRS AND s.SAKNR = g.RACCT "
              "WHERE s.SAKNR IS NULL"),
        Check("GL-002", "Partner reconciliation account of the wrong type", "Customer / Vendor",
              "SELECT (SELECT COUNT(*) FROM knb1) + (SELECT COUNT(*) FROM lfb1)",
              "SELECT b.KUNNR || '/' || b.BUKRS, 'AKONT ' || b.AKONT FROM knb1 b "
              "WHERE NOT EXISTS (SELECT 1 FROM skb1 s WHERE s.BUKRS = b.BUKRS "
              "AND s.SAKNR = b.AKONT AND s.MITKZ = 'D') "
              "UNION ALL "
              "SELECT b.LIFNR || '/' || b.BUKRS, 'AKONT ' || b.AKONT FROM lfb1 b "
              "WHERE NOT EXISTS (SELECT 1 FROM skb1 s WHERE s.BUKRS = b.BUKRS "
              "AND s.SAKNR = b.AKONT AND s.MITKZ = 'K')"),
        Check("GL-003", "GL account without description", "GL Account",
              "SELECT COUNT(*) FROM skb1",
              "SELECT BUKRS || '/' || SAKNR, 'TXT50 is blank' FROM skb1 WHERE TXT50 = ''"),
        Check("GL-004", "Primary cost element without GL account", "Cost Element",
              "SELECT COUNT(*) FROM cskb WHERE KATYP IN ('1', '11')",
              "SELECT KSTAR, KTEXT FROM cskb WHERE KATYP IN ('1', '11') "
              "AND KSTAR NOT IN (SELECT SAKNR FROM skb1)"),
        # ---- Trial balance --------------------------------------------------------
        Check("TB-001", "Trial balance does not net to zero", "GL Balance",
              "SELECT COUNT(DISTINCT RBUKRS) FROM glbal",
              "SELECT RBUKRS, 'Net balance ' || ROUND(SUM(HSLVT), 2) FROM glbal "
              "GROUP BY RBUKRS HAVING ABS(SUM(HSLVT)) > 0.005"),
        Check("TB-002", "Reconciliation account differs from open-item subledger", "GL Balance",
              "SELECT 2 * COUNT(DISTINCT RBUKRS) FROM glbal",
              f"""
              WITH sub AS (
                SELECT BUKRS, '140000' AS ACCT, SUM({_signed()}) AS SUBLEDGER FROM bsid GROUP BY BUKRS
                UNION ALL
                SELECT BUKRS, '160000', SUM({_signed()}) FROM bsik GROUP BY BUKRS)
              SELECT g.RBUKRS || '/' || g.RACCT,
                     'GL ' || ROUND(g.HSLVT, 2) || ' vs open items ' || ROUND(sub.SUBLEDGER, 2)
              FROM glbal g JOIN sub ON sub.BUKRS = g.RBUKRS AND sub.ACCT = g.RACCT
              WHERE ABS(g.HSLVT - sub.SUBLEDGER) > 0.005"""),
        # ---- Business partners ----------------------------------------------------
        Check("BP-001", "Duplicate customer/vendor keys in the extract", "Customer / Vendor",
              "SELECT (SELECT COUNT(*) FROM kna1) + (SELECT COUNT(*) FROM lfa1)",
              "SELECT KUNNR, COUNT(*) || ' rows' FROM kna1 GROUP BY KUNNR HAVING COUNT(*) > 1 "
              "UNION ALL "
              "SELECT LIFNR, COUNT(*) || ' rows' FROM lfa1 GROUP BY LIFNR HAVING COUNT(*) > 1"),
        Check("BP-002", "Likely duplicate partners (normalized name + country + postal code)",
              "Customer / Vendor",
              "SELECT (SELECT COUNT(DISTINCT KUNNR) FROM kna1) + (SELECT COUNT(DISTINCT LIFNR) FROM lfa1)",
              func=near_duplicates),
        Check("BP-003", "Postal code does not match the country format", "Customer / Vendor",
              "SELECT (SELECT COUNT(*) FROM kna1) + (SELECT COUNT(*) FROM lfa1)",
              f"SELECT DISTINCT KUNNR, LAND1 || ' ' || PSTLZ FROM kna1 WHERE NOT ({postal}) "
              f"UNION ALL SELECT DISTINCT LIFNR, LAND1 || ' ' || PSTLZ FROM lfa1 WHERE NOT ({postal})"),
        Check("BP-004", "E-mail address not well formed", "Customer / Vendor",
              "SELECT (SELECT COUNT(*) FROM kna1) + (SELECT COUNT(*) FROM lfa1)",
              f"SELECT DISTINCT KUNNR, 'Invalid e-mail' FROM kna1 WHERE SMTP_ADDR <> '' AND NOT {email_ok} "
              f"UNION ALL SELECT DISTINCT LIFNR, 'Invalid e-mail' FROM lfa1 "
              f"WHERE SMTP_ADDR <> '' AND NOT {email_ok}"),
        Check("BP-005", "Payment terms missing in company code data", "Customer / Vendor",
              "SELECT (SELECT COUNT(*) FROM knb1) + (SELECT COUNT(*) FROM lfb1)",
              "SELECT KUNNR || '/' || BUKRS, 'ZTERM is blank' FROM knb1 WHERE ZTERM = '' "
              "UNION ALL SELECT LIFNR || '/' || BUKRS, 'ZTERM is blank' FROM lfb1 WHERE ZTERM = ''"),
        Check("BP-006", "Payment terms not in the value map", "Customer / Vendor",
              "SELECT (SELECT COUNT(*) FROM knb1) + (SELECT COUNT(*) FROM lfb1)",
              "SELECT KUNNR || '/' || BUKRS, 'ZTERM ' || ZTERM FROM knb1 WHERE ZTERM <> '' "
              "AND ZTERM NOT IN (SELECT LEGACY_ZTERM FROM map_payment_terms) "
              "UNION ALL SELECT LIFNR || '/' || BUKRS, 'ZTERM ' || ZTERM FROM lfb1 WHERE ZTERM <> '' "
              "AND ZTERM NOT IN (SELECT LEGACY_ZTERM FROM map_payment_terms)"),
        Check("BP-007", "Flagged for deletion but has open items", "Customer / Vendor",
              "SELECT (SELECT COUNT(*) FROM kna1) + (SELECT COUNT(*) FROM lfa1)",
              "SELECT DISTINCT KUNNR, 'LOEVM = X' FROM kna1 WHERE LOEVM = 'X' "
              "AND KUNNR IN (SELECT KUNNR FROM bsid) "
              "UNION ALL SELECT DISTINCT LIFNR, 'LOEVM = X' FROM lfa1 WHERE LOEVM = 'X' "
              "AND LIFNR IN (SELECT LIFNR FROM bsik)"),
        Check("BP-008", "Account group not in the value map", "Customer / Vendor",
              "SELECT (SELECT COUNT(*) FROM kna1) + (SELECT COUNT(*) FROM lfa1)",
              "SELECT DISTINCT KUNNR, 'KTOKD ' || KTOKD FROM kna1 WHERE KTOKD NOT IN "
              "(SELECT LEGACY_GROUP FROM map_account_groups WHERE SOURCE_OBJECT = 'Customer') "
              "UNION ALL SELECT DISTINCT LIFNR, 'KTOKK ' || KTOKK FROM lfa1 WHERE KTOKK NOT IN "
              "(SELECT LEGACY_GROUP FROM map_account_groups WHERE SOURCE_OBJECT = 'Vendor')"),
        Check("BP-009", "Name has extra spaces", "Customer / Vendor",
              "SELECT (SELECT COUNT(*) FROM kna1) + (SELECT COUNT(*) FROM lfa1)",
              r"SELECT DISTINCT KUNNR, 'Extra spaces' FROM kna1 "
              r"WHERE NAME1 <> trim(regexp_replace(NAME1, '\s+', ' ', 'g')) "
              r"UNION ALL SELECT DISTINCT LIFNR, 'Extra spaces' FROM lfa1 "
              r"WHERE NAME1 <> trim(regexp_replace(NAME1, '\s+', ' ', 'g'))"),
        Check("BP-010", "German/Indian vendor without tax number", "Vendor",
              "SELECT COUNT(*) FROM lfa1 WHERE LAND1 IN ('DE', 'IN')",
              "SELECT DISTINCT LIFNR, LAND1 || ' vendor' FROM lfa1 "
              "WHERE LAND1 IN ('DE', 'IN') AND STCD1 = ''"),
        # ---- Project System -------------------------------------------------------
        Check("PS-001", "WBS element without an existing project", "WBS Element",
              "SELECT COUNT(*) FROM prps",
              "SELECT POSID, 'Project ' || PSPHI FROM prps WHERE PSPHI NOT IN (SELECT PSPID FROM proj)"),
        Check("PS-002", "WBS parent missing", "WBS Element",
              "SELECT COUNT(*) FROM prps",
              "SELECT POSID, 'Parent ' || PARENT || ' not found' FROM prps "
              "WHERE PARENT <> '' AND PARENT NOT IN (SELECT POSID FROM prps)"),
        Check("PS-002", "WBS hierarchy loop", "WBS Element",
              "SELECT COUNT(*) FROM prps", func=wbs_loops),
        Check("PS-003", "WBS company code differs from project", "WBS Element",
              "SELECT COUNT(*) FROM prps",
              "SELECT w.POSID, w.PBUKR || ' vs project ' || p.VBUKR FROM prps w "
              "JOIN proj p ON p.PSPID = w.PSPHI WHERE w.PBUKR <> p.VBUKR"),
        Check("PS-004", "Responsible cost center missing or expired", "WBS Element",
              "SELECT COUNT(*) FROM prps",
              f"SELECT POSID, 'FKSTL ' || FKSTL FROM prps WHERE FKSTL NOT IN ({valid_cc})"),
        Check("PS-005", "Settlement receiver missing or expired", "Settlement Rule",
              "SELECT COUNT(*) FROM cobrb",
              f"SELECT POSID || '/' || LFDNR, 'KOSTL ' || KOSTL FROM cobrb "
              f"WHERE KOSTL NOT IN ({valid_cc})"),
        Check("PS-006", "Settlement percentages do not total 100%", "Settlement Rule",
              "SELECT COUNT(DISTINCT POSID) FROM cobrb",
              "SELECT POSID, 'Total ' || SUM(PROZS) || '%' FROM cobrb GROUP BY POSID "
              "HAVING ROUND(SUM(PROZS), 2) <> 100"),
        Check("PS-007", "Account-assignment WBS element without settlement rule", "WBS Element",
              "SELECT COUNT(*) FROM prps WHERE BELKZ = 'X'",
              "SELECT POSID, 'No settlement rule' FROM prps WHERE BELKZ = 'X' "
              "AND POSID NOT IN (SELECT POSID FROM cobrb)"),
        Check("PS-008", "Project profile not in the value map", "Project",
              "SELECT COUNT(*) FROM proj",
              "SELECT PSPID, 'PROFL ' || PROFL FROM proj "
              "WHERE PROFL NOT IN (SELECT LEGACY_PROFL FROM map_project_profiles)"),
        # ---- Open items -----------------------------------------------------------
        Check("OI-001", "Open item for a customer/vendor not in master data", "Open Item",
              "SELECT (SELECT COUNT(*) FROM bsid) + (SELECT COUNT(*) FROM bsik)",
              "SELECT BUKRS || '/' || BELNR || '/' || GJAHR || '/' || BUZEI, 'Customer ' || KUNNR "
              "FROM bsid WHERE KUNNR NOT IN (SELECT KUNNR FROM kna1) "
              "UNION ALL SELECT BUKRS || '/' || BELNR || '/' || GJAHR || '/' || BUZEI, 'Vendor ' || LIFNR "
              "FROM bsik WHERE LIFNR NOT IN (SELECT LIFNR FROM lfa1)"),
        Check("OI-002", "Posting date after cutover", "Open Item",
              "SELECT (SELECT COUNT(*) FROM bsid) + (SELECT COUNT(*) FROM bsik)",
              f"SELECT BUKRS || '/' || BELNR || '/' || GJAHR || '/' || BUZEI, 'BUDAT ' || BUDAT "
              f"FROM bsid WHERE BUDAT > '{c}' UNION ALL "
              f"SELECT BUKRS || '/' || BELNR || '/' || GJAHR || '/' || BUZEI, 'BUDAT ' || BUDAT "
              f"FROM bsik WHERE BUDAT > '{c}'"),
        Check("OI-003", "Document currency missing", "Open Item",
              "SELECT (SELECT COUNT(*) FROM bsid) + (SELECT COUNT(*) FROM bsik)",
              "SELECT BUKRS || '/' || BELNR || '/' || GJAHR || '/' || BUZEI, 'WAERS is blank' "
              "FROM bsid WHERE WAERS = '' UNION ALL "
              "SELECT BUKRS || '/' || BELNR || '/' || GJAHR || '/' || BUZEI, 'WAERS is blank' "
              "FROM bsik WHERE WAERS = ''"),
        Check("OI-004", "Baseline date missing", "Open Item",
              "SELECT (SELECT COUNT(*) FROM bsid) + (SELECT COUNT(*) FROM bsik)",
              "SELECT BUKRS || '/' || BELNR || '/' || GJAHR || '/' || BUZEI, 'ZFBDT is blank' "
              "FROM bsid WHERE ZFBDT = '' UNION ALL "
              "SELECT BUKRS || '/' || BELNR || '/' || GJAHR || '/' || BUZEI, 'ZFBDT is blank' "
              "FROM bsik WHERE ZFBDT = ''"),
        Check("OI-005", "Item reconciliation account differs from master", "Open Item",
              "SELECT (SELECT COUNT(*) FROM bsid) + (SELECT COUNT(*) FROM bsik)",
              # Only where the master's account is itself valid; otherwise GL-002 is the cause.
              "SELECT i.BUKRS || '/' || i.BELNR || '/' || i.GJAHR || '/' || i.BUZEI, "
              "'HKONT ' || i.HKONT || ' vs master ' || b.AKONT FROM bsid i "
              "JOIN knb1 b ON b.KUNNR = i.KUNNR AND b.BUKRS = i.BUKRS "
              "JOIN skb1 s ON s.BUKRS = b.BUKRS AND s.SAKNR = b.AKONT AND s.MITKZ = 'D' "
              "WHERE i.HKONT <> b.AKONT UNION ALL "
              "SELECT i.BUKRS || '/' || i.BELNR || '/' || i.GJAHR || '/' || i.BUZEI, "
              "'HKONT ' || i.HKONT || ' vs master ' || b.AKONT FROM bsik i "
              "JOIN lfb1 b ON b.LIFNR = i.LIFNR AND b.BUKRS = i.BUKRS "
              "JOIN skb1 s ON s.BUKRS = b.BUKRS AND s.SAKNR = b.AKONT AND s.MITKZ = 'K' "
              "WHERE i.HKONT <> b.AKONT"),
        Check("OI-006", "Duplicate open-item document keys", "Open Item",
              "SELECT (SELECT COUNT(*) FROM bsid) + (SELECT COUNT(*) FROM bsik)",
              "SELECT BUKRS || '/' || BELNR || '/' || GJAHR || '/' || BUZEI, COUNT(*) || ' rows' "
              "FROM bsid GROUP BY BUKRS, BELNR, GJAHR, BUZEI HAVING COUNT(*) > 1 UNION ALL "
              "SELECT BUKRS || '/' || BELNR || '/' || GJAHR || '/' || BUZEI, COUNT(*) || ' rows' "
              "FROM bsik GROUP BY BUKRS, BELNR, GJAHR, BUZEI HAVING COUNT(*) > 1"),
    ]


SELECTION_SQL = {
    "SEL-001": ("One-time (CPD) accounts",
                "SELECT KUNNR AS RECORD_KEY FROM kna1 WHERE KTOKD = 'CPD' "
                "UNION SELECT LIFNR FROM lfa1 WHERE KTOKK = 'CPD'"),
    "SEL-002": ("Flagged for deletion, no open items",
                "SELECT KUNNR FROM kna1 WHERE LOEVM = 'X' AND KUNNR NOT IN (SELECT KUNNR FROM bsid) "
                "UNION SELECT LIFNR FROM lfa1 WHERE LOEVM = 'X' AND LIFNR NOT IN (SELECT LIFNR FROM bsik)"),
    "SEL-003": ("No postings in 24 months, no open items",
                f"SELECT KUNNR FROM kna1 WHERE ZZ_LAST_POSTING < '{INACTIVE_BEFORE}' AND LOEVM = '' "
                "AND KTOKD <> 'CPD' AND KUNNR NOT IN (SELECT KUNNR FROM bsid) "
                f"UNION SELECT LIFNR FROM lfa1 WHERE ZZ_LAST_POSTING < '{INACTIVE_BEFORE}' AND LOEVM = '' "
                "AND KTOKK <> 'CPD' AND LIFNR NOT IN (SELECT LIFNR FROM bsik)"),
    "SEL-004": ("Expired cost centers, not referenced",
                f"SELECT DISTINCT KOSTL FROM csks WHERE DATBI < '{CUTOVER}' "
                "AND KOSTL NOT IN (SELECT FKSTL FROM prps) AND KOSTL NOT IN (SELECT KOSTL FROM cobrb)"),
}


def connect(tables: dict[str, pd.DataFrame], value_maps: dict[str, pd.DataFrame]):
    con = duckdb.connect()
    for name, df in tables.items():
        con.register(name, df)
    for name, df in value_maps.items():
        con.register(f"map_{name}", df)
    return con


def run_checks(tables, value_maps) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (summary per check, every failing record)."""
    con = connect(tables, value_maps)
    summary, details = [], []
    for chk in build_checks():
        if chk.func is not None:
            found = chk.func(tables)
        else:
            found = con.execute(chk.sql).df()
            found.columns = ["RECORD_KEY", "DETAIL"]
        population = int(con.execute(chk.population).fetchone()[0])
        summary.append({
            "RULE_ID": chk.rule_id, "CHECK": chk.title, "OBJECT": chk.obj,
            "SEVERITY": SEVERITY[chk.rule_id], "CHECKED": population,
            "FINDINGS": len(found),
            "SAMPLE_KEYS": ", ".join(found["RECORD_KEY"].astype(str).head(3)),
        })
        for _, r in found.iterrows():
            details.append({"RULE_ID": chk.rule_id, "CHECK": chk.title,
                            "SEVERITY": SEVERITY[chk.rule_id], "RECORD_KEY": str(r["RECORD_KEY"]),
                            "DETAIL": str(r["DETAIL"])})
    con.close()
    summary_df = pd.DataFrame(summary)
    detail_df = pd.DataFrame(details, columns=["RULE_ID", "CHECK", "SEVERITY", "RECORD_KEY", "DETAIL"])
    return summary_df, detail_df


def run_selection_preview(tables, value_maps) -> tuple[pd.DataFrame, pd.DataFrame]:
    con = connect(tables, value_maps)
    summary, details = [], []
    for rule, (title, sql) in SELECTION_SQL.items():
        keys = con.execute(sql).df().iloc[:, 0].astype(str)
        summary.append({"RULE_ID": rule, "SELECTION": title, "RECORDS": len(keys)})
        details += [{"RULE_ID": rule, "RECORD_KEY": k} for k in keys]
    con.close()
    return pd.DataFrame(summary), pd.DataFrame(details, columns=["RULE_ID", "RECORD_KEY"])


def financial_overview(tables) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Trial balance per company code and recon accounts vs open-item subledgers."""
    con = duckdb.connect()
    for name in ("glbal", "bsid", "bsik"):
        con.register(name, tables[name])
    tb = con.execute(
        "SELECT RBUKRS AS COMPANY_CODE, ANY_VALUE(RTCUR) AS CURRENCY, COUNT(*) AS ACCOUNTS, "
        "ROUND(SUM(CASE WHEN HSLVT > 0 THEN HSLVT ELSE 0 END), 2) AS DEBITS, "
        "ROUND(SUM(CASE WHEN HSLVT < 0 THEN -HSLVT ELSE 0 END), 2) AS CREDITS, "
        "ROUND(SUM(HSLVT), 2) AS NET FROM glbal GROUP BY RBUKRS ORDER BY RBUKRS").df()
    recon = con.execute(f"""
        WITH sub AS (
          SELECT BUKRS, 'AR' AS LEDGER, '140000' AS ACCT, COUNT(*) AS ITEMS,
                 SUM({_signed()}) AS SUBLEDGER FROM bsid GROUP BY BUKRS
          UNION ALL
          SELECT BUKRS, 'AP', '160000', COUNT(*), SUM({_signed()}) FROM bsik GROUP BY BUKRS)
        SELECT sub.BUKRS AS COMPANY_CODE, sub.LEDGER, sub.ACCT AS RECON_ACCOUNT, sub.ITEMS,
               ROUND(sub.SUBLEDGER, 2) AS OPEN_ITEMS_TOTAL, ROUND(g.HSLVT, 2) AS GL_BALANCE,
               ROUND(g.HSLVT - sub.SUBLEDGER, 2) AS DIFFERENCE
        FROM sub LEFT JOIN glbal g ON g.RBUKRS = sub.BUKRS AND g.RACCT = sub.ACCT
        ORDER BY sub.BUKRS, sub.LEDGER DESC""").df()
    con.close()
    return tb, recon
