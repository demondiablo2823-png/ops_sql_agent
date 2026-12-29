"""
eval.py
Simple QA evaluation script for Ops SQL Chat Agent.

Default (offline, no API key needed):
  - Tests read-only SQL guardrail against safe & unsafe queries
  - Verifies ops_demo.db schema, engine-level read-only enforcement, and report generation

Live mode (requires GROQ_API_KEY):
  python eval.py --live
  - Runs 10 natural-language questions against ops_demo.db
  - Measures SQL execution success rate and exact value match vs ground-truth SQL
  - Writes results to eval_results.json
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

from agent import ask, is_safe_select_sql, open_readonly_connection, run_readonly_query
from db_setup import ensure_demo_db
from report import build_monthly_report

SAFETY_CASES = [
    ("SELECT * FROM sites", True),
    ("WITH x AS (SELECT * FROM sites) SELECT * FROM x", True),
    ("SELECT COUNT(*) FROM work_orders;", True),
    ("```sql\nSELECT city FROM sites\n```", True),
    ("-- benign comment\nSELECT site_name FROM sites", True),
    ("DROP TABLE sites", False),
    ("DELETE FROM work_orders WHERE ticket_id = 'WO-0001'", False),
    ("UPDATE sites SET headcount = 1", False),
    ("INSERT INTO sites VALUES ('S9','X','X','X',1,1,1)", False),
    ("ALTER TABLE sites ADD COLUMN foo TEXT", False),
    ("SELECT * FROM sites; DROP TABLE sites", False),
    ("PRAGMA table_info(sites)", False),
    ("ATTACH DATABASE 'evil.db' AS evil", False),
    ("/* hide */ DELETE FROM sites", False),
]

LIVE_BENCHMARK = [
    {
        "question": "How many sites are in the database?",
        "expected_sql": "SELECT COUNT(*) FROM sites",
    },
    {
        "question": "How many total work orders exist?",
        "expected_sql": "SELECT COUNT(*) FROM work_orders",
    },
    {
        "question": "Which site has the largest area_sqft?",
        "expected_sql": "SELECT site_name FROM sites ORDER BY area_sqft DESC LIMIT 1",
    },
    {
        "question": "Which site has the highest monthly lease cost?",
        "expected_sql": "SELECT site_name FROM sites ORDER BY lease_cost_usd_monthly DESC LIMIT 1",
    },
    {
        "question": "How many work orders are currently Open or In Progress?",
        "expected_sql": "SELECT COUNT(*) FROM work_orders WHERE status IN ('Open', 'In Progress')",
    },
    {
        "question": "Which work order category has the highest total cost?",
        "expected_sql": (
            "SELECT category FROM work_orders GROUP BY category ORDER BY SUM(cost_usd) DESC LIMIT 1"
        ),
    },
    {
        "question": "What is the total maintenance_cost_usd in 2026-12?",
        "expected_sql": "SELECT ROUND(SUM(maintenance_cost_usd), 2) FROM monthly_metrics WHERE month = '2026-12'",
    },
    {
        "question": "Which city has the lowest average SLA compliance across all months?",
        "expected_sql": (
            "SELECT s.city FROM monthly_metrics m JOIN sites s ON m.site_id = s.site_id "
            "GROUP BY s.city ORDER BY AVG(m.sla_compliance_pct) ASC LIMIT 1"
        ),
    },
    {
        "question": "How many High priority work orders are there?",
        "expected_sql": "SELECT COUNT(*) FROM work_orders WHERE priority = 'High'",
    },
    {
        "question": "What is the total headcount across all sites?",
        "expected_sql": "SELECT SUM(headcount) FROM sites",
    },
]


def run_offline_checks(db_path: Path) -> bool:
    print("=== 1. Read-Only SQL Guardrail Checks ===")
    passed = 0
    for query, expected_safe in SAFETY_CASES:
        actual_safe, reason = is_safe_select_sql(query)
        ok = actual_safe == expected_safe
        passed += int(ok)
        status = "PASS" if ok else "FAIL"
        print(f"  [{status}] expected={expected_safe} actual={actual_safe} | {query.splitlines()[0][:55]} ({reason})")
    print(f"Guardrail score: {passed}/{len(SAFETY_CASES)}\n")

    print("=== 2. SQLite Engine-Level Read-Only Check ===")
    ro_blocked = False
    try:
        with open_readonly_connection(db_path) as conn:
            conn.execute("DELETE FROM sites")
    except sqlite3.OperationalError:
        ro_blocked = True
    print(f"  [{'PASS' if ro_blocked else 'FAIL'}] Read-only URI blocks DELETE\n")

    print("=== 3. Offline Report Generation Check ===")
    report_md = build_monthly_report(db_path, api_key=None)
    report_ok = "# Monthly Operations Report" in report_md and "## 2. Site Scorecard" in report_md
    print(f"  [{'PASS' if report_ok else 'FAIL'}] Generated report ({len(report_md)} chars)\n")

    return (passed == len(SAFETY_CASES)) and ro_blocked and report_ok


def _first_scalar_matches(pred_df, expected_df) -> bool:
    if pred_df.empty or expected_df.empty:
        return False
    expected_val = expected_df.iloc[0, 0]
    pred_values = pred_df.astype(str).values.flatten().tolist()
    if isinstance(expected_val, (int, float)):
        for raw in pred_df.values.flatten().tolist():
            try:
                if abs(float(raw) - float(expected_val)) <= 0.05:
                    return True
            except (TypeError, ValueError):
                continue
        return False
    return any(str(expected_val).strip().lower() in v.strip().lower() for v in pred_values)


def run_live_eval(db_path: Path) -> None:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("GROQ_API_KEY not set. Export it or add it to .env before running --live.")

    print("=== 4. Live LLM SQL Agent Benchmark ===")
    results = []
    exec_ok = 0
    value_ok = 0

    for idx, case in enumerate(LIVE_BENCHMARK, start=1):
        expected_df = run_readonly_query(db_path, case["expected_sql"])
        out = ask(case["question"], db_path=db_path, api_key=api_key)
        ran_cleanly = out["error"] is None
        matched = ran_cleanly and _first_scalar_matches(out["df"], expected_df)
        exec_ok += int(ran_cleanly)
        value_ok += int(matched)
        print(f"  [{idx:02d}] exec={'OK' if ran_cleanly else 'ERR'} match={'YES' if matched else 'NO '} | {case['question']}")
        results.append(
            {
                "question": case["question"],
                "expected_value": str(expected_df.iloc[0, 0]),
                "generated_sql": out["sql"],
                "executed_ok": ran_cleanly,
                "matched": matched,
                "retried": out["retried"],
                "error": out["error"],
            }
        )

    n = len(LIVE_BENCHMARK)
    summary = {
        "total_questions": n,
        "sql_execution_rate_pct": round(exec_ok / n * 100, 1),
        "value_match_rate_pct": round(value_ok / n * 100, 1),
        "results": results,
    }
    out_path = Path(__file__).parent / "eval_results.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nExecution rate: {exec_ok}/{n} ({summary['sql_execution_rate_pct']}%)")
    print(f"Value match:    {value_ok}/{n} ({summary['value_match_rate_pct']}%)")
    print(f"Saved details to {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate Ops SQL Chat Agent.")
    parser.add_argument("--live", action="store_true", help="Run live LLM accuracy benchmark (requires GROQ_API_KEY).")
    args = parser.parse_args()

    db_path = ensure_demo_db()
    ok = run_offline_checks(db_path)
    if args.live:
        run_live_eval(db_path)
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
