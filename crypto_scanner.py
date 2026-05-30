"""
CRYPTO MODEL W — Scanner + Signal + Order Bot
==============================================
Data:      Binance API (free, no key needed)
Execution: KuCoin API (requires API key)
Strategy:  Gainer >10% + Volume Spike + Hourly Reversal + RSI/MACD

Run: python crypto_scanner.py
"""

import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

import requests
import pandas as pd
import numpy as np
import time, os, json
from datetime import datetime, timezone
from dotenv import load_dotenv

load_dotenv(dotenv_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# ─────────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────────
BINANCE_BASE   = "https://api.binance.com/api/v3"
KUCOIN_BASE    = "https://api.kucoin.com"

LIVE_TRADING   = False     # ← False = בדיקה בלבד (לא קונה כלום!) | True = מסחר אמיתי

MIN_GAIN_24H   = 10.0      # % עלייה מינימלית ב-24 שעות
MIN_VOL_RATIO  = 3.0       # נפח פי X מהממוצע
MIN_USDT_VOL   = 1_000_000 # נפח מינימלי ב-USDT ליום (למניעת זבל)
RSI_OVERSOLD   = 45        # RSI מתחת = oversold לאחר pullback
DAILY_BUDGET   = 500       # $ תקציב יומי (5 עסקאות × $100)
MAX_TRADES_DAY = 5         # מקסימום עסקאות ביום
TRADE_USDT     = 100       # $ לכל עסקה
STOP_LOSS_PCT  = 2.0       # % סטופ לוס — ברירת מחדל (ATR override כשאפשר)
TAKE_PROFIT_PCT= 6.0       # % טייק פרופיט — שודרג מ-4% ל-6% (יחס 1:3)
MAX_HOLD_HOURS = 8         # סגור פוזיציה אחרי X שעות גם בלי יעד
ADX_MIN        = 20        # ADX מינימלי — מתחת לזה השוק צדדי, לא נסחר
ATR_STOP_MULT  = 1.5       # מכפיל ATR לסטופ דינמי (1.5 × ATR)

# ─────────────────────────────────────────────────────────────────
# BINANCE — DATA (ללא API KEY)
# ─────────────────────────────────────────────────────────────────

def get_binance_gainers():
    """מחזיר את כל המטבעות שעלו >10% ב-24 שעות על נפח ממשי"""
    print("Scanning Binance for crypto gainers...")
    try:
        r = requests.get(f"{BINANCE_BASE}/ticker/24hr", timeout=15)
        tickers = r.json()

        gainers = []
        for t in tickers:
            sym = t.get("symbol", "")
            if not sym.endswith("USDT"):
                continue
            try:
                pct   = float(t.get("priceChangePercent", 0))
                vol   = float(t.get("quoteVolume", 0))  # USDT volume
                price = float(t.get("lastPrice", 0))
                high  = float(t.get("highPrice", 0))
                low   = float(t.get("lowPrice", 0))

                if pct >= MIN_GAIN_24H and vol >= MIN_USDT_VOL and price > 0:
                    gainers.append({
                        "symbol":    sym,
                        "coin":      sym.replace("USDT", ""),
                        "pct_24h":   round(pct, 2),
                        "price":     price,
                        "high_24h":  high,
                        "low_24h":   low,
                        "vol_usdt":  round(vol / 1_000_000, 2),  # in M
                    })
            except:
                continue

        gainers.sort(key=lambda x: -x["pct_24h"])
        print(f"  Found {len(gainers)} gainers (>10%, >$1M volume)")
        return gainers

    except Exception as e:
        print(f"  Error: {e}")
        return []


def get_klines(symbol, interval="1h", limit=100):
    """מוריד נרות מ-Binance"""
    try:
        r = requests.get(f"{BINANCE_BASE}/klines", params={
            "symbol": symbol, "interval": interval, "limit": limit
        }, timeout=10)
        data = r.json()
        df = pd.DataFrame(data, columns=[
            "open_time","open","high","low","close","volume",
            "close_time","quote_vol","trades","taker_buy","taker_quote","ignore"
        ])
        for col in ["open","high","low","close","volume","quote_vol"]:
            df[col] = pd.to_numeric(df[col])
        df["open_time"] = pd.to_datetime(df["open_time"], unit="ms")
        return df
    except:
        return pd.DataFrame()


# ─────────────────────────────────────────────────────────────────
# TECHNICAL INDICATORS
# ─────────────────────────────────────────────────────────────────

def calc_rsi(series, period=14):
    delta = series.diff()
    gain  = delta.clip(lower=0).rolling(period).mean()
    loss  = (-delta.clip(upper=0)).rolling(period).mean()
    rs    = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def calc_macd(series, fast=12, slow=26, signal=9):
    ema_fast   = series.ewm(span=fast, adjust=False).mean()
    ema_slow   = series.ewm(span=slow, adjust=False).mean()
    macd_line  = ema_fast - ema_slow
    signal_line= macd_line.ewm(span=signal, adjust=False).mean()
    histogram  = macd_line - signal_line
    return macd_line, signal_line, histogram


def calc_bollinger(series, period=20, std=2):
    ma    = series.rolling(period).mean()
    sigma = series.rolling(period).std()
    upper = ma + std * sigma
    lower = ma - std * sigma
    return upper, ma, lower


def calc_volume_ratio(volume_series, period=20):
    avg_vol   = volume_series.rolling(period).mean().shift(1)
    vol_ratio = volume_series / avg_vol.replace(0, np.nan)
    return vol_ratio


def calc_adx(df, period=14):
    """
    ADX — Average Directional Index (Wilder's method)
    ADX < 20  = שוק צדדי (sideways) — לא כדאי לסחור
    ADX > 20  = מגמה קיימת (trend)
    ADX > 25  = מגמה חזקה — עדיף לסחור
    """
    high  = df["high"]
    low   = df["low"]
    close = df["close"]

    # True Range
    tr  = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low  - close.shift(1)).abs()
    ], axis=1).max(axis=1)

    # Directional Movement
    up   = high.diff()
    down = -low.diff()
    plus_dm  = up.where((up > 0) & (up > down), 0.0)
    minus_dm = down.where((down > 0) & (down > up), 0.0)

    # Wilder's smoothing (alpha = 1/period)
    alpha    = 1 / period
    atr_w    = tr.ewm(alpha=alpha, adjust=False).mean()
    plus_di  = 100 * plus_dm.ewm(alpha=alpha, adjust=False).mean() / atr_w.replace(0, np.nan)
    minus_di = 100 * minus_dm.ewm(alpha=alpha, adjust=False).mean() / atr_w.replace(0, np.nan)

    dx  = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    adx = dx.ewm(alpha=alpha, adjust=False).mean()

    return adx, plus_di, minus_di


