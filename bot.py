import ccxt
import pandas as pd
import numpy as np
import requests
import os
import time
import json
from datetime import datetime, timezone

# --- TELEGRAM CONFIG ---
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or os.getenv("TELEGRAM_CHANNEL_ID")

def send_telegram(msg):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print(f"Telegram not configured - Token: {bool(TELEGRAM_TOKEN)} Chat: {bool(TELEGRAM_CHAT_ID)}")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        r = requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": msg}, timeout=15)
        if r.status_code == 200 and r.json().get("ok") is True:
            print("Telegram sent")
            return True
        print(f"Telegram failed: HTTP {r.status_code} - {r.text[:300]}")
        return False
    except Exception as e:
        print(f"Telegram error: {e}")
        return False

# --- EXCHANGE - OKX LOCKED - FUTURES ONLY ---
exchange = ccxt.okx({'enableRateLimit': True, 'options': {'defaultType': 'swap'}})
MARKETS = exchange.load_markets()

def swap_symbol_for_base(base):
    """Return the active OKX USDT-margined perpetual symbol for a base asset."""
    for market in MARKETS.values():
        if (market.get('swap') and market.get('active') is not False
                and market.get('base') == base and market.get('quote') == 'USDT'
                and market.get('settle') == 'USDT'):
            return market['symbol']
    return None

BTC_SWAP = swap_symbol_for_base('BTC')
ETH_SWAP = swap_symbol_for_base('ETH')
if not BTC_SWAP:
    raise RuntimeError('No active OKX USDT-margined BTC perpetual contract found')

# --- RISK / TARGET CONFIGURATION ---
# No account balance, margin, leverage, or dollar position size is assumed.
# SL/TP levels are signal references only; choose size separately on your exchange.
SL_MULTIPLIER = 2.0
TP1_MULTIPLIER = 2.0  # 1:1 reward/risk relative to the ATR-based stop
TP2_MULTIPLIER = 4.0  # 2:1 reward/risk relative to the ATR-based stop
TRAILING_ATR_MULT = 2.0  # Informational only; this bot does not execute trailing stops.
MAX_SIGNALS_PER_SCAN = 3
MAX_ALERTS_PER_UTC_DAY = 3
ALTSEASON_THRESHOLD = 65
ALTSEASON_HISTORY_FILE = "altseason_history.json"
ALTSEASON_HISTORY_DAYS = 45
MAX_STOP_DISTANCE_PCT = 4.0  # Reject signals requiring an unusually wide stop.
MIN_RISK_REWARD_TP1 = 0.9
MIN_RISK_REWARD_TP2 = 1.8

# --- COOLDOWN CONFIG ---
COOLDOWN_FILE = "cooldown.json"
DAILY_ALERT_FILE = "daily_alerts.json"
COOLDOWN_SAME_DIRECTION = 240  # 240 minutes = 4h
COOLDOWN_ANY_DIRECTION = 60   # 60 minutes = 1h

def load_cooldown():
    try:
        if os.path.exists(COOLDOWN_FILE):
            with open(COOLDOWN_FILE, 'r') as f:
                return json.load(f)
    except Exception as e:
        print(f"Cooldown load error: {e}")
    return {}

def save_cooldown(data):
    try:
        with open(COOLDOWN_FILE, 'w') as f:
            json.dump(data, f)
    except Exception as e:
        print(f"Cooldown save error: {e}")

def is_on_cooldown(symbol, direction):
    data = load_cooldown()
    key = f"{symbol}_{direction}"
    any_key = f"{symbol}_ANY"
    now = time.time()
    if key in data:
        elapsed_min = (now - data[key]) / 60
        if elapsed_min < COOLDOWN_SAME_DIRECTION:
            return True, COOLDOWN_SAME_DIRECTION - elapsed_min, f"Same {direction} sent {elapsed_min:.0f}m ago"
    if any_key in data:
        elapsed_min = (now - data[any_key]) / 60
        if elapsed_min < COOLDOWN_ANY_DIRECTION:
            return True, COOLDOWN_ANY_DIRECTION - elapsed_min, f"Same coin sent {elapsed_min:.0f}m ago"
    return False, 0, ""

def mark_as_sent(symbol, direction):
    data = load_cooldown()
    now = time.time()
    data[f"{symbol}_{direction}"] = now
    data[f"{symbol}_ANY"] = now
    cleaned = {k: v for k, v in data.items() if (now - v) < 86400}
    save_cooldown(cleaned)
    print(f"{symbol} {direction} marked as sent - cooldown {COOLDOWN_SAME_DIRECTION}m started")


