"""
agent.py
Simple, beginner-friendly plain-English SQL chat agent:
  1. Read database schema (table names, columns, sample rows)
  2. Ask Groq LLM to write ONE read-only SQLite SELECT query
  3. Validate the SQL is read-only (plus open SQLite in mode=ro)
  4. Run the query (with 1 automatic retry if SQLite raises an error)
  5. Ask Groq LLM to explain the result concisely in plain English
"""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd
from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq

load_dotenv()

DEFAULT_MODEL = "llama-3.3-70b-versatile"
MAX_DISPLAY_ROWS = 200
MAX_SUMMARY_ROWS = 30

FORBIDDEN_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX)\b",
    re.IGNORECASE,
)

SQL_SYSTEM_PROMPT = """You are a careful SQLite data analyst.
Write ONE valid read-only SQLite SELECT query to answer the user's question.

Rules:
- Use ONLY tables and columns from the provided schema.
- Output ONLY the SQL query (no explanation, no markdown commentary).
- Never use INSERT, UPDATE, DELETE, DROP, ALTER, CREATE, or PRAGMA.
- Use LIMIT 100 when listing raw rows (not needed for aggregates/GROUP BY).
- Use the recent conversation history to resolve follow-up questions like "break that down by site" or "what about last month?".
"""

ANSWER_SYSTEM_PROMPT = """You are a concise business operations analyst.
Answer the user's question using ONLY the SQL query result provided below.

Rules:
- Do not make up numbers or facts outside the table.
- Highlight the key takeaway first in 1-3 short sentences or tight bullet points.
- If the result is empty, say no matching records were found.
"""


def get_llm(api_key: str | None = None, model: str = DEFAULT_MODEL) -> ChatGroq:
    """Create a deterministic Groq LLM client (temperature=0 for exact SQL)."""
    key = (api_key or os.getenv("GROQ_API_KEY", "")).strip()
    if not key:
        raise ValueError("Missing GROQ_API_KEY. Paste your key in the sidebar or set it in .env.")
    return ChatGroq(model=model, api_key=key, temperature=0)


def open_readonly_connection(db_path: str | Path) -> sqlite3.Connection:
    """Open SQLite in strict read-only URI mode as defense-in-depth."""
    abs_path = Path(db_path).resolve()
    return sqlite3.connect(f"file:{abs_path}?mode=ro", uri=True)


def get_schema_summary(db_path: str | Path) -> str:
    """Return tables, column types, and 2 sample rows per table for prompting."""
    parts: list[str] = []
    with open_readonly_connection(db_path) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        for table in tables:
            cols = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
            col_desc = ", ".join(f"{c[1]} ({c[2]})" for c in cols)
            sample_df = pd.read_sql_query(f'SELECT * FROM "{table}" LIMIT 2', conn)
            parts.append(
                f"Table: {table}\n"
                f"Columns: {col_desc}\n"
                f"Sample rows:\n{sample_df.to_string(index=False)}"
            )
    return "\n\n".join(parts)


