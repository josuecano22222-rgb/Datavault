# Performance: what is measured, what is assumed

Numbers in this file are labelled the same way the audit labels them — **measured**, **derived**, or
**assumed** — because a performance claim nobody can reproduce is a guess with a decimal point.

## What was measured, and where

| Measurement | Value | Method |
| --- | --- | --- |
| Export encoding, 10,000 rows, CSV | **~54 ms** median (53.2 ms min) | `python3 scripts/export_benchmark.py` |
| Export encoding, 10,000 rows, JSON | **~22 ms** median | same |
| Export encoding, 10,000 rows, XLSX | **~1.0 s** median, 361 KB → 482 KB as base64 | same |
| Search page, statements per request | **2** (one count, one page) for any page size | `test_search_permissions.py::test_a_page_costs_a_fixed_number_of_queries` |
| Value lookups per request | **1 batch per 200 value names** (450 rows → 200+200+50) | same |
| Workspace cold paint demand | **1 document + 6 counts + 4 chart calls** | `test_desk_surfaces.py::test_the_first_paint_asks_for_six_counts_and_four_charts` |
| Row-level import throughput | ~25 rows/s single lane (1,107,666 rows in ~6 min 19 s) | operator run reported earlier in this project — **measured elsewhere**, not re-measured here |

The export benchmark runs on Python 3.11.2, 2 vCPU (Intel Xeon @ 2.60 GHz), against the encoders in
`datavault/export_utils.py` (`csv_content`, `xlsx_bytes`) and `json.dumps`. Its 10,000 rows carry the
branches that cost time: formula-like text (`=SUM(A1:A9)`), a control character inside a password,
Arabic identifiers, and long URLs. It measures **encoding only** — no database, no HTTP, no
row-permission layer — so a real export is slower than these numbers by whatever the query and the
network cost.

Reproduce any of it:

```bash
python3 scripts/export_benchmark.py                    # the table above, 10,000 rows
python3 scripts/export_benchmark.py --rows 20000 --repeat 5
python3 -m pytest datavault/tests/test_search_permissions.py -q
```

## The 10,000-row export ceiling (PERF-001)

`export_search_results` refuses `max_rows` above 10,000 (`api/exports.py`), and XLSX is base64-encoded
to travel through Frappe's JSON API. At the measured 8-column width that is a bounded ~1 s of CPU and
a 482 KB payload; payload size scales with how much text the selected columns hold, which is why the
bound is on rows and not on bytes. The README's export table now states the ceiling and the measured
cost instead of implying it.

## Cold paint (PERF-002)

The workspace is a single document (14.3 KB, 37 blocks) but it asks for ten more round trips: six
`frappe.client.get_count` calls for the number cards, and four chart data calls. Each count is a
permission-checked `COUNT` and Frappe caches the result per session, so the cost is a cold cache, not
a steady state. Two things follow, and both are now enforced rather than remembered:

- the card and chart counts are pinned by a test, so a seventh card is a deliberate decision;
- `exact_total=0` exists for search (`SearchEngine.execute`), where a capped count is worth the
  approximation. It is **not** applied to the number cards: a card that says "1000+" instead of the
  real number would be wrong in the one place an operator looks for a total.

## Query budget (PERF-003)

A search page costs exactly two statements — one `COUNT`, one page — plus one batched lookup per
value column on that page, chunked at 200 names so an export can never build one giant `IN` list.
The budget is asserted, so an accidental per-row query fails the build instead of a production site.

## Not measured here

- End-to-end import lane throughput on this build (the ~25 rows/s figure is older operator evidence).
- Search latency against a large PostgreSQL corpus with `pg_trgm` (CI's "Measure Search Performance"
  step reports it without enforcing a limit; shared runners are too noisy for a pass/fail bar).
- Desk front-end render time for the workspace on a low-end machine.

Each of those needs a bench with production-sized data; guessing them would be exactly what this
document is meant to avoid.
