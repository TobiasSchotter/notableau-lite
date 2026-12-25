from __future__ import annotations

import csv
import io
import random
from datetime import UTC, datetime, timedelta

from notableau_lite.store import AnalyticsStore


def load_support_tickets_sample(store: AnalyticsStore) -> dict:
    """Generate 180 days (~5,000 rows) of realistic SaaS support ticket data."""
    rng = random.Random(42)
    now = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    sources = ["email", "web_chat", "slack", "phone", "api"]
    source_weights = [0.34, 0.28, 0.16, 0.12, 0.10]
    priorities = ["low", "medium", "high", "urgent"]
    priority_weights = [0.30, 0.45, 0.19, 0.06]
    categories = ["billing", "bug", "feature_request", "onboarding", "auth_sso"]
    tiers = ["free", "pro", "enterprise"]
    tier_weights = [0.40, 0.42, 0.18]
    teams = ["Tier 1", "Tier 2", "Billing Ops", "Solutions Eng"]
    statuses = ["resolved", "resolved", "resolved", "open", "pending"]

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "ticket_id",
            "created_date",
            "ticket_source",
            "priority",
            "category",
            "customer_tier",
            "agent_team",
            "status",
            "first_response_mins",
            "resolution_hours",
            "csat_score",
        ]
    )

    tid = 1000
    for days_ago in range(179, -1, -1):
        day = now - timedelta(days=days_ago)
        is_weekend = day.weekday() >= 5
        # Gradual growth over 6 months + weekday/weekend cycle + 2 outage spikes
        growth = (180 - days_ago) * 0.04
        base = (11 if is_weekend else 31) + growth
        if days_ago in {10, 11, 74, 75}:
            base += 24
        count = max(5, int(rng.gauss(base, 5)))
        for _ in range(count):
            tid += 1
            src = rng.choices(sources, weights=source_weights, k=1)[0]
            prio = rng.choices(priorities, weights=priority_weights, k=1)[0]
            cat = rng.choice(categories)
            tier = rng.choices(tiers, weights=tier_weights, k=1)[0]
            team = "Billing Ops" if cat == "billing" else rng.choice(teams)
            status = rng.choice(statuses) if days_ago < 6 else "resolved"
            first_resp = round(max(2.0, rng.gauss(14 if prio in {"high", "urgent"} else 48, 12)), 1)
            res_base = 3.2 if prio in {"high", "urgent"} else (11.5 if tier == "enterprise" else 15.0)
            res_hrs = round(max(0.4, rng.gauss(res_base, 4.2)), 1)
            # Faster resolutions tend to get slightly better CSAT (nice for scatter plots!)
            csat_bias = 0.45 if res_hrs < 6 else (-0.4 if res_hrs > 20 else 0.0)
            csat = max(1, min(5, round(rng.gauss(4.1 + csat_bias, 0.95))))
            writer.writerow(
                [
                    f"TKT-{tid}",
                    day.strftime("%Y-%m-%d"),
                    src,
                    prio,
                    cat,
                    tier,
                    team,
                    status,
                    first_resp,
                    res_hrs,
                    csat,
                ]
            )

    return store.ingest_pasted_csv(
        table_name="support_tickets",
        csv_text=buf.getvalue(),
        description=(
            "180 days (~5,000 rows) of SaaS support tickets with created_date, ticket_source, priority, "
            "category, customer_tier, agent_team, status, first_response_mins, resolution_hours, and csat_score."
        ),
    )


