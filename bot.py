import ccxt
import pandas as pd
import numpy as np
import requests
import os
import time
import json
from datetime import datetime, timezone

# --- TELEGRAM ---
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or os.getenv("TELEGRAM_CHANNEL_ID")

def send_telegram(msg):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print(f"Telegram not configured")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        r = requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": msg}, timeout=15)
        return r.status_code == 200 and r.json().get("ok") is True
    except Exception as e:
        print(f"Telegram error: {e}")
        return False

# --- BYBIT LIVE - BYTICK FIX CORRECTED ---
BYBIT_TESTNET = os.getenv("BYBIT_TESTNET", "false").lower() == "true"
exchange = ccxt.bybit({
    'apiKey': os.getenv("BYBIT_API_KEY"),
    'secret': os.getenv("BYBIT_SECRET"),
    'enableRateLimit': True,
    'options': {'defaultType': 'swap'},
})
try:
    exchange.urls['api']['public'] = 'https://api.bytick.com'
    exchange.urls['api']['private'] = 'https://api.bytick.com'
    for k in list(exchange.urls['api'].keys()):
        if isinstance(exchange.urls['api'][k], str):
            exchange.urls['api'][k] = 'https://api.bytick.com'
    print(f"✅ Using Bytick API: {exchange.urls['api']['public']}")
except Exception as e:
    print(f"Bytick URL set fail: {e}")

if BYBIT_TESTNET:
    exchange.set_sandbox_mode(True)
    print("⚠️ BYBIT TESTNET MODE")
else:
    print("🔴 BYBIT LIVE MODE - 7x AUTOMATIC - ATR TP/SL - via api.bytick.com")

try:
    MARKETS = exchange.load_markets()
    print(f"✅ load_markets OK - {len(MARKETS)} markets")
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

# --- RISK - NEW ATR TP/SL LOGIC ---
LEVERAGE = 7
RISK_PER_TRADE_PCT = 2.0
TIMEFRAMES = ['15m', '1h', '4h']
MAX_OPEN_TRADES = 5
MAX_MARGIN_PCT_PER_TRADE = 15.0

ACCOUNT_SIZE = 0.0
RISK_PER_TRADE_USD = 0.0

def get_account_balance():
    try:
        bal = exchange.fetch_balance()
        usdt = bal.get('USDT', {})
        free = float(usdt.get('free', 0) or 0)
        total = float(usdt.get('total', 0) or 0)
        amount = free if free > 0 else total
        print(f"💰 REAL Bybit Balance: Total ${total:.2f} | Free ${free:.2f} | Using ${amount:.2f}")
        return float(amount)
    except Exception as e:
        print(f"❌ Balance fetch FAIL: {e}")
        return 0.0

def calc_position_size(entry_price, sl_price, risk_usd=None):
    if risk_usd is None:
        risk_usd = RISK_PER_TRADE_USD
    if entry_price <= 0 or sl_price <= 0 or ACCOUNT_SIZE <= 0:
        return 0, 0, 0
    sl_dist_pct = abs(entry_price - sl_price) / entry_price
    if sl_dist_pct == 0:
        return 0, 0, 0
    pos_usd = risk_usd / sl_dist_pct
    max_margin = ACCOUNT_SIZE * (MAX_MARGIN_PCT_PER_TRADE / 100)
    max_pos = max_margin * LEVERAGE
    if pos_usd > max_pos:
        pos_usd = max_pos
    qty = pos_usd / entry_price
    margin_used = pos_usd / LEVERAGE
    print(f"📐 Auto Calc: Balance ${ACCOUNT_SIZE:.2f} | Risk ${risk_usd:.2f} | Pos ${pos_usd:.2f} | Margin ${margin_used:.2f} ({margin_used/ACCOUNT_SIZE*100:.2f}%) @ {LEVERAGE}x")
    return pos_usd, qty, margin_used

def fmt_price(p):
    if p == 0 or p is None: return "0"
    if p >= 1: return f"{p:.4f}"
    if p >= 0.1: return f"{p:.5f}"
    if p >= 0.01: return f"{p:.6f}"
    if p >= 0.001: return f"{p:.7f}"
    if p >= 0.0001: return f"{p:.8f}"
    if p >= 0.00001: return f"{p:.9f}"
    return f"{p:.10f}"

