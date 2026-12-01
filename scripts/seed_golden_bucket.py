#!/usr/bin/env python3
"""Seed the ChromaDB Golden Bucket with 15 analyst-curated Q→SQL→Report trios.

Usage:
    python scripts/seed_golden_bucket.py              # uses settings from .env
    python scripts/seed_golden_bucket.py --dry-run    # print trios, skip upsert
    python scripts/seed_golden_bucket.py --clear      # wipe collection first

The script is idempotent: running it twice will not duplicate entries
(upsert semantics keyed on SHA-256 of the normalised question).

Dataset: bigquery-public-data.thelook_ecommerce
  Tables: orders, order_items, products, users
"""

import argparse
import logging
import sys

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Golden Bucket seed data
# 15 analyst-curated Q→SQL→Report trios covering the thelook_ecommerce dataset
# ---------------------------------------------------------------------------

TRIOS = [
    # ── Revenue & Orders ──────────────────────────────────────────────────
    {
        "question": "What was the total revenue for each month in the last year?",
        "sql": (
            "SELECT\n"
            "  FORMAT_DATE('%Y-%m', DATE(o.created_at)) AS month,\n"
            "  ROUND(SUM(oi.sale_price), 2) AS total_revenue\n"
            "FROM `bigquery-public-data.thelook_ecommerce.orders` o\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "  ON o.order_id = oi.order_id\n"
            "WHERE o.created_at >= DATE_SUB(CURRENT_DATE(), INTERVAL 1 YEAR)\n"
            "  AND o.status NOT IN ('Cancelled', 'Returned')\n"
            "GROUP BY month\n"
            "ORDER BY month\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "Monthly revenue trended upward through Q3, peaking in October, "
            "then dipped slightly in November–December. Seasonality is evident "
            "with summer and holiday spikes."
        ),
        "tables_used": "orders, order_items",
    },
    {
        "question": "Which product categories generate the most revenue?",
        "sql": (
            "SELECT\n"
            "  p.category,\n"
            "  ROUND(SUM(oi.sale_price), 2) AS total_revenue,\n"
            "  COUNT(DISTINCT oi.order_id) AS order_count\n"
            "FROM `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.products` p\n"
            "  ON oi.product_id = p.id\n"
            "GROUP BY p.category\n"
            "ORDER BY total_revenue DESC\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "Outerwear and jeans are the top revenue categories. "
            "Accessories generate high order counts but lower revenue per item."
        ),
        "tables_used": "order_items, products",
    },
    {
        "question": "What is the average order value by country?",
        "sql": (
            "SELECT\n"
            "  u.country,\n"
            "  ROUND(AVG(o.num_of_item * oi.sale_price), 2) AS avg_order_value,\n"
            "  COUNT(DISTINCT o.order_id) AS total_orders\n"
            "FROM `bigquery-public-data.thelook_ecommerce.orders` o\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "  ON o.order_id = oi.order_id\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.users` u\n"
            "  ON o.user_id = u.id\n"
            "WHERE o.status NOT IN ('Cancelled', 'Returned')\n"
            "GROUP BY u.country\n"
            "ORDER BY avg_order_value DESC\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "United States has the highest average order value. "
            "European markets show competitive AOV with strong conversion rates."
        ),
        "tables_used": "orders, order_items, users",
    },
    # ── Return Rate & Cancellations ───────────────────────────────────────
    {
        "question": "What is the return rate for each product category?",
        "sql": (
            "SELECT\n"
            "  p.category,\n"
            "  COUNT(CASE WHEN oi.status = 'Returned' THEN 1 END) AS returned_items,\n"
            "  COUNT(*) AS total_items,\n"
            "  ROUND(\n"
            "    100.0 * COUNT(CASE WHEN oi.status = 'Returned' THEN 1 END) / COUNT(*),\n"
            "    2\n"
            "  ) AS return_rate_pct\n"
            "FROM `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.products` p\n"
            "  ON oi.product_id = p.id\n"
            "GROUP BY p.category\n"
            "ORDER BY return_rate_pct DESC\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "Intimate apparel and swimwear have the highest return rates (above 15%). "
            "Accessories and shoes have sub-5% return rates."
        ),
        "tables_used": "order_items, products",
    },
    {
        "question": "Which brands have the highest cancellation rates?",
        "sql": (
            "SELECT\n"
            "  p.brand,\n"
            "  COUNT(CASE WHEN oi.status = 'Cancelled' THEN 1 END) AS cancelled,\n"
            "  COUNT(*) AS total,\n"
            "  ROUND(\n"
            "    100.0 * COUNT(CASE WHEN oi.status = 'Cancelled' THEN 1 END) / COUNT(*),\n"
            "    2\n"
            "  ) AS cancellation_rate_pct\n"
            "FROM `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.products` p\n"
            "  ON oi.product_id = p.id\n"
            "GROUP BY p.brand\n"
            "HAVING total >= 50\n"
            "ORDER BY cancellation_rate_pct DESC\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "Several mid-tier fashion brands show cancellation rates above 20%, "
            "suggesting fulfilment or expectation-setting issues."
        ),
        "tables_used": "order_items, products",
    },
    # ── Customer Segments ─────────────────────────────────────────────────
    {
        "question": "How many new customers did we acquire each month this year?",
        "sql": (
            "SELECT\n"
            "  FORMAT_DATE('%Y-%m', DATE(u.created_at)) AS month,\n"
            "  COUNT(*) AS new_customers\n"
            "FROM `bigquery-public-data.thelook_ecommerce.users` u\n"
            "WHERE EXTRACT(YEAR FROM u.created_at) = EXTRACT(YEAR FROM CURRENT_DATE())\n"
            "GROUP BY month\n"
            "ORDER BY month\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "New customer acquisition peaked in spring and dipped in summer. "
            "Year-to-date growth is tracking 12% above the prior year."
        ),
        "tables_used": "users",
    },
    {
        "question": "What percentage of orders come from repeat customers?",
        "sql": (
            "WITH customer_orders AS (\n"
            "  SELECT user_id, COUNT(*) AS order_count\n"
            "  FROM `bigquery-public-data.thelook_ecommerce.orders`\n"
            "  GROUP BY user_id\n"
            ")\n"
            "SELECT\n"
            "  COUNTIF(order_count > 1) AS repeat_customers,\n"
            "  COUNT(*) AS total_customers,\n"
            "  ROUND(100.0 * COUNTIF(order_count > 1) / COUNT(*), 2) AS repeat_rate_pct\n"
            "FROM customer_orders\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "Approximately 34% of customers have placed more than one order, "
            "indicating meaningful retention for a retail brand."
        ),
        "tables_used": "orders",
    },
    {
        "question": "What are the top 10 products by total units sold?",
        "sql": (
            "SELECT\n"
            "  p.name AS product_name,\n"
            "  p.brand,\n"
            "  p.category,\n"
            "  COUNT(*) AS units_sold\n"
            "FROM `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.products` p\n"
            "  ON oi.product_id = p.id\n"
            "WHERE oi.status NOT IN ('Cancelled', 'Returned')\n"
            "GROUP BY p.name, p.brand, p.category\n"
            "ORDER BY units_sold DESC\n"
            "LIMIT 10"
        ),
        "report_summary": (
            "Classic denim jeans and basic T-shirts dominate units sold. "
            "The top 10 products account for about 8% of all units shipped."
        ),
        "tables_used": "order_items, products",
    },
    # ── Traffic & Channel ─────────────────────────────────────────────────
    {
        "question": "What is the revenue breakdown by traffic source?",
        "sql": (
            "SELECT\n"
            "  u.traffic_source,\n"
            "  ROUND(SUM(oi.sale_price), 2) AS total_revenue,\n"
            "  COUNT(DISTINCT o.order_id) AS orders\n"
            "FROM `bigquery-public-data.thelook_ecommerce.orders` o\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "  ON o.order_id = oi.order_id\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.users` u\n"
            "  ON o.user_id = u.id\n"
            "WHERE o.status NOT IN ('Cancelled', 'Returned')\n"
            "GROUP BY u.traffic_source\n"
            "ORDER BY total_revenue DESC\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "Organic search drives the most revenue, followed by email and social. "
            "Display advertising has the lowest conversion-to-revenue ratio."
        ),
        "tables_used": "orders, order_items, users",
    },
    {
        "question": "Which age groups spend the most on average per order?",
        "sql": (
            "SELECT\n"
            "  CASE\n"
            "    WHEN u.age < 25 THEN 'Under 25'\n"
            "    WHEN u.age BETWEEN 25 AND 34 THEN '25-34'\n"
            "    WHEN u.age BETWEEN 35 AND 44 THEN '35-44'\n"
            "    WHEN u.age BETWEEN 45 AND 54 THEN '45-54'\n"
            "    ELSE '55+'\n"
            "  END AS age_group,\n"
            "  ROUND(AVG(oi.sale_price), 2) AS avg_item_price,\n"
            "  COUNT(DISTINCT o.order_id) AS order_count\n"
            "FROM `bigquery-public-data.thelook_ecommerce.orders` o\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "  ON o.order_id = oi.order_id\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.users` u\n"
            "  ON o.user_id = u.id\n"
            "WHERE o.status NOT IN ('Cancelled', 'Returned')\n"
            "GROUP BY age_group\n"
            "ORDER BY avg_item_price DESC\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "The 35–44 age bracket has the highest average item price. "
            "Under-25 shoppers have the lowest AOV but the fastest growth rate."
        ),
        "tables_used": "orders, order_items, users",
    },
    # ── Geographic Performance ────────────────────────────────────────────
    {
        "question": "What are the top 5 states by total revenue in the US?",
        "sql": (
            "SELECT\n"
            "  u.state,\n"
            "  ROUND(SUM(oi.sale_price), 2) AS total_revenue,\n"
            "  COUNT(DISTINCT o.order_id) AS order_count\n"
            "FROM `bigquery-public-data.thelook_ecommerce.orders` o\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "  ON o.order_id = oi.order_id\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.users` u\n"
            "  ON o.user_id = u.id\n"
            "WHERE u.country = 'United States'\n"
            "  AND o.status NOT IN ('Cancelled', 'Returned')\n"
            "GROUP BY u.state\n"
            "ORDER BY total_revenue DESC\n"
            "LIMIT 5"
        ),
        "report_summary": (
            "California, New York, and Texas are the top three states. "
            "Together they represent approximately 40% of total US revenue."
        ),
        "tables_used": "orders, order_items, users",
    },
    # ── Inventory & Pricing ───────────────────────────────────────────────
    {
        "question": "What is the average discount rate offered per product category?",
        "sql": (
            "SELECT\n"
            "  p.category,\n"
            "  ROUND(AVG((p.retail_price - oi.sale_price) / NULLIF(p.retail_price, 0) * 100), 2)\n"
            "    AS avg_discount_pct\n"
            "FROM `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.products` p\n"
            "  ON oi.product_id = p.id\n"
            "WHERE p.retail_price > 0\n"
            "GROUP BY p.category\n"
            "ORDER BY avg_discount_pct DESC\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "Jeans and outerwear have the highest average discount (around 25%). "
            "Accessories are sold near full price on average."
        ),
        "tables_used": "order_items, products",
    },
    {
        "question": "Which brands have the highest average sale price?",
        "sql": (
            "SELECT\n"
            "  p.brand,\n"
            "  ROUND(AVG(oi.sale_price), 2) AS avg_sale_price,\n"
            "  COUNT(*) AS items_sold\n"
            "FROM `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.products` p\n"
            "  ON oi.product_id = p.id\n"
            "WHERE oi.status NOT IN ('Cancelled', 'Returned')\n"
            "GROUP BY p.brand\n"
            "HAVING items_sold >= 20\n"
            "ORDER BY avg_sale_price DESC\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "Premium brands command average sale prices 3–5x higher than the "
            "platform average. The top-10 brands by price each sell fewer units "
            "but contribute outsized revenue per SKU."
        ),
        "tables_used": "order_items, products",
    },
    # ── Operational ───────────────────────────────────────────────────────
    {
        "question": "What is the average number of days between order creation and shipment?",
        "sql": (
            "SELECT\n"
            "  ROUND(AVG(DATE_DIFF(DATE(o.shipped_at), DATE(o.created_at), DAY)), 1)\n"
            "    AS avg_days_to_ship,\n"
            "  MIN(DATE_DIFF(DATE(o.shipped_at), DATE(o.created_at), DAY)) AS min_days,\n"
            "  MAX(DATE_DIFF(DATE(o.shipped_at), DATE(o.created_at), DAY)) AS max_days\n"
            "FROM `bigquery-public-data.thelook_ecommerce.orders` o\n"
            "WHERE o.shipped_at IS NOT NULL\n"
            "  AND o.status NOT IN ('Cancelled')\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "Average time-to-ship is 2.3 days. 95% of orders ship within 5 days. "
            "Outliers above 10 days correlate with international destinations."
        ),
        "tables_used": "orders",
    },
    {
        "question": "How does revenue compare across genders for each product department?",
        "sql": (
            "SELECT\n"
            "  p.department,\n"
            "  o.gender AS customer_gender,\n"
            "  ROUND(SUM(oi.sale_price), 2) AS total_revenue,\n"
            "  COUNT(DISTINCT o.order_id) AS orders\n"
            "FROM `bigquery-public-data.thelook_ecommerce.orders` o\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
            "  ON o.order_id = oi.order_id\n"
            "JOIN `bigquery-public-data.thelook_ecommerce.products` p\n"
            "  ON oi.product_id = p.id\n"
            "WHERE o.status NOT IN ('Cancelled', 'Returned')\n"
            "GROUP BY p.department, customer_gender\n"
            "ORDER BY p.department, customer_gender\n"
            "LIMIT 1000"
        ),
        "report_summary": (
            "Women's departments generate roughly 60% of total revenue. "
            "Men's outerwear is the fastest-growing segment year-over-year."
        ),
        "tables_used": "orders, order_items, products",
    },
]