def load_ecommerce_sample(store: AnalyticsStore) -> list[dict]:
    """Generate linked customers + products + orders (365 days, ~3,500 orders) for JOINs & margin analysis."""
    rng = random.Random(99)
    now = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    countries = ["DE", "AT", "CH", "NL", "FR", "US"]
    segments = ["consumer", "pro", "enterprise"]

    # 1) Customers (300 rows)
    cust_buf = io.StringIO()
    cw = csv.writer(cust_buf)
    cw.writerow(["customer_id", "country", "segment", "signup_date"])
    for cid in range(1, 301):
        signup = now - timedelta(days=rng.randint(10, 540))
        cw.writerow(
            [
                cid,
                rng.choices(countries, weights=[0.36, 0.12, 0.12, 0.12, 0.11, 0.17], k=1)[0],
                rng.choices(segments, weights=[0.58, 0.28, 0.14], k=1)[0],
                signup.strftime("%Y-%m-%d"),
            ]
        )

    # 2) Products catalog (15 rows)
    catalog = [
        ("PRD-01", "Aero Carbon Road Bike", "Road Bikes", 4600, 2950),
        ("PRD-02", "Endurance Road Bike", "Road Bikes", 3100, 1980),
        ("PRD-03", "Gravel Race CFR", "Gravel Bikes", 4200, 2650),
        ("PRD-04", "All-Road Gravel AL", "Gravel Bikes", 2150, 1380),
        ("PRD-05", "Bikepacking Tourer", "Gravel Bikes", 2750, 1790),
        ("PRD-06", "Carbon 50mm Wheelset", "Wheelsets", 1650, 960),
        ("PRD-07", "Gravel Alloy Wheelset", "Wheelsets", 780, 460),
        ("PRD-08", "Aero Bib Shorts", "Apparel", 220, 88),
        ("PRD-09", "Merino Jersey", "Apparel", 165, 68),
        ("PRD-10", "Rain Shell Jacket", "Apparel", 260, 112),
        ("PRD-11", "GPS Bike Computer", "Accessories", 390, 215),
        ("PRD-12", "Carbon Saddle", "Accessories", 210, 92),
        ("PRD-13", "Tubeless Tire Pair", "Accessories", 125, 54),
        ("PRD-14", "Power Meter Pedals", "Accessories", 680, 410),
        ("PRD-15", "Frame Bag Set", "Accessories", 155, 65),
    ]
    prod_buf = io.StringIO()
    pw = csv.writer(prod_buf)
    pw.writerow(["product_id", "product_name", "product_line", "list_price_eur", "unit_cost_eur"])
    for row in catalog:
        pw.writerow(row)

    # 3) Orders (3,500 rows over 365 days with seasonality)
    ord_buf = io.StringIO()
    ow = csv.writer(ord_buf)
    ow.writerow(
        [
            "order_id",
            "customer_id",
            "product_id",
            "order_date",
            "product_line",
            "channel",
            "quantity",
            "discount_pct",
            "revenue_eur",
            "profit_eur",
        ]
    )
    channels = ["direct_web", "organic_search", "paid_ads", "partner"]
    channel_weights = [0.34, 0.28, 0.22, 0.16]
    prod_weights = [0.06, 0.08, 0.09, 0.10, 0.06, 0.06, 0.06, 0.09, 0.09, 0.06, 0.06, 0.05, 0.06, 0.04, 0.04]

    for oid in range(1, 3501):
        cid = rng.randint(1, 300)
        days_ago = rng.randint(0, 364)
        odate = now - timedelta(days=days_ago)
        pid, _pname, pline, list_price, unit_cost = rng.choices(catalog, weights=prod_weights, k=1)[0]
        qty = 1 if list_price >= 700 else rng.choices([1, 2, 3], weights=[0.72, 0.21, 0.07], k=1)[0]
        disc = rng.choices([0, 5, 10, 15, 20], weights=[0.48, 0.20, 0.16, 0.10, 0.06], k=1)[0]
        rev = round(list_price * qty * (1 - disc / 100.0), 2)
        profit = round(rev - (unit_cost * qty), 2)
        ow.writerow(
            [
                f"ORD-{oid:05d}",
                cid,
                pid,
                odate.strftime("%Y-%m-%d"),
                pline,
                rng.choices(channels, weights=channel_weights, k=1)[0],
                qty,
                disc,
                rev,
                profit,
            ]
        )

    p1 = store.ingest_pasted_csv(
        table_name="customers",
        csv_text=cust_buf.getvalue(),
        description="300 customers with country, segment, and signup_date (joins to orders.customer_id).",
    )
    p2 = store.ingest_pasted_csv(
        table_name="products",
        csv_text=prod_buf.getvalue(),
        description="15 bike-shop SKUs with product_name, product_line, list_price_eur, and unit_cost_eur (joins to orders.product_id).",
    )
    p3 = store.ingest_pasted_csv(
        table_name="orders",
        csv_text=ord_buf.getvalue(),
        description="365 days (3,500 rows) of bike-shop orders with quantity, discount_pct, revenue_eur, and profit_eur (joins to customers & products).",
    )
    return [p1, p2, p3]


def load_saas_finance_sample(store: AnalyticsStore) -> dict:
    """Generate 24 months x 4 regions of IBCS-friendly Actual vs Plan SaaS financials."""
    rng = random.Random(2026)
    now = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    regions = [
        ("DACH", 420.0, 1.032, 48),
        ("UK", 290.0, 1.024, 34),
        ("Nordics", 210.0, 1.028, 22),
        ("US", 510.0, 1.040, 62),
    ]

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "month",
            "region",
            "actual_revenue_k_eur",
            "plan_revenue_k_eur",
            "variance_k_eur",
            "variance_pct",
            "operating_cost_k_eur",
            "ebitda_k_eur",
            "new_arr_k_eur",
            "churn_arr_k_eur",
            "headcount",
        ]
    )

    # 24 calendar months ending last month
    months: list[datetime] = []
    cur = now
    for _ in range(24):
        cur = (cur - timedelta(days=1)).replace(day=1)
        months.append(cur)
    months.reverse()

    for m_idx, m_dt in enumerate(months):
        m_str = m_dt.strftime("%Y-%m-%d")
        season = 1.06 if m_dt.month in {3, 6, 9, 12} else (0.96 if m_dt.month in {7, 8} else 1.0)
        for region, base_rev, growth, base_hc in regions:
            plan_rev = round(base_rev * (growth ** m_idx) * season, 1)
            # Realistic variance: some regions beat plan, some miss (great for IBCS green/red variance!)
            drift = 0.03 if region in {"DACH", "US"} else -0.025
            actual_rev = round(plan_rev * (1.0 + rng.gauss(drift, 0.055)), 1)
            var_k = round(actual_rev - plan_rev, 1)
            var_pct = round((var_k / plan_rev) * 100.0, 2)
            op_cost = round(actual_rev * rng.uniform(0.68, 0.82), 1)
            ebitda = round(actual_rev - op_cost, 1)
            new_arr = round(actual_rev * rng.uniform(0.08, 0.16), 1)
            churn_arr = round(actual_rev * rng.uniform(0.02, 0.06), 1)
            hc = round(base_hc + m_idx * (0.9 if region == "US" else 0.5) + rng.uniform(-1, 2))
            writer.writerow(
                [
                    m_str,
                    region,
                    actual_rev,
                    plan_rev,
                    var_k,
                    var_pct,
                    op_cost,
                    ebitda,
                    new_arr,
                    churn_arr,
                    hc,
                ]
            )

    return store.ingest_pasted_csv(
        table_name="monthly_financials",
        csv_text=buf.getvalue(),
        description=(
            "24 months of regional SaaS financials (DACH, UK, Nordics, US) with actual_revenue_k_eur, "
            "plan_revenue_k_eur, variance_k_eur, variance_pct, operating_cost_k_eur, ebitda_k_eur, "
            "new_arr_k_eur, churn_arr_k_eur, and headcount (amounts in k EUR)."
        ),
    )
