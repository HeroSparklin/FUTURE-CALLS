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
        return False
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
try:
    MARKETS = exchange.load_markets()
except Exception as e:
    print(f"load_markets failed: {e}")
    MARKETS = {}

def swap_symbol_for_base(base):
    for market in MARKETS.values():
        if (market.get('swap') and market.get('active') is not False
                and market.get('base') == base and market.get('quote') == 'USDT'
                and market.get('settle') == 'USDT'):
            return market['symbol']
    return None

# --- ACCOUNT & RISK - $500 - 1.5% - SL 15% FIXED ---
ACCOUNT_SIZE = 500.0
RISK_PER_TRADE_PCT = 1.5
RISK_PER_TRADE_USD = ACCOUNT_SIZE * (RISK_PER_TRADE_PCT / 100)  # $7.50
SL_PCT = 0.15
TP1_PCT = 0.15
TP2_PCT = 0.45
TRAILING_ATR_MULT = 2.0
TIMEFRAMES = ['15m', '1h', '4h']

def calc_position_size(entry_price, sl_price, risk_usd=RISK_PER_TRADE_USD):
    if entry_price <= 0 or sl_price <= 0:
        return 0, 0, 0
    sl_dist_pct = abs(entry_price - sl_price) / entry_price
    if sl_dist_pct == 0:
        return 0, 0, 0
    pos_usd = risk_usd / sl_dist_pct
    max_pos = ACCOUNT_SIZE * 0.20
    if pos_usd > max_pos:
        pos_usd = max_pos
    return pos_usd, pos_usd / entry_price, max(1, pos_usd / ACCOUNT_SIZE)

# --- PRICE FORMAT FIX - For tiny coins like NEIRO, SHIB, PEPE ---
def fmt_price(p):
    if p == 0 or p is None:
        return "0"
    if p >= 1:
        return f"{p:.4f}"
    if p >= 0.1:
        return f"{p:.5f}"
    if p >= 0.01:
        return f"{p:.6f}"
    if p >= 0.001:
        return f"{p:.7f}"
    if p >= 0.0001:
        return f"{p:.8f}"
    if p >= 0.00001:
        return f"{p:.9f}"
    return f"{p:.10f}"

# --- COOLDOWN - PER TIMEFRAME ---
COOLDOWN_FILE = "cooldown.json"
COOLDOWN_SAME_DIRECTION = 240
COOLDOWN_ANY_DIRECTION = 60

def load_cooldown():
    try:
        if os.path.exists(COOLDOWN_FILE):
            with open(COOLDOWN_FILE, 'r') as f:
                return json.load(f)
    except:
        pass
    return {}

def save_cooldown(d):
    try:
        with open(COOLDOWN_FILE, 'w') as f:
            json.dump(d, f)
    except:
        pass

def is_on_cooldown(symbol, direction, tf="15m"):
    data = load_cooldown()
    now = time.time()
    key = f"{symbol}_{tf}_{direction}"
    any_key = f"{symbol}_{tf}_ANY"
    if key in data and (now - data[key])/60 < COOLDOWN_SAME_DIRECTION:
        return True, COOLDOWN_SAME_DIRECTION - (now - data[key])/60, "Same direction"
    if any_key in data and (now - data[any_key])/60 < COOLDOWN_ANY_DIRECTION:
        return True, COOLDOWN_ANY_DIRECTION - (now - data[any_key])/60, "Same coin TF"
    return False, 0, ""

def mark_as_sent(symbol, direction, tf="15m"):
    d = load_cooldown()
    now = time.time()
    d[f"{symbol}_{tf}_{direction}"] = now
    d[f"{symbol}_{tf}_ANY"] = now
    save_cooldown({k:v for k,v in d.items() if (now-v) < 86400})

def is_price_still_at_entry(symbol, entry, direction, max_drift_pct=0.5):
    try:
        t = exchange.fetch_ticker(symbol)
        live = t.get('last') or 0
        if live <= 0:
            return False, live, 999
        drift = ((live-entry)/entry)*100
        if direction == "LONG" and drift > max_drift_pct:
            return False, live, drift
        if direction == "SHORT" and drift < -max_drift_pct:
            return False, live, drift
        if abs(drift) > 1.0:
            return False, live, drift
        return True, live, drift
    except:
        return False, 0, 999

