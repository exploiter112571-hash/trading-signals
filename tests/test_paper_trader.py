"""pm_paper_trader.py: rule timing and the order lifecycle, against a fake
broker and a temporary signals.db (no Gateway, no network)."""
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pm_paper_trader as pt  # noqa: E402

D = date.fromisoformat
MON = D("2027-01-04")
WEEKS = [MON + timedelta(days=i) for i in range(21) if (MON + timedelta(days=i)).weekday() < 5]


def test_constants_match_the_frozen_rule():
    src = (Path(pt.__file__).parent / "pm_daily_signal.py").read_text()
    assert f'RULE_VERSION = "{pt.RULE_VERSION}"' in src
    assert f"RULE_HOLD_DAYS = {pt.HOLD_DAYS}" in src
    assert "long BNO" in src and "long XLE" in src and pt.LEGS == ["BNO", "XLE"]


def test_entry_is_next_session_and_late_entries_are_missed():
    days = WEEKS[:2]  # Mon, Tue known; today Tue
    assert pt.entry_action(MON, days, WEEKS[1], True) == ("place", WEEKS[1])
    assert pt.entry_action(MON, days, WEEKS[1], False) == ("missed", WEEKS[1])  # past the MOC cutoff
    assert pt.entry_action(MON, WEEKS[:3], WEEKS[2], True) == ("missed", WEEKS[1])  # PC was off Tue
    assert pt.entry_action(WEEKS[4], WEEKS[:5], D("2027-01-09"), False) == ("wait", None)  # Fri signal, Sat


def test_exit_on_fifth_session_or_first_chance_after():
    assert pt.session_after(WEEKS[1], WEEKS, pt.HOLD_DAYS) == WEEKS[6]
    assert pt.exit_action(WEEKS[6], WEEKS[5], True) == ("wait", False)
    assert pt.exit_action(WEEKS[6], WEEKS[6], True) == ("place", False)
    assert pt.exit_action(WEEKS[6], WEEKS[7], True) == ("place", True)
    assert pt.exit_action(WEEKS[6], WEEKS[7], False) == ("wait", False)


def test_one_position_at_a_time_like_track_record():
    rows = [{"signal_day": "2027-01-04", "status": "closed", "exit_due": "2027-01-12"}]
    assert pt.is_busy("2027-01-08", rows)
    assert not pt.is_busy("2027-01-12", rows)  # signal on the exit day is allowed
    assert pt.is_busy("2027-01-08", [dict(rows[0], exit_due=None)])
    assert pt.is_busy("2027-01-08", [dict(rows[0], status="missed")])  # a missed trade still blocks
    assert not pt.is_busy("2027-01-08", [dict(rows[0], status="skipped")])


def test_sizing_and_stop():
    assert pt.shares_for(60.03) == 166
    assert pt.stop_for(60.00) == 52.80


# --- lifecycle with a fake broker ------------------------------------------

class FakeTrade:
    def __init__(self, order, status="PreSubmitted"):
        self.order = order
        self.orderStatus = SimpleNamespace(status=status)
        self.log = []


class FakeBroker:
    accepted = staticmethod(pt.Broker.accepted)
    why = staticmethod(pt.Broker.why)

    def __init__(self):
        self.days, self.today, self.can_place = [], None, True
        self.fills, self.open, self.placed, self.next_id = {}, {}, [], 100
        self.pos = {}  # account position per symbol (manual shares included)

    def position(self, symbol):
        return self.pos.get(symbol, 0.0)

    def bars(self, symbol):
        return {d: (61.0, 59.0) for d in self.days}  # (official close, low)

    def calendar(self):
        return [d for d in self.days if d <= self.today], self.today, self.can_place

    def price(self, symbol):
        return {"BNO": 60.0, "XLE": 90.0}[symbol]

    def fill(self, order_ref):
        return self.fills.get(order_ref)

    def open_order(self, order_ref):
        return self.open.get(order_ref)

    def _new(self, order_ref, **kw):
        self.next_id += 1
        t = FakeTrade(SimpleNamespace(orderId=self.next_id, orderRef=order_ref, **kw))
        self.open[order_ref] = t
        self.placed.append(order_ref)
        return t

    def place_entry(self, sd, sym, qty, stop):
        return self._new(pt.ref(sd, sym, "entry"), qty=qty), self._new(pt.ref(sd, sym, "stop"), qty=qty)

    def place_exit(self, sd, sym, qty):
        return self._new(pt.ref(sd, sym, "exit"), qty=qty)

    def cancel(self, trade):
        self.open.pop(trade.order.orderRef, None)
        trade.orderStatus.status = "Cancelled"
        return "Cancelled"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(pt, "DB_PATH", str(tmp_path / "signals.db"))
    monkeypatch.setattr(pt, "notify", lambda text: None)
    conn = pt.db()
    conn.execute("CREATE TABLE pm_signal (signal_day TEXT, computed_at INTEGER, rule_version TEXT, "
                 "pm_raw REAL, pm3_z REAL, n_active INTEGER, fired INTEGER)")
    conn.commit()
    b = FakeBroker()
    b.days = WEEKS
    return conn, b