COOLDOWN_FILE = "cooldown.json"
COOLDOWN_SAME_DIRECTION = 240
COOLDOWN_ANY_DIRECTION = 60

def load_cooldown():
    try:
        if os.path.exists(COOLDOWN_FILE):
            with open(COOLDOWN_FILE, 'r') as f: return json.load(f)
    except: pass
    return {}
def save_cooldown(d):
    try:
        with open(COOLDOWN_FILE, 'w') as f: json.dump(d, f)
    except: pass
def is_on_cooldown(symbol, direction, tf="15m"):
    data = load_cooldown(); now = time.time()
    key = f"{symbol}_{tf}_{direction}"; any_key = f"{symbol}_{tf}_ANY"
    if key in data and (now - data[key])/60 < COOLDOWN_SAME_DIRECTION:
        return True, COOLDOWN_SAME_DIRECTION - (now - data[key])/60, "Same direction"
    if any_key in data and (now - data[any_key])/60 < COOLDOWN_ANY_DIRECTION:
        return True, COOLDOWN_ANY_DIRECTION - (now - data[any_key])/60, "Same coin TF"
    return False, 0, ""
def mark_as_sent(symbol, direction, tf="15m"):
    d = load_cooldown(); now = time.time()
    d[f"{symbol}_{tf}_{direction}"] = now; d[f"{symbol}_{tf}_ANY"] = now
    save_cooldown({k:v for k,v in d.items() if (now-v) < 86400})
def is_price_still_at_entry(symbol, entry, direction, max_drift_pct=0.5):
    try:
        t = exchange.fetch_ticker(symbol); live = t.get('last') or 0
        if live <= 0: return False, live, 999
        drift = ((live-entry)/entry)*100
        if direction == "LONG" and drift > max_drift_pct: return False, live, drift
        if direction == "SHORT" and drift < -max_drift_pct: return False, live, drift
        if abs(drift) > 1.0: return False, live, drift
        return True, live, drift
    except: return False, 0, 999

def calc_indicators(df):
    if df is None or len(df) < 50: return None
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
        up = df['high'].diff(); down = -df['low'].diff()
        plus_dm = np.where((up > down) & (up > 0), up, 0.0)
        minus_dm = np.where((down > up) & (down > 0), down, 0.0)
        tr_smooth = pd.Series(df['tr']).ewm(alpha=1/14, adjust=False).mean()
        plus_di = 100 * pd.Series(plus_dm).ewm(alpha=1/14, adjust=False).mean() / tr_smooth
        minus_di = 100 * pd.Series(minus_dm).ewm(alpha=1/14, adjust=False).mean() / tr_smooth
        dx = 100 * abs(plus_di - minus_di) / (plus_di + minus_di).replace(0, np.nan)
        df['adx'] = dx.ewm(alpha=1/14, adjust=False).mean()
        df['plus_di'] = plus_di; df['minus_di'] = minus_di
        return df
    except Exception as e:
        print(f"calc_indicators fail: {e}")
        return None

def get_ohlcv(symbol, timeframe='15m', limit=250, retries=1):
    if not symbol:
        print("OHLCV fail: symbol is None")
        return None
    for attempt in range(retries):
        try:
            ohlcv = exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
            if not ohlcv or len(ohlcv) < min(50, limit):
                print(f"OHLCV too few {symbol} {timeframe}: {len(ohlcv) if ohlcv else 0}")
                if attempt < retries - 1:
                    time.sleep(2)
                continue
            df = pd.DataFrame(ohlcv, columns=['timestamp','open','high','low','close','volume'])
            df['timestamp'] = pd.to_datetime(df['timestamp'], unit='ms')
            return df
        except Exception as e:
            print(f"OHLCV fail {symbol} {timeframe} attempt {attempt+1}/{retries}: {e}")
            if attempt < retries - 1:
                time.sleep(3)
    return None

def check_orderbook(symbol, max_spread_pct=0.15):
    try:
        ob = exchange.fetch_order_book(symbol, limit=5)
        if not ob['bids'] or not ob['asks']: return False, 999
        bid = ob['bids'][0][0]; ask = ob['asks'][0][0]
        spread = ((ask-bid)/bid)*100
        return spread <= max_spread_pct, spread
    except: return False, 999

