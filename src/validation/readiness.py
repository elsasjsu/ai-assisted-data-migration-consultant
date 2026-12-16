"""Turn findings into a load-readiness status for every record.

Status (from the severity definitions in the functional spec, section 4):
    EXCLUDED            removed by a selection rule (goes to the exclusion sign-off)
    NOT READY           has a Critical finding: cannot be loaded
    NOT READY (DEPENDENCY)  clean itself, but something it depends on is not ready
                        (e.g. open items of a blocked customer, WBS elements under a
                        blocked parent, settlement rules of a blocked WBS element) -
                        see the load sequence in spec section 3
    READY WITH ISSUES   has a High finding: loads, but must be fixed before go-live
    READY               no findings, or only Low (accepted) findings
"""

from __future__ import annotations

import pandas as pd

SEVERITY_RANK = {"Critical": 0, "High": 1, "Low": 2}
READY, ISSUES, NOT_READY, DEPENDENCY, EXCLUDED = (
    "READY", "READY WITH ISSUES", "NOT READY", "NOT READY (DEPENDENCY)", "EXCLUDED")
STATUS_ORDER = [READY, ISSUES, NOT_READY, DEPENDENCY, EXCLUDED]

OBJECTS = [
    # name, table, key builder
    ("Cost centers", "csks", lambda d: d["KOSTL"]),
    ("Cost elements", "cskb", lambda d: d["KSTAR"]),
    ("GL accounts", "skb1", lambda d: d["BUKRS"] + "/" + d["SAKNR"]),
    ("Customers", "kna1", lambda d: d["KUNNR"]),
    ("Vendors", "lfa1", lambda d: d["LIFNR"]),
    ("Projects", "proj", lambda d: d["PSPID"]),
    ("WBS elements", "prps", lambda d: d["POSID"]),
    ("Settlement rules", "cobrb", lambda d: d["POSID"] + "/" + d["LFDNR"]),
    ("AR open items", "bsid", lambda d: d["BUKRS"] + "/" + d["BELNR"] + "/" + d["GJAHR"] + "/" + d["BUZEI"]),
    ("AP open items", "bsik", lambda d: d["BUKRS"] + "/" + d["BELNR"] + "/" + d["GJAHR"] + "/" + d["BUZEI"]),
]
FINANCIAL_RULES = {"GL-001", "TB-001", "TB-002"}  # balance-level, not tied to one record


def _keys(tables) -> dict[str, list[str]]:
    return {name: list(build(tables[t]).drop_duplicates()) for name, t, build in OBJECTS}


def assign_findings(findings: pd.DataFrame, tables) -> pd.DataFrame:
    """Attach each finding to the object record it belongs to."""
    keys = _keys(tables)
    customers, vendors = set(keys["Customers"]), set(keys["Vendors"])
    ar_items = set(keys["AR open items"])
    settlement = pd.Series(keys["Settlement rules"])
    rows = []
    for _, f in findings.iterrows():
        rule, key = f["RULE_ID"], f["RECORD_KEY"]
        prefix = rule[:2]
        targets: list[tuple[str, str]] = []
        if rule in FINANCIAL_RULES:
            targets = [("Financial", key)]
        elif prefix == "CC":
            targets = [("Cost centers", key)]
        elif rule == "GL-003":
            targets = [("GL accounts", key)]
        elif rule == "GL-004":
            targets = [("Cost elements", key)]
        elif rule == "GL-002" or prefix == "BP":
            partner = key.split("/")[0]
            obj = "Customers" if partner in customers else "Vendors" if partner in vendors else "Customers"
            targets = [(obj, partner)]
        elif rule == "PS-008":
            targets = [("Projects", key)]
        elif rule == "PS-005":
            targets = [("Settlement rules", key)]
        elif rule == "PS-006":
            targets = [("Settlement rules", k) for k in settlement[settlement.str.startswith(key + "/")]]
        elif prefix == "PS":
            targets = [("WBS elements", key)]
        elif prefix == "OI":
            targets = [("AR open items" if key in ar_items else "AP open items", key)]
        for obj, k in targets:
            rows.append({**f.to_dict(), "OBJECT_NAME": obj, "OBJECT_KEY": k})
    return pd.DataFrame(rows)