def fire(conn, day):
    conn.execute("INSERT INTO pm_signal VALUES (?, 0, ?, 0, 2.0, 40, 1)", (day.isoformat(), pt.RULE_VERSION))
    conn.commit()


def legs(conn, signal_day="2027-01-04"):
    return {r["symbol"]: r for r in pt.ledger(conn) if r["signal_day"] == signal_day}


def test_full_trade_entry_fill_exit_close(env):
    conn, b = env
    fire(conn, WEEKS[0])
    b.today = WEEKS[0]
    pt.run(b, conn, dry=False)
    assert legs(conn) == {}  # entry session (Tue) not reached yet

    b.today = WEEKS[1]
    pt.run(b, conn, dry=False)
    l = legs(conn)
    assert {s: l[s]["status"] for s in pt.LEGS} == {"BNO": "entry_placed", "XLE": "entry_placed"}
    assert l["BNO"]["qty"] == 166 and l["BNO"]["stop_price"] == 52.8 and l["BNO"]["entry_due"] == "2027-01-05"
    assert len(b.placed) == 4

    # fills arrive at Tuesday's close
    for s, p in (("BNO", 60.5), ("XLE", 91.0)):
        b.fills[pt.ref("2027-01-04", s, "entry")] = (166 if s == "BNO" else 111, p, "t", 1.0)
        b.open.pop(pt.ref("2027-01-04", s, "entry"))
    b.today = WEEKS[2]
    pt.run(b, conn, dry=False)
    assert legs(conn)["BNO"]["status"] == "open" and legs(conn)["BNO"]["entry_price"] == 60.5

    b.today = WEEKS[5]  # 4th session after entry: hold
    pt.run(b, conn, dry=False)
    assert legs(conn)["BNO"]["status"] == "open"

    b.today = WEEKS[6]  # 5th session: stop cancelled, MOC exit placed
    pt.run(b, conn, dry=False)
    l = legs(conn)
    assert l["BNO"]["status"] == "exit_placed" and l["BNO"]["exit_due"] == "2027-01-12"
    assert pt.ref("2027-01-04", "BNO", "stop") not in b.open

    for s in pt.LEGS:
        b.fills[pt.ref("2027-01-04", s, "exit")] = (1, 62.0, "t", 1.0)
    b.today = WEEKS[7]
    pt.run(b, conn, dry=False)
    assert {r["status"] for r in pt.ledger(conn)} == {"closed"}
    assert not pt.needs_broker(conn)


def test_signal_inside_open_trade_is_skipped_and_stop_fill_is_recorded(env):
    conn, b = env
    fire(conn, WEEKS[0])
    b.today = WEEKS[1]
    pt.run(b, conn, dry=False)
    for s in pt.LEGS:
        b.fills[pt.ref("2027-01-04", s, "entry")] = (10, 60.0, "t", 1.0)
    fire(conn, WEEKS[2])
    b.today = WEEKS[3]
    pt.run(b, conn, dry=False)
    rows = pt.ledger(conn)
    assert [r["status"] for r in rows if r["signal_day"] == "2027-01-06"] == ["skipped", "skipped"]

    b.fills[pt.ref("2027-01-04", "BNO", "stop")] = (10, 52.8, "t", 1.0)
    b.today = WEEKS[4]
    pt.run(b, conn, dry=False)
    assert legs(conn)["BNO"]["status"] == "stopped" and legs(conn)["XLE"]["status"] == "open"


