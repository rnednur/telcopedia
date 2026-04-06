"""Seed fake-gcs-server with sample wiki articles for thelook_ecommerce tables.

Uses urllib (stdlib only) to POST directly to the fake-gcs JSON API.

Run: python3 seed_articles.py
"""
from __future__ import annotations

import urllib.parse
import urllib.request

GCS_ENDPOINT = "http://localhost:4443"
BUCKET = "telcopedia-local"


def upload(path: str, content: str) -> None:
    encoded_path = urllib.parse.quote(path, safe="")
    url = f"{GCS_ENDPOINT}/upload/storage/v1/b/{BUCKET}/o?uploadType=media&name={encoded_path}"
    data = content.encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "text/plain; charset=utf-8"},
    )
    with urllib.request.urlopen(req) as resp:
        resp.read()  # consume response
    print(f"  ✓  {path}")

ARTICLES: dict[str, str] = {
    "tables/orders.md": """\
# orders

**Domain:** eCommerce | **Dataset:** `bigquery-public-data.thelook_ecommerce`

## What this table contains

The `orders` table is the central fact table for the TheLook Ecommerce dataset.
Each row represents a single customer order, capturing lifecycle status,
timestamps, and the link to the user who placed it. Orders can be in states
`Cancelled`, `Complete`, `Processing`, `Returned`, or `Shipped`.

## Key columns

| Column | Type | Description |
|--------|------|-------------|
| `order_id` | INTEGER | Primary key — unique order identifier |
| `user_id` | INTEGER | FK → [[users]] |
| `status` | STRING | Order lifecycle status |
| `gender` | STRING | Gender associated with the customer |
| `created_at` | TIMESTAMP | When the order was placed |
| `returned_at` | TIMESTAMP | When (if) the order was returned, else NULL |
| `shipped_at` | TIMESTAMP | Carrier pickup timestamp |
| `delivered_at` | TIMESTAMP | Delivery confirmation timestamp |
| `num_of_item` | INTEGER | Count of line-items in the order |

## Business rules

- `returned_at` is populated only when `status = 'Returned'`.
- `delivered_at` may lag `shipped_at` by 2–10 business days.
- Orders with `status = 'Processing'` have `shipped_at = NULL`.
- Each order belongs to exactly one user; users can have many orders.

## Common queries

```sql
-- Daily order volume and GMV
SELECT
  DATE(created_at) AS order_date,
  COUNT(*) AS orders,
  SUM(oi.sale_price) AS gmv
FROM `bigquery-public-data.thelook_ecommerce.orders` o
JOIN `bigquery-public-data.thelook_ecommerce.order_items` oi USING (order_id)
GROUP BY 1
ORDER BY 1 DESC;
```

```sql
-- Return rate by month
SELECT
  FORMAT_DATE('%Y-%m', created_at) AS month,
  COUNTIF(status = 'Returned') / COUNT(*) AS return_rate
FROM `bigquery-public-data.thelook_ecommerce.orders`
GROUP BY 1
ORDER BY 1;
```

## Gotchas

- `gender` on the orders table mirrors the user's gender at order time; it may
  differ from current user profile if data was backfilled.
- Filtering `status != 'Cancelled'` before joining to [[order_items]] avoids
  phantom revenue in GMV calculations.
- Partition by `created_at` (DAY). Always filter on `created_at` for
  cost-efficient scans.

## Related tables

- [[order_items]] — line-items for each order (1:many)
- [[users]] — customer who placed the order
- [[events]] — clickstream events leading up to the order

## Reliability

| Metric | Value |
|--------|-------|
| Freshness | Daily |
| Partition | `created_at` (DAY) |
| Row count | ~125 k |
| PII | `user_id` (indirect) |
""",

    "tables/order_items.md": """\
# order_items

**Domain:** eCommerce | **Dataset:** `bigquery-public-data.thelook_ecommerce`

## What this table contains

`order_items` is the line-item fact table. Each row is one product unit within
one order. A single `order_id` may appear many times — once per SKU purchased.
This is the primary table for revenue and margin analysis.

## Key columns

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER | Surrogate PK for the line item |
| `order_id` | INTEGER | FK → [[orders]] |
| `user_id` | INTEGER | FK → [[users]] (denormalised for convenience) |
| `product_id` | INTEGER | FK → [[products]] |
| `inventory_item_id` | INTEGER | FK → [[inventory_items]] |
| `status` | STRING | Line-item status (mirrors order status) |
| `created_at` | TIMESTAMP | When the line item was created |
| `shipped_at` | TIMESTAMP | Shipment timestamp |
| `delivered_at` | TIMESTAMP | Delivery timestamp |
| `returned_at` | TIMESTAMP | Return timestamp (NULL if not returned) |
| `sale_price` | FLOAT | Actual selling price (may differ from list price) |

## Business rules

- `sale_price` reflects any discounts applied at checkout; it is **not** the
  same as `products.retail_price`.
- `user_id` here is denormalised from the parent order. Always prefer joining
  through [[orders]] if you need order-level attributes.
- Cancellations appear as `status = 'Cancelled'` at the line-item level.

## Common queries

```sql
-- Top 10 products by revenue (last 90 days)
SELECT
  p.name,
  p.category,
  COUNT(*) AS units_sold,
  ROUND(SUM(oi.sale_price), 2) AS revenue
FROM `bigquery-public-data.thelook_ecommerce.order_items` oi
JOIN `bigquery-public-data.thelook_ecommerce.products` p USING (product_id)
WHERE oi.status NOT IN ('Cancelled', 'Returned')
  AND oi.created_at >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 90 DAY)
GROUP BY 1, 2
ORDER BY 4 DESC
LIMIT 10;
```

## Gotchas

- Always exclude `status IN ('Cancelled', 'Returned')` when computing revenue.
- The `sale_price` column uses FLOAT64; use `ROUND()` or `NUMERIC` casts for
  financial reporting to avoid floating-point drift.
- Partitioned on `created_at` (DAY).

## Related tables

- [[orders]] — parent order
- [[products]] — product details (name, category, brand)
- [[inventory_items]] — physical inventory unit
- [[users]] — buyer

## Reliability

| Metric | Value |
|--------|-------|
| Freshness | Daily |
| Partition | `created_at` (DAY) |
| Row count | ~300 k |
| PII | `user_id` (indirect) |
""",

    "tables/users.md": """\
# users

**Domain:** eCommerce | **Dataset:** `bigquery-public-data.thelook_ecommerce`

## What this table contains

`users` is the customer dimension table. Each row represents one registered
user of the TheLook Ecommerce platform. It includes demographics, geography,
and traffic-source attribution captured at registration.

## Key columns

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER | Primary key |
| `first_name` | STRING | First name (synthetic PII) |
| `last_name` | STRING | Last name (synthetic PII) |
| `email` | STRING | Email address (synthetic PII) |
| `age` | INTEGER | Age at registration |
| `gender` | STRING | Gender identity |
| `state` | STRING | US state |
| `city` | STRING | City |
| `country` | STRING | Country code |
| `zip` | STRING | Postal code |
| `latitude` | FLOAT | Geographic latitude |
| `longitude` | FLOAT | Geographic longitude |
| `traffic_source` | STRING | Acquisition channel (Email, Organic, Search, …) |
| `created_at` | TIMESTAMP | Account creation timestamp |

## Business rules

- All PII fields (`first_name`, `last_name`, `email`) are **synthetic** —
  generated by Faker. No real customer data is present.
- `traffic_source` represents the first-touch attribution channel.
- `country` values are mostly `'USA'` in this dataset.

## Common queries

```sql
-- User acquisition by channel and month
SELECT
  FORMAT_DATE('%Y-%m', created_at) AS cohort_month,
  traffic_source,
  COUNT(*) AS new_users
FROM `bigquery-public-data.thelook_ecommerce.users`
GROUP BY 1, 2
ORDER BY 1 DESC;
```

## Gotchas

- No `deleted_at` flag; users are never soft-deleted in this dataset.
- `age` is the age at account creation, **not** current age.
- Latitude/longitude are city-centroid approximations, not precise locations.

## Related tables

- [[orders]] — orders placed by this user
- [[events]] — web/app events attributed to this user

## Reliability

| Metric | Value |
|--------|-------|
| Freshness | Daily |
| Partition | `created_at` (DAY) |
| Row count | ~100 k |
| PII | Yes (synthetic) |
""",

    "tables/products.md": """\
# products

**Domain:** eCommerce | **Dataset:** `bigquery-public-data.thelook_ecommerce`

## What this table contains

The `products` dimension table describes every SKU available in the catalogue.
It is a slowly-changing snapshot; new products are appended but historical
prices are not versioned.

## Key columns

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER | PK — product identifier |
| `cost` | FLOAT | Wholesale cost |
| `category` | STRING | Top-level product category |
| `name` | STRING | Display name |
| `brand` | STRING | Brand name |
| `retail_price` | FLOAT | Listed retail price |
| `department` | STRING | Mens / Womens |
| `sku` | STRING | Stock-keeping unit code |
| `distribution_center_id` | INTEGER | FK → [[distribution_centers]] |

## Business rules

- Margin = `(retail_price - cost) / retail_price`. Typical gross margin is
  40–60 % in this synthetic dataset.
- `retail_price` is the list price; actual transaction price is in
  [[order_items]].`sale_price`.
- Each product is stocked at exactly one distribution centre.

## Common queries

```sql
-- Category margin analysis
SELECT
  category,
  AVG(retail_price) AS avg_retail,
  AVG(cost) AS avg_cost,
  AVG((retail_price - cost) / retail_price) AS avg_margin
FROM `bigquery-public-data.thelook_ecommerce.products`
GROUP BY 1
ORDER BY 4 DESC;
```

## Gotchas

- `cost` and `retail_price` are FLOAT64; apply `ROUND()` for financial outputs.
- No price-history table exists — `retail_price` reflects the latest value only.
- `sku` values are synthetic and not linked to any real product catalogue.

## Related tables

- [[order_items]] — purchase transactions for this product
- [[inventory_items]] — physical stock units
- [[distribution_centers]] — fulfilment warehouse

## Reliability

| Metric | Value |
|--------|-------|
| Freshness | Daily |
| Partition | None |
| Row count | ~29 k |
| PII | No |
""",

    "tables/inventory_items.md": """\
# inventory_items

**Domain:** eCommerce | **Dataset:** `bigquery-public-data.thelook_ecommerce`

## What this table contains

`inventory_items` tracks individual physical units of stock. Each row is one
item in a warehouse — either available, sold, or returned. This table bridges
the product catalogue and the fulfilment pipeline.

## Key columns

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER | PK — inventory unit ID |
| `product_id` | INTEGER | FK → [[products]] |
| `created_at` | TIMESTAMP | When the unit entered inventory |
| `sold_at` | TIMESTAMP | When the unit was sold (NULL if unsold) |
| `cost` | FLOAT | Unit acquisition cost |
| `product_category` | STRING | Denormalised category |
| `product_name` | STRING | Denormalised product name |
| `product_brand` | STRING | Denormalised brand |
| `product_retail_price` | FLOAT | Denormalised retail price |
| `product_department` | STRING | Denormalised department |
| `product_sku` | STRING | Denormalised SKU |
| `product_distribution_center_id` | INTEGER | Denormalised FK → [[distribution_centers]] |

## Business rules

- A unit is "available" when `sold_at IS NULL`.
- `cost` here may differ slightly from `products.cost` because it captures the
  purchase price at inbound receipt time.
- Denormalised product columns are snapshots from the time the item was received;
  they may drift from the current `products` record if prices change.

## Common queries

```sql
-- Current inventory value by category
SELECT
  product_category,
  COUNT(*) AS units_on_hand,
  ROUND(SUM(cost), 2) AS inventory_cost_value
FROM `bigquery-public-data.thelook_ecommerce.inventory_items`
WHERE sold_at IS NULL
GROUP BY 1
ORDER BY 3 DESC;
```

## Gotchas

- Joining `inventory_items` to `order_items` via `inventory_item_id` gives a
  precise item-level COGS match; avoid joining through `product_id` alone.
- `created_at` partition — always include a date filter for cost-efficiency.

## Related tables

- [[products]] — product master
- [[order_items]] — the transaction that consumed this unit
- [[distribution_centers]] — originating warehouse

## Reliability

| Metric | Value |
|--------|-------|
| Freshness | Daily |
| Partition | `created_at` (DAY) |
| Row count | ~500 k |
| PII | No |
""",

    "tables/events.md": """\
# events

**Domain:** eCommerce | **Dataset:** `bigquery-public-data.thelook_ecommerce`

## What this table contains

The `events` table is the clickstream fact table. Each row is a single web or
app event (page view, product interaction, cart action, purchase funnel step)
attributed to a user session. It is the highest-volume table in the dataset.

## Key columns

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER | Surrogate PK |
| `user_id` | INTEGER | FK → [[users]] (NULL for anonymous sessions) |
| `sequence_number` | INTEGER | Event position within a session |
| `session_id` | STRING | Session identifier |
| `created_at` | TIMESTAMP | Event timestamp |
| `ip_address` | STRING | Client IP (synthetic) |
| `city` | STRING | Derived from IP |
| `state` | STRING | Derived from IP |
| `postal_code` | STRING | Derived from IP |
| `browser` | STRING | User-agent browser |
| `traffic_source` | STRING | Referring channel |
| `uri` | STRING | Page or endpoint path |
| `event_type` | STRING | `home`, `department`, `product`, `cart`, `purchase`, `cancel` |

## Business rules

- `user_id` is NULL for pre-login / anonymous sessions.
- `event_type = 'purchase'` does **not** guarantee an order was placed — check
  [[orders]] for confirmed transactions.
- `sequence_number` resets to 1 at the start of each `session_id`.

## Common queries

```sql
-- Funnel drop-off analysis
SELECT
  event_type,
  COUNT(DISTINCT session_id) AS sessions
FROM `bigquery-public-data.thelook_ecommerce.events`
WHERE created_at >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 DAY)
GROUP BY 1
ORDER BY 2 DESC;
```

## Gotchas

- This is the largest table (~4 M+ rows). Always partition-prune with
  `created_at` filters.
- Anonymous sessions (`user_id IS NULL`) represent ~30 % of traffic.
- `ip_address` is synthetic and does **not** reflect real geolocation.

## Related tables

- [[users]] — authenticated user (when not anonymous)
- [[orders]] — downstream conversion events

## Reliability

| Metric | Value |
|--------|-------|
| Freshness | Daily |
| Partition | `created_at` (DAY) |
| Row count | ~4 M |
| PII | `user_id`, `ip_address` (both synthetic) |
""",

    "tables/distribution_centers.md": """\
# distribution_centers

**Domain:** eCommerce | **Dataset:** `bigquery-public-data.thelook_ecommerce`

## What this table contains

`distribution_centers` is a small reference / dimension table listing the
fulfilment warehouses used by TheLook Ecommerce. Products and inventory items
are linked to the distribution centre that stocks them.

## Key columns

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER | PK |
| `name` | STRING | Human-readable centre name |
| `latitude` | FLOAT | Warehouse latitude |
| `longitude` | FLOAT | Warehouse longitude |

## Business rules

- There are 10 distribution centres in the dataset, spread across the US.
- No capacity or utilisation data is available — this is purely a location
  reference table.
- Joins to [[products]] and [[inventory_items]] via `distribution_center_id`.

## Common queries

```sql
-- Inventory units per distribution centre
SELECT
  dc.name,
  COUNT(ii.id) AS units_on_hand
FROM `bigquery-public-data.thelook_ecommerce.distribution_centers` dc
LEFT JOIN `bigquery-public-data.thelook_ecommerce.inventory_items` ii
  ON ii.product_distribution_center_id = dc.id
  AND ii.sold_at IS NULL
GROUP BY 1
ORDER BY 2 DESC;
```

## Gotchas

- This is an unpartitioned, static reference table (< 20 rows).
- Latitude/longitude are approximate and should not be used for real routing.

## Related tables

- [[products]] — products stocked at this centre
- [[inventory_items]] — physical units held here

## Reliability

| Metric | Value |
|--------|-------|
| Freshness | Static |
| Partition | None |
| Row count | 10 |
| PII | No |
""",

    # ── Contexts ──────────────────────────────────────────────────────────────
    "contexts/revenue_analytics.md": """\
# revenue_analytics

**Type:** Context | **Domain:** eCommerce

## Purpose

The `revenue_analytics` context groups together the tables needed to answer
revenue, margin, and order-lifecycle questions. It is the primary context for
Finance and Growth analytics.

## Included tables

| Table | Role |
|-------|------|
| [[orders]] | Order header and lifecycle status |
| [[order_items]] | Line-item revenue (`sale_price`) |
| [[products]] | SKU attributes and cost |
| [[users]] | Customer demographic breakdown |

## Sample use cases

- Daily / weekly GMV dashboards
- Return-rate trending
- Category-level gross margin analysis
- Cohort LTV (lifetime value) calculations

## Canonical join path

```
orders
  └─ order_items  (order_id)
       └─ products (product_id)
users
  └─ orders (user_id)
```

## Notes

Exclude `status IN ('Cancelled', 'Returned')` at the `order_items` level for
all revenue metrics. For return-rate metrics, count returns at the [[orders]]
level rather than the line-item level to avoid double-counting multi-item
returns.
""",

    "contexts/customer_360.md": """\
# customer_360

**Type:** Context | **Domain:** eCommerce

## Purpose

The `customer_360` context provides a complete view of a customer: who they
are, how they were acquired, what they browse, and what they buy.

## Included tables

| Table | Role |
|-------|------|
| [[users]] | Customer identity and demographics |
| [[events]] | Clickstream and browsing behaviour |
| [[orders]] | Purchase history |
| [[order_items]] | Product-level purchase detail |

## Sample use cases

- Customer segmentation (RFM — Recency, Frequency, Monetary)
- Acquisition channel attribution
- Funnel analysis (browse → cart → purchase)
- Personalisation feature engineering

## Canonical join path

```
users
  ├─ events   (user_id)
  └─ orders   (user_id)
       └─ order_items (order_id)
```

## Notes

`events.user_id` is NULL for pre-login sessions. When building user-level
funnels, use `session_id` to attribute anonymous pre-login events to the user
who eventually authenticated in the same session.
""",

    # ── Concepts ──────────────────────────────────────────────────────────────
    "concepts/gmv.md": """\
# GMV (Gross Merchandise Value)

**Type:** Concept | **Domain:** eCommerce

## Definition

**Gross Merchandise Value (GMV)** is the total value of merchandise sold
through the platform in a given period, measured by the sum of `sale_price`
across all completed (non-cancelled, non-returned) line items.

## Formula

```
GMV = SUM(order_items.sale_price)
WHERE order_items.status NOT IN ('Cancelled', 'Returned')
```

## Important distinctions

| Term | Description |
|------|-------------|
| GMV | Total sale price of completed transactions |
| Net Revenue | GMV minus returns and refunds |
| Gross Margin | (sale_price − cost) / sale_price |

## Primary table

[[order_items]] via [[revenue_analytics]] context.

## Notes

GMV is a **top-of-funnel** vanity metric. Always report alongside **Net
Revenue** (GMV after returns) and **Gross Margin** to give a complete picture
of business health.
""",

    "concepts/return_rate.md": """\
# Return Rate

**Type:** Concept | **Domain:** eCommerce

## Definition

**Return Rate** is the percentage of orders (or order items) that are returned
by customers within the measurement period.

## Formula

```
Order-level:  COUNTIF(orders.status = 'Returned') / COUNT(orders.order_id)
Item-level:   COUNTIF(order_items.status = 'Returned') / COUNT(order_items.id)
```

## Primary tables

[[orders]], [[order_items]]

## Interpretation

- A return rate above 20 % at the category level may signal sizing or quality
  issues.
- Compare return rates by `traffic_source` (from [[users]]) to identify
  channels that attract low-quality demand.

## Notes

Use **order-level** return rate for executive reporting (avoids inflating the
metric for multi-item orders). Use **item-level** for category deep-dives.
""",

    # ── index ──────────────────────────────────────────────────────────────────
    "index.md": """\
# Telcopedia — eCommerce Wiki

Welcome to the Telcopedia knowledge base for the **TheLook Ecommerce** public
BigQuery dataset.

## What's in here

| Section | Articles | Description |
|---------|----------|-------------|
| [Tables](tables/index.md) | 7 | Core fact and dimension tables |
| [Contexts](contexts/index.md) | 2 | Curated table bundles for common use cases |
| [Concepts](concepts/index.md) | 2 | Business metric definitions |

## Quick start

1. Browse to [[orders]] to understand the order lifecycle.
2. Use the [[revenue_analytics]] context for GMV and margin queries.
3. Use the [[customer_360]] context for funnel and segmentation work.

## Dataset reference

- **BigQuery project:** `bigquery-public-data`
- **Dataset:** `thelook_ecommerce`
- **Tables:** 7 (orders, order_items, users, products, inventory_items, events, distribution_centers)
""",

    "tables/index.md": """\
# Tables

All core tables in the `thelook_ecommerce` dataset.

| Table | Description |
|-------|-------------|
| [[orders]] | Order header and lifecycle |
| [[order_items]] | Line-item revenue fact table |
| [[users]] | Customer dimension |
| [[products]] | SKU / product catalogue |
| [[inventory_items]] | Physical stock units |
| [[events]] | Clickstream / web events |
| [[distribution_centers]] | Fulfilment warehouses |
""",

    "contexts/index.md": """\
# Contexts

Pre-built table bundles for common analytics use cases.

| Context | Tables | Purpose |
|---------|--------|---------|
| [[revenue_analytics]] | orders, order_items, products, users | Revenue, margin, returns |
| [[customer_360]] | users, events, orders, order_items | Customer segmentation, funnels |
""",

    "concepts/index.md": """\
# Concepts

Business metric and terminology definitions.

| Concept | Summary |
|---------|---------|
| [[gmv]] | Gross Merchandise Value |
| [[return_rate]] | Percentage of orders returned |
""",
}


def main():
    print(f"Writing {len(ARTICLES)} articles to bucket '{BUCKET}' ...")
    for path, content in ARTICLES.items():
        upload(path, content)
    print("\nDone. Open http://localhost:8080/browse to explore the wiki.")


if __name__ == "__main__":
    main()
