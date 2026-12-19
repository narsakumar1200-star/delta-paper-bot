import os, json, time, requests
import pandas as pd
from datetime import datetime, timezone, timedelta

BASE_URL = "https://api.india.delta.exchange"
SYMBOLS = ["BTCUSD", "ETHUSD"]
# नुकसान देने वाला 15m टाइमफ्रेम बंद; केवल 5m और 1h चालू
TIMEFRAMES = {"5m": 300, "1h": 3600}

RR_RATIO = 5.0
BREAKEVEN_RR = 2.0      # 1:2 प्रॉफिट पर SL को Entry (0 लॉस) पर ले आएगा
RISK_PER_TRADE = 1000.0
STATE_FILE = "paper_wallet.json"
LOG_FILE = "paper_trades_log.csv"

TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
IST = timezone(timedelta(hours=5, minutes=30))

# पुरानी फिक्स तारीख: 15 नवंबर 2026 सुबह 10:00 AM IST
START_FROM_TS = int(datetime(2026, 11, 15, 10, 0, 0, tzinfo=IST).timestamp())
RULE_VERSION = "v4_all_fixes_sell5_breakeven_nov15"

def fmt_ist(ts):
    return datetime.fromtimestamp(int(ts), tz=IST).strftime("%d-%b %I:%M %p IST")

def send_tg(msg):
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT_ID, "text": msg, "parse_mode": "HTML"},
            timeout=10
        )
    except Exception as e:
        print("TG Error:", e)

def load_wallet():
    if os.path.exists(STATE_FILE) and os.path.getsize(STATE_FILE) > 0:
        try:
            with open(STATE_FILE, "r") as f:
                data = json.load(f)
                if data.get("rule_version") == RULE_VERSION:
                    return data
        except Exception:
            pass
    # नए v4 नियमों के साथ 15 नवंबर 10:00 AM IST से फ्रेश रीसेट
    if os.path.exists(LOG_FILE):
        os.remove(LOG_FILE)
    return {
        "rule_version": RULE_VERSION,
        "balance": 100000.0,
        "open_trades": {},
        "total_trades": 0,
        "wins": 0,
        "losses": 0,
        "breakevens": 0,
        "last_checked_ts": START_FROM_TS
    }

def save_wallet(data):
    with open(STATE_FILE, "w") as f:
        json.dump(data, f, indent=4)

def log_trade(row):
    df = pd.DataFrame([row])
    header = not os.path.exists(LOG_FILE)
    df.to_csv(LOG_FILE, mode="a", header=header, index=False)

def fetch_candles(symbol, resolution, sec, since_ts):
    end = int(time.time())
    start = min(since_ts - (sec * 80), end - (sec * 400))
    url = f"{BASE_URL}/v2/history/candles?resolution={resolution}&symbol={symbol}&start={start}&end={end}"
    r = requests.get(url, timeout=15).json()
    if not r.get("success") or not r.get("result"):
        return None
    df = pd.DataFrame(r["result"]).drop_duplicates(subset=["time"]).sort_values("time").reset_index(drop=True)
    df["ema5"] = df["close"].ewm(span=5, adjust=False).mean()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
    df["range"] = df["high"] - df["low"]
    df["avg_range"] = df["range"].rolling(20).mean()
    return df

def is_valid_alert_size(alert_row):
    rng = float(alert_row["range"])
    avg_rng = float(alert_row["avg_range"]) if pd.notna(alert_row["avg_range"]) else rng
    if avg_rng <= 0:
        return True
    # बहुत छोटी (<0.4x) और बहुत बड़ी (>2.5x) कैंडल को छोड़ दें
    return (0.4 * avg_rng) <= rng <= (2.5 * avg_rng)

def check_exit_candle(frow, t):
    high, low = float(frow["high"]), float(frow["low"])
    entry, sl, target = t["entry"], t["sl"], t["target"]
    be_trigger = t["be_trigger"]

    # 1. पहले 1:2 Breakeven चेक करें
    if not t.get("be_hit", False) and low <= be_trigger:
        t["sl"] = entry
        t["be_hit"] = True
        sl = entry

    # 2. SL या Target चेक
    if high >= sl:
        if t.get("be_hit", False):
            return "BREAKEVEN (0₹) ⚖️", 0.0
        return "SL HIT ❌", -RISK_PER_TRADE
    elif low <= target:
        return "TARGET HIT 🎯", RISK_PER_TRADE * RR_RATIO
    return None, 0.0

wallet = load_wallet()
last_ts = max(int(wallet.get("last_checked_ts", START_FROM_TS)), START_FROM_TS)
now_ts = int(time.time())
now_str = fmt_ist(now_ts)
wallet["last_checked"] = now_str

