import os, json, time, requests
import pandas as pd
from datetime import datetime, timezone, timedelta

API_BASES = [
    "https://api.india.delta.exchange",
    "https://api.delta.exchange"
]
SYMBOLS = ["BTCUSD", "ETHUSD"]
TIMEFRAMES = {"5m": 300, "1h": 3600}

RR_LIST = [3, 4, 5, 10]
RISK_PER_TRADE = 1000.0
START_BALANCE = 100000.0

STATE_FILE = "paper_wallet.json"
LOG_FILE = "paper_trades_log.csv"
REPORT_JSON = "RR_ANALYSIS.json"
DASHBOARD_HTML = "index.html"

TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
IST = timezone(timedelta(hours=5, minutes=30))

START_FROM_TS = int(datetime(2026, 11, 15, 10, 0, 0, tzinfo=IST).timestamp())
RULE_VERSION = "v6_clean_sell5_multi_rr_dec2026"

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

def fetch_candles(symbol, resolution, sec):
    end = int(time.time())
    start = START_FROM_TS - (sec * 80)

    for base in API_BASES:
        rows = []
        cur_end = end
        guards = 0
        while cur_end > start and guards < 40:
            guards += 1
            cur_start = max(start, cur_end - (sec * 500))
            url = f"{base}/v2/history/candles?resolution={resolution}&symbol={symbol}&start={cur_start}&end={cur_end}"
            try:
                resp = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
                data = resp.json()
                if data.get("success") and data.get("result"):
                    rows.extend(data["result"])
                else:
                    break
            except Exception as e:
                print(f"[WARN] {base} {symbol} {resolution}: {e}")
                break
            cur_end = cur_start - sec
            time.sleep(0.2)

        if rows:
            df = pd.DataFrame(rows).drop_duplicates(subset=["time"]).sort_values("time").reset_index(drop=True)
            for col in ["open", "high", "low", "close"]:
                df[col] = pd.to_numeric(df[col], errors="coerce")
            df = df.dropna(subset=["time", "high", "low", "close"]).reset_index(drop=True)
            if len(df) >= 20:
                df["ema5"] = df["close"].ewm(span=5, adjust=False).mean()
                print(f"[OK] {symbol} {resolution} via {base}: {len(df)} candles")
                return df

    print(f"[FAIL] {symbol} {resolution}: No valid candles")
    return None

def simulate_rr(all_dfs, rr_val):
    balance = START_BALANCE
    wins = losses = open_count = 0
    trades = []
    tf_stats = {}
    open_trades_map = {}

    for (sym, tf), df in all_dfs.items():
        key = f"SELL5|{sym}_{tf}"
        tf_key = f"{sym}_{tf}"
        tf_wins = tf_losses = 0
        tf_pnl = 0.0

        if df is None or len(df) < 20:
            tf_stats[tf_key] = {"wins": 0, "losses": 0, "pnl": 0.0}
            continue

        idx = 10
        while idx < len(df):
            brk = df.iloc[idx]
            brk_ts = int(brk["time"])
            if brk_ts < START_FROM_TS:
                idx += 1
                continue

            alert = df.iloc[idx - 1]
            alert_low = float(alert["low"])
            alert_high = float(alert["high"])
            alert_ema5 = float(alert["ema5"])
            brk_low = float(brk["low"])

            if alert_low > alert_ema5 and brk_low < alert_low:
                entry = alert_low
                sl = alert_high
                risk = sl - entry
                if risk > 0:
                    target = round(entry - (risk * rr_val), 2)
                    hit, pnl, exit_time, exit_idx = "OPEN", 0.0, "-", idx

                    for j in range(idx + 1, len(df)):
                        frow = df.iloc[j]
                        if float(frow["high"]) >= sl:
                            hit, pnl, exit_time, exit_idx = "SL HIT", -RISK_PER_TRADE, fmt_ist(frow["time"]), j
                            break
                        if float(frow["low"]) <= target:
                            hit, pnl, exit_time, exit_idx = f"TGT 1:{rr_val}", RISK_PER_TRADE * rr_val, fmt_ist(frow["time"]), j
                            break

                    if hit != "OPEN":
                        balance += pnl
                        tf_pnl += pnl
                        if pnl > 0:
                            wins += 1
                            tf_wins += 1
                        else:
                            losses += 1
                            tf_losses += 1
                        trades.append({
                            "Exit_Time": exit_time,
                            "RR": f"1:{rr_val}",
                            "Strategy": "SELL-5EMA",
                            "Symbol": sym,
                            "TF": tf,
                            "Side": "SELL",
                            "Entry": round(entry, 2),
                            "SL": round(sl, 2),
                            "Target": target,
                            "Status": hit,
                            "PnL_Rs": pnl,
                            "Balance_Rs": round(balance, 2)
                        })
                        idx = exit_idx + 1
                        continue
                    else:
                        open_count += 1
                        open_trades_map[key] = {
                            "strategy": "SELL-5EMA",
                            "side": "SELL",
                            "entry": round(entry, 2),
                            "sl": round(sl, 2),
                            "target": target,
                            "time": fmt_ist(brk_ts),
                            "entry_ts": brk_ts
                        }
                        break
            idx += 1

        tf_stats[tf_key] = {"wins": tf_wins, "losses": tf_losses, "pnl": round(tf_pnl, 2)}

    closed = wins + losses
    win_rate = round((wins / closed) * 100, 2) if closed > 0 else 0.0
    net_pnl = round(balance - START_BALANCE, 2)
    return {
        "rr": f"1:{rr_val}",
        "rr_val": rr_val,
        "total_trades": closed,
        "wins": wins,
        "losses": losses,
        "open_trades_count": open_count,
        "win_rate": win_rate,
        "net_pnl": net_pnl,
        "balance": round(balance, 2),
        "tf_stats": tf_stats,
        "open_trades_map": open_trades_map,
        "trades": trades
    }