def get_btc_trend():
    try:
        sym = swap_symbol_for_base('BTC') or 'BTC/USDT:USDT'
        print(f"BTC symbol: {sym}")
        df = get_ohlcv(sym, '15m', 250, retries=3)
        if df is None:
            print("BTC UNKNOWN: OHLCV returned None after retries")
            return "UNKNOWN", False, 0
        df = calc_indicators(df)
        if df is None:
            print("BTC UNKNOWN: calc_indicators returned None")
            return "UNKNOWN", False, 0
        last = df.iloc[-1]
        if pd.isna(last['ema7']) or pd.isna(last['ema25']) or pd.isna(last['close']):
            print("BTC UNKNOWN: EMA or close is NaN")
            return "UNKNOWN", False, 0
        change = ((last['close'] - df.iloc[-24]['close']) / df.iloc[-24]['close'] * 100) if len(df) >= 24 else 0
        choppy = abs(last['ema7'] - last['ema25']) / last['close'] * 100 < 0.08
        trend = "BULLISH" if last['close'] > last['ema25'] and last['ema7'] > last['ema25'] else "BEARISH" if last['close'] < last['ema25'] else "RANGE"
        print(f"BTC trend OK: {trend} price={last['close']} ema7={last['ema7']:.2f} ema25={last['ema25']:.2f} change6h={change:.2f}% choppy={choppy}")
        return trend, choppy, change
    except Exception as e:
        print(f"BTC UNKNOWN exception: {e}")
        return "UNKNOWN", False, 0

def get_alt_season_status():
    try:
        btc_sym = swap_symbol_for_base('BTC') or 'BTC/USDT:USDT'
        btc_df = get_ohlcv(btc_sym, '1d', 35, retries=3)
        eth_sym = swap_symbol_for_base('ETH') or 'ETH/USDT:USDT'
        eth_df = get_ohlcv(eth_sym, '1d', 35, retries=3)
        if btc_df is None or eth_df is None: return 45, 53.0, None, None, None, 72.0, False
        btc_7d = (btc_df.iloc[-1]['close'] - btc_df.iloc[-8]['close']) / btc_df.iloc[-8]['close'] * 100
        eth_7d = (eth_df.iloc[-1]['close'] - eth_df.iloc[-8]['close']) / eth_df.iloc[-8]['close'] * 100
        eth_btc_7d = eth_7d - btc_7d
        btc_30d = (btc_df.iloc[-1]['close'] - btc_df.iloc[-31]['close']) / btc_df.iloc[-31]['close'] * 100 if len(btc_df) >= 31 else 0
        eth_30d = (eth_df.iloc[-1]['close'] - eth_df.iloc[-31]['close']) / eth_df.iloc[-31]['close'] * 100 if len(eth_df) >= 31 else 0
        eth_btc_30d = eth_30d - btc_30d
        top = get_top_coins(20); beat = 0; total = 0
        for base in top:
            try:
                sym = swap_symbol_for_base(base); df = get_ohlcv(sym, '1d', 10)
                if df is None or len(df) < 8: continue
                c7d = (df.iloc[-1]['close'] - df.iloc[-8]['close']) / df.iloc[-8]['close'] * 100
                total += 1
                if c7d > btc_7d: beat += 1
            except: pass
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
        print(f"Altseason OK: score={score} eth_btc_7d={eth_btc_7d:.2f}% eth_btc_30d={eth_btc_30d:.2f}% breadth={breadth:.1f}%")
        return score, 53.37, None, eth_btc_7d, eth_btc_30d, breadth, confirmed
    except Exception as e:
        print(f"altseason fail: {e}"); return 45, 53.0, None, None, None, 72.0, False

EXCLUDE_BASES = {'USDC','USDT','DAI','FDUSD','TUSD','USDE','WBTC','STETH','WSTETH'}

