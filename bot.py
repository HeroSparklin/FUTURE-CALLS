import ccxt
import pandas as pd
import numpy as np
import requests
import os
import time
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
        if r.status_code == 200:
            print("Telegram sent")
        else:
            print(f"Telegram failed: {r.text}")
    except Exception as e:
        print(f"Telegram error: {e}")

# --- EXCHANGE - OKX LOCKED - FUTURES ONLY ---
exchange = ccxt.okx({'enableRateLimit': True, 'options': {'defaultType': 'swap'}})

# === PRIORITY COINS - FUTURES - ALWAYS SCANNED ===
PRIORITY_COINS = [
    'ZETA/USDT', 'STRK/USDT', 'ALGO/USDT', 'ENA/USDT', 'NEAR/USDT',
    'HYPE/USDT', 'TRX/USDT', 'SUI/USDT', 'APT/USDT',
    'OP/USDT', 'ARB/USDT', 'SEI/USDT', 'INJ/USDT', 'TAO/USDT',
    'WIF/USDT', 'BONK/USDT', 'FLOKI/USDT', 'PEPE/USDT', 'XLM/USDT',
    'HBAR/USDT', 'AVAX/USDT', 'LINK/USDT', 'DOT/USDT', 'ATOM/USDT',
    'FIL/USDT', 'RENDER/USDT', 'STX/USDT', 'LDO/USDT', 'ONDO/USDT',
    'ETH/USDT', 'SOL/USDT', 'XRP/USDT', 'DOGE/USDT', 'BNB/USDT',
    'ADA/USDT', 'LTC/USDT', 'BCH/USDT', 'UNI/USDT', 'SHIB/USDT',
    'PENGU/USDT', 'VIRTUAL/USDT', 'KAITO/USDT', 'XPL/USDT',
    'ASTER/USDT', 'PONS/USDT', 'KAT/USDT', 'STRN/USDT', 'FET/USDT',
    'IOTA/USDT', 'WET/USDT', 'CP/USDT', 'ALLO/USDT', 'AERO/USDT',
    'MOVE/USDT', 'ME/USDT', 'GOAT/USDT', 'PNUT/USDT', 'ACT/USDT'
]
# === END PRIORITY COINS ===

# === NEW: NEW LISTING DETECTION - OKX ONLY ===
def get_new_listings(hours=48):
    try:
        url = "https://www.okx.com/api/v5/public/instruments?instType=SPOT"
        r = requests.get(url, timeout=15)
        data = r.json().get('data', [])
        now_ms = int(time.time() * 1000)
        cutoff_ms = now_ms - (hours * 3600 * 1000)
        new_coins = set()
        for inst in data:
            try:
                list_time = int(inst.get('listTime') or 0)
                if list_time >= cutoff_ms:
                    base = inst.get('baseCcy', '')
                    quote = inst.get('quoteCcy', '')
                    if quote == 'USDT' and base:
                        symbol = f"{base}/USDT"
                        new_coins.add(symbol)
            except:
                continue
        print(f"New Listings (last {hours}h): {sorted(new_coins)}")
        return new_coins
    except Exception as e:
        print(f"New Listing fetch error: {e}")
        return set()
# === END NEW LISTING ===

# === NEW: ALT SEASON CHECK ===
def get_alt_season_status(btc_change, btc_trend):
    """
    Returns (is_alt_season, dominance, eth_vs_btc)
    Alt season = BTC calm + dominance falling / low + ETH outperforming BTC
    """
    try:
        # 1. BTC Dominance from CoinGecko
        dom = None
        try:
            r = requests.get("https://api.coingecko.com/api/v3/global", timeout=10)
            dom = r.json().get('data', {}).get('market_cap_percentage', {}).get('btc')
        except:
            dom = None

        # 2. ETH vs BTC - if ETH is outperforming BTC, money is moving to alts
        eth_vs_btc = 0
        try:
            eth_t = exchange.fetch_ticker('ETH/USDT')
            btc_t = exchange.fetch_ticker('BTC/USDT')
            eth_chg = eth_t.get('percentage') or 0
            btc_chg = btc_t.get('percentage') or 0
            eth_vs_btc = eth_chg - btc_chg
        except:
            eth_vs_btc = 0

        print(f"Alt Season Check: BTC Dom {dom} | ETH vs BTC {eth_vs_btc:.2f}% | BTC Trend {btc_trend} Change {btc_change:.2f}%")

        # BTC must be calm - not pumping/dumping hard
        btc_calm = abs(btc_change) < 2.0 and btc_trend in ["NORMAL", "BULLISH", "BEARISH"]

        # Alt season conditions
        # Dominance < 58% = alts gaining share, OR ETH beating BTC by >2%
        is_alt_season = False
        if btc_calm:
            if (dom is not None and dom < 58.0) or eth_vs_btc > 2.0:
                is_alt_season = True

        print(f"Alt Season: {is_alt_season}")
        return is_alt_season, dom, eth_vs_btc
    except Exception as e:
        print(f"Alt Season check error: {e}")
        return False, None, 0
