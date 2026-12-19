"""Build Power BI star-schema CSVs, SQL views, and pre-aggregated EDA marts from olist.db."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def build_geolocation_lookup(conn: sqlite3.Connection) -> pd.DataFrame:
    """Aggregate geolocation to one row per 5-digit ZIP prefix using median coordinates."""
    query = """
        SELECT
            geolocation_zip_code_prefix AS zip_prefix,
            geolocation_lat,
            geolocation_lng
        FROM olist_geolocation_dataset
        WHERE geolocation_zip_code_prefix IS NOT NULL
    """
    geo = pd.read_sql_query(query, conn)
    # Clip obvious extreme outlier coordinates outside Brazil bounding box
    geo = geo[
        geo["geolocation_lat"].between(-35.0, 6.0)
        & geo["geolocation_lng"].between(-75.0, -32.0)
    ]
    lookup = (
        geo.groupby("zip_prefix", as_index=False)
        .agg(lat=("geolocation_lat", "median"), lng=("geolocation_lng", "median"))
    )
    return lookup


def build_dim_date(min_date: pd.Timestamp, max_date: pd.Timestamp) -> pd.DataFrame:
    dates = pd.date_range(min_date.normalize(), max_date.normalize(), freq="D")
    dim = pd.DataFrame({"date": dates})
    dim["date_key"] = dim["date"].dt.strftime("%Y-%m-%d")
    dim["year"] = dim["date"].dt.year
    dim["quarter"] = "Q" + dim["date"].dt.quarter.astype(str)
    dim["year_quarter"] = dim["year"].astype(str) + "-" + dim["quarter"]
    dim["month"] = dim["date"].dt.month
    dim["month_name"] = dim["date"].dt.strftime("%b")
    dim["year_month"] = dim["date"].dt.strftime("%Y-%m")
    dim["week_of_year"] = dim["date"].dt.isocalendar().week.astype(int)
    dim["day_of_week"] = dim["date"].dt.dayofweek + 1  # Mon=1 .. Sun=7
    dim["day_name"] = dim["date"].dt.strftime("%a")
    dim["is_weekend"] = (dim["day_of_week"] >= 6).astype(int)
    return dim.drop(columns=["date"])


def build_powerbi_marts(db_path: Path, out_dir: Path, exports_dir: Path, report_path: Path | None) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    exports_dir.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path)
    try:
        print("Building geolocation lookup...")
        geo_lookup = build_geolocation_lookup(conn)

        print("Loading base tables...")
        customers = pd.read_sql_query("SELECT * FROM olist_customers_dataset", conn)
        sellers = pd.read_sql_query("SELECT * FROM olist_sellers_dataset", conn)
        products = pd.read_sql_query("SELECT * FROM olist_products_dataset", conn)
        translations = pd.read_sql_query("SELECT * FROM product_category_name_translation", conn)
        orders = pd.read_sql_query("SELECT * FROM olist_orders_dataset", conn)
        items = pd.read_sql_query("SELECT * FROM olist_order_items_dataset", conn)
        payments = pd.read_sql_query("SELECT * FROM olist_order_payments_dataset", conn)
        reviews = pd.read_sql_query("SELECT * FROM olist_order_reviews_dataset", conn)
    finally:
        conn.close()

    # --- Dimensions ---
    dim_customers = customers.merge(
        geo_lookup.rename(columns={"zip_prefix": "customer_zip_code_prefix", "lat": "customer_lat", "lng": "customer_lng"}),
        on="customer_zip_code_prefix",
        how="left",
    )

    dim_sellers = sellers.merge(
        geo_lookup.rename(columns={"zip_prefix": "seller_zip_code_prefix", "lat": "seller_lat", "lng": "seller_lng"}),
        on="seller_zip_code_prefix",
        how="left",
    )

    dim_products = products.merge(translations, on="product_category_name", how="left")
    dim_products["product_category_english"] = (
        dim_products["product_category_name_english"]
        .fillna(dim_products["product_category_name"])
        .fillna("unknown")
    )
    dim_products = dim_products.drop(columns=["product_category_name_english"])
    dim_products["product_volume_cm3"] = (
        dim_products["product_length_cm"]
        * dim_products["product_height_cm"]
        * dim_products["product_width_cm"]
    )
    dim_products["category_display"] = (
        dim_products["product_category_english"].str.replace("_", " ").str.title()
    )

    # Parse timestamps on orders & items
    date_cols_orders = [
        "order_purchase_timestamp",
        "order_approved_at",
        "order_delivered_carrier_date",
        "order_delivered_customer_date",
        "order_estimated_delivery_date",
    ]
    for col in date_cols_orders:
        orders[col] = pd.to_datetime(orders[col], errors="coerce")

    items["shipping_limit_date"] = pd.to_datetime(items["shipping_limit_date"], errors="coerce")
    reviews["review_creation_date"] = pd.to_datetime(reviews["review_creation_date"], errors="coerce")
    reviews["review_answer_timestamp"] = pd.to_datetime(reviews["review_answer_timestamp"], errors="coerce")

    # --- Order-level aggregations (grain-safe!) ---
    order_items_agg = (
        items.groupby("order_id", as_index=False)
        .agg(
            item_count=("order_item_id", "count"),
            distinct_sellers=("seller_id", "nunique"),
            distinct_products=("product_id", "nunique"),
            order_items_price=("price", "sum"),
            order_freight_value=("freight_value", "sum"),
        )
    )
    order_items_agg["order_gmv"] = (
        order_items_agg["order_items_price"] + order_items_agg["order_freight_value"]
    )

    primary_payment = (
        payments.sort_values(["order_id", "payment_value", "payment_sequential"], ascending=[True, False, True])
        .drop_duplicates(subset=["order_id"], keep="first")[["order_id", "payment_type"]]
        .rename(columns={"payment_type": "primary_payment_type"})
    )
    order_payments_agg = (
        payments.groupby("order_id", as_index=False)
        .agg(
            payment_total=("payment_value", "sum"),
            payment_count=("payment_sequential", "count"),
            max_installments=("payment_installments", "max"),
        )
        .merge(primary_payment, on="order_id", how="left")
    )

    # Deduplicate reviews to order grain (mean score + latest answer text flag)
    reviews["has_comment"] = reviews["review_comment_message"].notna() & (
        reviews["review_comment_message"].astype(str).str.strip() != ""
    )
    order_reviews_agg = (
        reviews.sort_values(["order_id", "review_creation_date", "review_answer_timestamp"])
        .groupby("order_id", as_index=False)
        .agg(
            review_score=("review_score", "mean"),
            review_score_latest=("review_score", "last"),
            review_count=("review_id", "count"),
            has_review_comment=("has_comment", "max"),
            review_response_hours=(
                "review_answer_timestamp",
                lambda s: np.nan,
            ),
        )
    )
    reviews["response_hours"] = (
        reviews["review_answer_timestamp"] - reviews["review_creation_date"]
    ).dt.total_seconds() / 3600.0
    resp_hours = reviews.groupby("order_id", as_index=False)["response_hours"].mean()
    order_reviews_agg = order_reviews_agg.drop(columns=["review_response_hours"]).merge(
        resp_hours, on="order_id", how="left"
    )
    order_reviews_agg["review_score"] = order_reviews_agg["review_score"].round(2)
    order_reviews_agg["has_review_comment"] = order_reviews_agg["has_review_comment"].astype(int)

    # --- fact_orders ---
    fact_orders = (
        orders.merge(order_items_agg, on="order_id", how="left")
        .merge(order_payments_agg, on="order_id", how="left")
        .merge(order_reviews_agg, on="order_id", how="left")
        .merge(customers[["customer_id", "customer_unique_id", "customer_state", "customer_city"]], on="customer_id", how="left")
    )
    fact_orders["purchase_date"] = fact_orders["order_purchase_timestamp"].dt.strftime("%Y-%m-%d")
    fact_orders["purchase_year_month"] = fact_orders["order_purchase_timestamp"].dt.strftime("%Y-%m")
    fact_orders["approval_hours"] = (
        (fact_orders["order_approved_at"] - fact_orders["order_purchase_timestamp"]).dt.total_seconds() / 3600.0
    ).round(2)
    fact_orders["carrier_handoff_days"] = (
        (fact_orders["order_delivered_carrier_date"] - fact_orders["order_approved_at"]).dt.total_seconds() / 86400.0
    ).round(2)
    fact_orders["actual_delivery_days"] = (
        (fact_orders["order_delivered_customer_date"] - fact_orders["order_purchase_timestamp"]).dt.total_seconds() / 86400.0
    ).round(2)
    fact_orders["estimated_delivery_days"] = (
        (fact_orders["order_estimated_delivery_date"] - fact_orders["order_purchase_timestamp"]).dt.total_seconds() / 86400.0
    ).round(2)
    fact_orders["delivery_delay_days"] = (
        (fact_orders["order_delivered_customer_date"].dt.normalize() - fact_orders["order_estimated_delivery_date"].dt.normalize()).dt.days
    )
    fact_orders["is_delivered"] = (fact_orders["order_status"] == "delivered").astype(int)
    fact_orders["is_canceled"] = (fact_orders["order_status"] == "canceled").astype(int)
    fact_orders["is_late"] = (
        (fact_orders["order_delivered_customer_date"].notna())
        & (fact_orders["delivery_delay_days"] > 0)
    ).astype(int)

    conditions = [
        fact_orders["order_delivered_customer_date"].isna(),
        fact_orders["delivery_delay_days"] < 0,
        fact_orders["delivery_delay_days"] == 0,
        fact_orders["delivery_delay_days"].between(1, 3),
        fact_orders["delivery_delay_days"].between(4, 7),
        fact_orders["delivery_delay_days"] >= 8,
    ]
    choices = ["Not Delivered", "Early", "On Time", "1-3 Days Late", "4-7 Days Late", "8+ Days Late"]
    fact_orders["delivery_bucket"] = np.select(conditions, choices, default="Not Delivered")
    fact_orders["freight_ratio"] = np.where(
        fact_orders["order_items_price"] > 0,
        (fact_orders["order_freight_value"] / fact_orders["order_items_price"]).round(4),
        np.nan,
    )

    # Mark repeat buyers (based on customer_unique_id having >1 order)
    cust_order_counts = fact_orders.groupby("customer_unique_id")["order_id"].transform("count")
    fact_orders["is_repeat_customer"] = (cust_order_counts > 1).astype(int)

    # --- fact_order_items ---
    fact_order_items = (
        items.merge(
            fact_orders[
                [
                    "order_id",
                    "customer_id",
                    "customer_state",
                    "order_status",
                    "purchase_date",
                    "purchase_year_month",
                    "order_delivered_carrier_date",
                    "delivery_delay_days",
                    "actual_delivery_days",
                    "is_delivered",
                    "is_late",
                    "review_score",
                ]
            ],
            on="order_id",
            how="left",
        )
        .merge(sellers[["seller_id", "seller_state"]], on="seller_id", how="left")
        .merge(dim_products[["product_id", "product_category_english", "category_display"]], on="product_id", how="left")
    )
    fact_order_items["line_total"] = (fact_order_items["price"] + fact_order_items["freight_value"]).round(2)
    fact_order_items["freight_ratio"] = np.where(
        fact_order_items["price"] > 0,
        (fact_order_items["freight_value"] / fact_order_items["price"]).round(4),
        np.nan,
    )
    fact_order_items["is_cross_state"] = (
        fact_order_items["customer_state"] != fact_order_items["seller_state"]
    ).astype(int)
    fact_order_items["is_seller_late_handoff"] = (
        fact_order_items["order_delivered_carrier_date"].notna()
        & (fact_order_items["order_delivered_carrier_date"] > fact_order_items["shipping_limit_date"])
    ).astype(int)

    # --- fact_payments ---
    fact_payments = payments.merge(
        fact_orders[["order_id", "purchase_date", "purchase_year_month", "order_status"]],
        on="order_id",
        how="left",
    )

    # --- dim_date ---
    min_dt = orders["order_purchase_timestamp"].min()
    max_dt = max(
        orders["order_purchase_timestamp"].max(),
        orders["order_delivered_customer_date"].max(),
        orders["order_estimated_delivery_date"].max(),
    )
    dim_date = build_dim_date(min_dt, max_dt)

    # --- Export Star Schema CSVs for Power BI ---
    star_tables = {
        "dim_date": dim_date,
        "dim_customers": dim_customers,
        "dim_sellers": dim_sellers,
        "dim_products": dim_products,
        "fact_orders": fact_orders,
        "fact_order_items": fact_order_items,
        "fact_payments": fact_payments,
    }
    print(f"Writing Power BI star-schema CSVs to {out_dir}...")
    for name, df in star_tables.items():
        path = out_dir / f"{name}.csv"
        df.to_csv(path, index=False, encoding="utf-8")
        print(f"  {name}.csv -> {len(df):,} rows x {df.shape[1]} cols")

    # --- Aggregated Analytical Marts ---
    delivered = fact_orders[fact_orders["order_delivered_customer_date"].notna()].copy()

    agg_monthly_ops = (
        fact_orders.groupby("purchase_year_month", as_index=False)
        .agg(
            orders=("order_id", "nunique"),
            delivered_orders=("is_delivered", "sum"),
            canceled_orders=("is_canceled", "sum"),
            gmv=("order_gmv", "sum"),
            item_revenue=("order_items_price", "sum"),
            freight_revenue=("order_freight_value", "sum"),
            avg_order_value=("order_gmv", "mean"),
            avg_review_score=("review_score", "mean"),
            late_orders=("is_late", "sum"),
            avg_delivery_days=("actual_delivery_days", "mean"),
            repeat_customer_orders=("is_repeat_customer", "sum"),
        )
    )
    agg_monthly_ops["late_rate_pct"] = np.where(
        agg_monthly_ops["delivered_orders"] > 0,
        (agg_monthly_ops["late_orders"] / agg_monthly_ops["delivered_orders"] * 100).round(2),
        0.0,
    )
    agg_monthly_ops["cancel_rate_pct"] = (
        agg_monthly_ops["canceled_orders"] / agg_monthly_ops["orders"] * 100
    ).round(2)
    agg_monthly_ops = agg_monthly_ops.round(2).sort_values("purchase_year_month")

    agg_order_status = (
        fact_orders.groupby("order_status", as_index=False)
        .agg(
            orders=("order_id", "nunique"),
            gmv=("order_gmv", "sum"),
            avg_review_score=("review_score", "mean"),
        )
        .sort_values("orders", ascending=False)
    )
    agg_order_status["share_pct"] = (
        agg_order_status["orders"] / agg_order_status["orders"].sum() * 100
    ).round(2)
    agg_order_status = agg_order_status.round(2)

    agg_delivery_sla = (
        fact_orders.groupby("delivery_bucket", as_index=False)
        .agg(
            orders=("order_id", "nunique"),
            avg_review_score=("review_score", "mean"),
            pct_low_review=("review_score", lambda s: (s <= 2).mean() * 100),
            avg_delay_days=("delivery_delay_days", "mean"),
            avg_actual_days=("actual_delivery_days", "mean"),
        )
    )
    bucket_order = {c: i for i, c in enumerate(choices)}
    agg_delivery_sla["sort_order"] = agg_delivery_sla["delivery_bucket"].map(bucket_order)
    agg_delivery_sla["share_pct"] = (
        agg_delivery_sla["orders"] / agg_delivery_sla["orders"].sum() * 100
    ).round(2)
    agg_delivery_sla = agg_delivery_sla.sort_values("sort_order").round(2)

    agg_state_sla = (
        delivered.groupby("customer_state", as_index=False)
        .agg(
            delivered_orders=("order_id", "nunique"),
            gmv=("order_gmv", "sum"),
            avg_order_value=("order_gmv", "mean"),
            avg_freight=("order_freight_value", "mean"),
            avg_delivery_days=("actual_delivery_days", "mean"),
            median_delivery_days=("actual_delivery_days", "median"),
            avg_estimated_days=("estimated_delivery_days", "mean"),
            late_orders=("is_late", "sum"),
            avg_review_score=("review_score", "mean"),
        )
    )
    agg_state_sla["late_rate_pct"] = (
        agg_state_sla["late_orders"] / agg_state_sla["delivered_orders"] * 100
    ).round(2)
    agg_state_sla = agg_state_sla.round(2).sort_values("gmv", ascending=False)

    agg_category = (
        fact_order_items.groupby(["product_category_english", "category_display"], as_index=False)
        .agg(
            items_sold=("order_item_id", "count"),
            orders=("order_id", "nunique"),
            item_revenue=("price", "sum"),
            freight_revenue=("freight_value", "sum"),
            total_gmv=("line_total", "sum"),
            avg_price=("price", "mean"),
            avg_freight=("freight_value", "mean"),
            avg_freight_ratio=("freight_ratio", "mean"),
            avg_review_score=("review_score", "mean"),
            late_rate_pct=("is_late", lambda s: s.mean() * 100),
            seller_count=("seller_id", "nunique"),
        )
        .round(2)
        .sort_values("total_gmv", ascending=False)
    )
    agg_category["gmv_share_pct"] = (
        agg_category["total_gmv"] / agg_category["total_gmv"].sum() * 100
    ).round(2)

    agg_payment_mix = (
        fact_payments.groupby("payment_type", as_index=False)
        .agg(
            transactions=("order_id", "count"),
            orders=("order_id", "nunique"),
            total_payment_value=("payment_value", "sum"),
            avg_payment_value=("payment_value", "mean"),
            avg_installments=("payment_installments", "mean"),
        )
        .sort_values("total_payment_value", ascending=False)
    )
    agg_payment_mix["value_share_pct"] = (
        agg_payment_mix["total_payment_value"] / agg_payment_mix["total_payment_value"].sum() * 100
    ).round(2)
    agg_payment_mix = agg_payment_mix.round(2)

    agg_seller_scorecard = (
        fact_order_items.groupby(["seller_id", "seller_state"], as_index=False)
        .agg(
            items_sold=("order_item_id", "count"),
            orders=("order_id", "nunique"),
            gmv=("line_total", "sum"),
            item_revenue=("price", "sum"),
            avg_price=("price", "mean"),
            late_handoff_count=("is_seller_late_handoff", "sum"),
            late_delivery_rate_pct=("is_late", lambda s: s.mean() * 100),
            avg_review_score=("review_score", "mean"),
            cross_state_share_pct=("is_cross_state", lambda s: s.mean() * 100),
        )
    )
    agg_seller_scorecard["late_handoff_rate_pct"] = (
        agg_seller_scorecard["late_handoff_count"] / agg_seller_scorecard["items_sold"] * 100
    ).round(2)
    agg_seller_scorecard = agg_seller_scorecard.round(2).sort_values("gmv", ascending=False)

    # Executive KPI summary table
    kpis = [
        ("Total Orders", int(fact_orders["order_id"].nunique())),
        ("Delivered Orders", int(fact_orders["is_delivered"].sum())),
        ("Canceled Orders", int(fact_orders["is_canceled"].sum())),
        ("Cancel Rate (%)", round(fact_orders["is_canceled"].mean() * 100, 2)),
        ("Unique Customers", int(customers["customer_unique_id"].nunique())),
        ("Repeat Customer Share (%)", round(
            (fact_orders.groupby("customer_unique_id")["order_id"].nunique() > 1).mean() * 100, 2
        )),
        ("Active Sellers", int(sellers["seller_id"].nunique())),
        ("Total Products", int(products["product_id"].nunique())),
        ("Total Item Revenue (BRL)", round(fact_orders["order_items_price"].sum(), 2)),
        ("Total Freight Revenue (BRL)", round(fact_orders["order_freight_value"].sum(), 2)),
        ("Total GMV (BRL)", round(fact_orders["order_gmv"].sum(), 2)),
        ("Total Payment Value (BRL)", round(fact_payments["payment_value"].sum(), 2)),
        ("Avg Order Value / GMV (BRL)", round(fact_orders["order_gmv"].mean(), 2)),
        ("Avg Delivery Days (Delivered)", round(delivered["actual_delivery_days"].mean(), 2)),
        ("Median Delivery Days (Delivered)", round(delivered["actual_delivery_days"].median(), 2)),
        ("Avg Estimated Days (Delivered)", round(delivered["estimated_delivery_days"].mean(), 2)),
        ("On-Time Delivery Rate (%)", round((1 - delivered["is_late"].mean()) * 100, 2)),
        ("Late Delivery Rate (%)", round(delivered["is_late"].mean() * 100, 2)),
        ("Avg Review Score (All Orders)", round(fact_orders["review_score"].mean(), 2)),
        ("Avg Review Score (On-Time)", round(delivered.loc[delivered["is_late"] == 0, "review_score"].mean(), 2)),
        ("Avg Review Score (Late)", round(delivered.loc[delivered["is_late"] == 1, "review_score"].mean(), 2)),
        ("Cross-State Item Share (%)", round(fact_order_items["is_cross_state"].mean() * 100, 2)),
        ("Seller Late Handoff Rate (%)", round(fact_order_items["is_seller_late_handoff"].mean() * 100, 2)),
        ("Date Range Start", min_dt.strftime("%Y-%m-%d")),
        ("Date Range End", orders["order_purchase_timestamp"].max().strftime("%Y-%m-%d")),
    ]
    df_kpis = pd.DataFrame(kpis, columns=["Metric", "Value"])

    # Data quality audit sheet from audit_report.json (if present)
    dq_rows = []
    if report_path and report_path.exists():
        audit_data = json.loads(report_path.read_text(encoding="utf-8"))
        for tbl, info in audit_data.get("tables", {}).items():
            dq_rows.append(
                {
                    "Table": tbl,
                    "Rows": info["rows"],
                    "Columns": info["columns"],
                    "Total Null Cells": sum(info.get("null_counts", {}).values()),
                    "Null Columns": ", ".join(f"{k}:{v}" for k, v in info.get("null_counts", {}).items()) or "None",
                    "Invalid Dates": sum(info.get("invalid_dates", {}).values()),
                    "Single-Col Duplicates": ", ".join(
                        f"{k}:{v}" for k, v in info.get("single_column_duplicates", {}).items()
                    ) or "None",
                    "Composite-Key Duplicates": ", ".join(
                        f"({k}):{v}" for k, v in info.get("composite_duplicates", {}).items()
                    ) or "N/A",
                    "Informational Duplicates": ", ".join(
                        f"{k}:{v}" for k, v in info.get("informational_duplicates", {}).items()
                    ) or "None",
                }
            )
        orphan_rows = [
            {"Relationship": rel, "Orphan Count": cnt}
            for rel, cnt in audit_data.get("orphan_checks", {}).items()
        ]
    else:
        orphan_rows = []

    df_dq = pd.DataFrame(dq_rows)
    df_orphans = pd.DataFrame(orphan_rows)

    # Export Excel EDA Summary Workbook
    xlsx_path = exports_dir / "olist_eda_summary.xlsx"
    print(f"Writing Excel EDA workbook to {xlsx_path}...")
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        df_kpis.to_excel(writer, sheet_name="Executive_KPIs", index=False)
        if not df_dq.empty:
            df_dq.to_excel(writer, sheet_name="Data_Quality_Audit", index=False)
        if not df_orphans.empty:
            df_orphans.to_excel(writer, sheet_name="FK_Orphan_Checks", index=False)
        agg_monthly_ops.to_excel(writer, sheet_name="Monthly_Ops", index=False)
        agg_order_status.to_excel(writer, sheet_name="Order_Status", index=False)
        agg_delivery_sla.to_excel(writer, sheet_name="Delivery_SLA", index=False)
        agg_state_sla.to_excel(writer, sheet_name="State_Performance", index=False)
        agg_category.to_excel(writer, sheet_name="Category_Performance", index=False)
        agg_payment_mix.to_excel(writer, sheet_name="Payment_Mix", index=False)
        agg_seller_scorecard.head(250).to_excel(writer, sheet_name="Top_250_Sellers", index=False)

        # Auto-fit column widths + header styling
        from openpyxl.styles import Font, PatternFill, Alignment

        header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True)
        for ws in writer.book.worksheets:
            ws.freeze_panes = "A2"
            for cell in ws[1]:
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            for col_cells in ws.columns:
                max_len = max(len(str(c.value or "")) for c in col_cells[:200])
                col_letter = col_cells[0].column_letter
                ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 45)

    # Also save CSV versions of key marts for quick reference
    for name, df in {
        "agg_monthly_ops": agg_monthly_ops,
        "agg_delivery_sla": agg_delivery_sla,
        "agg_state_sla": agg_state_sla,
        "agg_category_performance": agg_category,
        "agg_payment_mix": agg_payment_mix,
        "agg_seller_scorecard": agg_seller_scorecard,
    }.items():
        df.to_csv(exports_dir / f"{name}.csv", index=False, encoding="utf-8")

    print("Done! Power BI marts + Excel EDA workbook generated.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=PROJECT_ROOT / "staging" / "olist.db")
    parser.add_argument("--powerbi-dir", type=Path, default=PROJECT_ROOT / "powerbi" / "data")
    parser.add_argument("--exports-dir", type=Path, default=PROJECT_ROOT / "exports")
    parser.add_argument("--report", type=Path, default=PROJECT_ROOT / "staging" / "audit_report.json")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    build_powerbi_marts(args.db, args.powerbi_dir, args.exports_dir, args.report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