def daily_alert_count():
    """Count successfully delivered alerts for the current UTC date."""
    try:
        with open(DAILY_ALERT_FILE, "r") as f:
            data = json.load(f)
        return int(data.get("date") == datetime.now(timezone.utc).date().isoformat()) * int(data.get("count", 0))
    except Exception:
        return 0

def record_daily_alert():
    today = datetime.now(timezone.utc).date().isoformat()
    count = daily_alert_count() + 1
    try:
        with open(DAILY_ALERT_FILE, "w") as f:
            json.dump({"date": today, "count": count}, f)
    except Exception as e:
        print(f"Daily alert state save error: {e}")
    return count

def is_price_still_at_entry(symbol, entry_price, direction, max_drift_pct=0.3):
    try:
        ticker = exchange.fetch_ticker(symbol)
        live = ticker.get('last') or ticker.get('close') or 0
        if live <= 0 or entry_price <= 0:
            return False, live, 999
        drift = ((live - entry_price) / entry_price) * 100
        if direction == "LONG" and drift > max_drift_pct:
            print(f"{symbol} SKIP SEND - LONG pumped +{drift:.2f}% away from entry")
            return False, live, drift
        if direction == "SHORT" and drift < -max_drift_pct:
            print(f"{symbol} SKIP SEND - SHORT dumped {drift:.2f}% away from entry")
            return False, live, drift
        if abs(drift) > max_drift_pct:
            return False, live, drift
        print(f"{symbol} OK TO SEND - drift {drift:.2f}%")
        return True, live, drift
    except Exception as e:
        print(f"{symbol} price re-check error: {e} - SKIP SEND")
        return False, 0, 999

# === PRIORITY COINS ===
PRIORITY_COINS = [
    'ZETA/USDT', 'STRK/USDT', 'ALGO/USDT', 'ENA/USDT', 'NEAR/USDT',
    'HYPE/USDT', 'TRX/USDT', 'SUI/USDT', 'APT/USDT',
    'OP/USDT', 'ARB/USDT', 'SEI/USDT', 'INJ/USDT', 'TAO/USDT',
    'WIF/USDT', 'BONK/USDT', 'FLOKI/USDT', 'PEPE/USDT', 'XLM/USDT',
    'HBAR/USDT', 'AVAX/USDT', 'LINK/USDT', 'DOT/USDT', 'ATOM/USDT',
    'FIL/USDT', 'RENDER/USDT', 'STX/USDT', 'LDO/USDT', 'ONDO/USDT',
    ETH_SWAP, 'SOL/USDT', 'XRP/USDT', 'DOGE/USDT', 'BNB/USDT',
    'ADA/USDT', 'LTC/USDT', 'BCH/USDT', 'UNI/USDT', 'SHIB/USDT',
    'PENGU/USDT', 'VIRTUAL/USDT', 'KAITO/USDT', 'XPL/USDT',
    'ASTER/USDT', 'PONS/USDT', 'KAT/USDT', 'STRN/USDT', 'FET/USDT',
    'IOTA/USDT', 'WET/USDT', 'CP/USDT', 'ALLO/USDT', 'AERO/USDT',
    'MOVE/USDT', 'ME/USDT', 'GOAT/USDT', 'PNUT/USDT', 'ACT/USDT'
]

def get_new_listings(hours=48):
    """Return recently listed USDT-margined perpetual symbols only."""
    try:
        url = "https://www.okx.com/api/v5/public/instruments?instType=SWAP"
        r = requests.get(url, timeout=15)
        r.raise_for_status()
        data = r.json().get('data', [])
        cutoff_ms = int(time.time() * 1000) - (hours * 3600 * 1000)
        new_coins = set()
        for inst in data:
            try:
                if inst.get('settleCcy') != 'USDT':
                    continue
                if int(inst.get('listTime') or 0) < cutoff_ms:
                    continue
                inst_id = inst.get('instId', '')
                base = inst_id.split('-')[0]
                symbol = swap_symbol_for_base(base)
                if symbol:
                    new_coins.add(symbol)
            except (TypeError, ValueError, IndexError):
                continue
        print(f"New USDT swap listings (last {hours}h): {sorted(new_coins)}")
        return new_coins
    except Exception as e:
        print(f"New swap listing fetch error: {e}")
        return set()

def _load_altseason_history():
    try:
        with open(ALTSEASON_HISTORY_FILE, "r") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_altseason_snapshot(snapshot):
    """Persist one snapshot per UTC date so multi-day trends become measurable."""
    history = _load_altseason_history()
    today = datetime.now(timezone.utc).date().isoformat()
    history = [x for x in history if x.get("date") != today]
    history.append({"date": today, **snapshot})
    history = sorted(history, key=lambda x: x.get("date", ""))[-ALTSEASON_HISTORY_DAYS:]
    try:
        with open(ALTSEASON_HISTORY_FILE, "w") as f:
            json.dump(history, f, indent=2)
    except Exception as e:
        print(f"Altseason history save error: {e}")
    return history


