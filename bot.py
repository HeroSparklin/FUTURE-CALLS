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

# --- EXCHANGE - BYBIT - AUTO TRADE - 7x AUTOMATIC ---
BYBIT_TESTNET = os.getenv("BYBIT_TESTNET", "true").lower() == "true"
exchange = ccxt.bybit({
    'apiKey': os.getenv("BYBIT_API_KEY"),
    'secret': os.getenv("BYBIT_SECRET"),
    'enableRateLimit': True,
    'options': {'defaultType': 'swap'},
})
if BYBIT_TESTNET:
    exchange.set_sandbox_mode(True)
    print("⚠️ BYBIT TESTNET MODE - No real money")
else:
    print("🔴 BYBIT LIVE MODE - REAL MONEY - 7x AUTOMATIC")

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

# --- ACCOUNT & RISK - AUTO $15 BALANCE - 7x - SL 10% FOR 7x SAFETY ---
LEVERAGE = 7  # AUTOMATIC 7x - DO NOT CHANGE MANUALLY IN APP
RISK_PER_TRADE_PCT = 5.0  # For $15: $0.75 risk = $7.50 position at 10% SL
SL_PCT = 0.10  # 10% - REQUIRED for 7x to avoid liquidation. 15% + 7x = liquidation
TP1_PCT = 0.10  # TP1 = 1:1 with SL
TP2_PCT = 0.30  # TP2 = 3:1
TRAILING_ATR_MULT = 2.0
TIMEFRAMES = ['15m', '1h', '4h']
MAX_OPEN_TRADES = 2

ACCOUNT_SIZE = 15.0
RISK_PER_TRADE_USD = 0.75

def get_account_balance():
    try:
        bal = exchange.fetch_balance()
        usdt = bal.get('USDT', {})
        free = usdt.get('free', 0) or 0
        total = usdt.get('total', 0) or 0
        amount = free if free > 0 else total
        print(f"💰 Real Bybit Balance: ${amount:.2f} USDT (Free: ${free:.2f})")
        return float(amount) if amount > 0 else 15.0
    except Exception as e:
        print(f"Balance fetch fail: {e} - using $15 fallback")
        return 15.0

# --- AUTOMATIC 7x LEVERAGE - FORCES 7x BEFORE EVERY TRADE ---
def ensure_leverage_7x(symbol):
    """Force 7x Isolated on Bybit before EVERY trade - Automatic, no manual step"""
    try:
        # 1. Isolated first
        try:
            exchange.set_margin_mode('isolated', symbol, params={'category': 'linear'})
            print(f"✅ {symbol} Margin -> Isolated")
        except Exception as e:
            print(f"Margin mode already Isolated: {e}")
        # 2. Force 7x - Bybit specific
        try:
            exchange.set_leverage(LEVERAGE, symbol, params={'category': 'linear', 'buyLeverage': str(LEVERAGE), 'sellLeverage': str(LEVERAGE)})
            print(f"✅ {symbol} Leverage -> {LEVERAGE}x FORCED AUTOMATIC")
        except Exception as e:
            exchange.set_leverage(LEVERAGE, symbol)
            print(f"✅ {symbol} Leverage -> {LEVERAGE}x (fallback)")
        return True
    except Exception as e:
        print(f"❌ Leverage 7x FAILED for {symbol}: {e} - WILL NOT TRADE WITHOUT 7x")
        return False

def calc_position_size(entry_price, sl_price, risk_usd=None):
    if risk_usd is None:
        risk_usd = RISK_PER_TRADE_USD
    if entry_price <= 0 or sl_price <= 0:
        return 0, 0, 0
    sl_dist_pct = abs(entry_price - sl_price) / entry_price
    if sl_dist_pct == 0:
        return 0, 0, 0
    pos_usd = risk_usd / sl_dist_pct
    # With 7x: Max MARGIN = 20% of balance = $3 margin = $21 position max
    max_pos = ACCOUNT_SIZE * 0.20 * LEVERAGE
    if pos_usd > max_pos:
        pos_usd = max_pos
    qty = pos_usd / entry_price
    margin_used = pos_usd / LEVERAGE
    return pos_usd, qty, margin_used

# --- PRICE FORMAT FIX ---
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