def test_missed_entry_is_logged_not_traded(env):
    conn, b = env
    fire(conn, WEEKS[0])
    b.today = WEEKS[2]  # PC off on Tuesday, the entry session
    pt.run(b, conn, dry=False)
    assert {r["status"] for r in pt.ledger(conn)} == {"missed"}
    assert b.placed == []


def test_exit_without_a_live_stop_never_sells(env):
    conn, b = env
    fire(conn, WEEKS[0])
    b.today = WEEKS[1]
    pt.run(b, conn, dry=False)
    for s in pt.LEGS:
        b.fills[pt.ref("2027-01-04", s, "entry")] = (10, 60.0, "t", 1.0)
    b.open.pop(pt.ref("2027-01-04", "BNO", "stop"))  # stop vanished, no fill on record
    b.pos = {"BNO": 10, "XLE": 10}                     # ...but the shares are still there
    b.today = WEEKS[6]
    pt.run(b, conn, dry=False)
    assert legs(conn)["BNO"]["status"] == "error" and "UNPROTECTED" not in (legs(conn)["BNO"]["note"] or "")
    assert pt.ref("2027-01-04", "BNO", "exit") not in b.placed
    assert legs(conn)["XLE"]["status"] == "exit_placed"


def test_signals_before_paper_start_are_ignored(env):
    conn, b = env
    conn.execute("INSERT INTO pm_signal VALUES ('2026-11-20', 0, ?, 0, 2.0, 40, 1)", (pt.RULE_VERSION,))
    conn.commit()
    assert pt.unhandled_signals(conn) == [] and not pt.needs_broker(conn)


def test_track_record_lists_paper_fills_with_commissions(env, monkeypatch):
    import track_record as tr
    conn, _ = env
    monkeypatch.setattr(tr, "DB_PATH", pt.DB_PATH)
    pt.upsert(conn, "2027-01-04", "BNO", status="closed", entry_due="2027-01-05", qty=100,
              entry_price=60.0, entry_commission=1.0, exit_price=63.0, exit_commission=1.0)
    pt.upsert(conn, "2027-01-04", "XLE", status="missed", entry_due="2027-01-05", note="PC off")
    text = "\n".join(tr.paper_section())
    assert "| 2027-01-04 | BNO | closed | 2027-01-05 | 100 | 60.00 | 63.00 | $2.00 | +4.97% |" in text
    assert "missed: PC off" in text


# --- fills while the PC was off (no execution reports after a Gateway restart) ---

def entered_while_off(conn, b, manual=0):
    """Signal Mon, entry placed Tue evening (pre-market), MOC filled at Tue's
    close while the PC was off; Wednesday the Gateway has no executions."""
    fire(conn, WEEKS[0])
    b.pos = {"BNO": manual, "XLE": 0}
    b.today = WEEKS[1]
    pt.run(b, conn, dry=False)
    for s in pt.LEGS:
        b.open.pop(pt.ref("2027-01-04", s, "entry"))  # filled: entry gone, child stop live
    b.pos = {"BNO": manual + 166, "XLE": 111}


def test_entry_fill_inferred_from_live_stop_and_position(env):
    conn, b = env
    entered_while_off(conn, b, manual=1)
    b.today = WEEKS[2]
    pt.run(b, conn, dry=False)
    l = legs(conn)
    assert l["BNO"]["status"] == "open" and l["BNO"]["entry_price"] == 61.0 and l["BNO"]["pos_before"] == 1
    assert "official close" in l["BNO"]["inferred"]


def test_unfilled_entry_is_an_error_not_a_position(env):
    conn, b = env
    entered_while_off(conn, b)
    for s in pt.LEGS:
        b.open.pop(pt.ref("2027-01-04", s, "stop"))  # IBKR cancelled the child with the parent
    b.pos = {}
    b.today = WEEKS[2]
    pt.run(b, conn, dry=False)
    assert {r["status"] for r in pt.ledger(conn)} == {"error"}


