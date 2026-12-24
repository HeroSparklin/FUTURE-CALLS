import os
import subprocess
import threading
import sys
from flask import Flask, request

app = Flask(__name__)
running = False
lock = threading.Lock()

def run_bot():
    global running
    with lock:
        if running:
            print("Bot already running, skip", flush=True)
            return
        running = True
    try:
        print("=== BOT START ===", flush=True)
        result = subprocess.run(
            [sys.executable, "bot.py"],
            capture_output=True,
            text=True,
            timeout=1200
        )
        print(result.stdout, flush=True)
        print(result.stderr, flush=True)
        print("=== BOT END ===", flush=True)
    except Exception as e:
        print(f"BOT ERROR: {e}", flush=True)
    finally:
        with lock:
            running = False

@app.route("/")
def home():
    return "Bot server alive - Frankfurt"

@app.route("/run")
def run():
    token = os.environ.get("RUN_TOKEN", "")
    if token and request.args.get("token") != token:
        return "Unauthorized", 401
    threading.Thread(target=run_bot, daemon=True).start()
    return "Bot started"

@app.route("/test")
def test():
    try:
        import requests
        r = requests.get("https://api.bytick.com/v5/market/time", timeout=15)
        return f"Bybit status {r.status_code}: {r.text[:500]}"
    except Exception as e:
        return f"Bybit test failed: {e}"

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