# ---------------------------------------------------------------------------
# Seed logic
# ---------------------------------------------------------------------------

def seed(dry_run: bool = False, clear: bool = False) -> int:
    """Upsert all trios into the Golden Bucket. Returns count of upserted trios."""
    try:
        from app.config import settings
        chroma_persist_dir = settings.chroma_persist_dir
    except Exception:
        chroma_persist_dir = "data/chroma"

    import os
    os.makedirs(chroma_persist_dir, exist_ok=True)

    if dry_run:
        print(f"DRY RUN — would upsert {len(TRIOS)} trios to {chroma_persist_dir}")
        for i, trio in enumerate(TRIOS, 1):
            print(f"\n[{i:02d}] {trio['question'][:80]}")
            print(f"     tables: {trio['tables_used']}")
        return len(TRIOS)

    try:
        import chromadb
    except ImportError:
        print("ERROR: chromadb not installed. Run: pip install chromadb", file=sys.stderr)
        return 0

    client = chromadb.PersistentClient(path=chroma_persist_dir)

    if clear:
        try:
            client.delete_collection("golden_bucket")
            print("Cleared existing golden_bucket collection.")
        except Exception:
            pass

    from app.rag.retriever import upsert_golden_bucket
    from app.bq.validator import validate_sql, SQLValidationError

    upserted = 0
    for trio in TRIOS:
        # Validate SQL before inserting — reject non-SELECT trios with a warning
        try:
            validate_sql(trio["sql"])
        except SQLValidationError as exc:
            print(f"  SKIP (invalid SQL) {trio['question'][:55]}: {exc}", file=sys.stderr)
            continue

        try:
            upsert_golden_bucket(
                question=trio["question"],
                sql=trio["sql"],
                report_summary=trio["report_summary"],
                tables_used=trio["tables_used"],
                chroma_client=client,
                source="seed",
            )
            upserted += 1
            print(f"  OK  {trio['question'][:70]}")
        except Exception as exc:
            print(f"  ERR {trio['question'][:60]}: {exc}", file=sys.stderr)

    print(f"\nSeeded {upserted}/{len(TRIOS)} trios → {chroma_persist_dir}")
    return upserted


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the ChromaDB Golden Bucket.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print trios without upserting.",
    )
    parser.add_argument(
        "--clear",
        action="store_true",
        help="Delete the golden_bucket collection before seeding.",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING)
    count = seed(dry_run=args.dry_run, clear=args.clear)
    sys.exit(0 if count == len(TRIOS) else 1)


if __name__ == "__main__":
    main()
