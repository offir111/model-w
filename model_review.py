"""
MODEL W — מערכת למידה ושיפור עצמי
====================================
בודק ביצועי כל סיגנל בדיעבד:
- האם הגיע ליעד (+4%)?
- האם פגע בסטופ (-2%)?
- כמה זמן לקח?
מסיק מסקנות ומציע שיפורים לפרמטרים.
"""
import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

import json, os, glob, requests
from datetime import datetime, timedelta

BINANCE_BASE = "https://api.binance.com/api/v3"
DATA_DIR     = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
PERF_FILE    = os.path.join(DATA_DIR, "performance_log.json")

# ── טען היסטוריית ביצועים ─────────────────────────────────────────
def load_performance():
    if not os.path.exists(PERF_FILE):
        return []
    with open(PERF_FILE, encoding="utf-8") as f:
        return json.load(f)

def save_performance(records):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(PERF_FILE, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)

# ── קבל מחיר בנקודת זמן מסוימת ──────────────────────────────────
def get_price_at(symbol, target_time, interval="1m"):
    """מחיר הסגירה הקרוב ביותר לנקודת זמן"""
    try:
        ts = int(target_time.timestamp() * 1000)
        r  = requests.get(f"{BINANCE_BASE}/klines", params={
            "symbol": symbol, "interval": interval,
            "startTime": ts - 60000, "limit": 3
        }, timeout=10)
        candles = r.json()
        if candles:
            return float(candles[0][4])  # close price
    except:
        pass
    return None

# ── בדוק תוצאה בדיעבד ────────────────────────────────────────────
def check_signal_outcome(signal):
    """
    בדוק מה קרה אחרי הסיגנל:
    האם פגע ביעד? בסטופ? כמה זמן?
    """
    symbol      = signal["symbol"]
    entry       = signal["entry_price"]
    target      = signal["target_price"]
    stop        = signal["stop_price"]
    signal_time = datetime.fromisoformat(signal["time"])
    target_pct  = (target - entry) / entry * 100
    stop_pct    = (stop - entry) / entry * 100

    # בדוק כל 15 דקות עד 8 שעות
    result   = "timeout"
    exit_pct = 0
    exit_min = 480  # 8 שעות

    for minutes in [5, 15, 30, 60, 90, 120, 180, 240, 300, 360, 420, 480]:
        check_time = signal_time + timedelta(minutes=minutes)
        if check_time > datetime.now():
            break  # עדיין לא הגיע הזמן

        price = get_price_at(symbol, check_time)
        if price is None:
            continue

        pct = (price - entry) / entry * 100

        if pct >= target_pct:
            result   = "win"
            exit_pct = round(pct, 2)
            exit_min = minutes
            break
        elif pct <= stop_pct:
            result   = "loss"
            exit_pct = round(pct, 2)
            exit_min = minutes
            break
        else:
            exit_pct = round(pct, 2)  # עדכן לאחרון

    return {
        "result":   result,
        "exit_pct": exit_pct,
        "exit_min": exit_min,
    }

# ── עדכן ביצועים מקבצי סיגנלים ──────────────────────────────────
def update_performance_from_logs():
    """עובר על כל קבצי הסיגנלים ומוסיף ביצועים"""
    records   = load_performance()
    tracked   = {r["id"] for r in records}
    new_count = 0

    files = sorted(glob.glob(os.path.join(DATA_DIR, "signals_*.json")))
    for f in files:
        try:
            with open(f, encoding="utf-8") as fp:
                data = json.load(fp)
        except:
            continue

        for sig in data.get("signals", []):
            sig_id = f"{sig['symbol']}_{sig.get('time','')}"
            if sig_id in tracked:
                continue

            sig_time = datetime.fromisoformat(sig.get("time", datetime.now().isoformat()))
            if datetime.now() - sig_time < timedelta(hours=8):
                continue  # חכה 8 שעות לפני בדיקה

            outcome = check_signal_outcome(sig)

            record = {
                "id":          sig_id,
                "symbol":      sig["symbol"],
                "time":        sig.get("time"),
                "entry_price": sig.get("price"),
                "rsi":         sig.get("rsi"),
                "vol_ratio":   sig.get("vol_ratio"),
                "score":       sig.get("score"),
                "conditions":  {k: bool(v) for k, v in sig.get("conditions", {}).items()},
                "pct_24h":     sig.get("pct_24h"),
                **outcome
            }
            records.append(record)
            tracked.add(sig_id)
            new_count += 1
            print(f"  ✓ {sig['symbol']} → {outcome['result']} | {outcome['exit_pct']:+.1f}% | {outcome['exit_min']}min")

    save_performance(records)
    return records, new_count