# --- COOLDOWN ---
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
                    vol = float(t.get('info', {}).get('turnover24h', 0) or 0)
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
        pos_usd, qty, margin_used = calc_position_size(entry, sl)
        return {
            "symbol": symbol, "base": base, "timeframe": timeframe, "direction": direction, "score": score,
            "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2,
            "rsi": float(c['rsi']), "adx": float(c['adx']), "atr": atr,
            "pos_usd": pos_usd, "qty": qty, "margin_used": margin_used
        }
    except Exception as e:
        print(f"analyze fail {base} {timeframe}: {e}")
        return None

def count_open_positions():
    try:
        positions = exchange.fetch_positions()
        open_pos = [p for p in positions if float(p.get('contracts', 0) or 0) != 0]
        return len(open_pos), open_pos
    except Exception as e:
        print(f"count positions fail: {e}"); return 0, []

def execute_trade_on_bybit(res):
    symbol = res['symbol']; direction = res['direction']
    side = 'buy' if direction == 'LONG' else 'sell'
    open_count, _ = count_open_positions()
    if open_count >= MAX_OPEN_TRADES:
        print(f"SKIP {symbol} - already {open_count} open trades (max {MAX_OPEN_TRADES})")
        send_telegram(f"⏸️ {res['base']} {direction} SKIPPED - already {open_count} open trades")
        return False
    try:
        positions = exchange.fetch_positions([symbol])
        for p in positions:
            if float(p.get('contracts', 0) or 0) != 0:
                print(f"SKIP {symbol} - already in position"); return False
    except: pass
    # --- AUTOMATIC 7x - MUST PASS OR NO TRADE ---
    if not ensure_leverage_7x(symbol):
        send_telegram(f"❌ {res['base']} {direction} BLOCKED - Could not set 7x. No order placed.")
        return False
    try:
        qty = res['qty']
        order = exchange.create_order(symbol, 'market', side, qty)
        print(f"✅ MARKET ORDER PLACED {symbol} {side} qty {qty} id {order.get('id')} at 7x")
        opposite = 'sell' if side == 'buy' else 'buy'
        half_qty = qty / 2
        try:
            sl_order = exchange.create_order(symbol, 'market', opposite, qty, params={'stopLossPrice': res['sl'], 'reduceOnly': True, 'triggerBy': 'LastPrice'})
            print(f"SL set: {sl_order.get('id')}")
        except Exception as e:
            print(f"SL order fail: {e}")
            send_telegram(f"⚠️ {res['base']} {direction} ENTRY DONE but SL FAILED: {e} - CLOSE MANUALLY!")
        try:
            tp1_order = exchange.create_order(symbol, 'limit', opposite, half_qty, res['tp1'], params={'takeProfitPrice': res['tp1'], 'reduceOnly': True, 'timeInForce': 'GTC'})
            print(f"TP1 set: {tp1_order.get('id')}")
        except Exception as e: print(f"TP1 fail: {e}")
        try:
            tp2_order = exchange.create_order(symbol, 'limit', opposite, half_qty, res['tp2'], params={'takeProfitPrice': res['tp2'], 'reduceOnly': True, 'timeInForce': 'GTC'})
            print(f"TP2 set: {tp2_order.get('id')}")
        except Exception as e: print(f"TP2 fail: {e}")
        msg = (
            f"🤖 AUTO TRADE PLACED ON BYBIT {'TESTNET' if BYBIT_TESTNET else 'LIVE'} - 7x AUTOMATIC\n"
            f"🚨 {res['base']} {direction} | {res['timeframe']} | Score {res['score']}/100\n"
            f"Entry: {fmt_price(res['entry'])} | SL: {fmt_price(res['sl'])} (10%) | TP1: {fmt_price(res['tp1'])} (10%) | TP2: {fmt_price(res['tp2'])} (30%)\n"
            f"Position: ${res['pos_usd']:.2f} | Qty: {res['qty']:.4f} | Margin Used: ${res['margin_used']:.2f} | Lev: 7x Isolated\n"
            f"Risk: ${RISK_PER_TRADE_USD:.2f} (5% of ${ACCOUNT_SIZE:.2f}) | Balance: ${ACCOUNT_SIZE:.2f} | Order ID: {order.get('id')}"
        )
        send_telegram(msg)
        return True
    except Exception as e:
        print(f"EXECUTE FAIL {symbol}: {e}")
        send_telegram(f"❌ AUTO TRADE FAILED {res['base']} {direction} - {e}")
        return False

