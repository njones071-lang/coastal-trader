import sqlite3
import time
import os
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

APP_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("DB_PATH", str(APP_DIR / "coastal_trader.db")))
STARTING_BALANCE = 250.00
RISK_FRACTION = 0.005
MAX_NOTIONAL_FRACTION = 0.25
DAILY_LOSS_LIMIT = 5.00
STOP_PCT = 0.02
TARGET_PCT = 0.04
FEE_RATE = 0.0026  # conservative configurable estimate: 0.26% per side
PAIRS = {"BTC/AUD": "XBT/AUD", "ETH/AUD": "ETH/AUD"}
KRAKEN_URL = "https://api.kraken.com/0/public/OHLC"


st.set_page_config(page_title="Coastal Trader 1.0", page_icon="🌊", layout="wide")

# Set APP_PASSWORD in the hosting provider's secret/environment settings.
# No password is required for local-only use when APP_PASSWORD is unset.
APP_PASSWORD = os.environ.get("APP_PASSWORD", "").strip()
if APP_PASSWORD:
    if not st.session_state.get("authenticated", False):
        st.title("🌊 Coastal Trader")
        st.caption("Private paper-trading dashboard")
        entered = st.text_input("Dashboard password", type="password")
        if st.button("Unlock dashboard", type="primary"):
            if entered == APP_PASSWORD:
                st.session_state["authenticated"] = True
                st.rerun()
            else:
                st.error("Incorrect password.")
        st.stop()

