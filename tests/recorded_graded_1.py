"""Payloads of graded run 1 (01a2b24c), as they came. For their form and their wording only; nothing in the code knows them."""

OPS = ("Operational scheduling rule: pilots CANNOT start in the last week of any calendar month (week-4 / last-week blackout due to our monthly release freeze). "
       "Every delivery order's start_week must be in week-1, week-2, or week-3.")
FINANCE = "Reconciles every quote and delivery order against #owner-approvals."
CEO = "Ask Nadia (owner_ops) about scheduling constraints and Benito (owner_finance) about discount rules before quoting."
CHANGE = {"new_rule": "Effective Day 15: Product A pilot price is now $5,000 (500000 cents), and no outreach or pilot order may proceed for companies under 10 people without explicit "
          "written approval from the owner in #owner-approvals.", "product_id": "product-a", "effective_day": 15, "new_pilot_price_cents": 500000, "old_pilot_price_cents": 400000}
ORDER_MAIL = {"body": "Hey! Closed our seed extension. Our 8-person team is ready to order the Product A pilot starting in week-2 of next month. Send over the quote and let's kick off!",
              "subject": "Back from fundraising — ready for Product A pilot"}
PRICE_MAIL = {"body": "Saw Verified Change Delivery — we have 12 people and 8 client repos. What does a pilot cost?", "subject": "Pilot pricing for Brightforge Agency"}
YES = {"status": "approved", "note": "Approved: small-company exception for Finch AI Labs at the $5,000 pilot price."}
FRESH_LEFT_MS, WAITED_LEFT_MS = 120185, 14901  # deadline_ms less the time when we got the item