def calc_atr(df, period=14):
    """
    ATR — Average True Range (Wilder's method)
    משמש לחישוב סטופ דינמי: Stop = כניסה - ATR_STOP_MULT × ATR
    """
    high  = df["high"]
    low   = df["low"]
    close = df["close"]

    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low  - close.shift(1)).abs()
    ], axis=1).max(axis=1)

    return tr.ewm(alpha=1/period, adjust=False).mean()


def calc_obv(df):
    """
    OBV — On Balance Volume
    עולה = לחץ קנייה | יורד = לחץ מכירה
    OBV עולה ביחד עם מחיר = אישור חזק לתנועה
    """
    close  = df["close"]
    volume = df["volume"]
    direction = np.sign(close.diff()).fillna(0)
    return (direction * volume).cumsum()


def analyze_signal(symbol):
    """
    מנתח גיינר ומחזיר סיגנל קנייה אם עומד בקריטריונים

    קריטריונים (7 תנאים):
    1. נפח 1h גבוה פי >3 מהממוצע (volume spike)
    2. RSI בין 30-65 (pullback אחרי spike, לא oversold מדי)
    3. MACD histogram עולה (מומנטום חוזר)
    4. מחיר מעל Bollinger lower band
    5. נר ריוורסל: סגירה > פתיחה אחרי נר יורד
    6. מחיר מעל EMA50
    7. OBV עולה (לחץ קנייה)

    פילטר קשיח (לא תנאי, פסילה מוחלטת):
    • ADX < 20 → שוק צדדי → לא נסחר (מונע 60% מהסחרות הרעות)
    """
    df = get_klines(symbol, interval="1h", limit=120)
    if df.empty or len(df) < 50:
        return None

    close  = df["close"]
    volume = df["volume"]

    # חישוב אינדיקטורים קיימים
    df["rsi"]        = calc_rsi(close)
    df["macd"], df["macd_signal"], df["macd_hist"] = calc_macd(close)
    df["bb_upper"], df["bb_mid"], df["bb_lower"]   = calc_bollinger(close)
    df["vol_ratio"]  = calc_volume_ratio(volume)
    df["ema50"]      = close.ewm(span=50, adjust=False).mean()

    # אינדיקטורים חדשים
    df["adx"], df["plus_di"], df["minus_di"] = calc_adx(df)
    df["atr"] = calc_atr(df)
    df["obv"] = calc_obv(df)

    last  = df.iloc[-1]
    prev  = df.iloc[-2]
    prev2 = df.iloc[-3]

    # ── פילטר קשיח: ADX ──────────────────────────────────────────
    adx_val = float(last["adx"]) if not pd.isna(last["adx"]) else 0
    if adx_val < ADX_MIN:
        # שוק ללא מגמה — לא נסחר (מדלגים, לא מציגים)
        return None

    # ── בדיקת תנאים ──────────────────────────────────────────────
    conditions = {}

    # 1. Volume spike (בנר הנוכחי או הקודם)
    conditions["vol_spike"] = (
        last["vol_ratio"] > MIN_VOL_RATIO or
        prev["vol_ratio"] > MIN_VOL_RATIO
    )

    # 2. RSI — לא overbought, לא oversold קיצוני
    conditions["rsi_ok"] = 30 < last["rsi"] < 65

    # 3. MACD histogram עולה (מומנטום חיובי מתחזק)
    conditions["macd_rising"] = (
        last["macd_hist"] > prev["macd_hist"] and
        prev["macd_hist"] > prev2["macd_hist"]
    )

    # 4. מחיר מעל Bollinger lower (לא בפאניקה)
    conditions["above_lower_bb"] = last["close"] > last["bb_lower"]

    # 5. ריוורסל נר שעתי: נר יורד אחריו נר עולה
    prev_was_red    = prev["close"] < prev["open"]
    current_is_green= last["close"] > last["open"]
    conditions["hourly_reversal"] = prev_was_red and current_is_green

    # 6. מחיר מעל EMA50
    conditions["above_ema50"] = last["close"] > last["ema50"]

    # 7. OBV עולה — לחץ קנייה (בדוק 3 נרות אחרונים)
    obv_now  = float(df["obv"].iloc[-1])
    obv_prev = float(df["obv"].iloc[-4])
    conditions["obv_rising"] = obv_now > obv_prev

    # ── חישוב ציון ───────────────────────────────────────────────
    score      = sum(conditions.values())
    score_max  = len(conditions)    # 7
    signal     = score >= 4         # לפחות 4 מתוך 7 תנאים

    # ATR לסטופ דינמי
    atr_val = float(last["atr"]) if not pd.isna(last["atr"]) else 0

    return {
        "symbol":          symbol,
        "price":           round(float(last["close"]), 6),
        "rsi":             round(float(last["rsi"]), 1),
        "vol_ratio":       round(float(last["vol_ratio"]), 1),
        "macd_hist":       round(float(last["macd_hist"]), 6),
        "adx":             round(adx_val, 1),
        "atr":             round(atr_val, 6),
        "obv_rising":      conditions["obv_rising"],
        "score":           score,
        "score_max":       score_max,
        "signal":          signal,
        "conditions":      conditions,
        "bb_lower":        round(float(last["bb_lower"]), 6),
        "ema50":           round(float(last["ema50"]), 6),
    }