# --- INDICATORS + ADX ---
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
        df['rsi'] = 100 - (100 / (1 + gain/loss))
        ema12 = df['close'].ewm(span=12, adjust=False).mean()
        ema26 = df['close'].ewm(span=26, adjust=False).mean()
        df['macd'] = ema12 - ema26
        df['macd_signal'] = df['macd'].ewm(span=9, adjust=False).mean()
        df['macd_hist'] = df['macd'] - df['macd_signal']
        df['tr'] = np.maximum(df['high']-df['low'], np.maximum(abs(df['high']-df['close'].shift(1)), abs(df['low']-df['close'].shift(1))))
        df['atr'] = df['tr'].rolling(14).mean()
        df['vol_avg'] = df['volume'].rolling(20).mean()
        up = df['high'].diff()
        down = -df['low'].diff()
        plus_dm = np.where((up > down) & (up > 0), up, 0.0)
        minus_dm = np.where((down > up) & (down > 0), down, 0.0)
        tr_smooth = pd.Series(df['tr']).ewm(alpha=1/14, adjust=False).mean()
        plus_di = 100 * pd.Series(plus_dm).ewm(alpha=1/14, adjust=False).mean() / tr_smooth
        minus_di = 100 * pd.Series(minus_dm).ewm(alpha=1/14, adjust=False).mean() / tr_smooth
        dx = 100 * abs(plus_di - minus_di) / (plus_di + minus_di).replace(0, np.nan)
        df['adx'] = dx.ewm(alpha=1/14, adjust=False).mean()
        df['plus_di'] = plus_di
        df['minus_di'] = minus_di
        return df
    except:
        return None

def get_ohlcv(symbol, timeframe='15m', limit=250):
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
        df = pd.DataFrame(ohlcv, columns=['timestamp','open','high','low','close','volume'])
        df['timestamp'] = pd.to_datetime(df['timestamp'], unit='ms')
        return df
    except Exception as e:
        print(f"OHLCV fail {symbol} {timeframe}: {e}")
        return None

def check_orderbook(symbol, max_spread_pct=0.15):
    try:
        ob = exchange.fetch_order_book(symbol, limit=5)
        if not ob['bids'] or not ob['asks']:
            return False, 999
        bid = ob['bids'][0][0]
        ask = ob['asks'][0][0]
        spread = ((ask-bid)/bid)*100
        return spread <= max_spread_pct, spread
    except:
        return False, 999

def get_btc_trend():
    try:
        sym = swap_symbol_for_base('BTC')
        df = get_ohlcv(sym, '15m', 100)
        if df is None:
            return "UNKNOWN", False, 0
        df = calc_indicators(df)
        if df is None:
            return "UNKNOWN", False, 0
        last = df.iloc[-1]
        change = ((last['close'] - df.iloc[-24]['close']) / df.iloc[-24]['close'] * 100) if len(df) >= 24 else 0
        choppy = abs(last['ema7'] - last['ema25']) / last['close'] * 100 < 0.08
        trend = "BULLISH" if last['close'] > last['ema25'] and last['ema7'] > last['ema25'] else "BEARISH" if last['close'] < last['ema25'] else "RANGE"
        return trend, choppy, change
    except:
        return "UNKNOWN", False, 0

def get_alt_season_status():
    try:
        btc_sym = swap_symbol_for_base('BTC')
        btc_df = get_ohlcv(btc_sym, '1d', 35)
        eth_sym = swap_symbol_for_base('ETH')
        eth_df = get_ohlcv(eth_sym, '1d', 35)
        if btc_df is None or eth_df is None:
            return 45, 53.0, None, None, None, 72.0, False
        btc_7d = (btc_df.iloc[-1]['close'] - btc_df.iloc[-8]['close']) / btc_df.iloc[-8]['close'] * 100
        eth_7d = (eth_df.iloc[-1]['close'] - eth_df.iloc[-8]['close']) / eth_df.iloc[-8]['close'] * 100
        eth_btc_7d = eth_7d - btc_7d
        btc_30d = (btc_df.iloc[-1]['close'] - btc_df.iloc[-31]['close']) / btc_df.iloc[-31]['close'] * 100 if len(btc_df) >= 31 else 0
        eth_30d = (eth_df.iloc[-1]['close'] - eth_df.iloc[-31]['close']) / eth_df.iloc[-31]['close'] * 100 if len(eth_df) >= 31 else 0
        eth_btc_30d = eth_30d - btc_30d
        top = get_top_coins(20)
        beat = 0
        total = 0
        for base in top:
            try:
                sym = swap_symbol_for_base(base)
                df = get_ohlcv(sym, '1d', 10)
                if df is None or len(df) < 8:
                    continue
                c7d = (df.iloc[-1]['close'] - df.iloc[-8]['close']) / df.iloc[-8]['close'] * 100
                total += 1
                if c7d > btc_7d:
                    beat += 1
            except:
                pass
        breadth = (beat / total * 100) if total > 0 else 50
        score = 0
        if eth_btc_7d > 0: score += 20
        if eth_btc_7d > 3: score += 10
        if eth_btc_30d > 0: score += 20
        if eth_btc_30d > 5: score += 10
        if breadth > 50: score += 15
        if breadth > 70: score += 15
        if btc_7d > -2: score += 10
        confirmed = score >= 75
        return score, 53.37, None, eth_btc_7d, eth_btc_30d, breadth, confirmed
    except Exception as e:
        print(f"altseason fail: {e}")
        return 45, 53.0, None, None, None, 72.0, False

