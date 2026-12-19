# Olist Operations Analytics — Power BI Build Guide

This guide walks through loading the pre-modeled star schema (`powerbi/data/*.csv`) into **Power BI Desktop**, configuring relationships without many-to-many traps, adding the DAX measure library (`powerbi/dax_measures.dax`), and building a 4-page executive & operations dashboard.

---

## 1. Data Files to Load (`powerbi/data/`)

Load all 7 CSVs via **Home → Get Data → Text/CSV** (UTF-8, comma delimiter):

| Table | Role | Grain (Unique Key) | Rows |
| :--- | :--- | :--- | ---: |
| `dim_date` | Dimension (Date Table) | `date_key` | 800 |
| `dim_customers` | Dimension | `customer_id` | 99,441 |
| `dim_sellers` | Dimension | `seller_id` | 3,095 |
| `dim_products` | Dimension | `product_id` | 32,951 |
| `fact_orders` | Fact (Primary) | `order_id` | 99,441 |
| `fact_order_items` | Fact (Line Items) | `order_id + order_item_id` | 112,650 |
| `fact_payments` | Fact (Payments) | `order_id + payment_sequential` | 103,886 |

> **Important Power BI data type checks in Power Query:**
> - Set `dim_date[date_key]` and `fact_orders[purchase_date]` / `fact_order_items[purchase_date]` / `fact_payments[purchase_date]` to **Date**.
> - Keep `customer_zip_code_prefix` and `seller_zip_code_prefix` as **Text** (preserves leading zeros like `01001`).
> - Set `customer_lat`, `customer_lng`, `seller_lat`, `seller_lng` to **Decimal Number** and assign Data Category = **Latitude / Longitude** (under Column Tools) for maps.
> - Assign `customer_state` / `seller_state` Data Category = **State or Province** (or use lat/lng for exact Brazil bubbling).
> - Mark `dim_date` as the **Date Table** (**Table Tools → Mark as date table → `date_key`**) so `DATEADD` and `TOTALYTD` work accurately.
> - Sort `dim_date[month_name]` by `month`, and `dim_date[day_name]` by `day_of_week`.

---

## 2. Star-Schema Relationships (Model View)

Configure **Single** cross-filter direction (`One-to-Many`, `1 → *`) from every dimension to the fact tables:

```mermaid
flowchart LR
    D["dim_date (date_key)"] -->|"1:* (Single)"| FO["fact_orders (purchase_date)"]
    D -->|"1:* (Single)"| FI["fact_order_items (purchase_date)"]
    D -->|"1:* (Single)"| FP["fact_payments (purchase_date)"]
    C["dim_customers (customer_id)"] -->|"1:* (Single)"| FO
    C -->|"1:* (Single)"| FI
    P["dim_products (product_id)"] -->|"1:* (Single)"| FI
    S["dim_sellers (seller_id)"] -->|"1:* (Single)"| FI
```

> **Why NO direct relationship between `fact_orders` and `fact_order_items`?**  
> Keeping facts linked through shared dimensions (`dim_date`, `dim_customers`) avoids bidirectional filter ambiguity and double-counting order-level GMV or review scores when slicing by product category or seller.

---

## 3. Add DAX Measures

1. Click **Home → Enter Data**, create a blank 1-column table named `_Measures`, and load it.
2. Copy each measure from [dax_measures.dax](dax_measures.dax) into `_Measures`.
3. Format measures cleanly:
   - Revenue/GMV/AOV: Currency `R$` (BRL), 0–2 decimals
   - Rates (`%` measures): Percentage, 1–2 decimals
   - Counts: Whole Number with thousands separator
   - `Avg Review Score`: Decimal, 2 decimals

---

## 4. Recommended 4-Page Dashboard Blueprint

### Global Slicers (sync across all pages via View → Sync Slicers)
- `dim_date[year_month]` (dropdown or between-date slider)
- `dim_customers[customer_state]` (dropdown, multi-select)
- `fact_orders[order_status]` (dropdown; default all or delivered toggle)

---

