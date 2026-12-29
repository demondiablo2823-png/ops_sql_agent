"""
report.py
Generates a downloadable Markdown Monthly Operations Report (MBR-style brief).
- On the default facilities schema, runs fixed KPI SQL queries and month-over-month deltas.
- On any uploaded custom CSV/Excel/SQLite DB, generates a generic data summary report.
- Optionally adds an LLM-written Executive Summary when a Groq API key is provided.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
from langchain_core.messages import HumanMessage, SystemMessage

from agent import get_llm, open_readonly_connection, run_readonly_query

SUMMARY_PROMPT = """You are writing an executive Monthly Business Review (MBR) summary.
Using ONLY the KPI tables below, write:
1. **Executive Summary** (3 short bullets highlighting key trends and changes)
2. **Watchlist / Action Items** (2-3 concrete, data-backed recommendations)
Do not invent any numbers or facts not shown in the tables."""


def _df_to_markdown(df: pd.DataFrame, max_rows: int = 20) -> str:
    """Simple Markdown table formatter with no extra dependency (tabulate not required)."""
    if df.empty:
        return "_No rows returned._"
    sub = df.head(max_rows)
    headers = [str(c) for c in sub.columns]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for _, row in sub.iterrows():
        vals = [f"{v:,.2f}" if isinstance(v, float) else str(v) for v in row]
        lines.append("| " + " | ".join(vals) + " |")
    return "\n".join(lines)


def _has_demo_schema(db_path: str | Path) -> bool:
    with open_readonly_connection(db_path) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
    return {"sites", "work_orders", "monthly_metrics"}.issubset(tables)


def build_monthly_report(db_path: str | Path, api_key: str | None = None) -> str:
    """Build a complete Markdown report for the active SQLite database."""
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    if _has_demo_schema(db_path):
        monthly_df = run_readonly_query(
            db_path,
            """
            SELECT month,
                   ROUND(SUM(energy_cost_usd), 2) AS energy_cost_usd,
                   ROUND(SUM(maintenance_cost_usd), 2) AS maintenance_cost_usd,
                   ROUND(SUM(energy_cost_usd + maintenance_cost_usd), 2) AS total_ops_cost_usd,
                   ROUND(AVG(occupancy_pct), 1) AS avg_occupancy_pct,
                   ROUND(AVG(sla_compliance_pct), 1) AS avg_sla_pct,
                   SUM(open_tickets) AS open_tickets
            FROM monthly_metrics
            GROUP BY month
            ORDER BY month
            """,
        )

        site_df = run_readonly_query(
            db_path,
            """
            SELECT s.site_name,
                   s.city,
                   ROUND(SUM(m.energy_cost_usd + m.maintenance_cost_usd), 2) AS ops_cost_usd,
                   ROUND(AVG(m.sla_compliance_pct), 1) AS avg_sla_pct,
                   ROUND(AVG(m.occupancy_pct), 1) AS avg_occupancy_pct,
                   SUM(m.open_tickets) AS open_tickets
            FROM monthly_metrics m
            JOIN sites s ON m.site_id = s.site_id
            WHERE m.month = (SELECT MAX(month) FROM monthly_metrics)
            GROUP BY s.site_id
            ORDER BY ops_cost_usd DESC
            """,
        )

        cat_df = run_readonly_query(
            db_path,
            """
            SELECT category,
                   COUNT(*) AS tickets,
                   ROUND(SUM(cost_usd), 2) AS total_cost_usd,
                   ROUND(AVG(resolution_hours), 1) AS avg_resolution_hrs
            FROM work_orders
            GROUP BY category
            ORDER BY total_cost_usd DESC
            """,
        )

        latest_month = monthly_df["month"].iloc[-1]
        latest = monthly_df.iloc[-1]
        delta_line = ""
        if len(monthly_df) >= 2:
            prev = monthly_df.iloc[-2]
            cost_diff = latest["total_ops_cost_usd"] - prev["total_ops_cost_usd"]
            pct = (cost_diff / prev["total_ops_cost_usd"] * 100) if prev["total_ops_cost_usd"] else 0.0
            sla_diff = latest["avg_sla_pct"] - prev["avg_sla_pct"]
            delta_line = (
                f"- **Total Ops Cost vs {prev['month']}:** "
                f"${latest['total_ops_cost_usd']:,.2f} ({pct:+.1f}% MoM)\n"
                f"- **Average SLA Compliance vs {prev['month']}:** "
                f"{latest['avg_sla_pct']:.1f}% ({sla_diff:+.1f} pts)\n"
                f"- **Open Tickets ({latest_month}):** {int(latest['open_tickets'])}\n"
            )

        sections = (
            f"# Monthly Operations Report ({latest_month})\n\n"
            f"_Generated: {generated_at} | Data source: `{Path(db_path).name}` (synthetic demo dataset)_\n\n"
            f"## Key Highlights\n{delta_line}\n"
            f"## 1. Monthly Trend Summary\n{_df_to_markdown(monthly_df)}\n\n"
            f"## 2. Site Scorecard ({latest_month})\n{_df_to_markdown(site_df)}\n\n"
            f"## 3. Work Orders by Category (All Months)\n{_df_to_markdown(cat_df)}\n"
        )
    else:
        with open_readonly_connection(db_path) as conn:
            tables = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
        chunks = [
            "# Automated Data Summary Report",
            f"_Generated: {generated_at} | Data source: `{Path(db_path).name}`_",
        ]
        for tbl in tables:
            with open_readonly_connection(db_path) as conn:
                total_rows = conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
            df = run_readonly_query(db_path, f'SELECT * FROM "{tbl}" LIMIT 100')
            chunks.append(f"## Table: `{tbl}` ({total_rows} total rows)")
            chunks.append(f"**Columns:** {', '.join(df.columns)}")
            num = df.select_dtypes(include="number")
            if not num.empty:
                desc = num.describe().round(2).reset_index().rename(columns={"index": "stat"})
                chunks.append("### Numeric Summary\n" + _df_to_markdown(desc))
            chunks.append("### Sample Rows\n" + _df_to_markdown(df, max_rows=5))
        sections = "\n\n".join(chunks)

    if api_key and api_key.strip():
        try:
            llm = get_llm(api_key=api_key)
            resp = llm.invoke(
                [SystemMessage(content=SUMMARY_PROMPT), HumanMessage(content=sections)]
            )
            sections += f"\n\n## AI-Generated Executive Commentary\n{str(resp.content).strip()}\n"
        except Exception as exc:
            sections += f"\n\n_AI summary skipped ({exc}). Numeric tables above are unaffected._\n"

    return sections
