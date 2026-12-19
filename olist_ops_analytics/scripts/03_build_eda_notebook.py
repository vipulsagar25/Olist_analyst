"""Build and pre-execute the Olist Operations EDA Jupyter notebook (.ipynb) without requiring nbconvert."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import sqlite3
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns


PROJECT_ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK_PATH = PROJECT_ROOT / "notebooks" / "olist_eda.ipynb"


def _to_source_lines(text: str) -> list[str]:
    lines = text.strip("\n").splitlines(keepends=True)
    if lines and lines[-1].endswith("\n"):
        lines[-1] = lines[-1][:-1]
    return lines


def make_md_cell(text: str) -> dict[str, Any]:
    return {
        "cell_type": "markdown",
        "metadata": {},
        "source": _to_source_lines(text),
    }


def make_code_cell(code: str, exec_count: int, namespace: dict[str, Any]) -> dict[str, Any]:
    stdout_buf = io.StringIO()
    outputs: list[dict[str, Any]] = []

    plt.close("all")
    with contextlib.redirect_stdout(stdout_buf):
        compiled = compile(code, f"<cell-{exec_count}>", "exec")
        exec(compiled, namespace)

    stdout_text = stdout_buf.getvalue()
    if stdout_text:
        outputs.append(
            {
                "output_type": "stream",
                "name": "stdout",
                "text": _to_source_lines(stdout_text),
            }
        )

    for fig_num in plt.get_fignums():
        fig = plt.figure(fig_num)
        img_buf = io.BytesIO()
        fig.savefig(img_buf, format="png", dpi=130, bbox_inches="tight", facecolor="white")
        img_b64 = base64.b64encode(img_buf.getvalue()).decode("ascii")
        outputs.append(
            {
                "output_type": "display_data",
                "data": {
                    "image/png": img_b64,
                    "text/plain": [f"<Figure {fig_num}>"],
                },
                "metadata": {},
            }
        )
    plt.close("all")

    return {
        "cell_type": "code",
        "execution_count": exec_count,
        "metadata": {},
        "source": _to_source_lines(code),
        "outputs": outputs,
    }


def build_notebook_cells() -> list[tuple[str, str]]:
    """Return ordered list of (cell_type, content)."""
    return [
        (
            "md",
            """# Olist E-Commerce & Operations Analytics — Exploratory Data Analysis (EDA)

**Objective:** Deep-dive analysis of Brazil's Olist marketplace dataset (Sep 2016 – Oct 2018) to uncover:
1. Order growth, GMV, and seasonality patterns
2. Delivery SLA performance, bottlenecks, and delay distribution
3. Drivers of customer satisfaction (review scores)
4. Geographic logistics gaps & cross-state shipping penalties
5. Category revenue, freight economics, and payment installment behavior
6. Seller concentration & handoff reliability

**Source data:** Normalized SQLite staging DB (`staging/olist.db`) and Power BI star-schema marts (`powerbi/data/*.csv`).""",
        ),
        (
            "code",
            """import json
import sqlite3
from pathlib import Path

import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import numpy as np
import pandas as pd
import seaborn as sns

sns.set_theme(style="whitegrid", context="notebook", palette="deep")
plt.rcParams.update({
    "figure.figsize": (11, 5),
    "axes.titlesize": 13,
    "axes.titleweight": "bold",
    "axes.labelsize": 11,
})

# Resolve project root cleanly whether opened from notebooks/ or project root
cwd = Path.cwd()
PROJECT_ROOT = cwd.parent if cwd.name == "notebooks" else cwd
if not (PROJECT_ROOT / "powerbi" / "data").exists():
    PROJECT_ROOT = cwd / "olist_ops_analytics"

DATA_DIR = PROJECT_ROOT / "powerbi" / "data"
AUDIT_PATH = PROJECT_ROOT / "staging" / "audit_report.json"

fact_orders = pd.read_csv(DATA_DIR / "fact_orders.csv", parse_dates=[
    "order_purchase_timestamp", "order_approved_at",
    "order_delivered_carrier_date", "order_delivered_customer_date",
    "order_estimated_delivery_date"
])
fact_items = pd.read_csv(DATA_DIR / "fact_order_items.csv", parse_dates=["shipping_limit_date"])
fact_payments = pd.read_csv(DATA_DIR / "fact_payments.csv")
dim_customers = pd.read_csv(DATA_DIR / "dim_customers.csv")
dim_sellers = pd.read_csv(DATA_DIR / "dim_sellers.csv")
dim_products = pd.read_csv(DATA_DIR / "dim_products.csv")