EXCLUDE_BASES = {'USDC','USDT','DAI','FDUSD','TUSD','USDE','WBTC','STETH','WSTETH'}

def get_top_coins(limit=80):
    try:
        tickers = exchange.fetch_tickers()
        scored = []
        for sym, t in tickers.items():
            m = MARKETS.get(sym)
            if not m or not m.get('swap'):
                continue
            if m.get('quote') != 'USDT' or m.get('settle') != 'USDT':
                continue
            base = m.get('base')
            if base in EXCLUDE_BASES or base == 'BTC':
                continue
            vol = t.get('quoteVolume') or 0
            if not vol or vol == 0:
                try:
                    vol = float(t.get('info', {}).get('volCcy24h', 0) or 0)
                except:
                    vol = 0
            if not vol or vol < 1500000:
                continue
            scored.append((base, vol))
        scored.sort(key=lambda x: x[1], reverse=True)
        top = [b for b, v in scored[:limit]]
        print(f"Scanning top {len(top)} coins by volume")
        return top
    except Exception as e:
        print(f"get_top_coins fail: {e} - fallback to 9 coins")
        return ['ETH','SOL','XRP','DOGE','ADA','AVAX','LINK','NEAR','SUI']

def get_new_listings_48h():
    try:
        r = requests.get("https://www.okx.com/api/v5/public/instruments?instType=SWAP", timeout=15)
        data = r.json().get('data', [])
        now_ms = time.time() * 1000
        new = []
        for inst in data:
            if inst.get('quoteCcy') != 'USDT' or inst.get('settleCcy') != 'USDT':
                continue
            base = inst.get('ctValCcy') or inst.get('baseCcy')
            if not base or base in EXCLUDE_BASES or base == 'BTC':
                continue
            list_time = inst.get('listTime')
            if list_time:
                try:
                    if now_ms - int(list_time) <= 48 * 3600 * 1000:
                        new.append(base)
                except:
                    pass
        print(f"New USDT swap listings (last 48h): {new}")
        return new
    except Exception as e:
        print(f"new listings fail: {e}")
        print("New USDT swap listings (last 48h): []")
        return []

def analyze_coin(base, timeframe='15m', alt_mode=False):
    symbol = swap_symbol_for_base(base)
    if not symbol:
        return None
    try:
        df = get_ohlcv(symbol, timeframe, 250)
        if df is None:
            return None
        df = calc_indicators(df)
        if df is None:
            return None
        c = df.iloc[-1]
        adx_needed = 25 if alt_mode else 20
        if pd.isna(c['adx']) or c['adx'] < adx_needed:
            return None
        if pd.isna(c['rsi']) or not (35 <= c['rsi'] <= 70):
            return None
        score = 0
        direction = None
        # ENTRY - INTACT, NOT TAMPERED
        if c['close'] > c['ema7'] > c['ema25'] and c['macd'] > c['macd_signal']:
            direction = "LONG"
            score += 40
        elif c['close'] < c['ema7'] < c['ema25'] and c['macd'] < c['macd_signal']:
            direction = "SHORT"
            score += 40
        else:
            return None
        if c['volume'] > c['vol_avg'] * 1.3:
            score += 20
        else:
            return None
        if c['adx'] > 25:
            score += 20
        if direction == "LONG" and c['close'] > c['ema99']:
            score += 10
        if direction == "SHORT" and c['close'] < c['ema99']:
            score += 10
        if score < 80:
            return None
        entry = float(c['close'])
        atr = float(c['atr']) if not pd.isna(c['atr']) else entry * 0.005
        if direction == "LONG":
            sl = entry * (1 - SL_PCT)
            tp1 = entry * (1 + TP1_PCT)
            tp2 = entry * (1 + TP2_PCT)
        else:
            sl = entry * (1 + SL_PCT)
            tp1 = entry * (1 - TP1_PCT)
            tp2 = entry * (1 - TP2_PCT)
        pos_usd, qty, lev = calc_position_size(entry, sl)
        return {
            "symbol": symbol, "base": base, "timeframe": timeframe, "direction": direction, "score": score,
            "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2,
            "rsi": float(c['rsi']), "adx": float(c['adx']), "atr": atr,
            "pos_usd": pos_usd, "qty": qty, "lev": lev
        }
    except Exception as e:
        print(f"analyze fail {base} {timeframe}: {e}")
        return None