def _history_change(history, key, days):
    """Return percentage change versus the closest available snapshot >= days old."""
    if not history:
        return None
    today = datetime.now(timezone.utc).date()
    candidates = []
    for row in history:
        try:
            age = (today - datetime.fromisoformat(row["date"]).date()).days
            value = float(row[key])
            if days <= age <= days + 3 and value > 0:
                candidates.append((age, value))
        except (KeyError, TypeError, ValueError):
            continue
    if not candidates:
        return None
    old = min(candidates, key=lambda x: abs(x[0] - days))[1]
    current = float(history[-1][key])
    return (current / old - 1) * 100 if old else None


def get_alt_season_status(btc_change, btc_trend, tickers=None):
    """Multi-factor altseason regime score; heuristic, not a probability."""
    dom = total3 = btc_mcap = eth_mcap = None
    eth_vs_btc = breadth = 0.0
    try:
        r = requests.get("https://api.coingecko.com/api/v3/global", timeout=10)
        r.raise_for_status()
        gd = r.json().get("data", {})
        dom = gd.get("market_cap_percentage", {}).get("btc")
        total_mcap = gd.get("total_market_cap", {}).get("usd")
        # Fetch BTC/ETH market caps to derive TOTAL3 = total market cap less BTC and ETH.
        mr = requests.get("https://api.coingecko.com/api/v3/coins/markets",
                          params={"vs_currency": "usd", "ids": "bitcoin,ethereum"}, timeout=10)
        mr.raise_for_status()
        caps = {x.get("id"): x.get("market_cap") for x in mr.json()}
        btc_mcap, eth_mcap = caps.get("bitcoin"), caps.get("ethereum")
        if total_mcap and btc_mcap and eth_mcap:
            total3 = float(total_mcap) - float(btc_mcap) - float(eth_mcap)
    except Exception as e:
        print(f"Global market data unavailable: {e}")

    # Use daily candles for ETH/BTC relative strength over 7d and 30d.
    eth_btc_7d = eth_btc_30d = None
    try:
        spot_symbol = next((m["symbol"] for m in MARKETS.values()
                            if m.get("spot") and m.get("base") == "ETH" and m.get("quote") == "BTC"), None)
        if spot_symbol:
            candles = exchange.fetch_ohlcv(spot_symbol, "1d", limit=40)
            closes = [float(x[4]) for x in candles[:-1] if x[4] and x[4] > 0]
            if len(closes) >= 31:
                eth_btc_7d = (closes[-1] / closes[-8] - 1) * 100
                eth_btc_30d = (closes[-1] / closes[-31] - 1) * 100
    except Exception as e:
        print(f"ETH/BTC daily trend unavailable: {e}")

    if tickers:
        changes = []
        for sym, t in tickers.items():
            if sym in (BTC_SWAP, ETH_SWAP):
                continue
            pct = t.get("percentage")
            if pct is not None and np.isfinite(pct):
                changes.append(float(pct))
        if changes:
            breadth = 100.0 * sum(x > 0 for x in changes) / len(changes)

    snapshot = {"btc_dom": float(dom) if dom is not None else None,
                "total3": float(total3) if total3 is not None else None,
                "eth_btc": float(eth_btc_7d) if eth_btc_7d is not None else None,
                "breadth": float(breadth)}
    history = _save_altseason_snapshot(snapshot)
    dom_7d = _history_change(history, "btc_dom", 7)
    total3_7d = _history_change(history, "total3", 7)

    score = 0
    if dom is not None:
        score += 15 if dom < 50 else 10 if dom < 52 else 5 if dom < 55 else 0
    if dom_7d is not None:
        score += 15 if dom_7d <= -1.0 else 10 if dom_7d < -0.4 else 0
    if eth_btc_7d is not None:
        score += 10 if eth_btc_7d > 3 else 6 if eth_btc_7d > 1 else 0
    if eth_btc_30d is not None:
        score += 10 if eth_btc_30d > 5 else 5 if eth_btc_30d > 1 else 0
    if total3_7d is not None:
        score += 15 if total3_7d > 5 else 10 if total3_7d > 2 else 0
    if breadth >= 70: score += 20
    elif breadth >= 60: score += 15
    elif breadth >= 50: score += 10
    elif breadth >= 40: score += 5
    if abs(btc_change) < 2 and btc_trend in ("NORMAL", "BULLISH"): score += 15
    elif btc_trend == "BEARISH_SLOW_DROP": score -= 10
    score = max(0, min(100, score))
    # Confirmation requires current inputs plus multi-day confirmation; until enough history
    # accumulates, the bot reports a watch state rather than claiming altseason is confirmed.
    trend_data_ready = dom_7d is not None and total3_7d is not None and eth_btc_7d is not None
    confirmed = (score >= ALTSEASON_THRESHOLD and dom is not None and breadth > 0
                 and trend_data_ready and dom_7d < 0 and total3_7d > 0 and eth_btc_7d > 0)
    print(f"Altseason {score}/100 | BTC dom {dom} (7d {dom_7d}) | TOTAL3 7d {total3_7d} | ETH/BTC 7d {eth_btc_7d}, 30d {eth_btc_30d} | breadth {breadth:.1f}% | confirmed {confirmed}")
    return confirmed, dom, (eth_btc_7d if eth_btc_7d is not None else 0.0), breadth, score