# ── ניתוח ביצועים ────────────────────────────────────────────────
def analyze_performance(records):
    if not records:
        print("\n  אין מספיק נתונים עדיין.")
        return

    wins    = [r for r in records if r["result"] == "win"]
    losses  = [r for r in records if r["result"] == "loss"]
    timeout = [r for r in records if r["result"] == "timeout"]
    total   = len(records)

    win_rate  = len(wins) / total * 100 if total else 0
    avg_win   = sum(r["exit_pct"] for r in wins)   / len(wins)   if wins   else 0
    avg_loss  = sum(r["exit_pct"] for r in losses) / len(losses) if losses else 0
    avg_time  = sum(r["exit_min"] for r in wins)   / len(wins)   if wins   else 0
    expectancy= (win_rate/100 * avg_win) + ((1-win_rate/100) * avg_loss)

    print(f"\n{'='*55}")
    print(f"  📊 MODEL W — דוח ביצועים")
    print(f"{'='*55}")
    print(f"  סה\"כ עסקאות נבדקו : {total}")
    print(f"  ✅ הצלחות          : {len(wins)} ({win_rate:.1f}%)")
    print(f"  ❌ הפסדים          : {len(losses)} ({len(losses)/total*100:.1f}%)")
    print(f"  ⏰ Timeout         : {len(timeout)} ({len(timeout)/total*100:.1f}%)")
    print(f"  📈 רווח ממוצע      : +{avg_win:.2f}%")
    print(f"  📉 הפסד ממוצע      : {avg_loss:.2f}%")
    print(f"  ⏱️  זמן ממוצע לרווח : {avg_time:.0f} דקות")
    print(f"  💰 Expectancy      : {expectancy:+.3f}% לעסקה")

    # ביצועים לפי תנאי
    print(f"\n  📋 אילו תנאים תורמים להצלחה:")
    conditions = ["vol_spike","rsi_ok","macd_rising","above_lower_bb","hourly_reversal","above_ema50","obv_rising"]
    for cond in conditions:
        with_cond    = [r for r in records if r.get("conditions", {}).get(cond)]
        without_cond = [r for r in records if not r.get("conditions", {}).get(cond)]
        wr_with    = len([r for r in with_cond    if r["result"]=="win"]) / len(with_cond)    * 100 if with_cond    else 0
        wr_without = len([r for r in without_cond if r["result"]=="win"]) / len(without_cond) * 100 if without_cond else 0
        delta = wr_with - wr_without
        arrow = "⬆️" if delta > 3 else ("⬇️" if delta < -3 else "➡️")
        print(f"    {cond:<20} עם={wr_with:.0f}%  בלי={wr_without:.0f}%  {arrow} {delta:+.1f}%")

    # ביצועים לפי RSI
    print(f"\n  📋 ביצועים לפי RSI:")
    rsi_ranges = [(0,40,"0-40 (oversold)"),(40,55,"40-55"),(55,65,"55-65"),(65,80,"65-80 (overbought)")]
    for lo, hi, label in rsi_ranges:
        group = [r for r in records if r.get("rsi") and lo <= r["rsi"] < hi]
        if group:
            wr = len([r for r in group if r["result"]=="win"]) / len(group) * 100
            print(f"    RSI {label:<25} {wr:.0f}% win ({len(group)} עסקאות)")

    # המלצות שיפור
    print(f"\n{'='*55}")
    print(f"  🤖 המלצות לשיפור המודל:")
    print(f"{'='*55}")

    if win_rate < 50:
        print(f"  ⚠️  Win rate נמוך ({win_rate:.0f}%) — שקול להחמיר תנאים:")
        print(f"     הגדל MIN score מ-4 ל-5")
    elif win_rate > 65:
        print(f"  ✅ Win rate טוב ({win_rate:.0f}%) — המודל עובד!")

    if avg_time < 30 and win_rate > 55:
        print(f"  💡 רוב הרווחים מגיעים מהר ({avg_time:.0f}min) — שקול target גבוה יותר (+6%)")

    if len([r for r in records if r.get("rsi",100) > 70 and r["result"]=="loss"]) > 2:
        print(f"  ⚠️  הפסדים רבים כשRSI>70 — שקול לסנן RSI<65 בלבד")

    rsi_low_wins = [r for r in records if r.get("rsi",100) < 45 and r["result"]=="win"]
    if len(rsi_low_wins) > 2:
        print(f"  💡 RSI<45 מצליח טוב — שקול לתת לו משקל גבוה יותר בדירוג")

    print(f"\n  הדוח הבא: בעוד שבוע (אחרי צבירת נתונים נוספים)")
    print(f"{'='*55}\n")

# ── הרץ ─────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("\n🔄 מעדכן נתוני ביצועים מהסריקות האחרונות...")
    records, new = update_performance_from_logs()
    print(f"  נוספו {new} רשומות חדשות | סה\"כ: {len(records)}")
    analyze_performance(records)