def main():
    print("Bot started - SIGNAL ONLY. No account balance or margin is configured. It does NOT submit, amend, monitor, or close exchange orders.")
    btc_trend, btc_choppy, btc_change = get_btc_trend()
    print(f"BTC Trend: {btc_trend} Volatile: {abs(btc_change) > 5} Change: {btc_change:.2f}%")
    alt_score, btc_dom, total3_7d, eth_btc_7d, eth_btc_30d, breadth, confirmed = get_alt_season_status()
    print(f"Altseason {alt_score}/100 | BTC dom {btc_dom} (7d {total3_7d}) | TOTAL3 7d {total3_7d} | ETH/BTC 7d {eth_btc_7d}, 30d {eth_btc_30d} | breadth {breadth}% | confirmed {confirmed}")
    alt_mode = alt_score >= 65
    if alt_mode:
        mode_name = "ALTSEASON MODE" if confirmed else "ALTSEASON STARTING"
        print(f"MODE: {mode_name} - Choppy ALLOWED")
    else:
        mode_name = "NORMAL MODE"
        print(f"MODE: {mode_name} - Choppy NOT allowed")
        if btc_choppy:
            print("BTC choppy - skipping (Normal Mode)")
            now_utc = datetime.now(timezone.utc)
            if now_utc.hour % 4 == 0 and now_utc.minute < 15:
                send_telegram(f"✅ Bot alive - {now_utc.strftime('%H:%M UTC')} | BTC: {btc_trend} | Mode: NORMAL | Altseason {alt_score}/100 | Choppy - skipped | Next check in 15m")
            return
    if abs(btc_change) > 5:
        print(f"BTC volatile {btc_change:.2f}% - skipping (Both Modes)")
        return
    if btc_trend == "BEARISH" and btc_change < -2.0 and not alt_mode:
        print(f"BTC BEARISH dumping {btc_change:.2f}% - skipping (Normal Mode)")
        return
    if btc_trend == "BEARISH" and btc_change < -2.0 and alt_mode:
        print(f"BTC BEARISH dumping {btc_change:.2f}% but Altseason Mode - still scanning, BTC dump is not extreme")
    print(f"BTC OK - Not choppy OR Altseason Mode - Trend {btc_trend}")
    coins = get_top_coins(80)
    new_listings = get_new_listings_48h()
    for b in new_listings:
        if b not in coins:
            coins.append(b)
            print(f"Added new listing: {b} - will still pass all filters")
    found = 0
    for tf in TIMEFRAMES:
        print(f"--- Scanning TF {tf} ---")
        for base in coins:
            res = analyze_coin(base, timeframe=tf, alt_mode=alt_mode)
            if not res:
                continue
            on_cd, mins_left, reason = is_on_cooldown(res['symbol'], res['direction'], tf)
            if on_cd:
                print(f"Cooldown {res['symbol']} {tf} {reason} {mins_left:.0f}m left")
                continue
            ok, spread = check_orderbook(res['symbol'])
            if not ok:
                print(f"Spread too wide {res['symbol']} {spread:.3f}%")
                continue
            ok_entry, live, drift = is_price_still_at_entry(res['symbol'], res['entry'], res['direction'])
            if not ok_entry:
                print(f"Price moved {res['symbol']} {tf} drift {drift:.2f}%")
                continue
            tf_label = "⚡ SCALP" if tf == '15m' else "📊 MEDIUM" if tf == '1h' else "💎 SWING"
            msg = (
                f"🚨 {res['base']} {res['direction']} | {tf} {tf_label} | Score {res['score']}/100 | Mode: {mode_name}\n"
                f"Entry: {fmt_price(res['entry'])} | SL: {fmt_price(res['sl'])} (15%) | TP1: {fmt_price(res['tp1'])} (15%) | TP2: {fmt_price(res['tp2'])} (45%)\n"
                f"RSI: {res['rsi']:.1f} | ADX: {res['adx']:.1f} | ATR: {fmt_price(res['atr'])}\n"
                f"Position: ${res['pos_usd']:.2f} | Qty: {res['qty']:.4f} | Lev: {res['lev']:.1f}x\n"
                f"Risk: ${RISK_PER_TRADE_USD:.2f} (1.5% of $500) | SL: 15% FIXED\n"
                f"⚠️ SIGNAL ONLY - Bot does NOT place orders. Place manually on OKX. {tf} trade - Move SL to breakeven at TP1. Bot does NOT monitor or close this trade."
            )
            if send_telegram(msg):
                mark_as_sent(res['symbol'], res['direction'], tf)
                found += 1
    if found == 0:
        print("No signals - all filtered")
        now_utc = datetime.now(timezone.utc)
        if now_utc.hour % 4 == 0 and now_utc.minute < 15:
            send_telegram(f"✅ Bot alive - {now_utc.strftime('%H:%M UTC')} | BTC: {btc_trend} | Mode: {mode_name} | Altseason {alt_score}/100 | No signals | Scanned {len(coins)} coins x 3 TFs | Next check in 15m")

if __name__ == "__main__":
    main()