def test_stop_hit_while_off_is_inferred(env):
    conn, b = env
    entered_while_off(conn, b)
    b.today = WEEKS[2]
    pt.run(b, conn, dry=False)
    b.open.pop(pt.ref("2027-01-04", "BNO", "stop"))
    b.pos["BNO"] = 0
    b.today = WEEKS[3]
    pt.run(b, conn, dry=False)
    l = legs(conn)
    assert l["BNO"]["status"] == "stopped" and l["BNO"]["exit_price"] == l["BNO"]["stop_price"]
    assert l["XLE"]["status"] == "open"


def test_exit_fill_inferred_and_failed_exit_retried_without_a_stop(env):
    conn, b = env
    entered_while_off(conn, b)
    b.today = WEEKS[6]
    pt.run(b, conn, dry=False)  # exit session: stops cancelled, MOC sells placed
    assert {r["status"] for r in pt.ledger(conn)} == {"exit_placed"}
    b.open.pop(pt.ref("2027-01-04", "BNO", "exit"))
    b.open.pop(pt.ref("2027-01-04", "XLE", "exit"))
    b.pos = {"BNO": 0, "XLE": 111}  # BNO sold at the close; XLE's exit did not fill
    b.today = WEEKS[7]
    pt.run(b, conn, dry=False)
    l = legs(conn)
    assert l["BNO"]["status"] == "closed" and l["BNO"]["exit_price"] == 61.0 and "exit:" in l["BNO"]["inferred"]
    assert l["XLE"]["status"] == "exit_placed" and l["XLE"]["exit_late"] == 1  # retried at once
    assert b.placed.count(pt.ref("2027-01-04", "XLE", "exit")) == 2