def record_status(tables, assigned: pd.DataFrame, excluded: pd.DataFrame) -> pd.DataFrame:
    """One row per record with its status, worst severity and reasons."""
    excluded_keys = dict(zip(excluded["RECORD_KEY"], excluded["RULE_ID"]))
    by_record = {}
    for (obj, key), grp in assigned.groupby(["OBJECT_NAME", "OBJECT_KEY"]):
        worst = min(grp["SEVERITY"], key=SEVERITY_RANK.get)
        by_record[(obj, key)] = (worst, ", ".join(sorted(set(grp["RULE_ID"]))))

    rows = []
    for name, table, build in OBJECTS:
        for key in build(tables[table]).drop_duplicates():
            sel = excluded_keys.get(key) if name in ("Customers", "Vendors", "Cost centers") else None
            worst, rules = by_record.get((name, key), ("", ""))
            if sel:
                status, reason = EXCLUDED, sel
            elif worst == "Critical":
                status, reason = NOT_READY, rules
            elif worst == "High":
                status, reason = ISSUES, rules
            else:
                status, reason = READY, rules
            rows.append({"OBJECT": name, "RECORD_KEY": key, "STATUS": status,
                         "WORST_SEVERITY": worst, "REASON": reason})
    status = pd.DataFrame(rows)
    return _apply_dependencies(tables, status)


def _apply_dependencies(tables, status: pd.DataFrame) -> pd.DataFrame:
    """Block records whose parents cannot be loaded (spec section 3 load sequence)."""
    look = {(o, k): s for o, k, s in zip(status["OBJECT"], status["RECORD_KEY"], status["STATUS"])}
    position = {(o, k): i for i, (o, k) in enumerate(zip(status["OBJECT"], status["RECORD_KEY"]))}
    blocked = {NOT_READY, DEPENDENCY, EXCLUDED}

    def block(obj, key, reason):
        j = position.get((obj, key))
        if j is not None:
            if status.at[j, "STATUS"] in (READY, ISSUES):
                status.at[j, "STATUS"] = DEPENDENCY
                status.at[j, "REASON"] = (status.at[j, "REASON"] + "; " if status.at[j, "REASON"] else "") + reason
                look[(obj, key)] = DEPENDENCY

    # WBS elements depend on their project, their parent WBS element and their
    # responsible cost center. Top levels first, so a blocked parent blocks its children.
    for _, w in tables["prps"].sort_values("STUFE").iterrows():
        if look.get(("Projects", w["PSPHI"])) in blocked:
            block("WBS elements", w["POSID"], f"project {w['PSPHI']} not ready")
        elif w["PARENT"] and look.get(("WBS elements", w["PARENT"])) in blocked:
            block("WBS elements", w["POSID"], f"parent WBS {w['PARENT']} not ready")
        elif ("Cost centers", w["FKSTL"]) not in look:
            block("WBS elements", w["POSID"], f"cost center {w['FKSTL']} does not exist")
        elif look.get(("Cost centers", w["FKSTL"])) in blocked:
            block("WBS elements", w["POSID"], f"cost center {w['FKSTL']} not ready")
    # Settlement rules depend on their WBS element and receiver cost center
    for _, s in tables["cobrb"].iterrows():
        key = f"{s['POSID']}/{s['LFDNR']}"
        if look.get(("WBS elements", s["POSID"])) in blocked:
            block("Settlement rules", key, f"WBS {s['POSID']} not ready")
        elif look.get(("Cost centers", s["KOSTL"])) in blocked:
            block("Settlement rules", key, f"cost center {s['KOSTL']} not ready")
    # Open items depend on their customer / vendor
    for obj, table, col, partner_obj in (("AR open items", "bsid", "KUNNR", "Customers"),
                                         ("AP open items", "bsik", "LIFNR", "Vendors")):
        for _, it in tables[table].iterrows():
            key = f"{it['BUKRS']}/{it['BELNR']}/{it['GJAHR']}/{it['BUZEI']}"
            if look.get((partner_obj, it[col])) in blocked:
                block(obj, key, f"{partner_obj[:-1].lower()} {it[col]} not ready")
    return status


def readiness_summary(status: pd.DataFrame) -> pd.DataFrame:
    order = [o[0] for o in OBJECTS]
    pivot = (status.pivot_table(index="OBJECT", columns="STATUS", values="RECORD_KEY",
                                aggfunc="count", fill_value=0)
             .reindex(index=order, columns=STATUS_ORDER, fill_value=0))
    pivot.insert(0, "RECORDS", pivot.sum(axis=1))
    in_scope = pivot["RECORDS"] - pivot[EXCLUDED]
    pivot["LOADABLE_%"] = ((pivot[READY] + pivot[ISSUES]) / in_scope.where(in_scope > 0) * 100).round(1)
    return pivot.reset_index()
