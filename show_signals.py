"""
מציג המלצות קנייה עדכניות של בוט MODEL W
"""
import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

import json, os, glob
from datetime import datetime

# מצא את קובץ הסיגנלים האחרון
data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
files = sorted(glob.glob(os.path.join(data_dir, "signals_*.json")))

if not files:
    print("אין סיגנלים שמורים. הרץ תחילה: python crypto_scanner.py")
    sys.exit()

latest = files[-1]
fname  = os.path.basename(latest)
# חלץ תאריך ושעה מהשם
try:
    parts    = fname.replace("signals_","").replace(".json","")
    dt_str   = parts  # YYYYMMDD_HHMM
    scan_dt  = datetime.strptime(dt_str, "%Y%m%d_%H%M")
    age_min  = int((datetime.now() - scan_dt).total_seconds() / 60)
    time_str = scan_dt.strftime("%d/%m/%Y %H:%M")
except:
    age_min  = 0
    time_str = "לא ידוע"

with open(latest, encoding="utf-8") as f:
    data = json.load(f)

signals  = data.get("signals", [])

print()
print("=" * 55)
print("  📡 MODEL W — המלצות קנייה עדכניות")
print(f"  🕐 סריקה אחרונה: {time_str}  (לפני {age_min} דקות)")
print("=" * 55)

if not signals:
    print("\n  ❌ אין סיגנלים כרגע — השוק שקט\n")
else:
    print(f"\n  נמצאו {len(signals)} הזדמנויות קנייה:\n")
    for i, s in enumerate(signals, 1):
        sym    = s.get("symbol","")
        price  = s.get("price", 0)
        stop   = s.get("stop_price",  round(price * 0.95, 6))
        target = s.get("target_price", round(price * 1.15, 6))
        score  = s.get("score", 0)
        rsi    = s.get("rsi", 0)
        pct    = s.get("pct_24h", 0)
        vol    = s.get("vol_ratio", 0)

        adx = s.get("adx", 0)
        print(f"  {i}. {sym:<14} Score: {score}/7")
        print(f"     💰 מחיר קנייה : ${price}")
        print(f"     🛑 Stop Loss  : ${stop}")
        print(f"     🎯 Target     : ${target}  (+6%)")
        print(f"     📊 RSI={rsi}  |  ADX={adx}  |  עלייה 24h: +{pct}%  |  נפח: {vol}x")
        print()

print("=" * 55)
if age_min > 60:
    print(f"  ⚠️  הסריקה ישנה ({age_min} דקות) — מומלץ לרענן:")
    print(f"     python crypto_scanner.py")
else:
    print(f"  ✅ נתונים עדכניים")
print("=" * 55)
print()
