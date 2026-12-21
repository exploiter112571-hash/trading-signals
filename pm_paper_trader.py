#!/usr/bin/env python3
"""Paper-trade the frozen rule pm3-v1 (docs/SIGNAL_RULE.md) on the IBKR
paper account, so the forward record has broker fills and costs next to the
theoretical returns in track_record.py.

For every signal day in signals.db pm_signal with fired = 1 (from
PAPER_START on), the rule's trade is placed for each leg (BNO, XLE):

  entry  market-on-close BUY on the first US session after the signal day,
         with a GTC protective stop attached as a child order (so a fill is
         never unprotected, even if this PC sleeps right after);
  exit   on the 5th session after entry: cancel the stop, then a
         market-on-close SELL of exactly the shares this script bought.

It follows the rule, not judgement: one position at a time (a signal inside
an open trade is logged as skipped, as track_record.py does), and if the
entry close has already passed when the PC wakes, the leg is logged as
missed instead of entered late. A missed exit is placed at the next close
and flagged late. Every leg, including skipped and missed ones, is a row in
signals.db table pm_paper_trades; nothing is deleted.

Safety: paper only. It connects to the paper Gateway port and refuses to
place anything unless every account it sees is a paper account (DU...). It
only ever sells the shares its own orders bought (orders carry an orderRef
"pm3-v1:<signal day>:<symbol>:<entry|stop|exit>"), so manual positions in
the same symbols are left alone.

Cron runs it every 15 minutes; with nothing to do it exits without touching
the broker. Usage:
    python3 pm_paper_trader.py            # act
    python3 pm_paper_trader.py --dry-run  # connect and say what it would do
    python3 pm_paper_trader.py --status   # print the paper ledger, no broker
    python3 pm_paper_trader.py --halt why # kill switch: no new entries (exits go on)
    python3 pm_paper_trader.py --resume   # kill switch off

Risk limits (docs/GO_LIVE.md) are checked before each entry: kill switch,
realised loss limit, leg size and gross exposure caps, and no second entry
or exit if one is already at the broker. Each run also checks that held legs'
shares are in the account, and alerts if the Gateway stays down while needed.
"""

import math
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))

# Must match docs/SIGNAL_RULE.md / pm_daily_signal.py (checked in tests).
RULE_VERSION = "pm3-v1"
HOLD_DAYS = 5
LEGS = ["BNO", "XLE"]
# A test run (deploy/paper_test.sh) overrides the legs and the order tag so it
# can never touch the rule's own orders or positions.
LEGS = os.environ["PM_PAPER_LEGS"].split(",") if os.environ.get("PM_PAPER_LEGS") else LEGS
ORDER_TAG = os.environ.get("PM_PAPER_TAG", RULE_VERSION)

# Paper-trading choices (not part of the rule; see docs/SIGNAL_RULE.md).
PAPER_START = os.environ.get("PM_PAPER_START", "2026-12-04")  # first signal day the paper account trades
NOTIONAL_PER_LEG = float(os.environ.get("PM_PAPER_NOTIONAL", 10_000))  # USD; whole shares, rounded down
STOP_PCT = 12.0              # catastrophe stop below the reference price
CUTOFF_MINUTES = 15          # place MOC orders at least this long before the close

HOST = "127.0.0.1"
PORT = 4002                  # IB Gateway paper API port
CLIENT_ID = 7                # fixed, so later runs can see and cancel their own orders
ET = ZoneInfo("America/New_York")

ACTIVE = ("entry_placed", "open", "exit_placed")

# --- risk limits (docs/GO_LIVE.md). Checked before every new entry; exits are
# never blocked, since they reduce risk.
MAX_LEG_NOTIONAL = float(os.environ.get("PM_MAX_LEG_NOTIONAL", NOTIONAL_PER_LEG * 1.05))
MAX_GROSS = float(os.environ.get("PM_MAX_GROSS", NOTIONAL_PER_LEG * len(LEGS) * 1.1))
LOSS_LIMIT = float(os.environ.get("PM_LOSS_LIMIT", 0.15 * NOTIONAL_PER_LEG * len(LEGS)))  # realised USD
HALT_FILE = Path(os.environ.get("PM_HALT_FILE", str(HERE / "TRADING_HALTED")))
GATEWAY_ALERT_AFTER = 45 * 60  # seconds the Gateway may be unreachable while it is needed

SCHEMA = """
CREATE TABLE IF NOT EXISTS pm_paper_trades (
    signal_day TEXT NOT NULL,
    symbol TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    status TEXT NOT NULL,      -- skipped, missed, entry_placed, open, exit_placed, closed, stopped, error
    entry_due TEXT,            -- session whose close is the entry (rule)
    exit_due TEXT,             -- HOLD_DAYS sessions after entry_due (rule)
    qty REAL,
    ref_price REAL,            -- last price when the entry went in (sizes the trade, sets the stop)
    stop_price REAL,
    entry_order_id INTEGER, stop_order_id INTEGER, exit_order_id INTEGER,
    entry_price REAL, entry_time TEXT, entry_commission REAL,
    exit_price REAL, exit_time TEXT, exit_commission REAL,
    exit_placed_on TEXT,       -- ET date the exit MOC went in
    exit_late INTEGER DEFAULT 0,
    pos_before REAL,           -- shares of this symbol held before the entry (manual positions)
    stop_cancelled INTEGER DEFAULT 0,  -- this script cancelled the stop to exit
    inferred TEXT,             -- which fills were inferred (no execution report), and how
    note TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (signal_day, symbol)
)
"""


# --- trading-day logic (pure, tested) --------------------------------------

def session_after(day, days, n=1):
    """The n-th session strictly after `day` among known sessions, or None."""
    later = [d for d in days if d > day]
    return later[n - 1] if len(later) >= n else None