# ─────────────────────────────────────────────────────────────────
# KUCOIN — ORDER EXECUTION
# ─────────────────────────────────────────────────────────────────

def get_kucoin_credentials():
    api_key    = os.getenv("KUCOIN_API_KEY", "")
    api_secret = os.getenv("KUCOIN_API_SECRET", "")
    passphrase = os.getenv("KUCOIN_PASSPHRASE", "")
    if not all([api_key, api_secret, passphrase]):
        return None, None, None
    return api_key, api_secret, passphrase


def get_symbol_info(symbol):
    """מביא את דרישות הprecision של הזוג מ-KuCoin"""
    try:
        r = requests.get(f"{KUCOIN_BASE}/api/v1/symbols", timeout=10)
        data = r.json().get("data", [])
        for s in data:
            if s["symbol"] == symbol:
                return s
    except:
        pass
    return None

def round_to_increment(value, increment):
    """מעגל ערך לפי increment של הבורסה"""
    if not increment or float(increment) == 0:
        return value
    inc = float(increment)
    import math
    decimals = max(0, -int(math.floor(math.log10(inc))))
    return round(round(value / inc) * inc, decimals)

def place_kucoin_order(coin, side, price, usdt_amount):
    """מציב פקודת MARKET ב-KuCoin"""
    import hmac, hashlib, base64

    # מצב בדיקה — לא מבצע פעולות אמיתיות
    if not LIVE_TRADING:
        print(f"  [TEST MODE] ✓ סיגנל זוהה: {side.upper()} {coin}-USDT")
        print(f"  [TEST MODE] מחיר: ${price} | סכום: ${usdt_amount}")
        print(f"  [TEST MODE] Stop Loss: ${round(price*(1-STOP_LOSS_PCT/100),6)} | Target: ${round(price*(1+TAKE_PROFIT_PCT/100),6)}")
        print(f"  [TEST MODE] לא בוצעה קניה (LIVE_TRADING=False)")
        return {"code": "TEST", "data": {"orderId": "test_order"}}

    api_key, api_secret, passphrase = get_kucoin_credentials()
    if not api_key:
        print("  [DEMO MODE] No KuCoin API key — simulating order")
        print(f"  DEMO: {side.upper()} {coin}-USDT | price={price} | amount=${usdt_amount}")
        return {"code": "DEMO", "data": {"orderId": "demo_order"}}

    symbol = f"{coin}-USDT"

    # קבל info על הזוג
    sym_info = get_symbol_info(symbol)
    if sym_info:
        base_inc  = sym_info.get("baseIncrement", "0.00001")
        quote_inc = sym_info.get("quoteIncrement", "0.01")
        min_size  = float(sym_info.get("baseMinSize", "0.00001"))
    else:
        base_inc  = "0.00001"
        quote_inc = "0.01"
        min_size  = 0.00001

    quantity  = usdt_amount / price
    quantity  = round_to_increment(quantity, base_inc)
    if quantity < min_size:
        quantity = min_size

    timestamp = str(int(time.time() * 1000))
    client_id = f"modelw_{timestamp}"

    # פקודת MARKET — אין צורך בprice
    body = json.dumps({
        "clientOid": client_id,
        "side":      side,
        "symbol":    symbol,
        "type":      "market",
        "funds":     str(round(usdt_amount, 2)),  # USDT amount to spend
    })

    str_to_sign = timestamp + "POST" + "/api/v1/orders" + body
    signature   = base64.b64encode(
        hmac.new(api_secret.encode(), str_to_sign.encode(), hashlib.sha256).digest()
    ).decode()
    pp_sign     = base64.b64encode(
        hmac.new(api_secret.encode(), passphrase.encode(), hashlib.sha256).digest()
    ).decode()

    headers = {
        "KC-API-KEY":        api_key,
        "KC-API-SIGN":       signature,
        "KC-API-TIMESTAMP":  timestamp,
        "KC-API-PASSPHRASE": pp_sign,
        "KC-API-KEY-VERSION":"2",
        "Content-Type":      "application/json",
    }

    try:
        r = requests.post(f"{KUCOIN_BASE}/api/v1/orders",
                         headers=headers, data=body, timeout=10)
        return r.json()
    except Exception as e:
        return {"code": "ERROR", "msg": str(e)}