def get_table_overview(db_path: str | Path) -> list[dict[str, Any]]:
    """Return basic table names and row counts for the Streamlit sidebar."""
    info: list[dict[str, Any]] = []
    with open_readonly_connection(db_path) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        for table in tables:
            count = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            cols = [c[1] for c in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
            info.append({"table": table, "rows": count, "columns": cols})
    return info


def extract_sql(raw_text: str) -> str:
    """Strip markdown code fences if the LLM wraps the SQL query in ```sql ... ```."""
    text = raw_text.strip()
    fence_match = re.search(r"```(?:sql)?\s*(.*?)```", text, re.IGNORECASE | re.DOTALL)
    if fence_match:
        text = fence_match.group(1).strip()
    return text.rstrip(";").strip()


def _strip_sql_comments(sql: str) -> str:
    """Remove -- line comments and /* ... */ block comments before validation."""
    no_block = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", " ", no_block)


def is_safe_select_sql(sql: str) -> tuple[bool, str]:
    """Check that a SQL string is a single read-only SELECT or WITH query."""
    cleaned = extract_sql(sql)
    uncommented = _strip_sql_comments(cleaned).strip()

    if not uncommented:
        return False, "Empty SQL query."
    if ";" in uncommented:
        return False, "Multiple SQL statements are not allowed."
    if not re.match(r"^(SELECT|WITH)\b", uncommented, re.IGNORECASE):
        return False, "Only read-only SELECT or WITH queries are allowed."
    bad_match = FORBIDDEN_KEYWORDS.search(uncommented)
    if bad_match:
        return False, f"Blocked forbidden keyword: {bad_match.group(1).upper()}."
    return True, "OK"


def run_readonly_query(db_path: str | Path, sql: str) -> pd.DataFrame:
    """Validate SQL and run it against SQLite in read-only mode."""
    cleaned_sql = extract_sql(sql)
    ok, reason = is_safe_select_sql(cleaned_sql)
    if not ok:
        raise ValueError(f"Unsafe SQL blocked: {reason}")
    with open_readonly_connection(db_path) as conn:
        df = pd.read_sql_query(cleaned_sql, conn)
    return df.head(MAX_DISPLAY_ROWS)


def format_history(chat_history: list[dict[str, Any]] | None, max_turns: int = 4) -> str:
    """Format the last few conversation turns so follow-up questions make sense."""
    if not chat_history:
        return "None"
    recent = chat_history[-(max_turns * 2) :]
    lines = []
    for msg in recent:
        role = "User" if msg["role"] == "user" else "Assistant"
        content = str(msg["content"])[:250]
        if msg.get("sql"):
            content += f" [SQL: {msg['sql']}]"
        lines.append(f"{role}: {content}")
    return "\n".join(lines)


def generate_sql(
    question: str,
    schema: str,
    llm: ChatGroq,
    chat_history: list[dict[str, Any]] | None = None,
    previous_error: str | None = None,
    previous_sql: str | None = None,
) -> str:
    """Ask the LLM to generate one SQLite SELECT query (or fix a failed one)."""
    prompt = (
        f"Database schema:\n{schema}\n\n"
        f"Recent conversation:\n{format_history(chat_history)}\n\n"
        f"User question: {question}"
    )
    if previous_error and previous_sql:
        prompt += (
            f"\n\nYour previous SQL failed:\n{previous_sql}\n"
            f"SQLite error: {previous_error}\n"
            "Fix the query and return ONLY the corrected SELECT query."
        )
    response = llm.invoke([SystemMessage(content=SQL_SYSTEM_PROMPT), HumanMessage(content=prompt)])
    return extract_sql(str(response.content))


def summarize_answer(question: str, sql: str, df: pd.DataFrame, llm: ChatGroq) -> str:
    """Explain query results concisely using only the returned rows."""
    preview = df.head(MAX_SUMMARY_ROWS).to_string(index=False) if not df.empty else "(0 rows)"
    prompt = (
        f"User question: {question}\n\n"
        f"SQL executed:\n{sql}\n\n"
        f"Returned rows ({len(df)} total, showing up to {MAX_SUMMARY_ROWS}):\n{preview}"
    )
    response = llm.invoke([SystemMessage(content=ANSWER_SYSTEM_PROMPT), HumanMessage(content=prompt)])
    return str(response.content).strip()


def ask(
    question: str,
    db_path: str | Path,
    api_key: str | None = None,
    chat_history: list[dict[str, Any]] | None = None,
    model: str = DEFAULT_MODEL,
) -> dict[str, Any]:
    """
    End-to-end question answering pipeline:
      schema -> SQL generation -> safety check -> read-only execution (1 retry) -> plain-English answer.
    """
    llm = get_llm(api_key=api_key, model=model)
    schema = get_schema_summary(db_path)

    sql = generate_sql(question, schema, llm, chat_history=chat_history)
    last_error = None

    for attempt in range(2):
        ok, reason = is_safe_select_sql(sql)
        if not ok:
            return {
                "answer": f"I blocked that query for safety: {reason}",
                "sql": sql,
                "df": pd.DataFrame(),
                "error": reason,
                "retried": attempt > 0,
            }
        try:
            df = run_readonly_query(db_path, sql)
            answer = summarize_answer(question, sql, df, llm)
            return {
                "answer": answer,
                "sql": sql,
                "df": df,
                "error": None,
                "retried": attempt > 0,
            }
        except Exception as exc:
            last_error = str(exc)
            if attempt == 0:
                sql = generate_sql(
                    question,
                    schema,
                    llm,
                    chat_history=chat_history,
                    previous_error=last_error,
                    previous_sql=sql,
                )

    return {
        "answer": f"Sorry, I couldn't run a valid query for that question. Last error: {last_error}",
        "sql": sql,
        "df": pd.DataFrame(),
        "error": last_error,
        "retried": True,
    }
