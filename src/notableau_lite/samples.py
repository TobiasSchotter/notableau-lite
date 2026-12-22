from __future__ import annotations

import csv
import io
import random
from datetime import UTC, datetime, timedelta

from notableau_lite.store import AnalyticsStore


def load_support_tickets_sample(store: AnalyticsStore) -> dict:
    """Generate 60 days of realistic SaaS support ticket data for instant testing."""
    rng = random.Random(42)
    now = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    sources = ["email", "web_chat", "slack", "phone", "api"]
    source_weights = [0.34, 0.28, 0.16, 0.12, 0.10]
    priorities = ["low", "medium", "high", "urgent"]
    priority_weights = [0.30, 0.45, 0.19, 0.06]
    categories = ["billing", "bug", "feature_request", "onboarding", "auth_sso"]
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
            "status",
            "resolution_hours",
            "csat_score",
        ]
    )

    tid = 1000
    for days_ago in range(59, -1, -1):
        day = now - timedelta(days=days_ago)
        is_weekend = day.weekday() >= 5
        # Slight upward trend + realistic weekday/weekend rhythm + spike 10 days ago
        base = 12 if is_weekend else 34
        if days_ago in {10, 11}:
            base += 22
        count = max(5, int(rng.gauss(base, 5)))
        for _ in range(count):
            tid += 1
            src = rng.choices(sources, weights=source_weights, k=1)[0]
            prio = rng.choices(priorities, weights=priority_weights, k=1)[0]
            cat = rng.choice(categories)
            status = rng.choice(statuses) if days_ago < 5 else "resolved"
            res_hrs = round(max(0.4, rng.gauss(3.5 if prio in {"high", "urgent"} else 14.0, 4.0)), 1)
            csat = rng.choices([5, 4, 3, 2, 1], weights=[0.48, 0.28, 0.13, 0.07, 0.04], k=1)[0]
            writer.writerow(
                [
                    f"TKT-{tid}",
                    day.strftime("%Y-%m-%d"),
                    src,
                    prio,
                    cat,
                    status,
                    res_hrs,
                    csat,
                ]
            )

    return store.ingest_pasted_csv(
        table_name="support_tickets",
        csv_text=buf.getvalue(),
        description="60 days of SaaS support tickets by ticket_source, priority, category, resolution_hours, and CSAT.",
    )


def load_ecommerce_sample(store: AnalyticsStore) -> list[dict]:
    """Generate linked customers + orders tables to demonstrate multi-table JOIN queries."""
    rng = random.Random(99)
    now = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    countries = ["DE", "AT", "CH", "NL", "FR", "US"]
    segments = ["consumer", "pro", "enterprise"]

    cust_buf = io.StringIO()
    cw = csv.writer(cust_buf)
    cw.writerow(["customer_id", "country", "segment", "signup_date"])
    for cid in range(1, 151):
        signup = now - timedelta(days=rng.randint(15, 365))
        cw.writerow(
            [
                cid,
                rng.choices(countries, weights=[0.38, 0.12, 0.12, 0.12, 0.11, 0.15], k=1)[0],
                rng.choices(segments, weights=[0.6, 0.28, 0.12], k=1)[0],
                signup.strftime("%Y-%m-%d"),
            ]
        )

    ord_buf = io.StringIO()
    ow = csv.writer(ord_buf)
    ow.writerow(["order_id", "customer_id", "order_date", "product_line", "channel", "revenue_eur"])
    products = ["Road Bikes", "Gravel Bikes", "Wheelsets", "Apparel", "Accessories"]
    channels = ["direct_web", "organic_search", "paid_ads", "partner"]
    for oid in range(1, 901):
        cid = rng.randint(1, 150)
        odate = now - timedelta(days=rng.randint(0, 89))
        prod = rng.choices(products, weights=[0.18, 0.24, 0.15, 0.23, 0.20], k=1)[0]
        price_map = {
            "Road Bikes": (2400, 6500),
            "Gravel Bikes": (1800, 4800),
            "Wheelsets": (700, 2100),
            "Apparel": (65, 290),
            "Accessories": (25, 180),
        }
        lo, hi = price_map[prod]
        rev = round(rng.uniform(lo, hi), 2)
        ow.writerow(
            [
                f"ORD-{oid:04d}",
                cid,
                odate.strftime("%Y-%m-%d"),
                prod,
                rng.choice(channels),
                rev,
            ]
        )

    p1 = store.ingest_pasted_csv(
        table_name="customers",
        csv_text=cust_buf.getvalue(),
        description="Customer directory with country, segment, and signup_date (joins to orders.customer_id).",
    )
    p2 = store.ingest_pasted_csv(
        table_name="orders",
        csv_text=ord_buf.getvalue(),
        description="90 days of bike-shop orders with revenue_eur, product_line, and channel (joins to customers.customer_id).",
    )
    return [p1, p2]