# === END ALT SEASON CHECK ===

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
        gain = (delta.where(delta > 0, 0)).rolling(14).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
        rs = gain / loss
        df['rsi'] = 100 - (100 / (1 + rs))
        ema12 = df['close'].ewm(span=12, adjust=False).mean()
        ema26 = df['close'].ewm(span=26, adjust=False).mean()
        df['macd'] = ema12 - ema26
        df['macd_signal'] = df['macd'].ewm(span=9, adjust=False).mean()
        df['macd_hist'] = df['macd'] - df['macd_signal']
        df['tr'] = np.maximum(df['high']-df['low'], np.maximum(abs(df['high']-df['close'].shift(1)), abs(df['low']-df['close'].shift(1))))
        df['atr'] = df['tr'].rolling(14).mean()
        df['vol_avg'] = df['volume'].rolling(20).mean()
        return df
    except:
        return None

# === FIXED: ORDER BOOK DEPTH CHECK ===
def check_orderbook(symbol, price):
    try:
        ob = exchange.fetch_order_book(symbol, limit=20)
        bid_depth = sum([b[0] * b[1] for b in ob['bids'] if b[0] >= price * 0.99])
        ask_depth = sum([a[0] * a[1] for a in ob['asks'] if a[0] <= price * 1.01])
        total = bid_depth + ask_depth
        print(f"{symbol} OB Bid ${bid_depth:,.0f} Ask ${ask_depth:,.0f} Total ${total:,.0f}")
        if bid_depth < 50000 or ask_depth < 50000:
            print(f"{symbol} REJECT orderbook thin - Bid ${bid_depth:,.0f} Ask ${ask_depth:,.0f}")
            return False
        if total < 100000:
            print(f"{symbol} REJECT orderbook total ${total:,.0f} < $100k")
            return False
        return True
    except Exception as e:
        print(f"{symbol} OB error: {e} - FAIL SAFE REJECT")
        return False

def get_btc_trend():
    try:
        df_1h_raw = get_ohlcv('BTC/USDT', '1h', 250)
        if df_1h_raw is None or len(df_1h_raw) < 50:
            return "NORMAL", False, 0
        df_1h = calc_indicators(df_1h_raw)
        if df_1h is None or len(df_1h) < 50:
            return "NORMAL", False, 0
        last = df_1h.iloc[-1]
        df_4h_raw = get_ohlcv('BTC/USDT', '4h', 250)
        if df_4h_raw is None:
            return "BULLISH" if last['ema7'] > last['ema25'] else "NORMAL", False, 0
        df_4h = calc_indicators(df_4h_raw)
        if df_4h is None:
            return "NORMAL", False, 0
        last_4h = df_4h.iloc[-1]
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
        return "NORMAL", False, 0