def get_top_coins(limit=80):
    try:
        tickers = exchange.fetch_tickers(); scored = []
        for sym, t in tickers.items():
            m = MARKETS.get(sym)
            if not m or not m.get('swap'): continue
            if m.get('quote') != 'USDT' or m.get('settle') != 'USDT': continue
            base = m.get('base')
            if base in EXCLUDE_BASES or base == 'BTC': continue
            vol = t.get('quoteVolume') or 0
            if not vol or vol == 0:
                try: vol = float(t.get('info', {}).get('turnover24h', 0) or 0)
                except: vol = 0
            if not vol or vol < 1500000: continue
            scored.append((base, vol))
        scored.sort(key=lambda x: x[1], reverse=True)
        top = [b for b, v in scored[:limit]]
        print(f"Scanning top {len(top)} coins by volume")
        return top
    except Exception as e:
        print(f"get_top_coins fail: {e} - fallback to 9 coins")
        return ['ETH','SOL','XRP','DOGE','ADA','AVAX','LINK','NEAR','SUI']

def analyze_coin(base, timeframe='15m', alt_mode=False):
    symbol = swap_symbol_for_base(base)
    if not symbol: return None
    try:
        df = get_ohlcv(symbol, timeframe, 250)
        if df is None: return None
        df = calc_indicators(df)
        if df is None: return None
        c = df.iloc[-1]
        adx_needed = 25 if alt_mode else 20
        if pd.isna(c['adx']) or c['adx'] < adx_needed: return None
        if pd.isna(c['rsi']) or not (35 <= c['rsi'] <= 70): return None
        score = 0; direction = None
        if c['close'] > c['ema7'] > c['ema25'] and c['macd'] > c['macd_signal']:
            direction = "LONG"; score += 40
        elif c['close'] < c['ema7'] < c['ema25'] and c['macd'] < c['macd_signal']:
            direction = "SHORT"; score += 40
        else: return None
        if c['volume'] > c['vol_avg'] * 1.3: score += 20
        else: return None
        if c['adx'] > 25: score += 20
        if direction == "LONG" and c['close'] > c['ema99']: score += 10
        if direction == "SHORT" and c['close'] < c['ema99']: score += 10
        if score < 80: return None
        entry = float(c['close'])
        atr = float(c['atr']) if not pd.isna(c['atr']) and c['atr'] > 0 else entry * 0.005
        if timeframe == '15m':
            sl_dist = max(min(atr * 1.5, entry * 0.018), entry * 0.008)
        elif timeframe == '1h':
            sl_dist = max(min(atr * 1.5, entry * 0.030), entry * 0.012)
        else:
            sl_dist = max(min(atr * 1.5, entry * 0.045), entry * 0.020)
        if direction == "LONG":
            sl = entry - sl_dist
            tp1 = entry + (sl_dist * 1.5)
            tp2 = entry + (sl_dist * 3.0)
        else:
            sl = entry + sl_dist
            tp1 = entry - (sl_dist * 1.5)
            tp2 = entry - (sl_dist * 3.0)
        sl_pct = sl_dist / entry * 100
        tp1_pct = sl_pct * 1.5
        tp2_pct = sl_pct * 3.0
        pos_usd, qty, margin_used = calc_position_size(entry, sl)
        if pos_usd <= 0 or margin_used <= 0: return None
        return {"symbol": symbol, "base": base, "timeframe": timeframe, "direction": direction, "score": score,
                "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2,
                "sl_pct": sl_pct, "tp1_pct": tp1_pct, "tp2_pct": tp2_pct,
                "rsi": float(c['rsi']), "adx": float(c['adx']), "atr": atr,
                "pos_usd": pos_usd, "qty": qty, "margin_used": margin_used}
    except Exception as e:
        print(f"analyze fail {base} {timeframe}: {e}"); return None

def count_open_positions():
    try:
        positions = exchange.fetch_positions()
        open_pos = [p for p in positions if float(p.get('contracts', 0) or 0) != 0]
        return len(open_pos), open_pos
    except Exception as e:
        print(f"count positions fail: {e}"); return 0, []