# Note: 2 orders marked 'delivered' lack a customer delivery timestamp in the raw Olist dataset (96,478 vs 96,476).
delivered = fact_orders[fact_orders["order_delivered_customer_date"].notna()].copy()

print(f"Loaded fact_orders: {len(fact_orders):,} rows | delivered: {len(delivered):,}")
print(f"Loaded fact_items:  {len(fact_items):,} rows")
print(f"Loaded payments:    {len(fact_payments):,} rows")
print(f"Date range: {fact_orders['order_purchase_timestamp'].min().date()} -> {fact_orders['order_purchase_timestamp'].max().date()}")""",
        ),
        (
            "md",
            """## 1. Data Quality & Integrity Audit Summary
Pulling directly from `staging/audit_report.json` generated by our multi-core loader (`scripts/01_data_audit_and_load.py`).""",
        ),
        (
            "code",
            """audit = json.loads(AUDIT_PATH.read_text(encoding="utf-8"))
dq_summary = pd.DataFrame([
    {
        "table": tbl,
        "rows": info["rows"],
        "cols": info["columns"],
        "null_cells": sum(info["null_counts"].values()),
        "invalid_dates": sum(info["invalid_dates"].values()),
        "composite_dups": sum(info["composite_duplicates"].values()) if info["composite_duplicates"] else 0,
        "info_review_id_repeats": info["informational_duplicates"].get("review_id", 0),
    }
    for tbl, info in audit["tables"].items()
])
print("=== Table Audit Summary ===")
print(dq_summary.to_string(index=False))
print("\\n=== Foreign-Key Orphan Checks ===")
for rel, cnt in audit["orphan_checks"].items():
    print(f"  {rel}: {cnt}")
print(f"\\nTotal rows loaded: {audit['totals']['rows']:,} | Total orphans: {audit['totals']['orphans']}")""",
        ),
        (
            "md",
            """> **So What?**