def test_old_ledger_gets_new_columns(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE pm_paper_trades (signal_day TEXT NOT NULL, symbol TEXT NOT NULL, rule_version TEXT, "
              "status TEXT, entry_due TEXT, exit_due TEXT, qty REAL, created_at INTEGER, updated_at INTEGER, "
              "PRIMARY KEY (signal_day, symbol))")
    c.commit()
    c.close()
    monkeypatch.setattr(pt, "DB_PATH", str(path))
    cols = {r[1] for r in pt.db().execute("PRAGMA table_info(pm_paper_trades)")}
    assert {"pos_before", "stop_cancelled", "inferred"} <= cols


# --- Alpaca (cloud) ----------------------------------------------------------

def test_alpaca_target_session_for_moc_orders():
    from datetime import datetime
    et = pt.ET
    sessions = [(d, datetime(d.year, d.month, d.day, 16, 0, tzinfo=et)) for d in WEEKS]
    at = lambda d, h, m=0: datetime(d.year, d.month, d.day, h, m, tzinfo=et)  # noqa: E731
    assert pt.alpaca_target(sessions, at(WEEKS[1], 10)) == (WEEKS[1], True)    # session day, before cutoff
    assert pt.alpaca_target(sessions, at(WEEKS[1], 15, 50)) == (WEEKS[1], False)  # cutoff .. 19:00: rejected
    assert pt.alpaca_target(sessions, at(WEEKS[1], 19, 35)) == (WEEKS[2], True)  # evening: queues for next close
    assert pt.alpaca_target(sessions, at(D("2027-01-09"), 19, 35)) == (WEEKS[5], True)  # Saturday -> Monday


class FakeAlpaca(FakeBroker):
    STOP_WITH_ENTRY = False

    def place_entry(self, sd, sym, qty, stop):
        return self._new(pt.ref(sd, sym, "entry"), qty=qty), None

    def place_stop(self, sd, sym, qty, stop):
        return self._new(pt.ref(sd, sym, "stop"), qty=qty)


def test_alpaca_places_the_stop_after_the_fill(env):
    conn, _ = env
    b = FakeAlpaca()
    b.days = WEEKS
    fire(conn, WEEKS[0])
    b.today = WEEKS[1]
    pt.run(b, conn, dry=False)
    assert b.placed == [pt.ref("2027-01-04", s, "entry") for s in pt.LEGS]  # no stop yet
    assert legs(conn)["BNO"]["status"] == "entry_placed" and legs(conn)["BNO"]["stop_order_id"] is None
    for s in pt.LEGS:
        b.fills[pt.ref("2027-01-04", s, "entry")] = (166, 60.5, "t", 0.0)
        b.open.pop(pt.ref("2027-01-04", s, "entry"))
    b.pos = {"BNO": 166, "XLE": 166}
    b.today = WEEKS[2]
    pt.run(b, conn, dry=False)
    l = legs(conn)
    assert l["BNO"]["status"] == "open" and l["BNO"]["stop_order_id"] is not None
    assert pt.ref("2027-01-04", "BNO", "stop") in b.open and not l["BNO"]["inferred"]
    b.today = WEEKS[3]
    pt.run(b, conn, dry=False)  # stop is live: nothing to do
    assert legs(conn)["BNO"]["status"] == "open"


class FakeAlpacaHTTP:
    """Minimal stand-in for Alpaca's paper REST API."""

    def __init__(self):
        self.headers, self.orders, self.posted = {}, [], []

    def request(self, method, url, timeout=None, params=None, json=None):
        from types import SimpleNamespace
        import json as j

        def resp(code, body):
            return SimpleNamespace(status_code=code, text=j.dumps(body), content=b"x", json=lambda: body)
        if url.endswith("/v2/account"):
            return resp(200, {"status": "ACTIVE"})
        if url.endswith("/v2/orders") and method == "POST":
            if json["symbol"] == "BAD":
                return resp(422, {"message": "asset not tradable"})
            o = dict(json, id=f"id{len(self.orders)}", status="accepted", filled_qty="0")
            self.orders.append(o)
            self.posted.append(json)
            return resp(200, o)
        if url.endswith("/v2/orders"):
            live = [o for o in self.orders if o["status"] in ("new", "accepted")]
            return resp(200, live if params.get("status") == "open" else self.orders)
        if "/v2/positions/" in url:
            return resp(404, {})
        return resp(404, {})


def test_alpaca_broker_ids_fills_and_rejections(monkeypatch):
    monkeypatch.setenv("ALPACA_KEY_ID", "k")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "s")
    http = FakeAlpacaHTTP()
    b = pt.AlpacaBroker(session=http)
    t, st = b.place_entry("2027-01-04", "BNO", 166, 52.8)
    assert st is None and b.accepted(t)
    body = http.posted[0]
    assert body["time_in_force"] == "cls" and body["type"] == "market" and body["qty"] == "166"
    assert body["client_order_id"].startswith("pm3-v1:2027-01-04:BNO:entry#")
    assert b.open_order(pt.ref("2027-01-04", "BNO", "entry")) is not None
    assert b.fill(pt.ref("2027-01-04", "BNO", "entry")) is None
    http.orders[0].update(status="filled", filled_qty="166", filled_avg_price="60.55", filled_at="2027-01-05T21:00:00Z")
    b._orders = None
    assert b.fill(pt.ref("2027-01-04", "BNO", "entry")) == (166.0, 60.55, "2027-01-05T21:00:00Z", 0.0)
    assert b.fill(pt.ref("2027-01-04", "BNO", "exit")) is None  # refs never match each other
    bad, _ = b.place_entry("2027-01-04", "BAD", 1, 1.0)
    assert not b.accepted(bad) and "asset not tradable" in b.why(bad)
    assert b.position("BNO") == 0.0


# --- risk controls ----------------------------------------------------------

@pytest.fixture
def risk(env, tmp_path, monkeypatch):
    monkeypatch.setattr(pt, "HALT_FILE", tmp_path / "TRADING_HALTED")
    monkeypatch.delenv("PM_TRADING_HALTED", raising=False)
    sent = []
    monkeypatch.setattr(pt, "notify", sent.append)
    return (*env, sent)


def row(**kw):
    base = dict(signal_day="2027-01-04", symbol="BNO", status="closed", qty=100, entry_price=60.0,
                exit_price=60.0, ref_price=60.0, entry_commission=0, exit_commission=0, pos_before=0)
    return {**base, **kw}


def test_realised_pnl_and_exposure():
    rows = [row(exit_price=55.0, entry_commission=1, exit_commission=1), row(symbol="XLE", status="open")]
    assert pt.realised_pnl(rows) == -502.0
    assert pt.gross_exposure(rows) == 6000.0


def test_size_limits():
    assert pt.entry_problem([], 166, 60.0) is None
    assert "leg size" in pt.entry_problem([], 1000, 60.0)
    assert "size" in pt.entry_problem([], 0, 60.0)
    full = [row(status="open", qty=166), row(symbol="XLE", status="open", qty=111, entry_price=90.0)]
    assert "gross exposure" in pt.entry_problem(full, 166, 60.0)