def get_ohlcv(symbol, timeframe, limit=120):
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
        if not ohlcv:
            return None
        df = pd.DataFrame(ohlcv, columns=['ts','open','high','low','close','volume'])
        return df
    except Exception as e:
        print(f"Error {symbol} {timeframe}: {e}")
        return None

def calc_indicators(df):
    if df is None or len(df) < 50:
        return None
    try:
        df['ema7'] = df['close'].ewm(span=7, adjust=False).mean()
        df['ema25'] = df['close'].ewm(span=25, adjust=False).mean()
        df['ema99'] = df['close'].ewm(span=99, adjust=False).mean()
        df['sma200'] = df['close'].rolling(200).mean()
        delta = df['close'].diff()
        gain = (delta.where(delta > 0, 0)).ewm(alpha=1/14, adjust=False).mean()
        loss = (-delta.where(delta < 0, 0)).ewm(alpha=1/14, adjust=False).mean()
        rs = gain / loss
        df['rsi'] = 100 - (100 / (1 + rs))
        ema12 = df['close'].ewm(span=12, adjust=False).mean()
        ema26 = df['close'].ewm(span=26, adjust=False).mean()
        df['macd'] = ema12 - ema26
        df['macd_signal'] = df['macd'].ewm(span=9, adjust=False).mean()
        df['macd_hist'] = df['macd'] - df['macd_signal']
        df['tr'] = np.maximum(df['high']-df['low'], np.maximum(abs(df['high']-df['close'].shift(1)), abs(df['low']-df['close'].shift(1))))
        df['atr'] = df['tr'].rolling(14).mean()
        up_move = df['high'].diff()
        down_move = -df['low'].diff()
        plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
        minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
        atr14 = df['tr'].ewm(alpha=1/14, adjust=False).mean()
        plus_di = 100 * plus_dm.ewm(alpha=1/14, adjust=False).mean() / atr14.replace(0, np.nan)
        minus_di = 100 * minus_dm.ewm(alpha=1/14, adjust=False).mean() / atr14.replace(0, np.nan)
        dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
        df['plus_di'] = plus_di
        df['minus_di'] = minus_di
        df['adx'] = dx.ewm(alpha=1/14, adjust=False).mean()
        df['vol_avg'] = df['volume'].rolling(20).mean()
        return df
    except:
        return None

def check_orderbook(symbol, price):
    try:
        ob = exchange.fetch_order_book(symbol, limit=20)
        bid_depth = sum([b[0] * b[1] for b in ob['bids'] if b[0] >= price * 0.99])
        ask_depth = sum([a[0] * a[1] for a in ob['asks'] if a[0] <= price * 1.01])
        total = bid_depth + ask_depth
        if bid_depth < 50000 or ask_depth < 50000:
            return False
        if total < 100000:
            return False
        return True
    except Exception as e:
        print(f"{symbol} OB error: {e}")
        return False

