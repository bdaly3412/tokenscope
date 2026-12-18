"""Dated per-model price sheet and opt-in re-pricing of ledger counters, in USD. No network, nothing is looked up.

Opt-in on purpose: the reports' weighted units are a proxy and stay as they are. Here a price exists only where it was
verified; every entry carries the date and the page it was read from. A model, or a price component, without a verified
value is unknown: ``price`` returns None and never 0. Prices are per 1M tokens. Update the sheet by adding a new
dated entry, not by editing an old one: a number is only as good as its ``as_of`` date.
"""

import re
from dataclasses import dataclass

ANTHROPIC = 'https://platform.claude.com/docs/en/about-claude/pricing'


@dataclass(frozen=True)
class Price:
    as_of: str
    source: str
    uncached: float | None  # base input
    cache_write_5m: float | None
    cache_write_1h: float | None
    cache_read: float | None
    output: float | None
    note: str = ''


SHEET = {
    'claude-sonnet-5-5': Price('2026-12-18', ANTHROPIC, 2.0, 2.5, 4.0, 0.10, 10.0),
    'claude-opus-5-5': Price('2026-12-18', ANTHROPIC, 4.0, 5.0, 8.0, 0.20, 20.0),
    # Output price not verified: unknown, so a haiku call that produced output tokens is not priced.
    'claude-haiku-5-5': Price('2026-12-18', ANTHROPIC, 0.10, 0.125, 0.20, 0.01, None, 'prompts up to 100k tokens'),
    # Model id and output price not verified (the id is as given with the prices; confirm it before relying on it).
    'claude-mythos-5-2': Price('2026-12-18', ANTHROPIC, 8.0, 10.0, 16.0, 0.20, None, 'also sold as fable 5.2'),
}
COUNTERS = ('uncached', 'cache_read', 'cache_write_5m', 'cache_write_1h', 'output')


def lookup(model):
    """The sheet entry for a model id (case, dots/dashes, a provider prefix and a trailing -YYYYMMDD ignored), or None."""
    if type(model) is not str:
        return None
    key = re.sub(r'-\d{8}$', '', model.lower().rsplit('/', 1)[-1].replace('.', '-'))
    return SHEET.get(key)


def price(model, **counters):
    """USD for token counters ``uncached``, ``cache_read``, ``cache_write_5m``, ``cache_write_1h``, ``output``, or None
    when the model is not on the sheet, a counter is unknown (None), or a counter above 0 has no verified price."""
    entry = lookup(model)
    if entry is None or set(counters) != set(COUNTERS):
        return None
    total = 0.0
    for name in COUNTERS:
        tokens, rate = counters[name], getattr(entry, name)
        if type(tokens) is not int or tokens < 0:
            return None
        if tokens and rate is None:
            return None
        total += tokens * (rate or 0.0) / 1_000_000
    return total


def reprice_row(row):
    """USD for one ledger row (a dict with the ``requests`` columns), or None when it cannot be priced exactly: unknown
    model, usage not reported, or a cache write whose 5m/1h split is unknown (a split of 0 writes needs none)."""
    inp, out, read, write = (row.get(k) for k in ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens'))
    if None in (inp, out, read, write):
        return None
    five, hour = row.get('cache_write_5m_tokens'), row.get('cache_write_1h_tokens')
    if write == 0:
        five = hour = 0
    if five is None or hour is None or inp - read - write < 0:
        return None
    return price(row.get('model'), uncached=inp - read - write, cache_read=read, cache_write_5m=five,
                 cache_write_1h=hour, output=out)