def test_kill_switch_blocks_entries_but_not_exits(risk):
    conn, b, sent = risk
    fire(conn, WEEKS[0])
    pt.HALT_FILE.write_text("testing")
    b.today = WEEKS[1]
    pt.run(b, conn, False)
    assert b.placed == []
    assert {r["status"] for r in legs(conn).values()} == {"skipped"}
    assert any("NOT traded" in m for m in sent)


def test_loss_limit_halts_new_entries(risk, monkeypatch):
    conn, b, sent = risk
    monkeypatch.setattr(pt, "LOSS_LIMIT", 1000.0)
    pt.upsert(conn, "2026-12-01", "BNO", status="stopped", qty=100, entry_price=60.0, exit_price=48.0,
              entry_due="2026-12-02", exit_due="2026-12-09")
    assert "loss limit" in pt.halt_reason(pt.ledger(conn))
    fire(conn, WEEKS[0])
    b.today = WEEKS[1]
    pt.run(b, conn, False)
    assert b.placed == []


def test_oversized_leg_is_blocked(risk, monkeypatch):
    conn, b, sent = risk
    monkeypatch.setattr(pt, "MAX_LEG_NOTIONAL", 9975.0)  # BNO leg 9,960 USD, XLE 9,990
    fire(conn, WEEKS[0])
    b.today = WEEKS[1]
    pt.run(b, conn, False)
    assert legs(conn)["XLE"]["status"] == "skipped" and legs(conn)["BNO"]["status"] == "entry_placed"


def test_no_second_entry_if_one_is_already_at_the_broker(risk):
    conn, b, sent = risk
    fire(conn, WEEKS[0])
    b.today = WEEKS[1]
    b._new(pt.ref("2027-01-04", "BNO", "entry"))  # placed by a run that died before recording it
    pt.run(b, conn, False)
    assert b.placed.count(pt.ref("2027-01-04", "BNO", "entry")) == 1
    assert legs(conn)["BNO"]["status"] == "error"


def test_position_mismatch_alerts_once_a_day(risk):
    conn, b, sent = risk
    pt.upsert(conn, "2027-01-04", "BNO", status="open", qty=166, pos_before=0, entry_price=60.0,
              stop_price=52.8, entry_due="2027-01-05", exit_due="2027-01-12")
    b._new(pt.ref("2027-01-04", "BNO", "stop"))
    b.pos["BNO"] = 332.0  # a duplicate fill
    b.today = WEEKS[2]
    pt.run(b, conn, False)
    pt.run(b, conn, False)
    assert sum("expects 166 shares" in m for m in sent) == 1


def test_gateway_down_alerts_after_a_while(risk, monkeypatch):
    conn, b, sent = risk
    fire(conn, WEEKS[0])
    monkeypatch.setattr(pt, "Broker", lambda: (_ for _ in ()).throw(ConnectionRefusedError("refused")))
    monkeypatch.setattr(sys, "argv", ["pm_paper_trader.py"])
    monkeypatch.setattr(pt, "db", lambda: conn)
    with pytest.raises(SystemExit):
        pt.main()
    assert not any("unreachable" in m for m in sent)
    pt.state_set(conn, "gateway_down_since", 1)  # down for ages
    with pytest.raises(SystemExit):
        pt.main()
    assert any("unreachable" in m for m in sent)


def test_exit_waits_until_the_stop_cancel_is_confirmed(env):
    """Alpaca keeps an after-hours cancel pending until the open, and the pending
    stop still holds the shares: selling then is rejected. Wait for the cancel."""
    conn, b = env
    entered_while_off(conn, b)
    pending = {pt.ref("2027-01-04", "XLE", "stop")}

    def cancel(trade):
        if trade.order.orderRef in pending:
            return "pending_cancel"  # still open at the broker
        b.open.pop(trade.order.orderRef, None)
        return "canceled"
    b.cancel = cancel
    b.today = WEEKS[6]
    pt.run(b, conn, dry=False)
    l = legs(conn)
    assert l["BNO"]["status"] == "exit_placed"
    assert l["XLE"]["status"] == "open" and l["XLE"]["stop_cancelled"] == 2
    assert pt.ref("2027-01-04", "XLE", "exit") not in b.placed

    pt.run(b, conn, dry=False)  # still pending: nothing new
    assert pt.ref("2027-01-04", "XLE", "exit") not in b.placed

    b.open.pop(pt.ref("2027-01-04", "XLE", "stop"))  # the cancel went through at the open
    pt.run(b, conn, dry=False)
    l = legs(conn)
    assert l["XLE"]["status"] == "exit_placed" and l["XLE"]["stop_cancelled"] == 1
    assert l["XLE"]["exit_late"] == 0  # same session: still on time