def analyze_coin(symbol, btc_trend, btc_volatile, btc_change=0, is_alt_season=False):
    try:
        ticker = exchange.fetch_ticker(symbol)
        spread = ((ticker['ask'] - ticker['bid']) / ticker['bid']) * 100 if ticker['bid'] else 999
        if spread > 0.15:
            print(f"{symbol} REJECT spread {spread:.3f}%")
            return None
        qv = ticker.get('quoteVolume') or 0
        bv = ticker.get('baseVolume') or 0
        price_t = ticker.get('last') or ticker.get('close') or 0
        vol_usd = qv if qv else (bv * price_t if bv and price_t else 0)
        if vol_usd < 1000000:
            print(f"{symbol} REJECT vol ${vol_usd:,.0f} < $1M")
            return None
        change_24h = ticker['percentage'] if ticker['percentage'] else 0
        if abs(change_24h) < 3:
            return None
        df_5m = calc_indicators(get_ohlcv(symbol, '5m', 250))
        df_15m = calc_indicators(get_ohlcv(symbol, '15m', 250))
        df_1h = calc_indicators(get_ohlcv(symbol, '1h', 250))
        if df_5m is None or df_15m is None or df_1h is None:
            return None
        c1h = df_1h.iloc[-1]
        momentum = ((c1h['close'] - df_1h.iloc[-2]['close']) / df_1h.iloc[-2]['close']) * 100
        if abs(momentum) < 0.5:
            return None
        is_crash_short = change_24h <= -12 or momentum <= -3.0
        is_crash_long = change_24h >= 12 or momentum >= 3.0
        is_crash = is_crash_short or is_crash_long
        if is_crash:
            print(f"{symbol} CRASH MODE ON: 24h {change_24h:.1f}% Mom {momentum:.2f}%")
        ema_dist = abs((c1h['close'] - c1h['ema7']) / c1h['ema7']) * 100
        if not is_crash and ema_dist > 3.5:
            print(f"{symbol} REJECT ema_dist {ema_dist:.2f}%")
            return None
        long_stack = c1h['ema7'] > c1h['ema25'] > c1h['ema99']
        short_stack = c1h['ema7'] < c1h['ema25'] < c1h['ema99']
        direction = None
        if long_stack and c1h['close'] > c1h['sma200']:
            direction = "LONG"
        elif short_stack and c1h['close'] < c1h['sma200']:
            direction = "SHORT"
        else:
            if is_crash:
                if long_stack: direction = "LONG"
                elif short_stack: direction = "SHORT"
                else: return None
            else:
                return None
        if is_crash_short: direction = "SHORT"
        if is_crash_long: direction = "LONG"
        def tf_dir(df):
            last = df.iloc[-1]
            return "LONG" if last['ema7'] > last['ema25'] else "SHORT" if last['ema7'] < last['ema25'] else None
        if is_crash:
            if tf_dir(df_15m) != direction or tf_dir(df_1h) != direction:
                print(f"{symbol} REJECT crash TF 15m/1h mismatch")
                return None
        else:
            if tf_dir(df_5m) != direction or tf_dir(df_15m) != direction or tf_dir(df_1h) != direction:
                return None
        rsi = c1h['rsi']
        if not is_crash:
            if direction == "LONG" and not (50 <= rsi <= 78): return None
            if direction == "SHORT" and not (18 <= rsi <= 48): return None
            if direction == "LONG" and not (c1h['macd'] > c1h['macd_signal'] and c1h['macd_hist'] > 0): return None
            if direction == "SHORT" and not (c1h['macd'] < c1h['macd_signal'] and c1h['macd_hist'] < 0): return None
        else:
            if direction == "LONG" and not (c1h['macd_hist'] > 0): return None
            if direction == "SHORT" and not (c1h['macd_hist'] < 0): return None
        vol_ratio = c1h['volume'] / c1h['vol_avg'] if c1h['vol_avg'] else 0
        if vol_ratio < 1.15: return None
        if is_crash and vol_ratio < 1.8:
            print(f"{symbol} REJECT crash no volume Vol {vol_ratio:.2f}x < 1.8x")
            return None
        # === NEW: ALT SEASON SMART BTC FILTER - REPLACES OLD DECOUPLED RULE ===
        divergence = change_24h - btc_change
        is_decoupled = abs(divergence) > 5.0
        if is_decoupled:
            # BTC pumping hard -> NO SHORTs, BTC dumping hard -> NO LONGs
            if btc_change > 3.0 and direction == "SHORT":
                print(f"{symbol} REJECT Alt Season Filter: BTC pumping +{btc_change:.1f}% - No SHORTs against BTC pump")
                return None
            if btc_change < -3.0 and direction == "LONG":
                print(f"{symbol} REJECT Alt Season Filter: BTC dumping {btc_change:.1f}% - No LONGs against BTC dump")
                return None
            # Decoupled but BTC calm + Alt Season = ALLOW (real alt season)
            if is_alt_season:
                print(f"{symbol} ALT SEASON: Decoupled Div {divergence:.1f}% - Alt Season ON - Allowing {direction}")
                pass
            elif btc_trend == "NORMAL" and abs(btc_change) < 2.0:
                print(f"{symbol} Decoupled but BTC calm - Allowing {direction}")
                pass
            else:
                # Decoupled but BTC trending strongly and not alt season -> BLOCK
                print(f"{symbol} REJECT Decoupled but BTC {btc_trend} {btc_change:.1f}% - Not Alt Season")
                return None
        else:
            # Normal coupled trade - must follow BTC trend
            if not is_crash:
                if btc_trend == "BEARISH_SLOW_DROP" and direction == "LONG": return None
                if btc_volatile:
                    if btc_trend == "BULLISH" and direction == "SHORT": return None
                    if btc_trend == "BEARISH" and direction == "LONG": return None
        # === END ALT SEASON FILTER ===
        if not check_orderbook(symbol, c1h['close']):
            return None
        if is_crash:
            score = 95
        else:
            score = 70
            if vol_ratio > 1.8: score += 10
            elif vol_ratio > 1.5: score += 5
            if abs(momentum) > 1.5: score += 10
            elif abs(momentum) > 1.0: score += 5
            if direction == "LONG" and 60 <= rsi <= 70: score += 5
            if direction == "SHORT" and 25 <= rsi <= 40: score += 5
            if score > 100: score = 100
            if score < 85: return None
        if is_crash:
            lev, certainty = 5, "CRASH MODE"
        elif score >= 96:
            lev, certainty = 10, "HIGH"
        elif score >= 93:
            lev, certainty = 5, "MEDIUM"
        else:
            lev, certainty = 3, "LOW"
        atr, price = c1h['atr'], c1h['close']
        sl, tp = (price - atr*1.5, price + atr*3) if direction == "LONG" else (price + atr*1.5, price - atr*3)
        return {'symbol':symbol,'direction':direction,'price':price,'sl':sl,'tp':tp,'score':score,'lev':lev,'certainty':certainty,'rsi':rsi,'vol_ratio':vol_ratio,'momentum':momentum,'is_crash':is_crash}
    except Exception as e:
        print(f"Analyze error {symbol}: {e}")
        return None