def ensure_leverage_7x(symbol):
    try:
        try:
            exchange.set_margin_mode('isolated', symbol, params={'category': 'linear'})
        except Exception as e:
            if 'not modified' not in str(e).lower() and '110043' not in str(e):
                print(f"Margin mode note {symbol}: {e}")
        try:
            exchange.set_leverage(LEVERAGE, symbol, params={'category': 'linear', 'buyLeverage': str(LEVERAGE), 'sellLeverage': str(LEVERAGE)})
            print(f"✅ {symbol} Leverage -> {LEVERAGE}x FORCED")
            return True
        except Exception as e:
            if 'not modified' in str(e).lower() or '110043' in str(e):
                print(f"✅ {symbol} Leverage already {LEVERAGE}x")
                return True
            exchange.set_leverage(LEVERAGE, symbol)
            print(f"✅ {symbol} Leverage -> {LEVERAGE}x")
            return True
    except Exception as e:
        if 'not modified' in str(e).lower() or '110043' in str(e):
            print(f"✅ {symbol} Leverage already {LEVERAGE}x")
            return True
        print(f"❌ Leverage 7x FAILED {symbol}: {e}"); return False

def set_position_tp_sl(symbol, sl, tp):
    market = MARKETS[symbol]
    result = exchange.private_post_v5_position_trading_stop({
        'category': 'linear',
        'symbol': market['id'],
        'stopLoss': str(exchange.price_to_precision(symbol, sl)),
        'takeProfit': str(exchange.price_to_precision(symbol, tp)),
        'slTriggerBy': 'LastPrice',
        'tpTriggerBy': 'LastPrice',
        'tpslMode': 'Full',
        'positionIdx': 0,
    })
    print(f"TP/SL response {symbol}: {result}")
    if isinstance(result, dict) and result.get('retCode') not in (0, '0', None):
        raise Exception(f"Bybit TP/SL rejected: {result}")
    return result

def execute_trade_on_bybit(res):
    symbol = res['symbol']; direction = res['direction']
    side = 'buy' if direction == 'LONG' else 'sell'
    try:
        bal = exchange.fetch_balance()
        free = float(bal.get('USDT', {}).get('free', 0) or 0)
        if free < res['margin_used']:
            print(f"SKIP {symbol} - Free ${free:.2f} < Margin ${res['margin_used']:.2f}")
            return False
    except: pass
    open_count, _ = count_open_positions()
    if open_count >= MAX_OPEN_TRADES:
        print(f"SKIP {symbol} - already {open_count} open trades (max 5)"); return False
    try:
        positions = exchange.fetch_positions([symbol])
        for p in positions:
            if float(p.get('contracts', 0) or 0) != 0:
                print(f"SKIP {symbol} - already in position"); return False
    except: pass
    if not ensure_leverage_7x(symbol):
        send_telegram(f"❌ {res['base']} {direction} BLOCKED - Could not set 7x.")
        return False
    try:
        qty = float(exchange.amount_to_precision(symbol, res['qty']))
        order = exchange.create_order(symbol, 'market', side, qty)
        print(f"✅ ORDER PLACED {symbol} {side} qty {qty} id {order.get('id')} Margin ${res['margin_used']:.2f}")
        opposite = 'sell' if side == 'buy' else 'buy'
        half_qty = float(exchange.amount_to_precision(symbol, qty / 2))
        time.sleep(1)
        try:
            set_position_tp_sl(symbol, res['sl'], res['tp2'])
            print(f"✅ TP/SL SET {symbol} SL {res['sl']} TP {res['tp2']}")
        except Exception as e:
            print(f"❌ TP/SL FAILED {symbol}: {e} - CLOSING POSITION")
            try:
                exchange.create_order(symbol, 'market', opposite, qty, params={'reduceOnly': True})
                print(f"✅ Emergency close done {symbol}")
            except Exception as e2:
                print(f"❌ EMERGENCY CLOSE FAILED {symbol}: {e2}")
            send_telegram(f"❌ {res['base']} {direction} TP/SL FAILED, emergency close attempted: {e}")
            return False
        try:
            tp1_price = float(exchange.price_to_precision(symbol, res['tp1']))
            exchange.create_order(symbol, 'limit', opposite, half_qty, tp1_price, params={'reduceOnly': True, 'timeInForce': 'GTC'})
            print(f"✅ TP1 limit set {symbol} {half_qty} @ {tp1_price}")
        except Exception as e:
            print(f"TP1 limit failed {symbol}: {e}")
        msg = (
            f"🤖 AUTO TRADE - BYBIT LIVE - 7x - ATR TP/SL SET ✅\n"
            f"🚨 {res['base']} {direction} | {res['timeframe']} | Score {res['score']}/100\n"
            f"Entry: {fmt_price(res['entry'])} | SL: {fmt_price(res['sl'])} ({res['sl_pct']:.2f}%) | TP1: {fmt_price(res['tp1'])} ({res['tp1_pct']:.2f}%) | TP2: {fmt_price(res['tp2'])} ({res['tp2_pct']:.2f}%)\n"
            f"Balance: ${ACCOUNT_SIZE:.2f} | Position: ${res['pos_usd']:.2f} | Margin: ${res['margin_used']:.2f} | Lev: 7x\n"
            f"Risk: ${RISK_PER_TRADE_USD:.2f} (2%) | Open: {open_count+1}/5 | Order: {order.get('id')}"
        )
        send_telegram(msg)
        return True
    except Exception as e:
        print(f"EXECUTE FAIL {symbol}: {e}")
        send_telegram(f"❌ AUTO TRADE FAILED {res['base']} {direction} - {e}")
        return False