def test_stop_hit_while_its_cancel_was_pending_is_recorded(env):
    conn, b = env
    entered_while_off(conn, b)
    b.cancel = lambda trade: "pending_cancel"
    b.today = WEEKS[6]
    pt.run(b, conn, dry=False)
    sref = pt.ref("2027-01-04", "XLE", "stop")
    b.open.pop(sref)
    b.fills[sref] = (111, 50.0, "t", 0.0)
    pt.run(b, conn, dry=False)
    assert legs(conn)["XLE"]["status"] == "stopped" and legs(conn)["XLE"]["exit_price"] == 50.0
    assert pt.ref("2027-01-04", "XLE", "exit") not in b.placed


def test_alpaca_near_close_mode_places_day_orders_only_just_before_the_close(monkeypatch):
    from datetime import datetime
    et = pt.ET
    sessions = [(d, datetime(d.year, d.month, d.day, 16, 0, tzinfo=et)) for d in WEEKS]
    at = lambda d, h, m=0: datetime(d.year, d.month, d.day, h, m, tzinfo=et)  # noqa: E731
    t = pt.alpaca_near_close_target
    assert t(sessions, at(WEEKS[1], 10)) == (WEEKS[1], False)          # too early
    assert t(sessions, at(WEEKS[1], 15, 48)) == (WEEKS[1], True)       # in the window
    assert t(sessions, at(WEEKS[1], 15, 58)) == (WEEKS[1], False)      # too late
    assert t(sessions, at(WEEKS[1], 19, 35)) == (WEEKS[2], False)      # evening: next session, wait
    assert t(sessions, at(D("2027-01-09"), 15, 50)) == (WEEKS[5], False)  # Saturday
    monkeypatch.setenv("ALPACA_KEY_ID", "k")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "s")
    http = FakeAlpacaHTTP()
    b = pt.AlpacaBroker(session=http, near_close=True)
    b.place_entry("2027-01-04", "BNO", 166, 52.8)
    b.place_exit("2027-01-04", "XLE", 111)
    assert [(o["type"], o["time_in_force"]) for o in http.posted] == [("market", "day")] * 2
    monkeypatch.setenv("ALPACA_NEAR_CLOSE", "1")
    assert pt.AlpacaBroker(session=FakeAlpacaHTTP()).tif == "day"
    monkeypatch.delenv("ALPACA_NEAR_CLOSE")
    assert pt.AlpacaBroker(session=FakeAlpacaHTTP()).tif == "cls"


def test_ib_falls_back_to_yfinance_when_history_and_quotes_are_empty(monkeypatch):
    from types import SimpleNamespace as NS
    d1, d2 = date.today() - timedelta(days=3), date.today() - timedelta(days=2)  # calendar keeps days <= today
    yf = {d1: (60.0, 59.0), d2: (61.0, 60.0)}
    monkeypatch.setattr(pt, "yf_daily", lambda symbol, days=45: dict(yf))
    b = pt.Broker.__new__(pt.Broker)
    b._bars = {}
    b.contract = lambda symbol: symbol
    nan = float("nan")
    b.ib = NS(reqHistoricalData=lambda *a, **k: [], reqMarketDataType=lambda n: None, sleep=lambda s: None,
              reqMktData=lambda *a: NS(marketPrice=lambda: nan, close=nan),
              reqContractDetails=lambda c: [NS(liquidSessions=lambda: [])])
    assert b.bars("BNO") == yf
    assert b.price("BNO") == 61.0
    days, _, _ = b.calendar()
    assert d1 in days and d2 in days