def get_btc_trend():
    try:
        df_1h_raw = get_ohlcv(BTC_SWAP, '1h', 250)
        if df_1h_raw is None or len(df_1h_raw) < 210:
            return "DATA_UNAVAILABLE", True, 0
        df_1h = calc_indicators(df_1h_raw)
        if df_1h is None or len(df_1h) < 210:
            return "DATA_UNAVAILABLE", True, 0
        last = df_1h.iloc[-2]
        prior_1h = df_1h.iloc[-3]
        btc_1h_change = ((last['close'] - prior_1h['close']) / prior_1h['close']) * 100
        if abs(btc_1h_change) >= 1.8:
            print(f"BTC shock filter triggered: 1h move {btc_1h_change:.2f}%")
            return "BTC_SHOCK", True, btc_1h_change
        df_4h_raw = get_ohlcv(BTC_SWAP, '4h', 250)
        if df_4h_raw is None:
            return "DATA_UNAVAILABLE", True, 0
        df_4h = calc_indicators(df_4h_raw)
        if df_4h is None:
            return "DATA_UNAVAILABLE", True, 0
        last_4h = df_4h.iloc[-2]
        atr_pct = (last['atr'] / last['close']) * 100 if last['atr'] else 0
        is_volatile = atr_pct > 2.0
        change_24h = ((last['close'] - df_1h.iloc[-25]['close']) / df_1h.iloc[-25]['close']) * 100 if len(df_1h) > 25 else 0
        if last_4h['ema7'] < last_4h['ema25'] and change_24h < -3:
            return "BEARISH_SLOW_DROP", is_volatile, change_24h
        if last['ema7'] > last['ema25'] and last['close'] > last['sma200']:
            return "BULLISH", is_volatile, change_24h
        if last['ema7'] < last['ema25'] and last['close'] < last['sma200']:
            return "BEARISH", is_volatile, change_24h
        return "NORMAL", is_volatile, change_24h
    except Exception as e:
        print(f"BTC trend error: {e}")
        return "DATA_UNAVAILABLE", True, 0

def is_btc_choppy():
    try:
        df_15m = calc_indicators(get_ohlcv(BTC_SWAP, '15m', 100))
        df_1h = calc_indicators(get_ohlcv(BTC_SWAP, '1h', 100))
        if df_15m is None or df_1h is None or len(df_15m) < 20 or len(df_1h) < 30:
            return True, "BTC market data unavailable - fail-safe: no new signals"
        last_15 = df_15m.iloc[-2]
        last_1h = df_1h.iloc[-2]
        atr_pct_15m = (last_15['atr'] / last_15['close']) * 100 if last_15['atr'] else 0
        if atr_pct_15m < 0.15:
            return True, f"BTC ATR too low {atr_pct_15m:.3f}% - dead market"
        ema_dist_1h = abs((last_1h['close'] - last_1h['ema25']) / last_1h['ema25']) * 100
        ema_spread = abs((last_1h['ema7'] - last_1h['ema25']) / last_1h['ema25']) * 100
        if ema_dist_1h < 0.3 and ema_spread < 0.35:
            return True, f"BTC ranging around EMA - dist {ema_dist_1h:.2f}% spread {ema_spread:.2f}%"
        btc_change_24h = 0
        try:
            btc_t = exchange.fetch_ticker(BTC_SWAP)
            btc_change_24h = btc_t.get('percentage') or 0
        except:
            pass
        if 45 <= last_1h['rsi'] <= 55 and abs(btc_change_24h) < 1.0:
            return True, f"BTC chop - RSI {last_1h['rsi']:.1f} 24h {btc_change_24h:.2f}%"
        return False, ""
    except Exception as e:
        print(f"Chop check error: {e}")
        return True, f"BTC chop check failed - fail-safe: no new signals ({e})"