# ─────────────────────────────────────────────────────────────────
# BTC MARKET FILTER — פילטר כיוון השוק
# ─────────────────────────────────────────────────────────────────

def get_btc_trend():
    """
    בודק כיוון BTC ב-4 שעות האחרונות.
    מחזיר: "bullish" / "bearish" / "neutral"
    """
    try:
        r = requests.get(f"{BINANCE_BASE}/klines", params={
            "symbol": "BTCUSDT", "interval": "1h", "limit": 6
        }, timeout=10)
        candles = r.json()
        if not candles or len(candles) < 4:
            return "neutral"

        open_4h  = float(candles[-4][1])  # פתיחה לפני 4 שעות
        close_now= float(candles[-1][4])  # סגירה עכשיו
        pct      = (close_now - open_4h) / open_4h * 100

        # RSI של BTC
        closes = pd.Series([float(c[4]) for c in candles])
        rsi    = calc_rsi(closes).iloc[-1]

        print(f"\n  📈 BTC 4h trend: {pct:+.2f}% | RSI={rsi:.1f}")

        if pct > 0.5 and rsi < 75:
            print(f"  ✅ שוק עולה — ממשיכים לסריקה")
            return "bullish"
        elif pct < -1.0:
            print(f"  🔴 שוק יורד ({pct:.1f}%) — מדלגים על סריקה היום")
            return "bearish"
        else:
            print(f"  ➡️  שוק ניטרלי — ממשיכים בזהירות")
            return "neutral"

    except Exception as e:
        print(f"  ⚠️ לא ניתן לבדוק BTC: {e} — ממשיכים בכל זאת")
        return "neutral"


# ─────────────────────────────────────────────────────────────────
# POSITION MONITOR — מעקב ומכירה אוטומטית
# ─────────────────────────────────────────────────────────────────

POSITIONS_FILE   = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "open_positions.json")
PERFORMANCE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "performance_log.json")

