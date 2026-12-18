# Price sheet and re-pricing

`tokenscope.prices` is an opt-in, offline price sheet. Nothing in the reports, JSON outputs, dashboard or MCP server uses it: weighted units stay a proxy, not billing.

- `SHEET` holds one entry per model: USD per 1M tokens for uncached input, cache read, 5-minute cache write, 1-hour cache write and output, plus `as_of` (the date it was read) and `source` (the page). Seeded 2026-12-18 from Anthropic's pricing page.
- A value that was not verified is `None`. `price(model, uncached=, cache_read=, cache_write_5m=, cache_write_1h=, output=)` returns USD, or **None, never 0**, when the model is not on the sheet, a counter is unknown, or a counter above 0 has no verified price. `claude-haiku-5-5` and `claude-mythos-5-2` have no verified output price yet, so a call with output tokens is not priced for them.
- `reprice_row(row)` prices one ledger row. It needs the cache-write TTL split (`cache_write_5m_tokens`, `cache_write_1h_tokens`; schema 4): a row whose split is unknown is not priced, because 1h writes cost 2x base input and 5m writes 1.25x.
- To update, add a new dated entry rather than editing an old number.

`tokenscope diagnose --ttl-split` weighs 1h cache writes at 2.0 (5m at the `cache_write` weight) where the split is known. Without the flag writes stay flat at 1.25.
