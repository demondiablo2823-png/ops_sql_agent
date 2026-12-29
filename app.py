"""
app.py
Streamlit UI for the Ops SQL Chat Agent:
  - Bring-Your-Own-Key (BYOK) sidebar for Groq API key
  - Built-in synthetic APAC facilities DB OR upload your own CSV / Excel / SQLite file
  - Conversational SQL Q&A with executed SQL viewer, data table, and quick auto-chart
  - One-click Monthly Operations Report generator with Markdown download
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

from agent import ask, get_table_overview
from db_setup import ensure_demo_db, load_tabular_file_to_sqlite
from report import build_monthly_report

st.set_page_config(page_title="Ops SQL Chat Agent", page_icon="📊", layout="wide")
st.title("📊 Ops SQL Chat Agent")
st.caption(
    "Ask plain-English questions over CSV, Excel, or SQLite data with read-only SQL safety, "
    "source-verifiable tables/charts, and one-click Monthly Operations Report export."
)

# Auto-load Streamlit Cloud secret if configured
try:
    if "GROQ_API_KEY" in st.secrets and not os.getenv("GROQ_API_KEY"):
        os.environ["GROQ_API_KEY"] = str(st.secrets["GROQ_API_KEY"]).strip()
except Exception:
    pass

# Default database state
if "db_path" not in st.session_state:
    st.session_state.db_path = str(ensure_demo_db())
    st.session_state.db_label = "Sample Facilities DB (synthetic)"
if "messages" not in st.session_state:
    st.session_state.messages = []
if "uploaded_name" not in st.session_state:
    st.session_state.uploaded_name = None


def render_quick_chart(df: pd.DataFrame) -> None:
    """Draw a simple bar chart when the result has 1 label column + 1+ numeric columns."""
    if df.empty or len(df) < 2 or len(df) > 25:
        return
    num_cols = list(df.select_dtypes(include="number").columns)
    cat_cols = [c for c in df.columns if c not in num_cols]
    if cat_cols and num_cols:
        chart_df = df[[cat_cols[0], num_cols[0]]].copy()
        chart_df[cat_cols[0]] = chart_df[cat_cols[0]].astype(str)
        st.bar_chart(chart_df.set_index(cat_cols[0]))


# --- SIDEBAR ---
with st.sidebar:
    st.header("🔑 Bring Your Own Key")
    groq_key = st.text_input(
        "Groq API Key",
        value=os.getenv("GROQ_API_KEY", ""),
        type="password",
        placeholder="gsk_...",
        help="Free at console.groq.com/keys. Used only in your current session.",
    )
    if groq_key:
        os.environ["GROQ_API_KEY"] = groq_key.strip()
        st.success("Groq key active")
    else:
        st.info("Paste a Groq API key to enable chat queries and AI report commentary.")

    st.divider()
    st.header("📁 Data Source")
    uploaded = st.file_uploader(
        "Upload CSV, Excel, or SQLite (optional)",
        type=["csv", "xlsx", "xls", "db", "sqlite", "sqlite3"],
    )
    if uploaded is not None and uploaded.name != st.session_state.uploaded_name:
        try:
            tmp_dir = Path(tempfile.mkdtemp(prefix="ops_sql_"))
            tmp_db = tmp_dir / "uploaded.db"
            tables = load_tabular_file_to_sqlite(uploaded.getvalue(), uploaded.name, tmp_db)
            st.session_state.db_path = str(tmp_db)
            st.session_state.db_label = f"{uploaded.name} ({', '.join(tables)})"
            st.session_state.uploaded_name = uploaded.name
            st.session_state.messages = []
            st.success(f"Loaded {len(tables)} table(s): {', '.join(tables)}")
        except Exception as exc:
            st.error(f"Could not load file: {exc}")

    if st.button("Use Sample Facilities DB"):
        st.session_state.db_path = str(ensure_demo_db())
        st.session_state.db_label = "Sample Facilities DB (synthetic)"
        st.session_state.uploaded_name = None
        st.session_state.messages = []
        st.rerun()

    st.caption(f"**Active DB:** {st.session_state.db_label}")
    for info in get_table_overview(st.session_state.db_path):
        with st.expander(f"{info['table']} ({info['rows']} rows)"):
            st.write(", ".join(info["columns"]))

    st.divider()
    if st.button("Clear Chat"):
        st.session_state.messages = []
        st.rerun()

# --- REPORT EXPORT SECTION ---
with st.expander("📄 Generate Monthly Operations Report (MBR Brief)", expanded=False):
    st.write(
        "Runs fixed KPI SQL queries (works even without an API key) and optionally adds an "
        "AI-generated executive summary when your Groq key is active."
    )
    if st.button("Generate Report"):
        with st.spinner("Building Monthly Operations Report..."):
            report_md = build_monthly_report(
                st.session_state.db_path,
                api_key=os.getenv("GROQ_API_KEY", "").strip() or None,
            )
            st.session_state.latest_report = report_md

    if "latest_report" in st.session_state:
        st.download_button(
            label="Download Report (.md)",
            data=st.session_state.latest_report,
            file_name="monthly_operations_report.md",
            mime="text/markdown",
        )
        st.markdown(st.session_state.latest_report)

# --- SAMPLE QUESTIONS ---
st.markdown("**Try asking:**")
sample_qs = [
    "Which site had the highest total ops cost in 2026-12?",
    "Show total work order cost by category.",
    "Which sites have SLA compliance below 80%?",
    "How many open tickets are there per site?",
]
st.caption("  •  ".join(sample_qs))

# --- CHAT HISTORY ---
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.write(msg["content"])
        if msg.get("sql"):
            with st.expander("View Executed SQL"):
                st.code(msg["sql"], language="sql")
        if msg.get("df") is not None and not msg["df"].empty:
            st.dataframe(msg["df"], use_container_width=True)
            render_quick_chart(msg["df"])

# --- CHAT INPUT ---
if prompt := st.chat_input("Ask a question about your data..."):
    if not os.getenv("GROQ_API_KEY", "").strip():
        st.error("Please enter your Groq API key in the sidebar first.")
        st.stop()

    st.chat_message("user").write(prompt)
    history_before_turn = list(st.session_state.messages)
    st.session_state.messages.append({"role": "user", "content": prompt})

    with st.chat_message("assistant"):
        with st.spinner("Generating read-only SQL and analyzing results..."):
            try:
                result = ask(
                    question=prompt,
                    db_path=st.session_state.db_path,
                    api_key=os.getenv("GROQ_API_KEY", "").strip(),
                    chat_history=history_before_turn,
                )
            except Exception as exc:
                result = {"answer": f"Error: {exc}", "sql": "", "df": pd.DataFrame()}

        st.write(result["answer"])
        if result.get("sql"):
            with st.expander("View Executed SQL"):
                st.code(result["sql"], language="sql")
        if result.get("df") is not None and not result["df"].empty:
            st.dataframe(result["df"], use_container_width=True)
            render_quick_chart(result["df"])

    st.session_state.messages.append(
        {
            "role": "assistant",
            "content": result["answer"],
            "sql": result.get("sql", ""),
            "df": result.get("df"),
        }
    )
