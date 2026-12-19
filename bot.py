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