### Page 1 — Executive Overview
- **Top KPI Row (6 Cards):** `Total Orders`, `Total GMV`, `AOV (GMV)`, `Fulfillment Rate %`, `On-Time Delivery Rate %`, `Avg Review Score`
- **Combo Chart (Line + Clustered Column):** Monthly `Total GMV` (bars) & `Total Orders` (line) by `dim_date[year_month]` — clearly highlights the **Nov 2017 Black Friday peak**.
- **Donut / Bar Chart:** `Total Orders` by `order_status`.
- **Map Visual (Bubble Map):** `customer_lat` / `customer_lng` sized by `Total GMV`, colored by `Avg Review Score`.
- **Table:** Top 10 `category_display` by `Item GMV`, `Total Items Sold`, `Avg Review Score`, `Late Delivery Rate %`.

### Page 2 — Delivery SLA & Logistics
- **Top KPI Row (5 Cards):** `Avg Delivery Days`, `Median Delivery Days`, `Avg Estimated Days`, `Late Delivery Rate %`, `Avg Delay Days (Late Only)`
- **Clustered Column + Line Combo:** `delivery_bucket` (X-axis) → `Total Orders` (bars) & `Avg Review Score` (line). Shows the cliff:
  - Early: **4.29** avg review (`9.1%` low reviews)
  - 1–3 Days Late: **3.29** (`31.9%` low reviews)
  - 4–7 Days Late: **2.11** (`65.5%` low reviews)
  - 8+ Days Late: **1.70** (`76.9%` low reviews)
- **Scatter Plot (State Risk Matrix):** `customer_state` → X: `Avg Delivery Days`, Y: `Late Delivery Rate %`, Size: `Delivered Orders`, Color: `Avg Review Score`.
- **Stacked Bar Chart:** `Avg Approval Hours`, `Avg Carrier Handoff Days`, and transit duration breakdown by `customer_state`.
- **Card / Comparison Visual:** Intra-State vs Cross-State (`fact_order_items[is_cross_state]`) comparing `Avg Freight`, `Late Delivery Rate %`, and `Avg Review Score`.

### Page 3 — Customer Reviews & Category Economics
- **Top KPI Row (4 Cards):** `Avg Review (On-Time)`, `Avg Review (Late)`, `Late Review Penalty`, `Low Review Share % (<=2)`
- **Horizontal Bar Chart:** Top 15 Categories (`dim_products[category_display]`) by `Item GMV` with conditional color scale on `Avg Review Score`.
- **Scatter Plot:** Categories → X: `Freight % of Item Revenue`, Y: `Avg Review Score`, Size: `Item GMV`. Identifies heavy/bulky categories eroded by freight cost.
- **Matrix Visual:** `category_display` × `delivery_bucket` showing `Low Review Share % (<=2)`.

### Page 4 — Seller Performance & Payment Mix
- **Top KPI Row (4 Cards):** `Active Sellers`, `Seller Late Handoff Rate %`, `Total Payment Value`, `Repeat Customer Rate %`
- **Column Chart:** `Total Payment Value` by `fact_payments[payment_type]` (Credit Card `78.3%`, Boleto `17.9%`, Voucher `2.4%`, Debit `1.4%`).
- **Bar Chart:** Credit Card average payment value by `payment_installments` (1–12).
- **Seller Risk Table (Conditional Formatting):** `seller_id`, `seller_state`, `Item GMV`, `Total Items Sold`, `Seller Late Handoff Rate %`, `Late Delivery Rate %`, `Avg Review Score` (sorted descending by `Item GMV` to flag high-volume late-handoff sellers).

---

## 5. Companion Files
- **Jupyter EDA Notebook:** `notebooks/olist_eda.ipynb` (pre-executed with charts & statistical findings)
- **Excel EDA Summary Sheet:** `exports/olist_eda_summary.xlsx` (10 formatted sheets: KPIs, Data Quality Audit, FK Checks, Monthly Ops, Status, SLA, States, Categories, Payments, Top 250 Sellers)
- **Staging Audit Report:** `staging/audit_report.json`