def analyze_coin(symbol, btc_trend, btc_volatile, btc_change=0, is_alt_season=False):
    try:
        ticker = exchange.fetch_ticker(symbol)
        live_price = ticker.get('last') or ticker.get('close') or 0
        bid, ask = ticker.get('bid'), ticker.get('ask')
        if not live_price or live_price <= 0 or not bid or not ask or bid <= 0 or ask <= 0:
            return None
        spread = ((ask - bid) / bid) * 100
        if spread > 0.10:
            return None

        qv = ticker.get('quoteVolume') or 0
        bv = ticker.get('baseVolume') or 0
        vol_usd = qv if qv else (bv * live_price if bv else 0)
        if vol_usd < 3_000_000:
            return None

        change_24h = ticker.get('percentage')
        if change_24h is None or abs(change_24h) < 1.5 or abs(change_24h) > 9.0:
            return None

        df_5m = calc_indicators(get_ohlcv(symbol, '5m', 250))
        df_15m = calc_indicators(get_ohlcv(symbol, '15m', 250))
        df_1h = calc_indicators(get_ohlcv(symbol, '1h', 250))
        df_4h = calc_indicators(get_ohlcv(symbol, '4h', 250))
        if any(x is None or len(x) < 110 for x in (df_5m, df_15m, df_1h, df_4h)):
            return None

        # Use only fully closed candles: -2 is the last completed candle.
        c5, c15 = df_5m.iloc[-2], df_15m.iloc[-2]
        c1h, c4h = df_1h.iloc[-2], df_4h.iloc[-2]

        momentum = ((c15['close'] - df_15m.iloc[-5]['close']) / df_15m.iloc[-5]['close']) * 100
        if not 0.6 <= abs(momentum) <= 3.5:
            return None

        long_stack = c15['ema7'] > c15['ema25'] > c15['ema99']
        short_stack = c15['ema7'] < c15['ema25'] < c15['ema99']
        if long_stack:
            direction = "LONG"
        elif short_stack:
            direction = "SHORT"
        else:
            return None

        # Directional momentum must agree with the proposed trade.
        if direction == "LONG" and momentum <= 0:
            return None
        if direction == "SHORT" and momentum >= 0:
            return None

        # 1h breakout/continuation confirmation against the previous 20 completed candles.
        # Exclude the current completed candle from the reference range to avoid look-ahead.
        prior_1h = df_1h.iloc[-22:-2]
        if len(prior_1h) < 20:
            return None
        resistance = float(prior_1h["high"].max())
        support = float(prior_1h["low"].min())
        breakout_long = c1h["close"] > resistance and c1h["volume"] > c1h["vol_avg"] * 1.2
        breakout_short = c1h["close"] < support and c1h["volume"] > c1h["vol_avg"] * 1.2
        # Accept either a confirmed 1h range break or a strong trend continuation
        # with the 1h close on the correct side of EMA25.
        continuation_long = c1h["close"] > c1h["ema25"] and c1h["ema7"] > c1h["ema25"]
        continuation_short = c1h["close"] < c1h["ema25"] and c1h["ema7"] < c1h["ema25"]
        if direction == "LONG" and not (breakout_long or continuation_long):
            return None
        if direction == "SHORT" and not (breakout_short or continuation_short):
            return None

        def tf_dir(row):
            return "LONG" if row['ema7'] > row['ema25'] else "SHORT" if row['ema7'] < row['ema25'] else None

        if tf_dir(c5) != direction or tf_dir(c1h) != direction:
            return None

        # Do not enter against a clearly opposing 4h structure.
        if direction == "LONG" and c4h['ema7'] < c4h['ema25']:
            return None
        if direction == "SHORT" and c4h['ema7'] > c4h['ema25']:
            return None

        # ADX avoids treating weak EMA alignment as a strong trend.
        if pd.isna(c15['adx']) or c15['adx'] < 20:
            return None

        rsi = c15['rsi']
        if direction == "LONG" and not (45 <= rsi <= 65 and c15['rsi'] > df_15m.iloc[-3]['rsi']):
            return None
        if direction == "SHORT" and not (35 <= rsi <= 55 and c15['rsi'] < df_15m.iloc[-3]['rsi']):
            return None

        if direction == "LONG" and not (c15['macd'] > c15['macd_signal'] and c15['macd_hist'] > 0):
            return None
        if direction == "SHORT" and not (c15['macd'] < c15['macd_signal'] and c15['macd_hist'] < 0):
            return None

        ema25_dist = abs((live_price - c15['ema25']) / c15['ema25']) * 100
        if ema25_dist > 1.0:
            return None
        stale_move = abs((live_price - c15['close']) / c15['close']) * 100
        if stale_move > 0.3:
            return None

        vol_ratio = c15['volume'] / c15['vol_avg'] if c15['vol_avg'] else 0
        if vol_ratio < 1.3:
            return None

        # Reject unusually wide completed candles; this can also reject valid breakouts,
        # so this threshold must be validated with backtests.
        if (c15['high'] - c15['low']) > 2.0 * c15['atr']:
            return None

        divergence = change_24h - btc_change
        is_decoupled = abs(divergence) > 5.0
        if is_decoupled:
            if btc_change > 3.0 and direction == "SHORT":
                return None
            if btc_change < -3.0 and direction == "LONG":
                return None
            if not is_alt_season and not (btc_trend == "NORMAL" and abs(btc_change) < 2.0):
                return None
        else:
            if btc_trend == "BEARISH_SLOW_DROP" and direction == "LONG":
                return None
            if btc_volatile:
                if btc_trend == "BULLISH" and direction == "SHORT":
                    return None
                if btc_trend == "BEARISH" and direction == "LONG":
                    return None

        if not check_orderbook(symbol, live_price):
            return None

        score = 70
        if vol_ratio > 2.0:
            score += 10
        elif vol_ratio > 1.6:
            score += 6
        if abs(momentum) > 1.8:
            score += 5
        if direction == "LONG" and 50 <= rsi <= 60:
            score += 5
        if direction == "SHORT" and 40 <= rsi <= 50:
            score += 5
        if c15['adx'] >= 25:
            score += 5
        if ema25_dist < 0.5:
            score += 5
        if (direction == "LONG" and breakout_long) or (direction == "SHORT" and breakout_short):
            score += 5
        score = min(score, 100)
        if score < 90:
            return None

        # Signal score is NOT a probability and does not determine position size.
        atr, price = c15['atr'], live_price
        if pd.isna(atr) or atr <= 0 or price <= 0:
            return None

        if direction == "LONG":
            sl = price - atr * SL_MULTIPLIER
            tp1 = price + atr * TP1_MULTIPLIER
            tp2 = price + atr * TP2_MULTIPLIER
        else:
            sl = price + atr * SL_MULTIPLIER
            tp1 = price - atr * TP1_MULTIPLIER
            tp2 = price - atr * TP2_MULTIPLIER

        stop_distance_pct = abs(price - sl) / price * 100
        risk = abs(price - sl)
        rr_tp1 = abs(tp1 - price) / risk if risk else 0
        rr_tp2 = abs(tp2 - price) / risk if risk else 0
        if stop_distance_pct > MAX_STOP_DISTANCE_PCT:
            return None
        if rr_tp1 < MIN_RISK_REWARD_TP1 or rr_tp2 < MIN_RISK_REWARD_TP2:
            return None
        return {
            'symbol': symbol, 'direction': direction, 'price': price,
            'sl': sl, 'tp1': tp1, 'tp': tp2, 'tp2': tp2,
            'score': score, 'rsi': rsi, 'adx': c15['adx'],
            'vol_ratio': vol_ratio, 'momentum': momentum,
            'stop_distance_pct': stop_distance_pct, 'rr_tp1': rr_tp1, 'rr_tp2': rr_tp2,
        }
    except Exception as e:
        print(f"Analyze error {symbol}: {e}")
        return None

