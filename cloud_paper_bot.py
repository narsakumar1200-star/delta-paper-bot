import os, json, time, requests
import pandas as pd
from datetime import datetime, timezone, timedelta

BASE_URL = "https://api.india.delta.exchange"
SYMBOLS = ["BTCUSD", "ETHUSD"]
TIMEFRAMES = {"5m": 300, "1h": 3600}

# एक साथ 4 रिस्क-रिवॉर्ड टारगेट की तुलना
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

# पुरानी फिक्स तारीख: 15 नवंबर 2026 सुबह 10:00 AM IST
START_FROM_TS = int(datetime(2026, 11, 15, 10, 0, 0, tzinfo=IST).timestamp())
RULE_VERSION = "v5_multi_rr_sell5_nov15"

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
    start = START_FROM_TS - (sec * 60)
    all_rows = []
    cur_end = end
    while cur_end > start:
        cur_start = max(start, cur_end - (sec * 1500))
        url = f"{BASE_URL}/v2/history/candles?resolution={resolution}&symbol={symbol}&start={cur_start}&end={cur_end}"
        try:
            r = requests.get(url, timeout=15).json()
            if r.get("success") and r.get("result"):
                all_rows.extend(r["result"])
        except Exception:
            break
        cur_end = cur_start - sec
    if not all_rows:
        return None
    df = pd.DataFrame(all_rows).drop_duplicates(subset=["time"]).sort_values("time").reset_index(drop=True)
    df["ema5"] = df["close"].ewm(span=5, adjust=False).mean()
    return df

def simulate_for_rr(all_dfs, rr_val):
    balance = START_BALANCE
    wins, losses, open_count = 0, 0, 0
    trades = []
    tf_stats = {}

    for (sym, tf), df in all_dfs.items():
        if df is None or len(df) < 20:
            continue
        tf_key = f"{sym}_{tf}"
        tf_wins, tf_losses, tf_pnl = 0, 0, 0.0

        idx = 10
        while idx < len(df):
            brk = df.iloc[idx]
            brk_ts = int(brk["time"])
            if brk_ts < START_FROM_TS:
                idx += 1
                continue

            alert = df.iloc[idx - 1]
            # शुद्ध 5-EMA SELL सिग्नल
            if float(alert["low"]) > float(alert["ema5"]) and float(brk["low"]) < float(alert["low"]):
                entry = float(alert["low"])
                sl = float(alert["high"])
                risk = sl - entry
                if risk > 0:
                    target = round(entry - (risk * rr_val), 2)
                    hit, pnl, exit_time, exit_idx = "OPEN", 0.0, "-", idx

                    for j in range(idx, len(df)):
                        frow = df.iloc[j]
                        if float(frow["high"]) >= sl:
                            hit, pnl, exit_time, exit_idx = "SL HIT", -RISK_PER_TRADE, fmt_ist(frow["time"]), j
                            break
                        elif float(frow["low"]) <= target:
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
                            "Exit_Time": exit_time, "RR": f"1:{rr_val}", "Strategy": "SELL-5EMA",
                            "Symbol": sym, "TF": tf, "Side": "SELL",
                            "Entry": round(entry, 2), "SL": round(sl, 2), "Target": target,
                            "Status": hit, "PnL_Rs": pnl, "Balance_Rs": round(balance, 2)
                        })
                        # कोई डुप्लीकेट नहीं: ट्रेड बंद होने वाली कैंडल के बाद से ही अगला सिग्नल
                        idx = exit_idx + 1
                        continue
                    else:
                        open_count += 1
                        break
            idx += 1

        tf_stats[tf_key] = {"wins": tf_wins, "losses": tf_losses, "pnl": tf_pnl}

    total = wins + losses
    win_rate = round((wins / total) * 100, 2) if total > 0 else 0.0
    net_pnl = balance - START_BALANCE
    return {
        "rr": f"1:{rr_val}",
        "rr_val": rr_val,
        "total_trades": total,
        "wins": wins,
        "losses": losses,
        "open_trades": open_count,
        "win_rate": win_rate,
        "net_pnl": net_pnl,
        "balance": balance,
        "tf_stats": tf_stats,
        "trades": trades
    }

