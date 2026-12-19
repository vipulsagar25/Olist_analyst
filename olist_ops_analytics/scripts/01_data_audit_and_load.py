"""Audit Olist CSVs and load normalized source tables into SQLite."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import os
import sqlite3
import sys
import uuid
from pathlib import Path
from typing import Any

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_FILES = {
    "olist_customers_dataset.csv": "olist_customers_dataset",
    "olist_geolocation_dataset.csv": "olist_geolocation_dataset",
    "olist_order_items_dataset.csv": "olist_order_items_dataset",
    "olist_order_payments_dataset.csv": "olist_order_payments_dataset",
    "olist_order_reviews_dataset.csv": "olist_order_reviews_dataset",
    "olist_orders_dataset.csv": "olist_orders_dataset",
    "olist_products_dataset.csv": "olist_products_dataset",
    "olist_sellers_dataset.csv": "olist_sellers_dataset",
    "product_category_name_translation.csv": "product_category_name_translation",
}
DATE_COLUMNS = {
    "order_purchase_timestamp",
    "order_approved_at",
    "order_delivered_carrier_date",
    "order_delivered_customer_date",
    "order_estimated_delivery_date",
    "shipping_limit_date",
    "review_creation_date",
    "review_answer_timestamp",
}
ZIP_COLUMNS = {
    "customer_zip_code_prefix",
    "seller_zip_code_prefix",
    "geolocation_zip_code_prefix",
}
INDEX_COLUMNS = {
    "olist_customers_dataset": ["customer_id", "customer_unique_id"],
    "olist_geolocation_dataset": ["geolocation_zip_code_prefix"],
    "olist_order_items_dataset": ["order_id", "seller_id", "product_id"],
    "olist_order_payments_dataset": ["order_id"],
    "olist_order_reviews_dataset": ["order_id"],
    "olist_orders_dataset": ["order_id", "customer_id", "order_status"],
    "olist_products_dataset": ["product_id", "product_category_name"],
    "olist_sellers_dataset": ["seller_id", "seller_zip_code_prefix"],
}
SINGLE_KEY_DUPLICATE_COLUMNS = (
    "order_id",
    "customer_id",
    "customer_unique_id",
    "seller_id",
    "product_id",
)
COMPOSITE_KEY_COLUMNS: dict[str, list[str]] = {
    "olist_order_items_dataset": ["order_id", "order_item_id"],
    "olist_order_payments_dataset": ["order_id", "payment_sequential"],
    "olist_order_reviews_dataset": ["review_id", "order_id"],
}
FOREIGN_KEY_CHECKS: list[tuple[str, str, str, str]] = [
    ("olist_orders_dataset", "customer_id", "olist_customers_dataset", "customer_id"),
    ("olist_order_items_dataset", "order_id", "olist_orders_dataset", "order_id"),
    ("olist_order_items_dataset", "seller_id", "olist_sellers_dataset", "seller_id"),
    ("olist_order_items_dataset", "product_id", "olist_products_dataset", "product_id"),
    ("olist_order_payments_dataset", "order_id", "olist_orders_dataset", "order_id"),
    ("olist_order_reviews_dataset", "order_id", "olist_orders_dataset", "order_id"),
]


def normalize_frame(frame: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, int]]:
    frame = frame.copy()
    invalid_dates: dict[str, int] = {}
    for column in sorted(DATE_COLUMNS.intersection(frame.columns)):
        parsed = pd.to_datetime(frame[column], errors="coerce")
        invalid_count = int(frame[column].notna().sum() - parsed.notna().sum())
        if invalid_count > 0:
            invalid_dates[column] = invalid_count
        frame[column] = parsed
    for column in sorted(ZIP_COLUMNS.intersection(frame.columns)):
        values = (
            frame[column]
            .astype("string")
            .str.strip()
            .str.replace(r"\.0$", "", regex=True)
        )
        valid_mask = values.notna() & (values != "")
        cleaned = pd.Series(pd.NA, index=frame.index, dtype="string")
        if valid_mask.any():
            cleaned.loc[valid_mask] = values.loc[valid_mask].str.zfill(5)
        frame[column] = cleaned
    return frame, invalid_dates


def audit_frame(
    table_name: str,
    frame: pd.DataFrame,
    invalid_dates: dict[str, int],
) -> dict[str, Any]:
    nulls = frame.isna().sum()
    null_counts = {name: int(count) for name, count in nulls.items() if count}
    nonzero_invalid_dates = {
        col: int(count) for col, count in invalid_dates.items() if count > 0
    }

    single_duplicates: dict[str, int] = {}
    for column in SINGLE_KEY_DUPLICATE_COLUMNS:
        if column in frame.columns:
            duplicates = int(frame[column].duplicated().sum())
            if duplicates:
                single_duplicates[column] = duplicates

    composite_duplicates: dict[str, int] = {}
    composite_keys = COMPOSITE_KEY_COLUMNS.get(table_name)
    if composite_keys and all(col in frame.columns for col in composite_keys):
        key_label = ", ".join(composite_keys)
        composite_duplicates[key_label] = int(frame.duplicated(subset=composite_keys).sum())

    informational_duplicates: dict[str, int] = {}
    if "review_id" in frame.columns:
        repeated_reviews = int(frame["review_id"].duplicated().sum())
        if repeated_reviews:
            informational_duplicates["review_id"] = repeated_reviews

    return {
        "rows": int(len(frame)),
        "columns": int(len(frame.columns)),
        "null_counts": null_counts,
        "invalid_dates": nonzero_invalid_dates,
        "single_column_duplicates": single_duplicates,
        "composite_duplicates": composite_duplicates,
        "informational_duplicates": informational_duplicates,
    }


def print_table_audit(table_name: str, audit: dict[str, Any]) -> None:
    print(f"\n[{table_name}] rows={audit['rows']:,} columns={audit['columns']}")
    print("  null columns:", audit["null_counts"])
    if audit["invalid_dates"]:
        print("  invalid date values coerced to NULL:", audit["invalid_dates"])
    for column, duplicates in audit["single_column_duplicates"].items():
        print(f"  duplicate {column} values: {duplicates:,}")
    for key_label, duplicates in audit["composite_duplicates"].items():
        if duplicates:
            print(f"  duplicate composite key ({key_label}): {duplicates:,}")
    for column, repeats in audit["informational_duplicates"].items():
        print(f"  info: repeated {column} values (reused across orders): {repeats:,}")


def _process_csv_worker(table_name: str, csv_path: str) -> tuple[str, pd.DataFrame, dict[str, Any]]:
    frame = pd.read_csv(csv_path, low_memory=False)
    frame, invalid_dates = normalize_frame(frame)
    audit = audit_frame(table_name, frame, invalid_dates)
    return table_name, frame, audit


def check_foreign_keys(connection: sqlite3.Connection) -> dict[str, int]:
    orphan_counts: dict[str, int] = {}
    print("\n[foreign_key_orphan_checks]")
    for child_table, child_col, parent_table, parent_col in FOREIGN_KEY_CHECKS:
        query = (
            f'SELECT COUNT(*) FROM "{child_table}" AS child '
            f'LEFT JOIN "{parent_table}" AS parent '
            f'ON child."{child_col}" = parent."{parent_col}" '
            f'WHERE child."{child_col}" IS NOT NULL AND parent."{parent_col}" IS NULL'
        )
        orphan_count = int(connection.execute(query).fetchone()[0])
        label = f"{child_table}.{child_col} -> {parent_table}.{parent_col}"
        orphan_counts[label] = orphan_count
        print(f"  {label}: {orphan_count:,}")
    return orphan_counts


def load_sources(
    raw_dir: Path,
    database_path: Path,
    report_path: Path | None = None,
    workers: int | None = None,
) -> None:
    raw_dir = raw_dir.resolve()
    database_path = database_path.resolve()
    available = {path.name.lower(): path for path in raw_dir.glob("*.csv")}
    missing = [filename for filename in EXPECTED_FILES if filename.lower() not in available]
    if missing:
        raise FileNotFoundError(
            f"Missing required Olist CSVs in {raw_dir}: {', '.join(missing)}\n"
            "Place the original CSVs in raw_data/; no database was written."
        )

    cpu_count = os.cpu_count() or 1
    max_workers = max(1, min(workers if workers is not None else cpu_count, len(EXPECTED_FILES)))
    # Process larger files first so parallel workers stay well balanced.
    jobs = sorted(
        ((table_name, available[filename.lower()]) for filename, table_name in EXPECTED_FILES.items()),
        key=lambda item: item[1].stat().st_size,
        reverse=True,
    )
    print(f"Processing {len(jobs)} CSV files with {max_workers} worker(s)...")

    database_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = database_path.with_name(f"{database_path.stem}.{uuid.uuid4().hex}.tmp.db")
    table_audits: dict[str, dict[str, Any]] = {}
    orphan_counts: dict[str, int] = {}

    connection = sqlite3.connect(temporary_path)
    try:
        if max_workers == 1:
            for table_name, csv_path in jobs:
                _, frame, audit = _process_csv_worker(table_name, str(csv_path))
                table_audits[table_name] = audit
                print_table_audit(table_name, audit)
                frame.to_sql(table_name, connection, if_exists="replace", index=False, chunksize=25_000)
                for column in INDEX_COLUMNS.get(table_name, []):
                    connection.execute(
                        f'CREATE INDEX "idx_{table_name}_{column}" ON "{table_name}" ("{column}")'
                    )
                del frame
        else:
            with ProcessPoolExecutor(max_workers=max_workers) as executor:
                futures = {
                    executor.submit(_process_csv_worker, table_name, str(csv_path)): table_name
                    for table_name, csv_path in jobs
                }
                for future in as_completed(futures):
                    table_name, frame, audit = future.result()
                    table_audits[table_name] = audit
                    print_table_audit(table_name, audit)
                    frame.to_sql(table_name, connection, if_exists="replace", index=False, chunksize=25_000)
                    for column in INDEX_COLUMNS.get(table_name, []):
                        connection.execute(
                            f'CREATE INDEX "idx_{table_name}_{column}" ON "{table_name}" ("{column}")'
                        )
                    del frame

        orphan_counts = check_foreign_keys(connection)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

    try:
        os.replace(temporary_path, database_path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()

    if report_path is not None:
        resolved_report = report_path.resolve()
        resolved_report.parent.mkdir(parents=True, exist_ok=True)
        ordered_tables = {
            table_name: table_audits[table_name]
            for table_name in sorted(table_audits)
        }
        report_payload = {
            "raw_dir": str(raw_dir),
            "database": str(database_path),
            "workers": max_workers,
            "tables": ordered_tables,
            "orphan_checks": orphan_counts,
            "totals": {
                "tables": len(ordered_tables),
                "rows": sum(item["rows"] for item in ordered_tables.values()),
                "orphans": sum(orphan_counts.values()),
            },
        }
        resolved_report.write_text(json.dumps(report_payload, indent=2), encoding="utf-8")
        print(f"Audit report written: {resolved_report}")

    print(f"\nSQLite database created: {database_path}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=PROJECT_ROOT / "raw_data")
    parser.add_argument("--db", type=Path, default=PROJECT_ROOT / "staging" / "olist.db")
    parser.add_argument("--report", type=Path, default=PROJECT_ROOT / "staging" / "audit_report.json")
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Number of worker processes for CSV read/normalize/audit (default: CPU count, capped at file count).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        load_sources(args.raw_dir, args.db, report_path=args.report, workers=args.workers)
    except (OSError, ValueError, pd.errors.ParserError, sqlite3.Error) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())