def main():
    print("Bot started...")
    btc_trend, btc_volatile, btc_change = get_btc_trend()
    print(f"BTC Trend: {btc_trend} Volatile: {btc_volatile} Change: {btc_change:.2f}%")
    # === ALT SEASON CHECK ONCE PER RUN ===
    is_alt_season, btc_dom, eth_vs_btc = get_alt_season_status(btc_change, btc_trend)
    try:
        tickers = exchange.fetch_tickers()
        pairs = []
        for s, t in tickers.items():
            if not s.endswith('/USDT') or ':USDT' in s: continue
            qv = t.get('quoteVolume') or 0
            bv = t.get('baseVolume') or 0
            last = t.get('last') or t.get('close') or 0
            vol = qv if qv else (bv * last if bv and last else t.get('volume') or 0)
            if vol: pairs.append((s, vol))
        pairs.sort(key=lambda x: x[1], reverse=True)
        top_coins = [s for s, v in pairs[:80]]
    except Exception as e:
        print(f"Ticker error: {e}")
        top_coins = ['BTC/USDT','ETH/USDT','SOL/USDT','XRP/USDT','DOGE/USDT']
    # === ADD PRIORITY COINS - ALWAYS SCANNED ===
    for sym in PRIORITY_COINS:
        if sym not in top_coins:
            top_coins.append(sym)
    # === END ADD PRIORITY ===
    new_listings = get_new_listings(hours=48)
    for sym in new_listings:
        if sym not in top_coins:
            top_coins.append(sym)
    signals = []
    for sym in top_coins:
        if sym == 'BTC/USDT': continue
        res = analyze_coin(sym, btc_trend, btc_volatile, btc_change, is_alt_season)
        if res: signals.append(res)
        time.sleep(0.2)
    signals.sort(key=lambda x: x['score'], reverse=True)
    signals = signals[:3]
    utc_hour = datetime.now(timezone.utc).hour
    if signals:
        for s in signals:
            crash_tag = " 🔥 CRASH" if s.get('is_crash') else ""
            new_tag = " 🆕 NEW LISTING" if s['symbol'] in new_listings else ""
            alt_tag = " 🌊 ALT SEASON" if is_alt_season else ""
            msg = f"""🚀 SIGNAL {s['direction']} {s['symbol']}{crash_tag}{new_tag}{alt_tag}

💰 Entry: {s['price']:.6f}
🛑 SL: {s['sl']:.6f}
🎯 TP: {s['tp']:.6f}

⚡ Leverage: {s['lev']}x ({s['certainty']} - Score {s['score']})
📊 RSI: {s['rsi']:.1f} | Vol: {s['vol_ratio']:.2f}x | Mom: {s['momentum']:.2f}%
🧠 BTC: {btc_trend} | Alt Season: {'ON' if is_alt_season else 'OFF'}
⏰ {datetime.now(timezone.utc).strftime('%H:%M UTC')}"""
            send_telegram(msg)
    else:
        print("No signals - all filtered")
        if utc_hour % 4 == 0 or True:
            msg = f"""✅ BOT ALIVE

🧠 BTC Trend: {btc_trend} ({btc_change:.2f}%) | Alt Season: {'ON 🌊' if is_alt_season else 'OFF'}
🔍 Scanned 80 coins - No signals, all filtered
⏰ {datetime.now(timezone.utc).strftime('%H:%M UTC')}
Bot is running normally."""
            send_telegram(msg)

if __name__ == "__main__":
    main()