def main():
    global ACCOUNT_SIZE, RISK_PER_TRADE_USD
    print(f"Bot started - BYBIT AUTO TRADE {'TESTNET' if BYBIT_TESTNET else 'LIVE'} - 7x AUTOMATIC - Max {MAX_OPEN_TRADES} open trades")
    if not os.getenv("BYBIT_API_KEY") or not os.getenv("BYBIT_SECRET"):
        print("❌ BYBIT_API_KEY / BYBIT_SECRET missing")
        send_telegram("❌ Bybit API keys missing - bot stopped.")
        return
    ACCOUNT_SIZE = get_account_balance()
    RISK_PER_TRADE_USD = ACCOUNT_SIZE * (RISK_PER_TRADE_PCT / 100)
    print(f"Balance ${ACCOUNT_SIZE:.2f} | Risk {RISK_PER_TRADE_PCT}% = ${RISK_PER_TRADE_USD:.2f} | Position ${RISK_PER_TRADE_USD / SL_PCT:.2f} | Margin ${RISK_PER_TRADE_USD / SL_PCT / LEVERAGE:.2f} | Leverage {LEVERAGE}x")
    btc_trend, btc_choppy, btc_change = get_btc_trend()
    print(f"BTC Trend: {btc_trend} Change: {btc_change:.2f}%")
    alt_score, btc_dom, total3_7d, eth_btc_7d, eth_btc_30d, breadth, confirmed = get_alt_season_status()
    print(f"Altseason {alt_score}/100 | ETH/BTC 7d {eth_btc_7d}, 30d {eth_btc_30d} | breadth {breadth}% | confirmed {confirmed}")
    alt_mode = alt_score >= 65
    if alt_mode:
        mode_name = "ALTSEASON MODE" if confirmed else "ALTSEASON STARTING"
        print(f"MODE: {mode_name} - Choppy ALLOWED")
    else:
        mode_name = "NORMAL MODE"
        print(f"MODE: {mode_name} - Choppy NOT allowed")
        if btc_choppy:
            print("BTC choppy - skipping (Normal Mode)")
            return
    if abs(btc_change) > 5:
        print(f"BTC volatile {btc_change:.2f}% - skipping")
        return
    if btc_trend == "BEARISH" and btc_change < -2.0 and not alt_mode:
        print(f"BTC BEARISH dumping {btc_change:.2f}% - skipping")
        return
    print(f"BTC OK - Trend {btc_trend}")
    coins = get_top_coins(80)
    found = 0
    for tf in TIMEFRAMES:
        print(f"--- Scanning TF {tf} ---")
        for base in coins:
            res = analyze_coin(base, timeframe=tf, alt_mode=alt_mode)
            if not res: continue
            on_cd, mins_left, reason = is_on_cooldown(res['symbol'], res['direction'], tf)
            if on_cd:
                print(f"Cooldown {res['symbol']} {tf} {reason} {mins_left:.0f}m left"); continue
            ok, spread = check_orderbook(res['symbol'])
            if not ok:
                print(f"Spread too wide {res['symbol']} {spread:.3f}%"); continue
            ok_entry, live, drift = is_price_still_at_entry(res['symbol'], res['entry'], res['direction'])
            if not ok_entry:
                print(f"Price moved {res['symbol']} {tf} drift {drift:.2f}%"); continue
            if execute_trade_on_bybit(res):
                mark_as_sent(res['symbol'], res['direction'], tf)
                found += 1
                if found >= MAX_OPEN_TRADES:
                    print("Max trades reached this run - stopping"); break
        if found >= MAX_OPEN_TRADES: break
    if found == 0:
        print("No signals - all filtered")
        now_utc = datetime.now(timezone.utc)
        if now_utc.hour % 4 == 0 and now_utc.minute < 15:
            send_telegram(f"✅ Bot alive - {now_utc.strftime('%H:%M UTC')} | BTC: {btc_trend} | Mode: {mode_name} | Altseason {alt_score}/100 | Balance ${ACCOUNT_SIZE:.2f} | Lev 7x Auto | No signals")

if __name__ == "__main__":
    main()