def entry_action(signal_day, days, today, can_place):
    """What to do with a fired signal that has no paper legs yet.
    days: known sessions up to and including today (if today is one);
    can_place: today is a session and the MOC cutoff has not passed.
    Returns (action, entry_due): wait | place | missed."""
    due = session_after(signal_day, days)
    if due is None:
        return "wait", None
    if due < today or (due == today and not can_place):
        return "missed", due
    return "place", due


def exit_action(exit_due, today, can_place):
    """For an open leg: place the exit MOC on the exit session, or at the
    first chance after it (flagged late). Returns (action, late)."""
    if exit_due is None or exit_due > today or not can_place:
        return "wait", False
    return "place", exit_due < today


def is_busy(signal_day, rows):
    """One position at a time, as track_record.py: a signal is skipped if an
    earlier traded (or missed) signal's exit session is after it, or that
    exit session is not known yet."""
    for r in rows:
        if r["status"] == "skipped" or r["signal_day"] >= signal_day:
            continue
        if r["exit_due"] is None or signal_day < r["exit_due"]:
            return True
    return False


def shares_for(price):
    return math.floor(NOTIONAL_PER_LEG / price)


def stop_for(price):
    return round(price * (1 - STOP_PCT / 100), 2)


def ref(signal_day, symbol, kind):
    return f"{ORDER_TAG}:{signal_day}:{symbol}:{kind}"


# --- risk controls (pure, tested) -------------------------------------------

def realised_pnl(rows):
    """USD profit of finished legs, after the commissions that are known."""
    pnl = 0.0
    for r in rows:
        if r["status"] in ("closed", "stopped") and r["entry_price"] and r["exit_price"] and r["qty"]:
            pnl += (r["exit_price"] - r["entry_price"]) * r["qty"]
            pnl -= (r["entry_commission"] or 0) + (r["exit_commission"] or 0)
    return pnl


def gross_exposure(rows):
    """USD at risk in legs that are placed or held."""
    return sum((r["qty"] or 0) * (r["entry_price"] or r["ref_price"] or 0)
               for r in rows if r["status"] in ACTIVE)


def halt_reason(rows):
    """Why new entries must not go in, or None. Manual kill switch (a file, or
    PM_TRADING_HALTED for the cloud runner) or the realised loss limit."""
    if HALT_FILE.exists():
        return "kill switch on: " + (HALT_FILE.read_text().strip() or str(HALT_FILE))
    if os.environ.get("PM_TRADING_HALTED"):
        return "kill switch on: PM_TRADING_HALTED=" + os.environ["PM_TRADING_HALTED"]
    pnl = realised_pnl(rows)
    if pnl <= -LOSS_LIMIT:
        return f"loss limit: realised {pnl:,.0f} USD is past -{LOSS_LIMIT:,.0f}"
    return None


def entry_problem(rows, qty, price):
    """Why this entry breaks a size limit, or None."""
    if qty <= 0:
        return f"size: {qty} shares at {price:.2f}"
    if qty * price > MAX_LEG_NOTIONAL:
        return f"leg size {qty * price:,.0f} USD is over {MAX_LEG_NOTIONAL:,.0f}"
    if gross_exposure(rows) + qty * price > MAX_GROSS:
        return f"gross exposure would be {gross_exposure(rows) + qty * price:,.0f} USD, over {MAX_GROSS:,.0f}"
    return None


def position_mismatches(rows, position):
    """Held legs whose shares do not match the account. position(symbol) gives
    the account's shares. Returns [(signal_day, symbol, expected, actual)]."""
    out = []
    for r in rows:
        if r["status"] in ("open", "exit_placed") and r["qty"]:
            want = (r["pos_before"] or 0) + r["qty"]
            got = position(r["symbol"])
            if abs(got - want) > 1e-9:
                out.append((r["signal_day"], r["symbol"], want, got))
    return out


# --- ledger -----------------------------------------------------------------

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(SCHEMA)
    conn.execute("CREATE TABLE IF NOT EXISTS pm_risk_state (key TEXT PRIMARY KEY, value TEXT)")
    have = {r[1] for r in conn.execute("PRAGMA table_info(pm_paper_trades)")}
    for col, typ in (("pos_before", "REAL"), ("stop_cancelled", "INTEGER DEFAULT 0"), ("inferred", "TEXT")):
        if col not in have:  # tables created before these columns existed
            conn.execute(f"ALTER TABLE pm_paper_trades ADD COLUMN {col} {typ}")
    conn.commit()
    return conn