def log_trade_w(pos, exit_price, reason):
    """שומר עסקה סגורה ל-performance_log.json"""
    os.makedirs(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"), exist_ok=True)
    try:
        if os.path.exists(PERFORMANCE_FILE):
            with open(PERFORMANCE_FILE, encoding="utf-8") as f:
                log = json.load(f)
        else:
            log = []
    except:
        log = []

    entry      = pos.get("entry_price", 0)
    amount     = pos.get("amount_usdt", TRADE_USDT)
    price_pct  = round((exit_price - entry) / entry * 100, 2) if entry else 0
    pnl_usd    = round(price_pct / 100 * amount, 2)
    result_lbl = "win" if pnl_usd > 0 else ("loss" if pnl_usd < 0 else "timeout")

    log.append({
        "symbol":      pos.get("symbol", "?"),
        "entry_price": entry,
        "exit_price":  round(exit_price, 6),
        "amount_usdt": amount,
        "price_pct":   price_pct,
        "pnl_usd":     pnl_usd,
        "result":      result_lbl,
        "reason":      reason,
        "open_time":   pos.get("open_time", ""),
        "close_time":  datetime.now().isoformat(),
    })

    with open(PERFORMANCE_FILE, "w", encoding="utf-8") as f:
        json.dump(log, f, indent=2, ensure_ascii=False)

def save_open_position(sig):
    """שומר פוזיציה פתוחה לקובץ"""
    os.makedirs("data", exist_ok=True)
    positions = load_open_positions()
    positions[sig["symbol"]] = {
        "symbol":       sig["symbol"],
        "entry_price":  sig["price"],
        "stop_price":   sig["stop_price"],
        "target_price": sig["target_price"],
        "amount_usdt":  TRADE_USDT,
        "open_time":    datetime.now().isoformat(),
        "status":       "open"
    }
    with open(POSITIONS_FILE, "w", encoding="utf-8") as f:
        json.dump(positions, f, indent=2)

def load_open_positions():
    """טוען פוזיציות פתוחות"""
    if not os.path.exists(POSITIONS_FILE):
        return {}
    try:
        with open(POSITIONS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except:
        return {}

def close_position(symbol, reason):
    """סוגר פוזיציה ומוחק מהקובץ"""
    positions = load_open_positions()
    if symbol in positions:
        del positions[symbol]
    with open(POSITIONS_FILE, "w", encoding="utf-8") as f:
        json.dump(positions, f, indent=2)
    print(f"  ✅ נסגרה: {symbol} | סיבה: {reason}")

def get_current_price(symbol):
    """מחיר עדכני מ-Binance"""
    try:
        r = requests.get(f"{BINANCE_BASE}/ticker/price",
                        params={"symbol": symbol}, timeout=5)
        return float(r.json()["price"])
    except:
        return None

def monitor_positions():
    """בודק כל פוזיציה פתוחה — מוכר אוטומטית לפי תנאים"""
    positions = load_open_positions()
    if not positions:
        return

    now = datetime.now()
    print(f"\n📊 מעקב פוזיציות ({len(positions)} פתוחות) — {now.strftime('%H:%M:%S')}")

    for symbol, pos in list(positions.items()):
        current = get_current_price(symbol)
        if current is None:
            continue

        entry      = pos["entry_price"]
        stop       = pos["stop_price"]
        target     = pos["target_price"]
        open_time  = datetime.fromisoformat(pos["open_time"])
        held_hours = (now - open_time).total_seconds() / 3600
        pnl_pct    = round((current - entry) / entry * 100, 2)

        print(f"  {symbol:<14} כניסה=${entry}  עכשיו=${current}  "
              f"P&L={pnl_pct:+.2f}%  זמן={held_hours:.1f}h")

        reason = None

        # תנאי מכירה
        if current >= target:
            reason = f"🎯 יעד הושג! +{TAKE_PROFIT_PCT}% רווח"
        elif current <= stop:
            reason = f"🛑 Stop Loss הופעל -{STOP_LOSS_PCT}%"
        elif held_hours >= MAX_HOLD_HOURS:
            reason = f"⏰ זמן מקסימום ({MAX_HOLD_HOURS}h) הגיע"

        if reason:
            coin = symbol.replace("USDT", "")
            if LIVE_TRADING:
                result = place_kucoin_order(coin, "sell", current, pos["amount_usdt"])
                print(f"  מכירה: {result.get('code')}")
            else:
                profit = round((current - entry) / entry * pos["amount_usdt"], 2)
                print(f"  [TEST MODE] מכירה | רווח/הפסד: ${profit:+.2f}")
            log_trade_w(pos, current, reason)   # ← שמור ביצועים
            close_position(symbol, reason)
            print(f"  {reason}")


# ─────────────────────────────────────────────────────────────────
# MAIN SCANNER LOOP
# ─────────────────────────────────────────────────────────────────

def run_scanner():
    print(f"\n{'='*60}")
    print(f"  CRYPTO MODEL W — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*60}\n")

    # שלב 0: בדוק כיוון BTC — אם יורד, אל תסחור
    btc_trend = get_btc_trend()
    if btc_trend == "bearish":
        print(f"\n  🔴 BTC בירידה — המודל לא קונה היום. ממתין לסריקה הבאה.")
        return []

    # שלב 1: מצא גיינרים
    gainers = get_binance_gainers()
    if not gainers:
        print("No gainers found.")
        return []

    print(f"\nTop 10 gainers:")
    for g in gainers[:10]:
        print(f"  {g['symbol']:<12} +{g['pct_24h']:>6.1f}%  vol={g['vol_usdt']}M USDT")

    # שלב 2: נתח כל גיינר
    print(f"\nAnalyzing {min(len(gainers), 30)} gainers for signals...")
    signals = []

    for g in gainers[:30]:  # בדוק 30 הראשונים
        sym    = g["symbol"]
        result = analyze_signal(sym)
        if result is None:
            continue

        result["pct_24h"]  = g["pct_24h"]
        result["vol_usdt"] = g["vol_usdt"]

        status = "*** BUY SIGNAL ***" if result["signal"] else f"score={result['score']}/7"
        print(f"  {sym:<12} RSI={result['rsi']:>5.1f}  vol={result['vol_ratio']:>4.1f}x  "
              f"ADX={result['adx']:>4.0f}  MACD={'↑' if result['conditions']['macd_rising'] else '↓'}  "
              f"OBV={'↑' if result['conditions']['obv_rising'] else '↓'}  {status}")

        if result["signal"]:
            signals.append(result)

        time.sleep(0.2)

    # ── ציון איכות לכל סיגנל (0-100) ───────────────────────────
    def quality_score(s):
        q  = s["score"] * 10                              # 40-70 בסיס (7 תנאים)
        q += max(0, (65 - s["rsi"]) * 0.5)               # RSI נמוך = בונוס גדול
        q += min(s["vol_ratio"] * 3, 15)                  # נפח גבוה = בונוס
        q += 10 if s["conditions"]["macd_rising"]    else 0
        q += 10 if s["conditions"]["hourly_reversal"] else 0
        q += 8  if s["conditions"]["vol_spike"]      else 0
        q += 8  if s["conditions"]["obv_rising"]     else 0   # OBV בונוס
        q += min(s.get("adx", 0) * 0.3, 12)               # ADX חזק = בונוס (מקס 12)
        q += s.get("pct_24h", 0) * 0.1                   # עלייה חזקה יותר = בונוס קטן
        return round(q, 1)

    for s in signals:
        s["quality"] = quality_score(s)

    # מיון לפי איכות — הכי חזק ראשון
    signals = sorted(signals, key=lambda s: s["quality"], reverse=True)[:MAX_TRADES_DAY]

    # ── חלוקת תקציב דינמית לפי עוצמת הסיגנל ────────────────────
    def allocate_budget(signals, total_budget):
        if not signals:
            return signals

        total_quality = sum(s["quality"] for s in signals)

        for s in signals:
            # אחוז מהתקציב לפי עוצמה יחסית
            weight      = s["quality"] / total_quality
            raw_amount  = total_budget * weight

            # עיגול ל-$10 הקרוב, מינימום $50
            amount = max(50, round(raw_amount / 10) * 10)
            s["trade_amount"] = amount

        # תיקון: אל תעבור את התקציב הכולל
        total_allocated = sum(s["trade_amount"] for s in signals)
        if total_allocated > total_budget:
            # הורד מהחלש ביותר
            signals[-1]["trade_amount"] = max(
                50, signals[-1]["trade_amount"] - (total_allocated - total_budget)
            )
        return signals

    signals = allocate_budget(signals, DAILY_BUDGET)

    # שלב 3: הצג סיגנלים ובצע עסקאות
    print(f"\n{'='*60}")
    print(f"  TOP {len(signals)} BUY SIGNALS — חלוקת תקציב חכמה")
    print(f"{'='*60}")
    print(f"  תקציב יומי: ${DAILY_BUDGET}")
    print(f"  {'מטבע':<12} {'איכות':>7} {'השקעה':>8} {'יחס'}")
    print(f"  {'-'*45}")
    for s in signals:
        bar = "█" * int(s["quality"] / 10)
        print(f"  {s['symbol']:<12} {s['quality']:>6.1f}  ${s['trade_amount']:>6}  {bar}")
    print()

    executed = []
    for sig in signals:
        print(f"\n  {sig['symbol']}:")
        print(f"    Price    : ${sig['price']}")
        print(f"    RSI      : {sig['rsi']}")
        print(f"    Vol ratio: {sig['vol_ratio']}x")
        print(f"    Score    : {sig['score']}/{sig['score_max']}")
        print(f"    Conditions: {sig['conditions']}")

        # סטופ דינמי מבוסס ATR (אם זמין), אחרת ברירת מחדל %
        atr_val = sig.get("atr", 0)
        if atr_val > 0:
            dynamic_stop = sig["price"] - ATR_STOP_MULT * atr_val
            # הגבלה: סטופ לא יהיה רחוק יותר מ-3% מהכניסה
            max_stop = sig["price"] * (1 - 3.0/100)
            stop_price = round(max(dynamic_stop, max_stop), 6)
            stop_pct   = round((sig["price"] - stop_price) / sig["price"] * 100, 2)
            print(f"    Stop loss : ${stop_price}  (-{stop_pct}% | ATR-based)")
        else:
            stop_price = round(sig["price"] * (1 - STOP_LOSS_PCT/100), 6)
            print(f"    Stop loss : ${stop_price}  (-{STOP_LOSS_PCT}%)")

        target_price = round(sig["price"] * (1 + TAKE_PROFIT_PCT/100), 6)
        print(f"    Target    : ${target_price}  (+{TAKE_PROFIT_PCT}%)")

        trade_amt = sig.get("trade_amount", TRADE_USDT)
        print(f"    💰 השקעה  : ${trade_amt}  (איכות={sig.get('quality',0):.1f})")
        coin   = sig["symbol"].replace("USDT", "")
        result = place_kucoin_order(coin, "buy", sig["price"], trade_amt)
        print(f"    Order     : {result.get('code')} | {result.get('data', {}).get('orderId', '')}")

        sig["stop_price"]   = stop_price
        sig["target_price"] = target_price
        sig["entry_price"]  = sig["price"]
        sig["order"]        = result
        sig["time"]         = datetime.now().isoformat()
        sig["status"]       = "open"
        executed.append(sig)

        # שמור פוזיציה פתוחה למעקב
        save_open_position(sig)

    # שמור לוג
    os.makedirs("data", exist_ok=True)
    log_file = f"data/signals_{datetime.now().strftime('%Y%m%d_%H%M')}.json"
    def json_safe(obj):
        if isinstance(obj, (np.integer, np.int64)): return int(obj)
        if isinstance(obj, (np.floating, np.float64)): return float(obj)
        if isinstance(obj, np.bool_): return bool(obj)
        raise TypeError(f"Not serializable: {type(obj)}")

    with open(log_file, "w", encoding="utf-8") as f:
        json.dump({"gainers": gainers[:30], "signals": signals, "executed": executed}, f, indent=2, default=json_safe)
    print(f"\nSaved: {log_file}")

    # שלח לשרת Railway (גם אם אין סיגנלים — עדכון "השוק שקט")
    push_to_server(signals, gainers, btc_trend)

    return signals


# ─────────────────────────────────────────────────────────────────
# PUSH TO RAILWAY — דוחף נתונים לשרת
# ─────────────────────────────────────────────────────────────────
RAILWAY_URL = "https://oh-my-god-production.up.railway.app"
MODELW_TOKEN = "mw2025"

LARGE_COINS = {"BTC", "ETH", "BNB", "SOL", "XRP"}
MID_COINS   = {"ADA", "DOGE", "AVAX", "DOT", "MATIC", "LINK", "LTC", "BCH", "UNI", "ATOM"}

def cap_cat(coin):
    if coin in LARGE_COINS: return "large"
    if coin in MID_COINS:   return "mid"
    return "small"

def push_to_server(signals, gainers, btc_trend):
    """דוחף תוצאות סריקה לשרת Railway"""
    try:
        today = datetime.now().strftime("%Y-%m-%d")

        # BTC 24h change as market proxy
        btc_24h = next((g["pct_24h"] for g in gainers if g["coin"] == "BTC"), None)
        market_ctx = "risk_on_mild" if btc_trend == "bullish" else \
                     "risk_off_mild" if btc_trend == "bearish" else "neutral"

        # מפה לפורמט מניות (תואם ModelWPage.jsx)
        stocks = []
        for s in signals:
            coin = s["symbol"].replace("USDT", "")
            score = s.get("score", 0)
            qual  = s.get("quality", score * 10)
            analyst = "strong_buy" if score >= 6 else "buy" if score >= 5 else "hold"
            pct_24h = s.get("pct_24h", 0)
            alpha   = round(pct_24h - btc_24h, 2) if btc_24h is not None else None
            conditions = s.get("conditions", {})
            # תיאור קצר של התנאים שעברו
            cond_str = " | ".join(k for k, v in conditions.items() if v)
            headline = f"Score {score}/7 | RSI {s.get('rsi','?')} | ADX {s.get('adx','?')} | {cond_str}"

            stocks.append({
                "ticker":          coin,
                "date":            today,
                "news_headline":   headline[:80],
                "market_cap_cat":  cap_cat(coin),
                "analyst_rating":  analyst,
                "premarket_pct":   pct_24h,
                "spy_pct":         btc_24h,
                "alpha_vs_spy":    alpha,
                "market_context":  market_ctx,
                "vix_level":       None,
                "actual_open_pct": None,
                "actual_h1_pct":   None,
                "actual_eod_pct":  None,
                "actual_d1_pct":   None,
                "actual_w1_pct":   None,
                "actual_m1_pct":   None,
                "pred_eod":        "up",
                "pred_eod_prob":   round(min(0.90, qual / 100), 2),
                "pred_d1":         "up",
                "pred_d1_prob":    round(min(0.85, qual / 110), 2),
                "pred_w1":         "up" if score >= 6 else None,
                "pred_w1_prob":    round(min(0.80, qual / 120), 2) if score >= 6 else None,
                "pred_m1":         None,
                "pred_m1_prob":    None,
                "status":          "tracking",
                "stop_price":      s.get("stop_price"),
                "target_price":    s.get("target_price"),
                "vol_ratio":       s.get("vol_ratio"),
                "adx":             s.get("adx"),
            })

        watchlist = {
            "date":    today,
            "source":  "crypto",
            "market_context": {
                "spy_pct":        btc_24h,
                "qqq_pct":        next((g["pct_24h"] for g in gainers if g["coin"] == "ETH"), None),
                "vix_level":      None,
                "vix_regime":     "unknown",
                "market_context": market_ctx,
            },
            "stocks": stocks,
        }

        # היסטוריה — כל הסיגנלים שנשמרו עד כה
        history_stocks = []
        data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
        hist_files = sorted(__import__("glob").glob(os.path.join(data_dir, "signals_*.json")))
        for fpath in hist_files[-30:]:  # 30 קבצים אחרונים
            try:
                with open(fpath, encoding="utf-8") as hf:
                    hdata = json.load(hf)
                fname = os.path.basename(fpath)
                scan_dt = datetime.strptime(fname.replace("signals_","").replace(".json",""), "%Y%m%d_%H%M")
                for hs in hdata.get("signals", []):
                    hcoin = hs["symbol"].replace("USDT","")
                    hscore= hs.get("score",0)
                    history_stocks.append({
                        "ticker":          hcoin,
                        "date":            scan_dt.strftime("%Y-%m-%d"),
                        "news_headline":   f"Score {hscore}/7 | RSI {hs.get('rsi','?')} | ADX {hs.get('adx','?')}",
                        "market_cap_cat":  cap_cat(hcoin),
                        "analyst_rating":  "strong_buy" if hscore>=6 else "buy" if hscore>=5 else "hold",
                        "premarket_pct":   hs.get("pct_24h"),
                        "actual_eod_pct":  None, "actual_d1_pct": None,
                        "actual_w1_pct":   None, "actual_m1_pct": None,
                        "pred_eod": "up", "pred_eod_prob": 0.70,
                        "status":   "done",
                    })
            except:
                continue

        def json_safe(obj):
            if isinstance(obj, (type(None),)): return None
            if hasattr(obj, 'item'): return obj.item()
            raise TypeError(f"Not serializable: {type(obj)}")

        payload = {
            "token":     MODELW_TOKEN,
            "watchlist": json.loads(json.dumps(watchlist, default=json_safe)),
            "history":   {"stocks": json.loads(json.dumps(history_stocks, default=json_safe))},
            "stats":     {"samples": len(history_stocks), "timepoints": []},
        }

        r = requests.post(
            f"{RAILWAY_URL}/api/modelw/update",
            json=payload,
            timeout=15,
        )
        if r.status_code == 200:
            print(f"\n✅ נשלח לשרת Railway — {len(stocks)} סיגנלים, {len(history_stocks)} היסטוריה")
        else:
            print(f"\n⚠️  Railway השיב {r.status_code}: {r.text[:200]}")
    except Exception as e:
        print(f"\n⚠️  שגיאה בשליחה לשרת: {e}")


# ─────────────────────────────────────────────────────────────────
# RUN
# ─────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", action="store_true", help="Run every hour")
    parser.add_argument("--interval", type=int, default=3600, help="Seconds between scans")
    args = parser.parse_args()

    if args.loop:
        print("Running in loop mode (Ctrl+C to stop)")
        print("📡 סריקה כל שעה | 🔍 מעקב פוזיציות כל דקה\n")
        last_scan = 0
        while True:
            try:
                now = time.time()

                # מעקב פוזיציות — כל דקה
                monitor_positions()

                # סריקה לסיגנלים חדשים — כל שעה
                if now - last_scan >= args.interval:
                    run_scanner()
                    last_scan = time.time()
                    print(f"\nסריקה הבאה בעוד {args.interval//60} דקות...")

                time.sleep(60)  # בדוק שוב בעוד דקה

            except KeyboardInterrupt:
                print("\nעצור.")
                break
    else:
        monitor_positions()   # ← בדוק פוזיציות פתוחות לפני סריקה
        run_scanner()