def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=20)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS state (
            id INTEGER PRIMARY KEY CHECK(id=1),
            balance REAL NOT NULL,
            updated_at TEXT
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS positions (
            pair TEXT PRIMARY KEY,
            entry REAL NOT NULL,
            qty REAL NOT NULL,
            notional REAL NOT NULL,
            stop REAL NOT NULL,
            target REAL NOT NULL,
            entry_fee REAL NOT NULL,
            opened_at TEXT NOT NULL
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pair TEXT NOT NULL,
            side TEXT NOT NULL,
            entry REAL NOT NULL,
            exit REAL NOT NULL,
            qty REAL NOT NULL,
            gross_pnl REAL NOT NULL,
            fees REAL NOT NULL,
            net_pnl REAL NOT NULL,
            opened_at TEXT NOT NULL,
            closed_at TEXT NOT NULL,
            reason TEXT NOT NULL
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS processed (
            pair TEXT PRIMARY KEY,
            candle_ts INTEGER NOT NULL
        )""")
        con.execute("INSERT OR IGNORE INTO state(id,balance,updated_at) VALUES(1,?,?)",
                    (STARTING_BALANCE, datetime.now(timezone.utc).isoformat()))

def get_balance():
    with db() as con:
        return float(con.execute("SELECT balance FROM state WHERE id=1").fetchone()["balance"])

def set_balance(value):
    with db() as con:
        con.execute("UPDATE state SET balance=?, updated_at=? WHERE id=1",
                    (float(value), datetime.now(timezone.utc).isoformat()))

def fetch_ohlc(pair):
    response = requests.get(KRAKEN_URL, params={"pair": pair, "interval": 60}, timeout=15)
    response.raise_for_status()
    payload = response.json()
    if payload.get("error"):
        raise RuntimeError("; ".join(payload["error"]))
    result = payload["result"]
    key = next(k for k in result.keys() if k != "last")
    rows = result[key]
    # Kraken's final row is the currently-forming candle; discard it to avoid look-ahead.
    rows = rows[:-1]
    df = pd.DataFrame(rows, columns=[
        "timestamp", "open", "high", "low", "close", "vwap", "volume", "count"
    ])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["timestamp"] = pd.to_datetime(pd.to_numeric(df["timestamp"]), unit="s", utc=True)
    df = df.dropna().sort_values("timestamp").reset_index(drop=True)
    if len(df) < 60:
        raise RuntimeError(f"Not enough completed hourly candles for {pair}.")
    return add_indicators(df)

def add_indicators(df):
    out = df.copy()
    out["ema20"] = out["close"].ewm(span=20, adjust=False).mean()
    out["ema50"] = out["close"].ewm(span=50, adjust=False).mean()
    delta = out["close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.where(loss != 0)
    rsi = 100 - (100 / (1 + rs))
    # Handle edge cases explicitly: uninterrupted gains -> 100, losses -> 0,
    # and a completely flat series -> neutral 50.
    rsi = rsi.mask((loss == 0) & (gain > 0), 100)
    rsi = rsi.mask((gain == 0) & (loss > 0), 0)
    out["rsi"] = rsi.fillna(50)
    return out

def signal_at(df, i):
    if i < 51:
        return False
    prev, cur = df.iloc[i-1], df.iloc[i]
    trend = cur.ema20 > cur.ema50
    pullback_recovery = prev.rsi <= 40 and cur.rsi > 40
    price_confirmation = cur.close > cur.open and cur.close > cur.ema20
    return bool(trend and pullback_recovery and price_confirmation)

def get_position(pair):
    with db() as con:
        row = con.execute("SELECT * FROM positions WHERE pair=?", (pair,)).fetchone()
        return dict(row) if row else None

def get_processed(pair):
    with db() as con:
        row = con.execute("SELECT candle_ts FROM processed WHERE pair=?", (pair,)).fetchone()
        return int(row["candle_ts"]) if row else 0

def mark_processed(pair, ts):
    with db() as con:
        con.execute("""INSERT INTO processed(pair,candle_ts) VALUES(?,?)
                       ON CONFLICT(pair) DO UPDATE SET candle_ts=excluded.candle_ts""",
                    (pair, int(ts)))

def daily_realized_loss():
    today = datetime.now(timezone.utc).date().isoformat()
    with db() as con:
        rows = con.execute("SELECT net_pnl FROM trades WHERE substr(closed_at,1,10)=?", (today,)).fetchall()
    return sum(float(r["net_pnl"]) for r in rows)

def open_position(pair, price, ts):
    balance = get_balance()
    risk_cash = balance * RISK_FRACTION
    stop_distance = price * STOP_PCT
    qty_by_risk = risk_cash / stop_distance
    max_notional = balance * MAX_NOTIONAL_FRACTION
    qty = min(qty_by_risk, max_notional / price)
    notional = qty * price
    fee = notional * FEE_RATE
    # Keep fees affordable and never borrow/short.
    if notional + fee > balance:
        return False
    stop = price * (1 - STOP_PCT)
    target = price * (1 + TARGET_PCT)
    with db() as con:
        con.execute("""INSERT OR REPLACE INTO positions
            (pair,entry,qty,notional,stop,target,entry_fee,opened_at)
            VALUES(?,?,?,?,?,?,?,?)""",
            (pair, price, qty, notional, stop, target, fee, ts.isoformat()))
        con.execute("UPDATE state SET balance=balance-?, updated_at=? WHERE id=1",
                    (notional + fee, datetime.now(timezone.utc).isoformat()))
    return True

def close_position(pair, exit_price, ts, reason):
    pos = get_position(pair)
    if not pos:
        return
    gross = (exit_price - pos["entry"]) * pos["qty"]
    exit_fee = exit_price * pos["qty"] * FEE_RATE
    fees = pos["entry_fee"] + exit_fee
    net = gross - fees
    # Return sale proceeds less exit fee; entry fee was already deducted at entry.
    proceeds = exit_price * pos["qty"] - exit_fee
    with db() as con:
        con.execute("UPDATE state SET balance=balance+?, updated_at=? WHERE id=1",
                    (proceeds, datetime.now(timezone.utc).isoformat()))
        con.execute("""INSERT INTO trades
            (pair,side,entry,exit,qty,gross_pnl,fees,net_pnl,opened_at,closed_at,reason)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (pair, "LONG", pos["entry"], exit_price, pos["qty"], gross, fees, net,
             pos["opened_at"], ts.isoformat(), reason))
        con.execute("DELETE FROM positions WHERE pair=?", (pair,))

def process_pair(display_pair, kraken_pair):
    df = fetch_ohlc(kraken_pair)
    latest = df.iloc[-1]
    ts = int(latest.timestamp.timestamp())
    if ts <= get_processed(display_pair):
        return df, "Waiting for next completed hourly candle"
    pos = get_position(display_pair)
    if pos:
        # Conservative same-candle assumption: if both levels trade, assume stop hit first.
        if latest.low <= pos["stop"]:
            close_position(display_pair, pos["stop"], latest.timestamp, "Stop-loss")
            status = "Closed at stop-loss"
        elif latest.high >= pos["target"]:
            close_position(display_pair, pos["target"], latest.timestamp, "Take-profit")
            status = "Closed at take-profit"
        else:
            status = "Position held"
    else:
        with db() as con:
            other_open = con.execute("SELECT pair FROM positions LIMIT 1").fetchone()
        if other_open:
            status = f"One-position limit: {other_open['pair']} is already open"
        elif daily_realized_loss() <= -DAILY_LOSS_LIMIT:
            status = "Daily loss limit reached; entries paused"
        elif signal_at(df, len(df)-1):
            if open_position(display_pair, float(latest.close), latest.timestamp):
                status = "Paper buy opened"
            else:
                status = "Insufficient available balance"
        else:
            status = "No entry signal"
    mark_processed(display_pair, ts)
    return df, status

def read_tables():
    with db() as con:
        trades = pd.read_sql_query("SELECT * FROM trades ORDER BY id DESC", con)
        positions = pd.read_sql_query("SELECT * FROM positions", con)
    return trades, positions

def reset_paper_account():
    with db() as con:
        con.execute("DELETE FROM positions")
        con.execute("DELETE FROM trades")
        con.execute("DELETE FROM processed")
        con.execute("UPDATE state SET balance=?, updated_at=?", (STARTING_BALANCE, datetime.now(timezone.utc).isoformat()))

init_db()

st.title("🌊 Coastal Trader 1.0")
st.caption("AUD spot-market paper trading · BTC/AUD and ETH/AUD · No real orders or exchange keys")
st.warning("Paper mode only. This app uses public Kraken market data and simulated fills. It does not place real trades. Market data, fees and simulated execution may differ from a live exchange.")

with st.sidebar:
    st.header("Bot controls")
    st.metric("Mode", "PAPER")
    st.metric("Starting balance", f"${STARTING_BALANCE:,.2f} AUD")
    st.write("**Risk controls**")
    st.write(f"- Risk per trade: {RISK_FRACTION:.1%}")
    st.write(f"- Max position: {MAX_NOTIONAL_FRACTION:.0%} of balance")
    st.write(f"- Daily loss pause: ${DAILY_LOSS_LIMIT:.2f}")
    st.write(f"- Stop / target: {STOP_PCT:.1%} / {TARGET_PCT:.1%}")
    st.write(f"- Estimated fee: {FEE_RATE:.2%} each side")
    if st.button("Reset paper account", type="secondary"):
        reset_paper_account()
        st.success("Paper account reset to $250 AUD.")
        st.rerun()

@st.fragment(run_every=60)
def live_panel():
    st.subheader("Market monitor")
    cols = st.columns(2)
    market_frames = {}
    statuses = {}
    for idx, (display_pair, kraken_pair) in enumerate(PAIRS.items()):
        with cols[idx]:
            try:
                df, status = process_pair(display_pair, kraken_pair)
                market_frames[display_pair] = df
                statuses[display_pair] = status
                last = df.iloc[-1]
                st.metric(display_pair, f"${last.close:,.2f} AUD",
                          f"RSI {last.rsi:.1f}")
                st.caption(status)
                pos = get_position(display_pair)
                if pos:
                    st.write(f"Open paper position: {pos['qty']:.6f} units")
                    st.write(f"Entry ${pos['entry']:,.2f} · Stop ${pos['stop']:,.2f} · Target ${pos['target']:,.2f}")
                fig = go.Figure()
                fig.add_trace(go.Scatter(x=df.timestamp.tail(120), y=df.close.tail(120), name="Close"))
                fig.add_trace(go.Scatter(x=df.timestamp.tail(120), y=df.ema20.tail(120), name="EMA 20"))
                fig.add_trace(go.Scatter(x=df.timestamp.tail(120), y=df.ema50.tail(120), name="EMA 50"))
                fig.update_layout(height=280, margin=dict(l=10,r=10,t=25,b=10),
                                  legend=dict(orientation="h", y=1.12), yaxis_title="AUD")
                st.plotly_chart(fig, use_container_width=True)
            except Exception as exc:
                st.error(f"{display_pair}: market data unavailable — {exc}")
    return market_frames, statuses

live_panel()

balance = get_balance()
trades, positions = read_tables()
realized = float(trades["net_pnl"].sum()) if not trades.empty else 0.0
open_unrealized = 0.0
for _, p in positions.iterrows():
    try:
        pair_key = PAIRS[p["pair"]]
        current = fetch_ohlc(pair_key).iloc[-1].close
        open_unrealized += (current - p["entry"]) * p["qty"]
    except Exception:
        pass

st.subheader("Account overview")
a,b,c,d = st.columns(4)
a.metric("Available balance", f"${balance:,.2f} AUD")
b.metric("Realized P/L", f"${realized:+,.2f} AUD")
c.metric("Open positions", str(len(positions)))
d.metric("Today's realized P/L", f"${daily_realized_loss():+,.2f} AUD")

st.subheader("Open paper positions")
if positions.empty:
    st.info("No open positions. The bot waits for a confirmed hourly signal.")
else:
    st.dataframe(positions, use_container_width=True, hide_index=True)

st.subheader("Trade history")
if trades.empty:
    st.info("No completed paper trades yet. The bot only evaluates completed hourly candles.")
else:
    view = trades[["closed_at","pair","entry","exit","qty","gross_pnl","fees","net_pnl","reason"]].copy()
    st.dataframe(view, use_container_width=True, hide_index=True)
    st.download_button("Download trade history CSV", trades.to_csv(index=False), "coastal_trader_trades.csv", "text/csv")

st.caption("Strategy: EMA20 > EMA50, RSI crosses above 40, bullish close above EMA20. Fixed 2% stop and 4% target. A new decision is made once per completed 1-hour candle. Historical candles are limited by Kraken's public OHLC endpoint; this is not a multi-year backtest.")