def ledger(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM pm_paper_trades ORDER BY signal_day, symbol")]


def upsert(conn, signal_day, symbol, **fields):
    now = int(datetime.now(timezone.utc).timestamp())
    exists = conn.execute("SELECT 1 FROM pm_paper_trades WHERE signal_day = ? AND symbol = ?",
                          (signal_day, symbol)).fetchone()
    if exists:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE pm_paper_trades SET {sets}, updated_at = ? WHERE signal_day = ? AND symbol = ?",
                     (*fields.values(), now, signal_day, symbol))
    else:
        cols = ["signal_day", "symbol", "rule_version", "created_at", "updated_at", *fields]
        conn.execute(f"INSERT INTO pm_paper_trades ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                     (signal_day, symbol, RULE_VERSION, now, now, *fields.values()))
    conn.commit()


def state_get(conn, key):
    r = conn.execute("SELECT value FROM pm_risk_state WHERE key = ?", (key,)).fetchone()
    return r[0] if r else None


def state_set(conn, key, value):
    if value is None:
        conn.execute("DELETE FROM pm_risk_state WHERE key = ?", (key,))
    else:
        conn.execute("INSERT OR REPLACE INTO pm_risk_state VALUES (?, ?)", (key, str(value)))
    conn.commit()


def alert_once(conn, key, text):
    """notify() once per key (keys carry the day, so a problem repeats daily)."""
    if state_get(conn, "alerted:" + key) is None:
        notify(text)
        state_set(conn, "alerted:" + key, int(datetime.now(timezone.utc).timestamp()))


def unhandled_signals(conn):
    return [r[0] for r in conn.execute(
        "SELECT signal_day FROM pm_signal WHERE fired = 1 AND rule_version = ? AND signal_day >= ? "
        "AND signal_day NOT IN (SELECT signal_day FROM pm_paper_trades) ORDER BY signal_day",
        (RULE_VERSION, PAPER_START))]


def needs_broker(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS pm_signal (signal_day TEXT, rule_version TEXT, fired INTEGER)")
    if unhandled_signals(conn):
        return True
    return conn.execute(
        f"SELECT 1 FROM pm_paper_trades WHERE status IN ({','.join('?' * len(ACTIVE))}) "
        "OR (status NOT IN ('skipped') AND exit_due IS NULL)", ACTIVE).fetchone() is not None


# --- broker -----------------------------------------------------------------

def notify(text):
    if ORDER_TAG != RULE_VERSION:  # a test run: never looks like the rule
        text = text.replace(f"{RULE_VERSION} paper", f"TEST ({ORDER_TAG}) paper")
    print(text)
    try:
        from scorer import send_telegram_message
        send_telegram_message(text)
    except Exception as exc:
        print(f"(Telegram not sent: {exc})")



def yf_daily(symbol, days=45):
    """{date: (close, low)} from yfinance, unadjusted (official closes). The
    fallback when IB's historical data times out or its quote is empty."""
    try:
        import yfinance as yf
        df = yf.Ticker(symbol).history(period=f"{days}d", interval="1d", auto_adjust=False)
    except Exception as e:  # network, rate limit: callers treat {} as no data
        print(f"yfinance {symbol}: {e}")
        return {}
    return {ts.date(): (float(r["Close"]), float(r["Low"])) for ts, r in df.iterrows()}


class Broker:
    def __init__(self):
        from ib_insync import IB
        self.ib = IB()
        self.ib.connect(HOST, PORT, clientId=CLIENT_ID, timeout=20)
        accounts = self.ib.managedAccounts()
        if not accounts or not all(a.startswith("DU") for a in accounts):
            self.ib.disconnect()
            raise SystemExit(f"refusing: not a paper account ({accounts})")
        self.contracts = {}
        self._fills = None
        self._bars = {}

    def contract(self, symbol):
        if symbol not in self.contracts:
            from ib_insync import Stock
            c = Stock(symbol, "SMART", "USD")
            self.ib.qualifyContracts(c)
            self.contracts[symbol] = c
        return self.contracts[symbol]

    def calendar(self):
        """(known sessions up to today, today's date ET, can_place_moc_now).
        Past sessions from IB's daily bars, today's from its liquid hours."""
        c = self.contract(LEGS[0])
        bars = self.ib.reqHistoricalData(c, "", "30 D", "1 day", "TRADES", True, timeout=30)
        days = {b.date for b in bars} or set(yf_daily(LEGS[0]))  # IB timed out: yfinance
        now = datetime.now(timezone.utc)
        today = now.astimezone(ET).date()
        details = self.ib.reqContractDetails(c)[0]
        can_place = False
        for s in details.liquidSessions():
            if s.start.astimezone(ET).date() == today:
                days.add(today)
                can_place = now < s.end - timedelta(minutes=CUTOFF_MINUTES)
        return sorted(d for d in days if d <= today), today, can_place

    def price(self, symbol):
        self.ib.reqMarketDataType(3)  # delayed is fine for sizing and the stop
        t = self.ib.reqMktData(self.contract(symbol), "", True, False)
        self.ib.sleep(3)
        p = t.marketPrice()
        if not p or math.isnan(p) or p <= 0:
            p = t.close
        if not p or math.isnan(p) or p <= 0:
            last = sorted(yf_daily(symbol, 10).items())  # IB sent no quote: last close
            p = last[-1][1][0] if last else None
        if not p or math.isnan(p) or p <= 0:
            raise RuntimeError(f"no price for {symbol}")
        return float(p)

    def fill(self, order_ref):
        """(qty, avg price, time, commission) of this order's fills, or None."""
        if self._fills is None:
            self.ib.reqExecutions()
            self.ib.sleep(2)
            self._fills = self.ib.fills()
        fs = [f for f in self._fills if f.execution.orderRef == order_ref]
        if fs:
            qty = sum(f.execution.shares for f in fs)
            px = sum(f.execution.shares * f.execution.price for f in fs) / qty
            comm = sum(f.commissionReport.commission or 0 for f in fs if f.commissionReport)
            return qty, px, str(fs[-1].execution.time), comm
        # Executions only go back about a day; completed orders go further.
        for t in self.ib.reqCompletedOrders(apiOnly=True):
            if t.order.orderRef == order_ref and t.orderStatus.filled > 0:
                return t.orderStatus.filled, t.orderStatus.avgFillPrice, None, None
        return None

    def position(self, symbol):
        """Shares of symbol held in the account (all sources, manual included)."""
        return float(sum(p.position for p in self.ib.positions() if p.contract.symbol == symbol))

    def bars(self, symbol):
        """{date: (close, low)} for the last ~30 sessions (official close, regular hours)."""
        if symbol not in self._bars:
            b = self.ib.reqHistoricalData(self.contract(symbol), "", "30 D", "1 day", "TRADES", True, timeout=30)
            self._bars[symbol] = {x.date: (float(x.close), float(x.low)) for x in b} or yf_daily(symbol)
        return self._bars[symbol]

    def open_order(self, order_ref):
        self.ib.reqOpenOrders()
        self.ib.sleep(1)
        for t in self.ib.openTrades():
            if t.order.orderRef == order_ref:
                return t
        return None

    def place_entry(self, signal_day, symbol, qty, stop_price):
        from ib_insync import Order, StopOrder
        c = self.contract(symbol)
        parent = Order(orderId=self.ib.client.getReqId(), action="BUY", orderType="MOC",
                       totalQuantity=qty, tif="DAY", transmit=False,
                       orderRef=ref(signal_day, symbol, "entry"))
        stop = StopOrder("SELL", qty, stop_price, orderId=self.ib.client.getReqId(),
                         parentId=parent.orderId, tif="GTC", transmit=True,
                         orderRef=ref(signal_day, symbol, "stop"))
        pt = self.ib.placeOrder(c, parent)
        st = self.ib.placeOrder(c, stop)
        self._await(pt, st)
        return pt, st

    def place_exit(self, signal_day, symbol, qty):
        from ib_insync import Order
        o = Order(action="SELL", orderType="MOC", totalQuantity=qty, tif="DAY",
                  orderRef=ref(signal_day, symbol, "exit"))
        t = self.ib.placeOrder(self.contract(symbol), o)
        self._await(t)
        return t

    def cancel(self, trade):
        self.ib.cancelOrder(trade.order)
        for _ in range(10):
            self.ib.sleep(1)
            if trade.orderStatus.status in ("Cancelled", "ApiCancelled", "Filled"):
                break
        return trade.orderStatus.status

    def _await(self, *trades):
        for _ in range(10):
            self.ib.sleep(1)
            if all(t.orderStatus.status in ("PreSubmitted", "Submitted", "Filled", "Cancelled",
                                            "ApiCancelled", "Inactive") for t in trades):
                break

    @staticmethod
    def accepted(trade):
        return trade.orderStatus.status in ("PreSubmitted", "Submitted", "Filled")

    @staticmethod
    def why(trade):
        return "; ".join(l.message for l in trade.log if l.message) or trade.orderStatus.status


# --- Alpaca paper (for the cloud runner: plain HTTPS, no Gateway) ----------

ALPACA_TRADING = "https://paper-api.alpaca.markets"  # paper only, hard-coded
ALPACA_DATA = "https://data.alpaca.markets"
ALPACA_QUEUE_FROM = (19, 0)  # ET: MOC ("cls") orders after 19:00 queue for the next session's close
# Final statuses of a cancelled order (IB, Alpaca); anything else (PendingCancel,
# pending_cancel, ...) is not a confirmed cancel.
CANCELLED = ("Cancelled", "ApiCancelled", "canceled", "expired")

ALPACA_OK = {"new", "accepted", "pending_new", "accepted_for_bidding", "held", "filled",
             "partially_filled", "calculated", "done_for_day"}


def alpaca_target(sessions, now_et, cutoff_minutes=CUTOFF_MINUTES):
    """Which session's close an MOC order placed now would join, and whether
    one can be placed now. sessions: [(date, close datetime ET)], sorted.
    Before the cutoff on a session day: today. From 19:00 ET (or on a day
    with no session): the next session. Between the cutoff and 19:00 on a
    session day Alpaca rejects MOC orders: today, but not placeable."""
    today = now_et.date()
    todays = [c for d, c in sessions if d == today]
    if todays and now_et.time() < datetime.min.replace(hour=ALPACA_QUEUE_FROM[0], minute=ALPACA_QUEUE_FROM[1]).time():
        return today, now_et < todays[0] - timedelta(minutes=cutoff_minutes)
    later = [d for d, _ in sessions if d > today]
    return (later[0], True) if later else (today, False)


# Alpaca's paper venue has no real closing auction: "cls" orders are worked
# against the quote just before 16:00 ET and often expire unfilled (widely
# reported by Alpaca users). With ALPACA_NEAR_CLOSE=1, orders are plain DAY market
# orders placed in the last minutes before the close; the cloud runs a pass
# then (pm3-cloud paper.yml, triggered at a set New York time).
NEAR_CLOSE_WINDOW = (12, 2)  # minutes before the close: from, until


def alpaca_near_close_target(sessions, now_et, window=NEAR_CLOSE_WINDOW):
    """Like alpaca_target, for near-close DAY market orders: today's session
    until its close (then the next one), placeable only inside the window."""
    today = now_et.date()
    for d, close in sessions:
        if d >= today and now_et < close:
            return d, d == today and close - timedelta(minutes=window[0]) <= now_et < close - timedelta(minutes=window[1])
    return today, False


class AlpacaBroker:
    """Same interface as Broker, on an Alpaca *paper* account (keys in
    ALPACA_KEY_ID / ALPACA_SECRET_KEY). Order and fill history is kept by
    Alpaca, so fills are exact: nothing is inferred. Alpaca cannot attach a
    stop to an MOC order, so the stop is placed on the run after the fill
    (STOP_WITH_ENTRY False); stops only trigger in regular hours, so the
    position is covered from the next open. Client order ids are the same
    refs plus "#<time>", so a retried order gets a fresh id."""

    STOP_WITH_ENTRY = False

    def __init__(self, session=None, near_close=None):
        import requests
        self.near_close = os.environ.get("ALPACA_NEAR_CLOSE") == "1" if near_close is None else near_close
        self.tif = "day" if self.near_close else "cls"
        self.http = session or requests.Session()
        self.http.headers.update({"APCA-API-KEY-ID": os.environ["ALPACA_KEY_ID"],
                                  "APCA-API-SECRET-KEY": os.environ["ALPACA_SECRET_KEY"]})
        acct = self._get(ALPACA_TRADING + "/v2/account") or {"_error": "HTTP 404"}
        if acct.get("status") != "ACTIVE":
            hint = ""
            if "401" in acct.get("_error", "") or "403" in acct.get("_error", ""):
                hint = (" -- keys refused by the PAPER endpoint: use the keys generated on the Paper "
                        "dashboard (the key ID starts with PK), and check ID and secret are not swapped")
            raise SystemExit(f"Alpaca paper account not usable: {acct.get('_error') or acct.get('status')}{hint}")
        self._orders = None

    def _req(self, method, url, **kw):
        r = self.http.request(method, url, timeout=30, **kw)
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            return {"_error": f"HTTP {r.status_code}: {r.text[:200]}"}
        return r.json() if r.content else {}

    def _get(self, url, **params):
        return self._req("GET", url, params=params)

    @staticmethod
    def _wrap(o):
        from types import SimpleNamespace
        if o is None or "_error" in o:
            msg = (o or {}).get("_error", "no response")
            return SimpleNamespace(order=SimpleNamespace(orderId=None, orderRef=None),
                                   orderStatus=SimpleNamespace(status="rejected"),
                                   log=[SimpleNamespace(message=msg)], raw=o or {})
        return SimpleNamespace(order=SimpleNamespace(orderId=o["id"], orderRef=o.get("client_order_id")),
                               orderStatus=SimpleNamespace(status=o["status"]), log=[], raw=o)

    def calendar(self):
        now_et = datetime.now(timezone.utc).astimezone(ET)
        cal = self._get(ALPACA_TRADING + "/v2/calendar",
                        start=(now_et.date() - timedelta(days=45)).isoformat(),
                        end=(now_et.date() + timedelta(days=10)).isoformat())
        sessions = [(date.fromisoformat(c["date"]),
                     datetime.fromisoformat(f"{c['date']}T{c['close']}").replace(tzinfo=ET)) for c in cal]
        target, can_place = (alpaca_near_close_target if self.near_close else alpaca_target)(sessions, now_et)
        return sorted(d for d, _ in sessions if d <= target), target, can_place

    def price(self, symbol):
        t = self._get(f"{ALPACA_DATA}/v2/stocks/{symbol}/trades/latest", feed="iex")
        p = (t or {}).get("trade", {}).get("p")
        if not p:
            raise RuntimeError(f"no price for {symbol}")
        return float(p)

    def _all_orders(self):
        if self._orders is None:
            self._orders = self._get(ALPACA_TRADING + "/v2/orders", status="all", limit=500, direction="desc") or []
        return self._orders

    def _match(self, orders, order_ref):
        return [o for o in orders if (o.get("client_order_id") or "").split("#")[0] == order_ref]

    def fill(self, order_ref):
        for o in self._match(self._all_orders(), order_ref):
            if o["status"] in ("filled", "partially_filled") and float(o.get("filled_qty") or 0) > 0:
                return float(o["filled_qty"]), float(o["filled_avg_price"]), o.get("filled_at"), 0.0
        return None

    def open_order(self, order_ref):
        live = self._match(self._get(ALPACA_TRADING + "/v2/orders", status="open", limit=500) or [], order_ref)
        return self._wrap(live[0]) if live else None

    def position(self, symbol):
        p = self._get(f"{ALPACA_TRADING}/v2/positions/{symbol}")
        return float(p["qty"]) if p and "qty" in p else 0.0

    def bars(self, symbol):
        b = self._get(f"{ALPACA_DATA}/v2/stocks/{symbol}/bars", timeframe="1Day", feed="iex",
                      start=(datetime.now(timezone.utc) - timedelta(days=45)).strftime("%Y-%m-%d"))
        return {date.fromisoformat(x["t"][:10]): (float(x["c"]), float(x["l"])) for x in (b or {}).get("bars") or []}

    def _order(self, **body):
        body["client_order_id"] = f"{body['client_order_id']}#{int(datetime.now(timezone.utc).timestamp())}"
        self._orders = None
        return self._wrap(self._req("POST", ALPACA_TRADING + "/v2/orders", json=body))

    def place_entry(self, signal_day, symbol, qty, stop_price):
        return self._order(symbol=symbol, qty=str(qty), side="buy", type="market", time_in_force=self.tif,
                           client_order_id=ref(signal_day, symbol, "entry")), None

    def place_stop(self, signal_day, symbol, qty, stop_price):
        return self._order(symbol=symbol, qty=str(qty), side="sell", type="stop", stop_price=str(stop_price),
                           time_in_force="gtc", client_order_id=ref(signal_day, symbol, "stop"))

    def place_exit(self, signal_day, symbol, qty):
        return self._order(symbol=symbol, qty=str(qty), side="sell", type="market", time_in_force=self.tif,
                           client_order_id=ref(signal_day, symbol, "exit"))

    def cancel(self, trade):
        self._req("DELETE", f"{ALPACA_TRADING}/v2/orders/{trade.order.orderId}")
        import time as _t
        for _ in range(10):
            o = self._get(f"{ALPACA_TRADING}/v2/orders/{trade.order.orderId}") or {}
            if o.get("status") in ("canceled", "filled", "expired"):
                break
            _t.sleep(1)
        self._orders = None
        return "Filled" if o.get("status") == "filled" else o.get("status", "unknown")

    @staticmethod
    def accepted(trade):
        return trade.orderStatus.status in ALPACA_OK

    @staticmethod
    def why(trade):
        return "; ".join(l.message for l in trade.log if l.message) or trade.orderStatus.status


# --- one run ----------------------------------------------------------------

def run(broker, conn, dry):
    days, today, can_place = broker.calendar()
    act = (lambda msg: print("[dry-run] would " + msg)) if dry else None
    print(f"--- {datetime.now(ET):%Y-%m-%d %H:%M} ET, session day {today}, "
          f"{'MOC window open' if can_place else 'no MOC window now'}")

    # 1. Rule exit dates, once the sessions are known (missed legs too: they
    #    still block new entries, exactly as in track_record.py).
    for r in ledger(conn):
        if r["status"] != "skipped" and r["exit_due"] is None and r["entry_due"]:
            due = session_after(date.fromisoformat(r["entry_due"]), days, HOLD_DAYS)
            if due and not dry:
                upsert(conn, r["signal_day"], r["symbol"], exit_due=due.isoformat())

    # 2. Reconcile placed orders with the broker. MOC orders fill at the US
    #    close (05:00 Singapore time), usually while this PC is off, and a
    #    restarted Gateway reports no executions from earlier days. So when
    #    there is no execution report, fills are inferred from what survives
    #    a restart (live orders and the account's position), checked against
    #    each other, priced at the official close (what an MOC order gets) and
    #    flagged in `inferred`.
    for r in ledger(conn):
        sd, sym = r["signal_day"], r["symbol"]
        held = (r["pos_before"] or 0) + (r["qty"] or 0)
        if r["status"] == "entry_placed":
            f = broker.fill(ref(sd, sym, "entry"))
            if f:
                if not dry:
                    upsert(conn, sd, sym, status="open", qty=f[0], entry_price=f[1],
                           entry_time=f[2], entry_commission=f[3])
                stop_note = f"stop {r['stop_price']:.2f} GTC."
                if not getattr(broker, "STOP_WITH_ENTRY", True) and not dry:
                    # Alpaca cannot attach a stop to an MOC entry: place it now.
                    st = broker.place_stop(sd, sym, f[0], r["stop_price"])
                    if broker.accepted(st):
                        upsert(conn, sd, sym, stop_order_id=st.order.orderId)
                        stop_note = f"stop {r['stop_price']:.2f} GTC placed."
                    else:
                        upsert(conn, sd, sym, note=f"stop rejected: {broker.why(st)}")
                        stop_note = f"stop REJECTED ({broker.why(st)}): the position is UNPROTECTED."
                notify(f"pm3-v1 paper: bought {f[0]:g} {sym} at {f[1]:.2f} (signal {sd}); " + stop_note)
            elif date.fromisoformat(r["entry_due"]) < today and not broker.open_order(ref(sd, sym, "entry")):
                # The stop is a child of the entry: IBKR cancels it with an
                # unfilled entry, so a live stop plus the shares = filled.
                close = broker.bars(sym).get(date.fromisoformat(r["entry_due"]), (None,))[0]
                if broker.open_order(ref(sd, sym, "stop")) and broker.position(sym) >= held - 1e-9 and close:
                    if not dry:
                        upsert(conn, sd, sym, status="open", entry_price=close, entry_time=r["entry_due"],
                               inferred="entry: no execution report; stop live and shares held; "
                                        "price = official close")
                    notify(f"pm3-v1 paper: bought {r['qty']:g} {sym} at the {r['entry_due']} close, "
                           f"{close:.2f} (signal {sd}); stop {r['stop_price']:.2f} GTC is live.")
                else:
                    if not dry:
                        upsert(conn, sd, sym, status="error", note="entry MOC did not fill")
                    notify(f"pm3-v1 paper: entry MOC for {sym} (signal {sd}) did NOT fill. Check the account.")
        elif r["status"] in ("open", "exit_placed"):
            f = broker.fill(ref(sd, sym, "stop"))
            if f:
                if not dry:
                    upsert(conn, sd, sym, status="stopped", exit_price=f[1], exit_time=f[2], exit_commission=f[3])
                notify(f"pm3-v1 paper: {sym} stop hit at {f[1]:.2f} (signal {sd}).")
                continue
            if r["status"] == "open" and not r["stop_cancelled"] and not broker.open_order(ref(sd, sym, "stop")):
                if broker.position(sym) < held - 1e-9:
                    # Stop gone and the shares with it: the stop was hit.
                    lows = sorted((d, low) for d, (_, low) in broker.bars(sym).items()
                                  if d > date.fromisoformat(r["entry_due"]) and low <= r["stop_price"])
                    when = lows[0][0].isoformat() if lows else None
                    if not dry:
                        upsert(conn, sd, sym, status="stopped", exit_price=r["stop_price"], exit_time=when,
                               inferred="stop: no execution report; stop gone and shares sold; "
                                        "price = stop price (a gap could fill lower)")
                    notify(f"pm3-v1 paper: {sym} stop hit (signal {sd}), about {r['stop_price']:.2f}"
                           f"{' on ' + when if when else ''}.")
                else:
                    if not dry:
                        upsert(conn, sd, sym, status="error", note="stop order missing; shares still held")
                    notify(f"pm3-v1 paper: {sym} (signal {sd}) has NO stop order but the shares are still "
                           "held: the position is UNPROTECTED. Check the account by hand.")
                continue
            if r["status"] == "exit_placed":
                f = broker.fill(ref(sd, sym, "exit"))
                if f:
                    if not dry:
                        upsert(conn, sd, sym, status="closed", exit_price=f[1], exit_time=f[2],
                               exit_commission=f[3])
                    net = (f[1] - r["entry_price"]) / r["entry_price"]
                    notify(f"pm3-v1 paper: sold {f[0]:g} {sym} at {f[1]:.2f} (signal {sd}), "
                           f"{net * 100:+.2f}% before commissions.")
                elif today > date.fromisoformat(r["exit_placed_on"]) \
                        and not broker.open_order(ref(sd, sym, "exit")):
                    close = broker.bars(sym).get(date.fromisoformat(r["exit_placed_on"]), (None,))[0]
                    if broker.position(sym) <= (r["pos_before"] or 0) + 1e-9 and close:
                        if not dry:
                            upsert(conn, sd, sym, status="closed", exit_price=close,
                                   exit_time=r["exit_placed_on"],
                                   inferred=((r["inferred"] + "; ") if r["inferred"] else "")
                                   + "exit: no execution report; exit order gone and shares sold; "
                                     "price = official close")
                        net = (close - r["entry_price"]) / r["entry_price"]
                        notify(f"pm3-v1 paper: sold {r['qty']:g} {sym} at the {r['exit_placed_on']} close, "
                               f"{close:.2f} (signal {sd}), {net * 100:+.2f}% before commissions.")
                    else:
                        # Gone without selling: back to open (stop already
                        # cancelled) so the next close is tried.
                        if not dry:
                            upsert(conn, sd, sym, status="open", exit_late=1,
                                   note="exit MOC did not fill; retrying next close")
                        notify(f"pm3-v1 paper: exit MOC for {sym} (signal {sd}) did not fill; retrying. "
                               "No stop is in place until it sells.")

    # 2b. Every held leg's shares must be in the account (more or fewer means
    #     a duplicate fill, a manual trade, or a fill this script missed).
    for sd, sym, want, got in position_mismatches(ledger(conn), broker.position):
        alert_once(conn, f"pos:{sd}:{sym}:{today}",
                   f"pm3-v1 paper RISK: {sym} (signal {sd}) expects {want:g} shares in the account, "
                   f"it holds {got:g}. Check the account by hand.")

    # 3. Exits due.
    for r in ledger(conn):
        if r["status"] != "open":
            continue
        sd, sym = r["signal_day"], r["symbol"]
        action, late = exit_action(date.fromisoformat(r["exit_due"]) if r["exit_due"] else None, today, can_place)
        if action != "place":
            continue
        if dry:
            act(f"cancel stop and place MOC SELL {r['qty']:g} {sym} (signal {sd}{', LATE' if late else ''})")
            continue
        # stop_cancelled: 0 = stop live, 2 = cancel asked for but not yet confirmed,
        # 1 = cancel confirmed. The exit is placed only at 1: a stop still pending
        # cancellation holds the shares, so the broker rejects the sell (Alpaca
        # keeps an after-hours cancel pending until the next open).
        sref = ref(sd, sym, "stop")
        if r["stop_cancelled"] != 1:
            stop = broker.open_order(sref)
            if stop is not None and r["stop_cancelled"] == 2:
                continue  # cancel still pending at the broker: try again next run
            res = broker.cancel(stop) if stop is not None else None
            if res is not None and res != "Filled" and res not in CANCELLED:
                upsert(conn, sd, sym, stop_cancelled=2, note=f"stop cancel pending ({res}); exit waits for it")
                alert_once(conn, f"stopcancel:{sd}:{sym}",
                           f"pm3-v1 paper: {sym} (signal {sd}) stop cancel is pending ({res}); "
                           "the exit is placed once the broker confirms it.")
                continue
            f = broker.fill(sref) if stop is None or res == "Filled" else None
            if f:
                upsert(conn, sd, sym, status="stopped", exit_price=f[1], exit_time=f[2], exit_commission=f[3])
                notify(f"pm3-v1 paper: {sym} stop hit at {f[1]:.2f} (signal {sd}).")
                continue
            if stop is None and r["stop_cancelled"] != 2 or res == "Filled":
                # Never sell without knowing the shares are still there.
                upsert(conn, sd, sym, status="error", note="stop order not found at exit; nothing sold")
                notify(f"pm3-v1 paper: {sym} (signal {sd}) stop order not found at exit; "
                       "nothing sold. Check the account by hand.")
                continue
            # cancel confirmed: just now, or one left pending by an earlier run
        upsert(conn, sd, sym, stop_cancelled=1)
        if broker.open_order(ref(sd, sym, "exit")) or broker.fill(ref(sd, sym, "exit")):
            # Placed by an earlier run that died before recording it: never a second one.
            upsert(conn, sd, sym, status="exit_placed", exit_placed_on=today.isoformat(), exit_late=int(late),
                   note="exit order found at the broker from an earlier run; not placed again")
            notify(f"pm3-v1 paper: exit for {sym} (signal {sd}) was already at the broker; not placed again.")
            continue
        t = broker.place_exit(sd, sym, r["qty"])
        if broker.accepted(t):
            upsert(conn, sd, sym, status="exit_placed", exit_order_id=t.order.orderId,
                   exit_placed_on=today.isoformat(), exit_late=int(late))
            notify(f"pm3-v1 paper: MOC SELL {r['qty']:g} {sym} placed for today's close "
                   f"(signal {sd}{', LATE: missed the exit session' if late else ''}).")
        else:
            upsert(conn, sd, sym, status="error", note=f"exit rejected: {broker.why(t)}")
            notify(f"pm3-v1 paper: exit for {sym} (signal {sd}) REJECTED: {broker.why(t)}. "
                   "The stop was cancelled: the position is UNPROTECTED. Check the account.")

    # 4. New signals.
    for sd in unhandled_signals(conn):
        day = date.fromisoformat(sd)
        if is_busy(sd, ledger(conn)):
            if dry:
                act(f"log signal {sd} as skipped (position open)")
            else:
                for sym in LEGS:
                    upsert(conn, sd, sym, status="skipped", note="position open (one at a time)")
                notify(f"pm3-v1 paper: signal {sd} fired while a position is open; skipped, as the rule says.")
            continue
        action, due = entry_action(day, days, today, can_place)
        if action == "wait":
            continue
        if action == "missed":
            if dry:
                act(f"log signal {sd} as missed (entry close {due} passed)")
            else:
                for sym in LEGS:
                    upsert(conn, sd, sym, status="missed", entry_due=due.isoformat(),
                           note="entry close passed before the order could go in")
                notify(f"pm3-v1 paper: signal {sd} MISSED; its entry close ({due}) passed "
                       "before the order could go in (PC or Gateway off?).")
            continue
        halted = halt_reason(ledger(conn))
        if halted:
            if dry:
                act(f"log signal {sd} as skipped ({halted})")
            else:
                for sym in LEGS:
                    upsert(conn, sd, sym, status="skipped", note="halted: " + halted)
                notify(f"pm3-v1 paper: signal {sd} NOT traded: {halted}.")
            continue
        for sym in LEGS:
            px = broker.price(sym)
            qty, stop_px = shares_for(px), stop_for(px)
            problem = entry_problem(ledger(conn), qty, px)
            if problem:
                if not dry:
                    upsert(conn, sd, sym, status="skipped", entry_due=due.isoformat(), note="risk limit: " + problem)
                notify(f"pm3-v1 paper: {sym} entry (signal {sd}) blocked: {problem}.")
                continue
            if broker.open_order(ref(sd, sym, "entry")) or broker.fill(ref(sd, sym, "entry")):
                if not dry:
                    upsert(conn, sd, sym, status="error", entry_due=due.isoformat(),
                           note="entry order already at the broker from an earlier run; not placed again")
                notify(f"pm3-v1 paper: an entry for {sym} (signal {sd}) is already at the broker but not in "
                       "the ledger; not placing a second one. Check the account by hand.")
                continue
            if dry:
                act(f"place MOC BUY {qty} {sym} (~{px:.2f}) with GTC stop {stop_px} (signal {sd})")
                continue
            pos_before = broker.position(sym)
            pt, st = broker.place_entry(sd, sym, qty, stop_px)  # st is None if the stop comes after the fill
            if broker.accepted(pt) and (st is None or broker.accepted(st)):
                upsert(conn, sd, sym, status="entry_placed", entry_due=due.isoformat(), qty=qty,
                       ref_price=px, stop_price=stop_px, entry_order_id=pt.order.orderId, pos_before=pos_before,
                       stop_order_id=st.order.orderId if st is not None else None)
                notify(f"pm3-v1 paper: MOC BUY {qty} {sym} (~{px:.2f}) for the {due} close, stop {stop_px} GTC "
                       f"{'attached' if st is not None else 'to follow the fill'} "
                       f"(signal {sd}, exit after {HOLD_DAYS} sessions).")
            else:
                for t in (x for x in (pt, st) if x is not None):
                    if t.orderStatus.status not in ("Cancelled", "ApiCancelled", "Inactive", "canceled", "rejected"):
                        broker.cancel(t)
                upsert(conn, sd, sym, status="error", entry_due=due.isoformat(),
                       note=f"entry rejected: {broker.why(pt)}" + (f" / {broker.why(st)}" if st is not None else ""))
                notify(f"pm3-v1 paper: entry for {sym} (signal {sd}) REJECTED: {broker.why(pt)}")


def print_status(conn):
    rows = ledger(conn)
    print(f"risk: {halt_reason(rows) or 'entries allowed'}; realised {realised_pnl(rows):+,.0f} USD "
          f"(limit -{LOSS_LIMIT:,.0f}); exposure {gross_exposure(rows):,.0f} of {MAX_GROSS:,.0f} USD")
    if not rows:
        print("No paper trades yet.")
        return
    for r in rows:
        print(f"{r['signal_day']} {r['symbol']:<4} {r['status']:<12} entry {r['entry_due'] or '-'} "
              f"exit {r['exit_due'] or '-'} qty {r['qty'] or '-'} in {r['entry_price'] or '-'} "
              f"out {r['exit_price'] or '-'} {r['note'] or ''}")


def main():
    conn = db()
    if "--status" in sys.argv:
        return print_status(conn)
    if "--halt" in sys.argv:
        why = " ".join(sys.argv[sys.argv.index("--halt") + 1:]) or "halted by hand"
        HALT_FILE.write_text(f"{why} ({datetime.now().isoformat(timespec='minutes')})\n")
        return notify(f"pm3-v1 paper: kill switch ON ({why}). No new entries; open trades still exit.")
    if "--resume" in sys.argv:
        if HALT_FILE.exists():  # a full on/off cycle: gate 8 of docs/GO_LIVE.md
            state_set(conn, "kill_switch_cycled", datetime.now().isoformat(timespec="minutes"))
        HALT_FILE.unlink(missing_ok=True)
        return notify("pm3-v1 paper: kill switch off; new entries allowed.")
    dry = "--dry-run" in sys.argv
    if not dry and not needs_broker(conn):
        state_set(conn, "gateway_down_since", None)
        return
    try:
        broker = Broker()
    except SystemExit:
        raise
    except Exception as exc:
        print(f"{datetime.now().isoformat(timespec='seconds')} cannot reach IB Gateway on {HOST}:{PORT}: {exc}")
        now = int(datetime.now(timezone.utc).timestamp())
        since = state_get(conn, "gateway_down_since")
        if since is None:
            state_set(conn, "gateway_down_since", now)
        elif now - int(since) >= GATEWAY_ALERT_AFTER:
            alert_once(conn, f"gateway:{since}",
                       f"pm3-v1 paper: IB Gateway unreachable for {(now - int(since)) // 60} min while a "
                       f"signal or open trade needs it ({exc}). Start the Gateway.")
        sys.exit(1)
    state_set(conn, "gateway_down_since", None)
    try:
        run(broker, conn, dry)
    finally:
        broker.ib.disconnect()


if __name__ == "__main__":
    main()