def build_html(summary_list, now_str, best_rr):
    rows_html = ""
    for s in summary_list:
        color = "#3fb950" if s["net_pnl"] >= 0 else "#f85149"
        badge = " 🏆 BEST" if s["rr"] == best_rr else ""
        rows_html += f"""
        <tr>
            <td><b>{s['rr']}{badge}</b></td>
            <td>{s['total_trades']}</td>
            <td style="color:#3fb950">{s['wins']}W</td>
            <td style="color:#f85149">{s['losses']}L</td>
            <td>{s['win_rate']}%</td>
            <td style="color:{color}"><b>₹{s['net_pnl']:+,.0f}</b></td>
            <td style="color:{color}"><b>₹{s['balance']:,.0f}</b></td>
        </tr>"""

    detail_rows = ""
    for s in summary_list:
        for tf_k, st in s["tf_stats"].items():
            c = "#3fb950" if st["pnl"] >= 0 else "#f85149"
            detail_rows += f"<tr><td>{s['rr']}</td><td>{tf_k}</td><td>{st['wins']}W / {st['losses']}L</td><td style='color:{c}'><b>₹{st['pnl']:+,.0f}</b></td></tr>"

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<title>Delta 5-EMA Multi-RR Dashboard (1:3, 1:4, 1:5, 1:10)</title>
<style>
  body {{ font-family: Arial, sans-serif; background:#0d1117; color:#e6edf3; padding:20px; max-width:980px; margin:auto; }}
  h2 {{ color:#58a6ff; margin-bottom:5px; }}
  .sub {{ color:#8b949e; font-size:13px; margin-bottom:20px; }}
  table {{ width:100%; border-collapse:collapse; background:#161b22; margin-bottom:25px; border-radius:8px; overflow:hidden; }}
  th, td {{ padding:12px; border:1px solid #30363d; text-align:center; font-size:14px; }}
  th {{ background:#21262d; color:#e6edf3; }}
</style>
</head>
<body>
  <h2>📊 5-EMA SELL Multi-RR Live Analysis (1:3 vs 1:4 vs 1:5 vs 1:10)</h2>
  <div class="sub">डेटा रेंज: 15-Nov 10:00 AM IST → {now_str} | कॉइन: BTCUSD & ETHUSD | टाइमफ्रेम: 5m & 1h</div>

  <h3>1. मुख्य तुलना (किस Target पर सबसे ज़्यादा प्रॉफिट हो रहा है?)</h3>
  <table>
    <tr><th>Risk-Reward</th><th>Total Trades</th><th>Wins</th><th>Losses</th><th>Win Rate</th><th>Net P&L</th><th>Final Balance</th></tr>
    {rows_html}
  </table>

  <h3>2. कॉइन और टाइमफ्रेम के हिसाब से विभाजन</h3>
  <table>
    <tr><th>Target (RR)</th><th>Pair & TF</th><th>Wins / Losses</th><th>Net P&L</th></tr>
    {detail_rows}
  </table>
</body>
</html>"""

# === मुख्य निष्पादन ===
now_ts = int(time.time())
now_str = fmt_ist(now_ts)

all_dfs = {}
for sym in SYMBOLS:
    for tf, sec in TIMEFRAMES.items():
        all_dfs[(sym, tf)] = fetch_candles(sym, tf, sec)

results = []
all_trades_1to5 = []
for rr in RR_LIST:
    res = simulate_for_rr(all_dfs, rr)
    if rr == 5:
        all_trades_1to5 = res["trades"]
    results.append({k: v for k, v in res.items() if k != "trades"})

best = max(results, key=lambda x: x["net_pnl"])
print(f"=== MULTI-RR ANALYSIS ({now_str}) ===")
for s in results:
    print(f"  {s['rr']:4s} | Trades: {s['total_trades']:3d} | {s['wins']}W/{s['losses']}L ({s['win_rate']}%) | Net PnL: Rs.{s['net_pnl']:+,.0f} | Bal: Rs.{s['balance']:,.0f}")

# 1. RR_ANALYSIS.json सेव करें
with open(REPORT_JSON, "w", encoding="utf-8") as f:
    json.dump({"updated": now_str, "best_rr": best["rr"], "results": results}, f, indent=4)

# 2. paper_wallet.json सेव करें (1:5 वाले मुख्य बैलेंस के साथ)
res_5 = next(x for x in results if x["rr_val"] == 5)
wallet = {
    "rule_version": RULE_VERSION,
    "balance": res_5["balance"],
    "best_rr": best["rr"],
    "total_trades": res_5["total_trades"],
    "wins": res_5["wins"],
    "losses": res_5["losses"],
    "multi_rr_summary": {x["rr"]: {"pnl": x["net_pnl"], "balance": x["balance"], "win_rate": x["win_rate"]} for x in results},
    "last_checked_ts": now_ts,
    "last_checked": now_str
}
with open(STATE_FILE, "w", encoding="utf-8") as f:
    json.dump(wallet, f, indent=4)

# 3. paper_trades_log.csv सेव करें (1:5 के ट्रेड लॉग)
if all_trades_1to5:
    pd.DataFrame(all_trades_1to5).to_csv(LOG_FILE, index=False)

# 4. index.html लाइव डैशबोर्ड जनरेट करें
with open(DASHBOARD_HTML, "w", encoding="utf-8") as f:
    f.write(build_html(results, now_str, best["rr"]))

# Telegram पर संक्षिप्त रिपोर्ट भेजें
summary_txt = "\n".join([f"<b>{s['rr']}</b>: ₹{s['net_pnl']:+,.0f} ({s['wins']}W/{s['losses']}L)" for s in results])
send_tg(f"📊 <b>Multi-RR Update ({now_str})</b>\n{summary_txt}\n\n🏆 Best Target: <b>{best['rr']}</b>")