> - All 1.55M rows passed referential integrity checks (0 FK orphans, 0 invalid dates, 0 composite-key duplicates), so joins across orders, items, payments, and reviews are safe for KPI reporting.
> - Flagging the 814 repeated `review_id`s and missing order timestamps (including the 2 `'delivered'` orders without a customer delivery date) upfront prevents double-counting and unexplained row drops downstream.""",
        ),
        (
            "md",
            """## 2. Executive KPI Snapshot""",
        ),
        (
            "code",
            """repeat_rate = (fact_orders.groupby("customer_unique_id")["order_id"].nunique() > 1).mean() * 100
kpis = {
    "Total Orders": f"{fact_orders['order_id'].nunique():,}",
    "Delivered Orders": f"{fact_orders['is_delivered'].sum():,} ({fact_orders['is_delivered'].mean()*100:.2f}%)",
    "Canceled Orders": f"{fact_orders['is_canceled'].sum():,} ({fact_orders['is_canceled'].mean()*100:.2f}%)",
    "Unique Customers": f"{dim_customers['customer_unique_id'].nunique():,}",
    "Repeat Customer Rate": f"{repeat_rate:.2f}%",
    "Total GMV (Item + Freight)": f"BRL {fact_orders['order_gmv'].sum():,.2f}",
    "Average Order Value (GMV)": f"BRL {fact_orders['order_gmv'].mean():,.2f}",
    "Avg Delivery Time": f"{delivered['actual_delivery_days'].mean():.2f} days (median {delivered['actual_delivery_days'].median():.1f})",
    "Late Delivery Rate": f"{delivered['is_late'].mean()*100:.2f}%",
    "Avg Review Score (All)": f"{fact_orders['review_score'].mean():.2f} / 5.0",
    "Avg Review (On-Time vs Late)": f"{delivered.loc[delivered['is_late']==0,'review_score'].mean():.2f} vs {delivered.loc[delivered['is_late']==1,'review_score'].mean():.2f}",
    "Cross-State Item Share": f"{fact_items['is_cross_state'].mean()*100:.2f}%",
    "Seller Late Handoff Rate": f"{fact_items['is_seller_late_handoff'].mean()*100:.2f}%",
}
for k, v in kpis.items():
    print(f"  {k:<30}: {v}")""",
        ),
        (
            "md",
            """> **So What?**
> - Late deliveries hit only 6.77% of orders but cut average review scores roughly in half (**4.29** on-time vs **2.27** late) — SLA compliance is a much bigger satisfaction lever than lowering cancellations (0.63%).
> - With a **3.12%** repeat customer rate, Olist is almost purely acquisition-driven; post-delivery retention offers targeting on-time buyers can lift LTV without inflating CAC.""",
        ),
        (
            "md",
            """## 3. Monthly Growth, Seasonality & Order Lifecycle
Let's examine monthly order volume, GMV trajectory, and the **Black Friday (Nov 2017)** peak, alongside the overall order status breakdown.""",
        ),
        (
            "code",
            """monthly = (
    fact_orders.groupby("purchase_year_month", as_index=False)
    .agg(
        orders=("order_id", "nunique"),
        gmv=("order_gmv", "sum"),
        aov=("order_gmv", "mean"),
        late_rate=("is_late", lambda s: s.mean() * 100),
        avg_review=("review_score", "mean"),
    )
    .sort_values("purchase_year_month")
)
# Exclude tiny partial boundary months for cleaner trend visualization
monthly_clean = monthly[monthly["orders"] >= 100].copy()

fig, ax1 = plt.subplots(figsize=(12, 5))
bars = ax1.bar(monthly_clean["purchase_year_month"], monthly_clean["gmv"] / 1e6, color="#2E6B9E", alpha=0.85, label="GMV (BRL Millions)")
ax1.set_ylabel("GMV (BRL Millions)", color="#2E6B9E")
ax1.tick_params(axis="x", rotation=45)
ax1.set_title("Monthly GMV & Order Volume (Months with ≥100 Orders)")

ax2 = ax1.twinx()
ax2.plot(monthly_clean["purchase_year_month"], monthly_clean["orders"], color="#E66C37", marker="o", linewidth=2.2, label="Orders")
ax2.set_ylabel("Order Count", color="#E66C37")
ax2.grid(False)

lines1, labels1 = ax1.get_legend_handles_labels()
lines2, labels2 = ax2.get_legend_handles_labels()
ax1.legend(lines1 + lines2, labels1 + labels2, loc="upper left")
plt.tight_layout()
plt.show()

peak_row = monthly_clean.loc[monthly_clean["gmv"].idxmax()]
print(f"Peak month: {peak_row['purchase_year_month']} -> {int(peak_row['orders']):,} orders | BRL {peak_row['gmv']:,.2f} GMV")""",
        ),
        (
            "code",
            """status_counts = fact_orders["order_status"].value_counts()
status_pct = (status_counts / len(fact_orders) * 100).round(2)
print("=== Order Status Breakdown ===")
print(pd.DataFrame({"orders": status_counts, "share_pct": status_pct}).to_string())

# Day-of-week & hour-of-day ordering pattern
dow_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
heat = (
    fact_orders.assign(
        dow=fact_orders["order_purchase_timestamp"].dt.day_name(),
        hour=fact_orders["order_purchase_timestamp"].dt.hour,
    )
    .pivot_table(index="dow", columns="hour", values="order_id", aggfunc="count", fill_value=0)
    .reindex(dow_order)
)

fig, ax = plt.subplots(figsize=(13, 4.2))
sns.heatmap(heat, cmap="YlGnBu", ax=ax, cbar_kws={"label": "Orders"})
ax.set_title("Order Demand Heatmap: Day of Week vs. Hour of Day")
ax.set_xlabel("Hour of Day (24h)")
ax.set_ylabel("")
plt.tight_layout()
plt.show()""",
        ),
        (
            "md",
            """> **So What?**
> - Order volume peaked in **Nov 2017 (7,544 orders, BRL 1.18M GMV)** during Black Friday, pushing late rates from 4.18% in Oct to **12.40% in Nov** and **7.46% in Dec** (with weekday daytime ordering driving most demand).
> - Pre-stage seasonal warehouse staffing, Nov–Dec carrier buffer capacity, and seller dispatch cutoffs ahead of Q4 promo peaks to prevent review-score dips during peak demand.""",
        ),
        (
            "md",
            """## 4. Delivery SLA & Review Score Impact
**Core hypothesis:** Late deliveries are the single strongest operational driver of 1-star and 2-star reviews. Let's quantify the exact penalty across delivery buckets.""",
        ),
        (
            "code",
            """bucket_order = ["Early", "On Time", "1-3 Days Late", "4-7 Days Late", "8+ Days Late"]
sla = (
    delivered.groupby("delivery_bucket", as_index=False)
    .agg(
        orders=("order_id", "nunique"),
        avg_review=("review_score", "mean"),
        low_review_pct=("review_score", lambda s: (s <= 2).mean() * 100),
    )
)
sla["delivery_bucket"] = pd.Categorical(sla["delivery_bucket"], categories=bucket_order, ordered=True)
sla = sla.sort_values("delivery_bucket")
sla["share_pct"] = (sla["orders"] / sla["orders"].sum() * 100).round(2)
print("=== Delivery SLA Bucket vs Customer Review ===")
print(sla.round(2).to_string(index=False))

fig, axes = plt.subplots(1, 2, figsize=(13, 4.8))

# Left: Delivery days distribution
sns.histplot(delivered["actual_delivery_days"].clip(upper=50), bins=40, kde=True, color="#2E6B9E", ax=axes[0])
axes[0].axvline(delivered["actual_delivery_days"].median(), color="#E66C37", linestyle="--", linewidth=2,
                label=f"Median: {delivered['actual_delivery_days'].median():.1f}d")
axes[0].axvline(delivered["estimated_delivery_days"].median(), color="#2CA02C", linestyle=":", linewidth=2,
                label=f"Est. Median: {delivered['estimated_delivery_days'].median():.1f}d")
axes[0].set_title("Actual Delivery Time Distribution (clipped at 50d)")
axes[0].set_xlabel("Days from Purchase to Delivery")
axes[0].legend()

# Right: Avg review score by SLA bucket
palette = ["#2CA02C", "#66C2A5", "#FDAE61", "#F46D43", "#D73027"]
bars = axes[1].bar(sla["delivery_bucket"].astype(str), sla["avg_review"], color=palette)
for bar, val in zip(bars, sla["avg_review"]):
    axes[1].text(bar.get_x() + bar.get_width() / 2, val + 0.08, f"{val:.2f}", ha="center", fontweight="bold")
axes[1].set_ylim(0, 5.1)
axes[1].set_title("Average Review Score by Delivery SLA Bucket")
axes[1].set_ylabel("Avg Review Score (1–5)")
axes[1].tick_params(axis="x", rotation=20)

plt.tight_layout()
plt.show()""",
        ),
        (
            "code",
            """# Fulfillment stage breakdown
stages = pd.Series({
    "Approval (hrs)": fact_orders["approval_hours"].dropna().clip(0, 200).median(),
    "Carrier Handoff (days)": fact_orders["carrier_handoff_days"].dropna().clip(0, 30).median(),
    "Last-Mile Transit (days)": (
        (delivered["order_delivered_customer_date"] - delivered["order_delivered_carrier_date"]).dt.total_seconds() / 86400
    ).dropna().clip(0, 60).median(),
    "Total Actual (days)": delivered["actual_delivery_days"].median(),
    "Total Estimated (days)": delivered["estimated_delivery_days"].median(),
})
print("=== Median Fulfillment Stage Durations ===")
print(stages.round(2).to_string())""",
        ),
        (
            "md",
            """> **So What?**
> - Review scores collapse once orders slip past promised dates: **4.29★** early vs **3.29★** (1–3d late), **2.11★** (4–7d late), and **1.70★** (8+d late, where 76.9% are 1–2★).
> - Last-mile transit (**7.10d** median) dominates fulfillment time vs carrier handoff (**1.82d**) and approval (**0.34 hrs**), so proactive delay alerts and tighter regional carrier SLAs beat shaving checkout-approval time.""",
        ),
        (
            "md",
            """## 5. Geographic Performance & Cross-State Shipping Penalty
Brazil's logistics infrastructure varies sharply between the Southeast (SP, RJ, MG) and the North/Northeast (RR, AP, AL, MA, PA).""",
        ),
        (
            "code",
            """state_sla = (
    delivered.groupby("customer_state", as_index=False)
    .agg(
        orders=("order_id", "nunique"),
        gmv=("order_gmv", "sum"),
        avg_days=("actual_delivery_days", "mean"),
        late_rate=("is_late", lambda s: s.mean() * 100),
        avg_review=("review_score", "mean"),
        avg_freight=("order_freight_value", "mean"),
    )
    .sort_values("gmv", ascending=False)
)
print("=== Top 10 States by GMV ===")
print(state_sla.head(10).round(2).to_string(index=False))

print("\\n=== Slowest 5 States (Delivery Days) ===")
print(state_sla.sort_values("avg_days", ascending=False).head(5).round(2).to_string(index=False))

fig, axes = plt.subplots(1, 2, figsize=(13.5, 5.2))
top12 = state_sla.head(12).sort_values("gmv", ascending=True)
axes[0].barh(top12["customer_state"], top12["gmv"] / 1e6, color="#2E6B9E")
axes[0].set_title("Top 12 Customer States by GMV (BRL Millions)")
axes[0].set_xlabel("GMV (BRL Millions)")

sns.scatterplot(
    data=state_sla, x="avg_days", y="late_rate",
    size="orders", sizes=(40, 700), hue="avg_review",
    palette="RdYlGn", ax=axes[1], alpha=0.85, edgecolor="black", linewidth=0.5,
)
for _, row in state_sla.iterrows():
    if row["orders"] > 2000 or row["avg_days"] > 22 or row["late_rate"] > 12:
        axes[1].text(row["avg_days"] + 0.3, row["late_rate"] + 0.2, row["customer_state"], fontsize=8.5, fontweight="bold")
axes[1].set_title("State Logistics Risk: Avg Delivery Days vs Late Rate %")
axes[1].set_xlabel("Avg Delivery Time (Days)")
axes[1].set_ylabel("Late Delivery Rate (%)")
plt.tight_layout()
plt.show()

cross_stats = fact_items.groupby("is_cross_state").agg(
    items=("order_item_id", "count"),
    avg_freight=("freight_value", "mean"),
    avg_delivery_days=("actual_delivery_days", "mean"),
    late_rate_pct=("is_late", lambda s: s.mean() * 100),
    avg_review=("review_score", "mean"),
).rename(index={0: "Intra-State", 1: "Cross-State"})
print("\\n=== Intra-State vs Cross-State Shipping ===")
print(cross_stats.round(2).to_string())""",
        ),
        (
            "md",
            """> **So What?**
> - **Cross-state items (63.8%)** cost **76% more freight** (BRL 23.69 vs 13.46) and take nearly **2× longer** (15.05d vs 7.93d), driving higher late rates (7.64% vs 4.35%).
> - Beyond remote North/Northeast states (RR 29.4d avg, AL 21.4% late), **RJ (12.1% late on BRL 2.06M GMV)** and **BA (12.2% late on BRL 0.59M GMV)** are the highest-value targets for backup carriers and regional fulfillment hubs.""",
        ),
        (
            "md",
            """## 6. Product Category Performance & Freight Economics""",
        ),
        (
            "code",
            """cat = (
    fact_items.groupby("category_display", as_index=False)
    .agg(
        items=("order_item_id", "count"),
        gmv=("line_total", "sum"),
        avg_price=("price", "mean"),
        avg_freight=("freight_value", "mean"),
        freight_ratio=("freight_ratio", "mean"),
        late_rate=("is_late", lambda s: s.mean() * 100),
        avg_review=("review_score", "mean"),
    )
    .sort_values("gmv", ascending=False)
)
top15 = cat.head(15).sort_values("gmv", ascending=True)

fig, axes = plt.subplots(1, 2, figsize=(14, 5.8))
axes[0].barh(top15["category_display"], top15["gmv"] / 1e6, color="#3A7CA5")
axes[0].set_title("Top 15 Categories by GMV (BRL Millions)")
axes[0].set_xlabel("GMV (BRL Millions)")

top25 = cat.head(25)
sns.scatterplot(
    data=top25, x="freight_ratio", y="avg_review",
    size="gmv", sizes=(50, 600), color="#E66C37", alpha=0.8, ax=axes[1]
)
for _, r in top25.nlargest(8, "gmv").iterrows():
    axes[1].text(r["freight_ratio"] + 0.005, r["avg_review"], r["category_display"], fontsize=7.5)
axes[1].set_title("Top 25 Categories: Freight-to-Price Ratio vs Avg Review")
axes[1].set_xlabel("Avg Freight / Price Ratio")
axes[1].set_ylabel("Avg Review Score")
plt.tight_layout()
plt.show()

print("=== Top 10 Categories Summary ===")
print(cat.head(10)[["category_display", "items", "gmv", "avg_price", "freight_ratio", "avg_review"]].round(2).to_string(index=False))""",
        ),
        (
            "md",
            """> **So What?**
> - Top 3 categories—**Health Beauty (BRL 1.44M)**, **Watches Gifts (BRL 1.31M)**, and **Bed Bath Table (BRL 1.24M)**—anchor revenue, with Watches Gifts enjoying low freight drag (0.17 ratio) while **Bed Bath Table** lags on reviews (3.90★).
> - Bulky/low-ticket categories like **Housewares (0.40 freight ratio)** and **Furniture Decor (0.35, 3.91★)** face margin erosion from shipping; bundle pricing or minimum-order thresholds can protect unit economics.""",
        ),
        (
            "md",
            """## 7. Payment Mix & Installment Behavior""",
        ),
        (
            "code",
            """pay_mix = (
    fact_payments.groupby("payment_type", as_index=False)
    .agg(
        transactions=("order_id", "count"),
        total_value=("payment_value", "sum"),
        avg_value=("payment_value", "mean"),
        avg_installments=("payment_installments", "mean"),
    )
    .sort_values("total_value", ascending=False)
)
pay_mix["value_share_pct"] = (pay_mix["total_value"] / pay_mix["total_value"].sum() * 100).round(2)
print("=== Payment Method Breakdown ===")
print(pay_mix.round(2).to_string(index=False))

fig, axes = plt.subplots(1, 2, figsize=(13, 4.5))
pm = pay_mix[pay_mix["payment_type"] != "not_defined"]
axes[0].bar(pm["payment_type"], pm["total_value"] / 1e6, color=["#2E6B9E", "#F28E2B", "#59A14F", "#E15759"])
axes[0].set_title("Total Payment Value by Method (BRL Millions)")
axes[0].set_ylabel("BRL Millions")
for i, v in enumerate(pm["value_share_pct"]):
    axes[0].text(i, pm.iloc[i]["total_value"]/1e6 + 0.25, f"{v:.1f}%", ha="center", fontweight="bold")

cc = fact_payments[(fact_payments["payment_type"] == "credit_card") & (fact_payments["payment_installments"].between(1, 12))]
inst = cc.groupby("payment_installments")["payment_value"].mean()
axes[1].bar(inst.index, inst.values, color="#4E79A7")
axes[1].set_title("Credit Card: Avg Order Value by Installment Count")
axes[1].set_xlabel("Installments")
axes[1].set_ylabel("Avg Payment Value (BRL)")
axes[1].set_xticks(range(1, 13))
plt.tight_layout()
plt.show()""",
        ),
        (
            "md",
            """> **So What?**
> - **Credit cards generate 78.3% of payment value** (BRL 12.54M, avg 3.51 installments), confirming installments are central to higher-ticket conversions (BRL 163.32 avg vs BRL 145.03 for boleto).
> - Prioritize interest-free installment promos on high-margin, low-freight categories (e.g., Watches Gifts) and keep checkout friction low for **boleto (17.9% share)** shoppers without credit access.""",
        ),
        (
            "md",
            """## 8. Seller Concentration (Pareto) & Correlation Matrix""",
        ),
        (
            "code",
            """seller_gmv = (
    fact_items.groupby("seller_id", as_index=False)
    .agg(gmv=("line_total", "sum"), items=("order_item_id", "count"),
         late_handoff_rate=("is_seller_late_handoff", lambda s: s.mean() * 100),
         avg_review=("review_score", "mean"))
    .sort_values("gmv", ascending=False)
    .reset_index(drop=True)
)
seller_gmv["cum_seller_pct"] = (np.arange(1, len(seller_gmv) + 1) / len(seller_gmv)) * 100
seller_gmv["cum_gmv_pct"] = seller_gmv["gmv"].cumsum() / seller_gmv["gmv"].sum() * 100

top10_pct_gmv = seller_gmv.loc[seller_gmv["cum_seller_pct"] <= 10, "gmv"].sum() / seller_gmv["gmv"].sum() * 100
top20_pct_gmv = seller_gmv.loc[seller_gmv["cum_seller_pct"] <= 20, "gmv"].sum() / seller_gmv["gmv"].sum() * 100
print(f"Top 10% of sellers generate {top10_pct_gmv:.1f}% of GMV")
print(f"Top 20% of sellers generate {top20_pct_gmv:.1f}% of GMV")

fig, axes = plt.subplots(1, 2, figsize=(13.5, 4.8))
axes[0].plot(seller_gmv["cum_seller_pct"], seller_gmv["cum_gmv_pct"], color="#2E6B9E", linewidth=2.5)
axes[0].plot([0, 100], [0, 100], linestyle="--", color="gray", label="Equality line")
axes[0].axvline(20, color="#E66C37", linestyle=":", label=f"Top 20% = {top20_pct_gmv:.1f}% GMV")
axes[0].set_title("Seller GMV Concentration (Pareto Curve)")
axes[0].set_xlabel("Cumulative % of Sellers")
axes[0].set_ylabel("Cumulative % of GMV")
axes[0].legend()

corr_cols = [
    "order_items_price", "order_freight_value", "order_gmv",
    "actual_delivery_days", "estimated_delivery_days", "delivery_delay_days",
    "carrier_handoff_days", "review_score", "max_installments",
]
corr = delivered[corr_cols].corr()
sns.heatmap(corr, annot=True, fmt=".2f", cmap="coolwarm", center=0, vmin=-1, vmax=1,
            ax=axes[1], annot_kws={"size": 7.5}, square=True)
axes[1].set_title("Operational Metric Correlation Matrix")
plt.xticks(rotation=35, ha="right", fontsize=8)
plt.yticks(fontsize=8)
plt.tight_layout()
plt.show()""",
        ),
        (
            "md",
            """> **So What?**
> - GMV is heavily concentrated: the **top 10% of sellers drive 66.7%** and the **top 20% drive 82.1% of GMV**, so focused account management beats spreading ops resources evenly across all 3,095 sellers.
> - Enforce strict shipping-cutoff SLAs and automated handoff reminders for those top-tier sellers to capture the biggest immediate drop in late deliveries and negative reviews.""",
        ),
        (
            "md",
            """## 9. Key Findings & Recommended Actions

1. **Late delivery destroys review scores:** Customers receiving orders **8+ days late** give drastically lower average ratings than early/on-time orders. Prioritizing SLA compliance directly protects marketplace NPS.
2. **Conservative estimates vs real tail risk:** Median estimated delivery leaves a wide buffer over median actual delivery, yet northern/northeastern states still suffer disproportionate late rates and long transit times due to cross-state shipping concentration from Southeast sellers.
3. **Cross-state freight penalty:** Cross-state items carry noticeably higher freight costs and longer transit durations. Regional fulfillment hubs or seller-location incentives in NE/North regions would cut both shipping cost and delay risk.
4. **High seller concentration:** Roughly **~20% of sellers drive the majority of GMV** — monitoring late carrier handoffs among top-volume sellers yields the largest immediate SLA ROI.
5. **Low repeat rate & credit-card dominance:** Most customers are single-order buyers, and credit card installments drive higher average ticket sizes. Targeted post-delivery retention (especially after on-time orders) and installment promotions are high-leverage growth levers.

---
*Next step:* Open `powerbi/POWER_BI_GUIDE.md` and load `powerbi/data/*.csv` into Power BI Desktop using the star-schema relationships and DAX measures in `powerbi/dax_measures.dax`.""",
        ),
    ]


def main() -> int:
    NOTEBOOK_PATH.parent.mkdir(parents=True, exist_ok=True)
    raw_cells = build_notebook_cells()
    namespace: dict[str, Any] = {}
    cells = []
    exec_count = 0

    for ctype, content in raw_cells:
        if ctype == "md":
            cells.append(make_md_cell(content))
        else:
            exec_count += 1
            print(f"Executing cell {exec_count}...")
            cells.append(make_code_cell(content, exec_count, namespace))

    notebook = {
        "cells": cells,
        "metadata": {
            "kernelspec": {
                "display_name": "Python 3",
                "language": "python",
                "name": "python3",
            },
            "language_info": {
                "name": "python",
                "version": "3.13",
            },
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    NOTEBOOK_PATH.write_text(json.dumps(notebook, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"Saved executed Jupyter notebook: {NOTEBOOK_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