def build_html(summary_list, now_str, best_rr):
    rows_html = ""
    for s in summary_list:
        color = "#3fb950" if s["net_pnl"] >= 0 else "#f85149"
        badge = " [BEST]" if s["rr"] == best_rr else ""
        rows_html += (
            f"<tr><td><b>{s['rr']}{badge}</b></td>"
            f"<td>{s['total_trades']}</td>"
            f"<td style='color:#3fb950'>{s['wins']}W</td>"
            f"<td style='color:#f85149'>{s['losses']}L</td>"
            f"<td>{s['win_rate']}%</td>"
            f"<td style='color:{color}'><b>Rs.{s['net_pnl']:+,.0f}</b></td>"
            f"<td style='color:{color}'><b>Rs.{s['balance']:,.0f}</b></td></tr>"
        )

    detail_rows = ""
    for s in summary_list:
        for k, st in s["tf_stats"].items():
            color = "#3fb950" if st["pnl"] >= 0 else "#f85149"
            detail_rows += (
                f"<tr><td>{s['rr']}</td><td>{k}</td>"
                f"<td>{st['wins']}W / {st['losses']}L</td>"
                f"<td style='color:{color}'><b>Rs.{st['pnl']:+,.0f}</b></td></tr>"
            )

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<title>5-EMA SELL Multi-RR Dashboard</title>
<style>
  body {{ font-family: Arial, sans-serif; background:#0d1117; color:#e6edf3; padding:20px; max-width:980px; margin:auto; }}
  h2 {{ color:#58a6ff; margin-bottom:4px; }}
  .sub {{ color:#8b949e; font-size:13px; margin-bottom:18px; }}
  table {{ width:100%; border-collapse:collapse; background:#161b22; margin-bottom:24px; }}
  th, td {{ padding:10px; border:1px solid #30363d; text-align:center; }}
  th {{ background:#21262d; }}
</style>
</head>
<body>
  <h2>5-EMA SELL Multi-RR Dashboard (1:3, 1:4, 1:5, 1:10)</h2>
  <div class="sub">Range: 15-Nov 10:00 AM IST to {now_str} | Pairs: BTCUSD, ETHUSD | TFs: 5m, 1h</div>
  <table>
    <tr><th>RR</th><th>Trades</th><th>Wins</th><th>Losses</th><th>Win Rate</th><th>Net P&L</th><th>Balance</th></tr>
    {rows_html}
  </table>
  <h3>Coin & Timeframe Breakdown</h3>
  <table>
    <tr><th>RR</th><th>Pair_TF</th><th>W / L</th><th>Net P&L</th></tr>
    {detail_rows}
  </table>
</body>
</html>"""

def main():
    now_ts = int(time.time())
    now_str = fmt_ist(now_ts)

    all_dfs = {
        (sym, tf): fetch_candles(sym, tf, sec)
        for sym in SYMBOLS
        for tf, sec in TIMEFRAMES.items()
    }

    results = []
    trades_1to5 = []
    open_map_1to5 = {}

    for rr in RR_LIST:
        sim = simulate_rr(all_dfs, rr)
        if rr == 5:
            trades_1to5 = sim["trades"]
            open_map_1to5 = sim["open_trades_map"]
        results.append({k: v for k, v in sim.items() if k not in ("trades", "open_trades_map")})

    best = max(results, key=lambda x: x["net_pnl"])
    res_5 = next(x for x in results if x["rr_val"] == 5)

    with open(REPORT_JSON, "w", encoding="utf-8") as f:
        json.dump({"updated": now_str, "best_rr": best["rr"], "results": results}, f, indent=4)

    wallet = {
        "rule_version": RULE_VERSION,
        "balance": res_5["balance"],
        "open_trades": open_map_1to5,
        "best_rr": best["rr"],
        "total_trades": res_5["total_trades"],
        "wins": res_5["wins"],
        "losses": res_5["losses"],
        "multi_rr_summary": {
            x["rr"]: {"pnl": x["net_pnl"], "balance": x["balance"], "win_rate": x["win_rate"]}
            for x in results
        },
        "last_checked_ts": now_ts,
        "last_checked": now_str
    }
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(wallet, f, indent=4)

    cols = ["Exit_Time", "RR", "Strategy", "Symbol", "TF", "Side", "Entry", "SL", "Target", "Status", "PnL_Rs", "Balance_Rs"]
    pd.DataFrame(trades_1to5, columns=cols).to_csv(LOG_FILE, index=False)

    with open(DASHBOARD_HTML, "w", encoding="utf-8") as f:
        f.write(build_html(results, now_str, best["rr"]))

    summary_lines = "\n".join(
        [f"<b>{r['rr']}</b>: Rs.{r['net_pnl']:+,.0f} ({r['wins']}W/{r['losses']}L)" for r in results]
    )
    send_tg(f"<b>Multi-RR Sync ({now_str})</b>\n{summary_lines}\nBest: <b>{best['rr']}</b>")

    print(f"DONE [{now_str}] | Best={best['rr']} | 1:5 Trades={res_5['total_trades']} | Bal=Rs.{res_5['balance']:,.0f}")

if __name__ == "__main__":
    main()
