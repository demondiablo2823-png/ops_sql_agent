# Ops SQL Chat Agent

A simple, beginner-friendly **plain-English SQL chat agent** built with Python, Streamlit, SQLite, and Groq (`llama-3.3-70b-versatile`).

Upload a **CSV, Excel, or SQLite** file — or explore the built-in **synthetic APAC facilities operations dataset** (`sites`, `work_orders`, `monthly_metrics`) — ask questions in plain English, inspect the exact read-only SQL that ran, view tables and quick bar charts, and download a **Monthly Operations Report (`.md`)**.

> **Note:** The built-in `data/ops_demo.db` database is **100% synthetic sample data** generated reproducibly by `db_setup.py` for demo and testing purposes.

---

## Architecture

```mermaid
flowchart LR
    U[User Question] --> S[Read Schema + Recent History]
    S --> G[LLM Generates 1 SELECT Query]
    G --> V{Read-Only Guard<br/>is_safe_select_sql}
    V -->|Blocked| B[Return Safety Message]
    V -->|Safe| E[Run in SQLite mode=ro]
    E -->|SQL Error & 1st Try| G
    E -->|DataFrame| A[LLM Explains Result Only]
    A --> UI[Answer + SQL Expander + Table + Bar Chart]
```

---

## Features

- **Bring Your Own Key (BYOK):** Paste a free Groq API key in the sidebar (session-only, never stored).
- **Flexible Data Sources:** Ships with a synthetic 3-table facilities operations DB (`sites`, `work_orders`, `monthly_metrics`) and supports uploading `.csv`, `.xlsx`, `.xls`, or `.db`/`.sqlite` files.
- **Two-Layer Read-Only SQL Safety:**
  1. `is_safe_select_sql()` strips comments/fences, blocks multiple statements, enforces `SELECT`/`WITH` only, and blocks write/admin keywords (`DROP`, `DELETE`, `UPDATE`, `INSERT`, `ALTER`, `PRAGMA`, etc.).
  2. SQLite is opened with read-only URI mode (`file:...?mode=ro`), so even the database engine itself refuses writes.
- **Single Self-Correction Retry:** If SQLite returns a syntax/column error, the error is sent back to the LLM once to fix the query automatically.
- **Conversation Memory:** Recent chat turns (including prior SQL) are passed into the SQL prompt so follow-ups like *"break that down by site"* work.
- **Transparent Answers:** Every response includes a **View Executed SQL** expander, the returned DataFrame, and an automatic bar chart for compact grouped results.
- **One-Click Monthly Operations Report (MBR Brief):** Runs fixed KPI SQL queries and month-over-month deltas (works even **without** an API key), optionally adds an AI-written Executive Summary & Watchlist, and exports a downloadable `.md` file.
- **QA Evaluation Script (`eval.py`):** Offline guardrail + report checks (no API key needed) and `--live` 10-question LLM accuracy benchmark.

---

## Project Structure

```text
ops_sql_agent/
├── app.py              # Streamlit UI (BYOK, file upload, chat, charts, report download)
├── agent.py            # Schema reader, SQL generation, read-only guard, retry, summary
├── db_setup.py         # Synthetic facilities DB generator + CSV/Excel/SQLite loader
├── report.py           # Fixed KPI queries + optional LLM commentary -> Markdown report
├── eval.py             # Offline safety/report tests + optional --live accuracy eval
├── data/
│   └── ops_demo.db     # Generated synthetic demo DB (6 sites, 144 work orders, 36 metrics)
├── requirements.txt
├── .env.example
└── LICENSE
```

---

## How It Works (2-Minute Walkthrough)

1. **`db_setup.py`** creates `ops_demo.db` using Python's built-in `sqlite3` and a fixed random seed (`Random(42)`), or converts any uploaded CSV/Excel file into SQLite using `pandas.DataFrame.to_sql()`.
2. **`agent.py`** avoids black-box agent magic:
   - Step 1: Reads table names, column names/types, and 2 sample rows (`get_schema_summary`).
   - Step 2: Sends schema + recent chat + question to Groq with `temperature=0` (`generate_sql`).
   - Step 3: Validates read-only rules (`is_safe_select_sql`) and runs in `mode=ro` (`run_readonly_query`). Retries once on error.
   - Step 4: Passes only the returned rows back to Groq to write a grounded plain-English summary (`summarize_answer`).
3. **`report.py`** computes deterministic KPI tables via fixed SQL queries (so numbers never come from LLM guesswork), and optionally appends LLM executive commentary.
4. **`eval.py`** tests 14 safe/unsafe SQL cases, engine-level `mode=ro` blocking, report generation, and (with `--live`) 10 natural-language questions scored against ground-truth SQL.

---

## Quick Start

```bash
git clone https://github.com/demondiablo2823-png/ops_sql_agent.git
cd ops_sql_agent

python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env        # optional — or paste your Groq key in the UI sidebar
python db_setup.py          # optional — app.py auto-creates ops_demo.db if missing
streamlit run app.py
```

### Run Evaluation Checks

```bash
# Offline safety, read-only DB, and report checks (no API key required)
python eval.py

# Live 10-question accuracy benchmark (requires GROQ_API_KEY)
python eval.py --live
```

### Deploy on Streamlit Cloud

1. Push this folder to a GitHub repo.
2. On [share.streamlit.io](https://share.streamlit.io), select the repo and set **Main file path** to `app.py`.
3. Optionally leave `GROQ_API_KEY` blank so visitors use their own key via the BYOK sidebar (or add it under Streamlit Cloud **Secrets**).

---

## License

MIT License — see [LICENSE](LICENSE).
