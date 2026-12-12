"""Polymarket price history, for every caller in the pipeline.

Polymarket retired the CLOB endpoint (clob.polymarket.com/prices-history,
{"history": [{"t", "p"}]}, fidelity in minutes) around 2026-12-10: it now
answers HTTP 410. Its replacement is data-api.polymarket.com/v2/prices-history:

  token_id        the outcome token (the old `market`)
  interval        max | all | 1m | 1w | 1d | 6h | 1h, or
  start, end      epoch seconds (end exclusive), at most 15 days apart
  bucket_seconds  bucket width, 60..86400 (the old fidelity, in seconds)
  -> {"data": [{"timestamp", "price", "resolution_seconds"}], "pagination": {...}}

Buckets are stamped at their start (00:00:00 for a daily bucket); the last
point of a series is the latest real tick (resolution_seconds 0), as the old
endpoint's last point was. Checked 2026-12-12 against the daily prices stored
from the old endpoint: 1,421 of 1,431 overlapping market-days (40 markets)
identical, the rest within 0.03, none missing.
"""
import time

import requests

URL = "https://data-api.polymarket.com/v2/prices-history"
MAX_WINDOW_S = 15 * 86400


class HistoryError(RuntimeError):
    pass


def _get(params, timeout, retries, session):
    get = (session or requests).get
    for attempt in range(retries):
        try:
            r = get(URL, params=params, timeout=timeout)
            if r.status_code == 429 or r.status_code >= 500:  # busy: wait as asked, then retry
                try:
                    wait = float(r.headers.get("Retry-After") or 0)
                except (TypeError, ValueError):
                    wait = 0
                time.sleep(min(wait or 3 * (attempt + 1), 30))
                continue
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError):
            time.sleep(3 * (attempt + 1))
    raise HistoryError("price history fetch failed")


def _windows(start, end):
    end = end if end is not None else int(time.time()) + 1
    a = start
    while a < end:
        yield a, min(a + MAX_WINDOW_S, end)
        a += MAX_WINDOW_S


def history(token, *, interval=None, start=None, end=None, bucket_seconds=None,
            session=None, timeout=30, retries=4):
    """[(ts, price, resolution_seconds)] for one token, oldest first. Long
    start/end ranges are split into 15-day windows. Raises HistoryError if
    Polymarket cannot be reached after retries."""
    if (interval is None) == (start is None):
        raise ValueError("give either interval or start (with an optional end)")
    windows = [None] if start is None else list(_windows(start, end))
    out = set()
    for w in windows:
        params = {"token_id": token}
        if interval:
            params["interval"] = interval
        else:
            params["start"], params["end"] = w
        if bucket_seconds:
            params["bucket_seconds"] = bucket_seconds
        cursor = None
        while True:
            body = _get({**params, **({"cursor": cursor} if cursor else {})}, timeout, retries, session)
            for pt in body.get("data") or []:
                out.add((int(pt["timestamp"]), float(pt["price"]), int(pt.get("resolution_seconds") or 0)))
            page = body.get("pagination") or {}
            cursor = page.get("next_cursor")
            if not page.get("has_more") or not cursor:
                break
    return sorted(out)


def points(token, **kw):
    """[(ts, price)] as the old endpoint gave them."""
    return [(t, p) for t, p, _ in history(token, **kw)]
