"""
db_setup.py
Builds the default synthetic facilities operations SQLite database
and converts uploaded CSV / Excel / SQLite files into a usable DB.
"""

from __future__ import annotations

import random
import re
import sqlite3
from pathlib import Path

import pandas as pd

DEFAULT_DB_PATH = Path(__file__).parent / "data" / "ops_demo.db"

SITES = [
    ("S1", "Marina Office", "Singapore", "Singapore", 45000, 320, 145000),
    ("S2", "Shibuya Hub", "Tokyo", "Japan", 38000, 260, 132000),
    ("S3", "BKC Tower", "Mumbai", "India", 52000, 410, 88000),
    ("S4", "Whitefield Campus", "Bengaluru", "India", 60000, 480, 72000),
    ("S5", "Barangaroo Level 8", "Sydney", "Australia", 34000, 210, 118000),
    ("S6", "BGC Annex", "Manila", "Philippines", 29000, 240, 54000),
]

MONTHS = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
CATEGORIES = ["HVAC", "Electrical", "Plumbing", "Cleaning", "Security"]
PRIORITIES = ["High", "Medium", "Low"]


def build_demo_db(db_path: Path = DEFAULT_DB_PATH) -> Path:
    """Create a reproducible synthetic facilities operations SQLite DB."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    rng = random.Random(42)
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE sites (
            site_id TEXT PRIMARY KEY,
            site_name TEXT NOT NULL,
            city TEXT NOT NULL,
            country TEXT NOT NULL,
            area_sqft INTEGER NOT NULL,
            headcount INTEGER NOT NULL,
            lease_cost_usd_monthly REAL NOT NULL
        );

        CREATE TABLE work_orders (
            ticket_id TEXT PRIMARY KEY,
            site_id TEXT NOT NULL,
            month TEXT NOT NULL,
            category TEXT NOT NULL,
            priority TEXT NOT NULL,
            status TEXT NOT NULL,
            resolution_hours REAL,
            sla_met INTEGER,
            cost_usd REAL NOT NULL,
            FOREIGN KEY (site_id) REFERENCES sites (site_id)
        );

        CREATE TABLE monthly_metrics (
            month TEXT NOT NULL,
            site_id TEXT NOT NULL,
            energy_kwh INTEGER NOT NULL,
            energy_cost_usd REAL NOT NULL,
            maintenance_cost_usd REAL NOT NULL,
            occupancy_pct REAL NOT NULL,
            open_tickets INTEGER NOT NULL,
            sla_compliance_pct REAL NOT NULL,
            PRIMARY KEY (month, site_id),
            FOREIGN KEY (site_id) REFERENCES sites (site_id)
        );
        """
    )

    cur.executemany("INSERT INTO sites VALUES (?,?,?,?,?,?,?)", SITES)

    work_orders = []
    ticket_num = 1
    monthly_totals: dict[tuple[str, str], dict[str, float]] = {}

    for site_id, _, _, _, area_sqft, _, _ in SITES:
        for month in MONTHS:
            key = (month, site_id)
            monthly_totals[key] = {
                "maint_cost": 0.0,
                "open_tickets": 0,
                "closed_tickets": 0,
                "sla_hits": 0,
            }
            # 4 tickets per site per month -> 144 total rows
            for _ in range(4):
                category = rng.choice(CATEGORIES)
                priority = rng.choices(PRIORITIES, weights=[0.25, 0.5, 0.25])[0]
                is_open = month == "2026-12" and rng.random() < 0.35

                # Slight realistic pattern: Tokyo & Mumbai spend more on HVAC
                base_cost = {
                    "HVAC": 950,
                    "Electrical": 720,
                    "Plumbing": 480,
                    "Cleaning": 320,
                    "Security": 410,
                }[category]
                if site_id in ("S2", "S3") and category == "HVAC":
                    base_cost *= 1.45
                cost_usd = round(base_cost * rng.uniform(0.75, 1.35), 2)

                if is_open:
                    status = rng.choice(["Open", "In Progress"])
                    resolution_hours = None
                    sla_met = None
                    monthly_totals[key]["open_tickets"] += 1
                else:
                    status = "Closed"
                    target = {"High": 8, "Medium": 24, "Low": 48}[priority]
                    # Manila slightly slower on High priority to create an actionable insight
                    slow_factor = 1.25 if (site_id == "S6" and priority == "High") else 1.0
                    resolution_hours = round(rng.uniform(0.4, 1.35) * target * slow_factor, 1)
                    sla_met = 1 if resolution_hours <= target else 0
                    monthly_totals[key]["closed_tickets"] += 1
                    monthly_totals[key]["sla_hits"] += sla_met

                monthly_totals[key]["maint_cost"] += cost_usd
                work_orders.append(
                    (
                        f"WO-{ticket_num:04d}",
                        site_id,
                        month,
                        category,
                        priority,
                        status,
                        resolution_hours,
                        sla_met,
                        cost_usd,
                    )
                )
                ticket_num += 1

    cur.executemany("INSERT INTO work_orders VALUES (?,?,?,?,?,?,?,?,?)", work_orders)

    metrics_rows = []
    for site_id, _, _, _, area_sqft, _, _ in SITES:
        for month_idx, month in enumerate(MONTHS):
            stats = monthly_totals[(month, site_id)]
            # Mild seasonal energy curve + small site variance
            season = 1.12 if month in ("2026-07", "2026-08") else 0.98 + (month_idx * 0.01)
            energy_kwh = int(area_sqft * rng.uniform(1.1, 1.3) * season)
            energy_cost_usd = round(energy_kwh * rng.uniform(0.14, 0.19), 2)
            occupancy_pct = round(rng.uniform(62.0, 88.0), 1)
            closed = stats["closed_tickets"]
            sla_pct = round((stats["sla_hits"] / closed) * 100, 1) if closed else 100.0

            metrics_rows.append(
                (
                    month,
                    site_id,
                    energy_kwh,
                    energy_cost_usd,
                    round(stats["maint_cost"], 2),
                    occupancy_pct,
                    int(stats["open_tickets"]),
                    sla_pct,
                )
            )

    cur.executemany("INSERT INTO monthly_metrics VALUES (?,?,?,?,?,?,?,?)", metrics_rows)
    conn.commit()
    conn.close()
    return db_path