def main():
    print("Bot started - SIGNAL ONLY. No account balance or margin is configured. It does NOT submit, amend, monitor, or close exchange orders.")
    btc_trend, btc_volatile, btc_change = get_btc_trend()
    print(f"BTC Trend: {btc_trend} Volatile: {btc_volatile} Change: {btc_change:.2f}%")
    if btc_trend == "DATA_UNAVAILABLE":
        msg = "🛑 NO SIGNALS — BTC market data unavailable. Bot is fail-closed."
        print(msg)
        send_telegram(msg)
        return
    choppy, chop_reason = is_btc_choppy()
    if choppy:
        print(f"🛑 BTC CHOP - NO TRADES - {chop_reason}")
        if datetime.now(timezone.utc).hour % 4 == 0:
            send_telegram(f"🛑 NO SIGNALS - BTC CHOP\n{chop_reason}\nBot blocked new signals because market conditions are unsuitable")
        return
    print(f"BTC OK - Not choppy - Trend {btc_trend}")
    if btc_trend == "BTC_SHOCK":
        send_telegram(f"🛑 BTC SHOCK FILTER — no new signals. Last completed 1h BTC move: {btc_change:.2f}%")
        return
    try:
        tickers = exchange.fetch_tickers()
        swap_symbols = [
            m['symbol'] for m in MARKETS.values()
            if m.get('swap') and m.get('active') is not False
            and m.get('quote') == 'USDT' and m.get('settle') == 'USDT'
            and m['symbol'] in tickers
        ]
        pairs = []
        for sym in swap_symbols:
            t = tickers.get(sym, {})
            qv = t.get('quoteVolume') or 0
            bv = t.get('baseVolume') or 0
            last = t.get('last') or t.get('close') or 0
            vol = qv if qv else (bv * last if bv and last else 0)
            if vol:
                pairs.append((sym, vol))
        pairs.sort(key=lambda x: x[1], reverse=True)
        top_coins = [sym for sym, _ in pairs[:80]]
    except Exception as e:
        print(f"Swap ticker error: {e}")
        tickers = {}
        top_coins = []

    is_alt_season, btc_dom, eth_vs_btc, alt_breadth, alt_score = get_alt_season_status(btc_change, btc_trend, tickers)

    # Add priority assets only when an active USDT-margined swap exists.
    for item in PRIORITY_COINS:
        base = item.split('/')[0]
        swap = swap_symbol_for_base(base)
        if swap and swap not in top_coins:
            top_coins.append(swap)

    new_listings = get_new_listings(hours=48)
    for sym in new_listings:
        if sym not in top_coins:
            top_coins.append(sym)
    signals = []
    for sym in top_coins:
        if sym == BTC_SWAP:
            continue
        res = analyze_coin(sym, btc_trend, btc_volatile, btc_change, is_alt_season)
        if res:
            signals.append(res)
        time.sleep(0.2)
    signals.sort(key=lambda x: x['score'], reverse=True)
    signals = signals[:MAX_SIGNALS_PER_SCAN]
    utc_hour = datetime.now(timezone.utc).hour
    sent_count = 0
    if signals:
        for s in signals:
            if daily_alert_count() >= MAX_ALERTS_PER_UTC_DAY:
                print(f"Daily alert cap reached ({MAX_ALERTS_PER_UTC_DAY}); no further alerts today")
                break
            on_cool, mins_left, reason = is_on_cooldown(s['symbol'], s['direction'])
            if on_cool:
                print(f"SKIP {s['symbol']} {s['direction']} - COOLDOWN {mins_left:.0f}m left - {reason}")
                continue
            ok, live_price, drift = is_price_still_at_entry(s['symbol'], s['price'], s['direction'], max_drift_pct=0.3)
            if not ok:
                print(f"SKIPPED {s['symbol']} {s['direction']} - price moved")
                continue
            entry_old = s['price']
            sl_dist_pct = abs(s['sl'] - entry_old) / entry_old
            tp1_dist_pct = abs(s['tp1'] - entry_old) / entry_old
            tp2_dist_pct = abs(s['tp2'] - entry_old) / entry_old
            if s['direction'] == "LONG":
                s['price'] = live_price
                s['sl'] = live_price * (1 - sl_dist_pct)
                s['tp1'] = live_price * (1 + tp1_dist_pct)
                s['tp2'] = live_price * (1 + tp2_dist_pct)
            else:
                s['price'] = live_price
                s['sl'] = live_price * (1 + sl_dist_pct)
                s['tp1'] = live_price * (1 - tp1_dist_pct)
                s['tp2'] = live_price * (1 - tp2_dist_pct)
            s['tp'] = s['tp2']
            s['stop_distance_pct'] = abs(s['price'] - s['sl']) / s['price'] * 100
            new_tag = " 🆕 NEW LISTING" if s['symbol'] in new_listings else ""
            alt_tag = " 🌊 ALT SEASON" if is_alt_season else ""
            msg = f"""🚀 SIGNAL {s['direction']} {s['symbol']}{new_tag}{alt_tag}

💰 Entry: {s['price']:.6f} (Live, drift {drift:.2f}%)
🛑 SL: {s['sl']:.6f} (2.0x ATR - Wider)
🎯 TP1: {s['tp1']:.6f} (Take 50% - +1R)
🎯 TP2: {s['tp2']:.6f} (Take 50% - +2R)

📐 Stop distance: {s['stop_distance_pct']:.2f}% from entry
⚖️ Reward/risk: TP1 {s['rr_tp1']:.2f}R | TP2 {s['rr_tp2']:.2f}R
⚡ No account balance or margin is assumed. No position size or leverage is calculated.
📊 Signal score: {s['score']} (not a win probability)

📋 MANUAL TRADE PLAN — SIGNAL ONLY:
1. Decide position size from your own available balance and risk limit.
2. Place and verify an exchange-side stop-loss before entering.
3. Consider taking partial profit at TP1; manage the remainder toward TP2.
⚠️ This bot does NOT place, amend, monitor, or close exchange orders. Telegram alerts are not protection.

📊 RSI: {s['rsi']:.1f} | ADX: {s['adx']:.1f} | Vol: {s['vol_ratio']:.2f}x | Mom: {s['momentum']:.2f}%
🧠 BTC: {btc_trend} | Altseason: {'CONFIRMED' if is_alt_season else 'NOT CONFIRMED'}
🌊 Altseason score: {alt_score}/100 | Alt breadth: {alt_breadth:.1f}% | BTC dom: {btc_dom if btc_dom is not None else 'N/A'}
⏰ {datetime.now(timezone.utc).strftime('%H:%M UTC')}"""
            delivered = send_telegram(msg)
            if delivered:
                mark_as_sent(s['symbol'], s['direction'])
                record_daily_alert()
                sent_count += 1
            else:
                print(f"{s['symbol']} alert not delivered; cooldown not consumed")
            time.sleep(1)
        if sent_count == 0:
            print("All signals skipped - price moved or cooldown. This is GOOD.")
    else:
        print("No signals - all filtered")
    if utc_hour % 4 == 0:
        msg = f"""✅ BOT ALIVE

🧠 BTC Trend: {btc_trend} ({btc_change:.2f}%) | Altseason: {'CONFIRMED 🌊' if is_alt_season else 'NOT CONFIRMED'}
🌊 Altseason score: {alt_score}/100 | Breadth: {alt_breadth:.1f}% | ETH relative: {eth_vs_btc:.2f}%
🔍 Scanned {len(top_coins)} coins - Found {len(signals)} signals, Sent {sent_count}
⏰ {datetime.now(timezone.utc).strftime('%H:%M UTC')}
Bot is running normally."""
        send_telegram(msg)

if __name__ == "__main__":
    main()