def main():
    global ACCOUNT_SIZE, RISK_PER_TRADE_USD
    print(f"Bot started - LIVE - 7x - ATR TP/SL x 5 Trades")
    if not os.getenv("BYBIT_API_KEY") or not os.getenv("BYBIT_SECRET"):
        print("❌ BYBIT keys missing"); return
    ACCOUNT_SIZE = get_account_balance()
    if ACCOUNT_SIZE <= 0:
        print("❌ Cannot get real balance - STOPPING"); return
    RISK_PER_TRADE_USD = ACCOUNT_SIZE * (RISK_PER_TRADE_PCT / 100)
    print(f"📐 DYNAMIC: Balance ${ACCOUNT_SIZE:.2f} | Risk 2% = ${RISK_PER_TRADE_USD:.2f} | Max Margin 15% | Lev 7x | Max 5 Trades")
    btc_trend, btc_choppy, btc_change = get_btc_trend()
    if btc_trend == "UNKNOWN":
        print("BTC UNKNOWN - skipping run for safety")
        send_telegram(f"⚠️ Bot skipped run - BTC trend UNKNOWN | Balance ${ACCOUNT_SIZE:.2f}")
        return
    alt_score, btc_dom, total3_7d, eth_btc_7d, eth_btc_30d, breadth, confirmed = get_alt_season_status()
    alt_mode = alt_score >= 65
    mode_name = "ALTSEASON MODE" if alt_mode else "NORMAL MODE"
    print(f"Mode: {mode_name} | Alt Score: {alt_score} | BTC: {btc_trend} {btc_change:.2f}%")
    if not alt_mode and btc_choppy:
        print("BTC choppy - skipping"); return
    if abs(btc_change) > 5:
        print(f"BTC volatile {btc_change:.2f}% - skipping"); return
    if btc_trend == "BEARISH" and btc_change < -2.0 and not alt_mode:
        print("BTC BEARISH dumping - skipping"); return
    coins = get_top_coins(80)
    found = 0
    for tf in TIMEFRAMES:
        for base in coins:
            res = analyze_coin(base, timeframe=tf, alt_mode=alt_mode)
            if not res: continue
            on_cd, mins_left, reason = is_on_cooldown(res['symbol'], res['direction'], tf)
            if on_cd: continue
            ok, spread = check_orderbook(res['symbol'])
            if not ok: continue
            ok_entry, live, drift = is_price_still_at_entry(res['symbol'], res['entry'], res['direction'])
            if not ok_entry: continue
            if execute_trade_on_bybit(res):
                mark_as_sent(res['symbol'], res['direction'], tf)
                found += 1
                if found >= MAX_OPEN_TRADES: break
        if found >= MAX_OPEN_TRADES: break
    if found == 0:
        print("No signals")
        now_utc = datetime.now(timezone.utc)
        if now_utc.hour % 4 == 0 and now_utc.minute < 15:
            send_telegram(f"✅ Bot alive - {now_utc.strftime('%H:%M UTC')} | BTC: {btc_trend} | Balance ${ACCOUNT_SIZE:.2f} | ATR TP/SL | No signals")

if __name__ == "__main__":
    main()