def clean_table_name(name: str) -> str:
    """Convert any filename or sheet name into a safe SQLite table name."""
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", name.strip().lower()).strip("_")
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"tbl_{cleaned}"
    return cleaned


def load_tabular_file_to_sqlite(file_bytes: bytes, filename: str, target_db_path: Path) -> list[str]:
    """Load an uploaded CSV, Excel (.xlsx/.xls), or SQLite (.db/.sqlite) file into target_db_path."""
    import io

    target_db_path = Path(target_db_path)
    target_db_path.parent.mkdir(parents=True, exist_ok=True)
    suffix = Path(filename).suffix.lower()

    if suffix in (".db", ".sqlite", ".sqlite3"):
        target_db_path.write_bytes(file_bytes)
        with sqlite3.connect(target_db_path) as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        return [r[0] for r in rows]

    conn = sqlite3.connect(target_db_path)
    loaded_tables: list[str] = []
    try:
        if suffix == ".csv":
            df = pd.read_csv(io.BytesIO(file_bytes))
            table_name = clean_table_name(Path(filename).stem)
            df.columns = [clean_table_name(str(c)) for c in df.columns]
            df.to_sql(table_name, conn, if_exists="replace", index=False)
            loaded_tables.append(table_name)
        elif suffix in (".xlsx", ".xls"):
            sheets = pd.read_excel(io.BytesIO(file_bytes), sheet_name=None)
            for sheet_name, df in sheets.items():
                table_name = clean_table_name(sheet_name)
                df.columns = [clean_table_name(str(c)) for c in df.columns]
                df.to_sql(table_name, conn, if_exists="replace", index=False)
                loaded_tables.append(table_name)
        else:
            raise ValueError(f"Unsupported file type: {suffix}. Upload CSV, Excel, or SQLite.")
    finally:
        conn.close()

    return loaded_tables


def ensure_demo_db() -> Path:
    """Return path to ops_demo.db, creating it if missing."""
    if not DEFAULT_DB_PATH.exists():
        build_demo_db(DEFAULT_DB_PATH)
    return DEFAULT_DB_PATH


if __name__ == "__main__":
    path = build_demo_db()
    with sqlite3.connect(path) as conn:
        for (tbl,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            count = conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
            print(f"{tbl}: {count} rows")
    print(f"\nCreated {path}")