for sym in SYMBOLS:
    for tf, sec in TIMEFRAMES.items():
        key = f"SELL5_V4|{sym}_{tf}"
        df = fetch_candles(sym, tf, sec, last_ts)
        if df is None or len(df) < 55:
            continue

        resume_ts = last_ts

        # 1. पहले से खुले ट्रेड को चेक करें
        if key in wallet["open_trades"]:
            t = wallet["open_trades"][key]
            entry_ts = int(t.get("entry_ts", last_ts))
            active_df = df[df["time"] > entry_ts]
            hit, pnl, hit_time, exit_candle_ts = None, 0.0, now_str, entry_ts

            for _, row in active_df.iterrows():
                hit, pnl = check_exit_candle(row, t)
                if hit:
                    hit_time, exit_candle_ts = fmt_ist(row["time"]), int(row["time"])
                    break

            if hit:
                wallet["balance"] += pnl
                wallet["total_trades"] += 1
                if pnl > 0: wallet["wins"] += 1
                elif pnl < 0: wallet["losses"] += 1
                else: wallet["breakevens"] = wallet.get("breakevens", 0) + 1
                del wallet["open_trades"][key]
                resume_ts = exit_candle_ts + sec
                log_trade({
                    "Exit_Time": hit_time, "Strategy": "SELL-5EMA (v4 All Fixes)", "Symbol": sym, "TF": tf,
                    "Side": "SELL", "Entry": t["entry"], "SL": t["sl"], "Target": t["target"],
                    "Status": hit, "PnL_Rs": pnl, "Balance_Rs": round(wallet["balance"], 2)
                })
                send_tg(f"<b>{hit} — {sym} ({tf})</b>\nEntry: {t['entry']} | Exit: {hit_time}\nP&L: <b>₹{pnl:+.0f}</b> | Bal: <b>₹{wallet['balance']:,.2f}</b>")
            else:
                continue

        # 2. नई कैंडल्स स्कैन करें (15-Nov 10:00 AM IST से, बिना डुप्लीकेट)
        idx = 51
        while idx < len(df):
            if key in wallet["open_trades"]:
                break
            brk = df.iloc[idx]
            brk_ts = int(brk["time"])
            if brk_ts < resume_ts or brk_ts < START_FROM_TS:
                idx += 1
                continue

            alert = df.iloc[idx - 1]
            # 5-EMA Alert + 50-EMA ट्रेंड फिल्टर + Alert Size फिल्टर
            ema_ok = float(alert["low"]) > float(alert["ema5"]) and float(brk["low"]) < float(alert["low"])
            trend_ok = float(brk["close"]) <= float(brk["ema50"]) or float(alert["close"]) < float(alert["open"])
            size_ok = is_valid_alert_size(alert)

            if ema_ok and trend_ok and size_ok:
                entry = float(alert["low"])
                sl = float(alert["high"])
                risk = sl - entry
                if risk > 0:
                    target = round(entry - (risk * RR_RATIO), 2)
                    be_trigger = round(entry - (risk * BREAKEVEN_RR), 2)
                    trade_obj = {
                        "strategy": "SELL-5EMA (v4 All Fixes)", "side": "SELL",
                        "entry": round(entry, 2), "sl": round(sl, 2), "target": target,
                        "be_trigger": be_trigger, "be_hit": False,
                        "risk_rs": RISK_PER_TRADE, "reward_rs": RISK_PER_TRADE * RR_RATIO,
                        "time": fmt_ist(brk_ts), "entry_ts": brk_ts
                    }

                    closed_status, closed_pnl, exit_time_str, exit_idx = None, 0.0, None, idx
                    for j in range(idx, len(df)):
                        frow = df.iloc[j]
                        closed_status, closed_pnl = check_exit_candle(frow, trade_obj)
                        if closed_status:
                            exit_time_str, exit_idx = fmt_ist(frow["time"]), j
                            break

                    if closed_status:
                        wallet["balance"] += closed_pnl
                        wallet["total_trades"] += 1
                        if closed_pnl > 0: wallet["wins"] += 1
                        elif closed_pnl < 0: wallet["losses"] += 1
                        else: wallet["breakevens"] = wallet.get("breakevens", 0) + 1
                        log_trade({
                            "Exit_Time": exit_time_str, "Strategy": "SELL-5EMA (v4 All Fixes)", "Symbol": sym, "TF": tf,
                            "Side": "SELL", "Entry": trade_obj["entry"], "SL": trade_obj["sl"], "Target": target,
                            "Status": closed_status, "PnL_Rs": closed_pnl, "Balance_Rs": round(wallet["balance"], 2)
                        })
                        idx = exit_idx + 1
                        continue
                    else:
                        wallet["open_trades"][key] = trade_obj
                        send_tg(f"🔴 <b>LIVE SELL (v4) — {sym} ({tf})</b>\nEntry: {trade_obj['entry']} | SL: {trade_obj['sl']}\nTarget (1:5): {target} | BE (1:2): {be_trigger}")
                        break
            idx += 1

wallet["last_checked_ts"] = now_ts
save_wallet(wallet)
