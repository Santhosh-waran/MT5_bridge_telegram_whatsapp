"""
WhatsApp → Claude → MT5 Bridge
================================
Flow:
  1. Receive WhatsApp message (via Twilio or WhatsApp Cloud API)
  2. Send message to Claude API to parse trade intent
  3. Write structured command to C:\MT5_Bridge\command.txt
  4. MT5 EA polls file and executes the trade

Requirements:
  pip install flask anthropic twilio requests

Setup:
  - Set your API keys below (or use environment variables)
  - Run: python whatsapp_claude_bridge.py
  - Expose via ngrok: ngrok http 5000
  - Set Twilio webhook URL to: https://<ngrok-url>/webhook
"""

import os
import uuid
import logging
from datetime import datetime
from flask import Flask, request
from anthropic import Anthropic
from twilio.twiml.messaging_response import MessagingResponse

# ─── CONFIG ──────────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "sk-ant-YOUR_KEY_HERE")
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "YOUR_TWILIO_SID")
TWILIO_AUTH_TOKEN  = os.getenv("TWILIO_AUTH_TOKEN",  "YOUR_TWILIO_TOKEN")
ALLOWED_NUMBERS    = ["+91XXXXXXXXXX"]   # Only these WhatsApp numbers can send commands

COMMAND_FILE = r"C:\MT5_Bridge\command.txt"
LOG_FILE     = r"C:\MT5_Bridge\bridge_log.txt"

# ─── LOGGING ─────────────────────────────────────────────────────────────────
logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
log = logging.getLogger(__name__)

# ─── CLAUDE PROMPT ───────────────────────────────────────────────────────────
SYSTEM_PROMPT = """
You are a Forex/MT5 trade command parser.
The user sends natural language trade instructions via WhatsApp.
Your ONLY job is to extract the trade parameters and respond in EXACTLY this format:

ACTION=<BUY_LIMIT|SELL_LIMIT|BUY_STOP|SELL_STOP|CLOSE_ALL|CANCEL_ALL|STATUS>|SYMBOL=<EURUSD>|PRICE=<1.08500>|LOT=<0.10>|SL=<1.08000>|TP=<1.09000>|ID=<unique_id>

Rules:
- ACTION is required always
- SYMBOL defaults to EURUSD if not specified
- PRICE is required for limit/stop orders
- LOT defaults to 0.01 if not specified
- SL and TP: use 0 if not provided (EA will auto-calculate)
- ID: generate a short unique ID like cmd_001
- For CLOSE_ALL, CANCEL_ALL, STATUS: only ACTION and SYMBOL are needed
- If the message is NOT a trade command, respond: INVALID

Examples:
  User: "Buy limit EURUSD at 1.0850 with 0.1 lot sl 1.08 tp 1.09"
  Response: ACTION=BUY_LIMIT|SYMBOL=EURUSD|PRICE=1.08500|LOT=0.10|SL=1.08000|TP=1.09000|ID=cmd_abc1

  User: "Close all positions"
  Response: ACTION=CLOSE_ALL|SYMBOL=|ID=cmd_abc2

  User: "What's my account status?"
  Response: ACTION=STATUS|SYMBOL=|ID=cmd_abc3

  User: "Hello how are you?"
  Response: INVALID
"""

# ─── CLAUDE CLIENT ───────────────────────────────────────────────────────────
claude = Anthropic(api_key=ANTHROPIC_API_KEY)

def parse_with_claude(user_message: str) -> str:
    """Send user message to Claude and get structured command."""
    try:
        response = claude.messages.create(
            model="claude-sonnet-4-5",
            max_tokens=256,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_message}]
        )
        result = response.content[0].text.strip()
        log.info(f"Claude parsed: '{user_message}' → '{result}'")
        return result
    except Exception as e:
        log.error(f"Claude API error: {e}")
        return "INVALID"

def write_command(command_str: str) -> bool:
    """Write the parsed command to C:\\MT5_Bridge\\command.txt"""
    try:
        os.makedirs(os.path.dirname(COMMAND_FILE), exist_ok=True)
        with open(COMMAND_FILE, "w", encoding="utf-8") as f:
            f.write(command_str)
        log.info(f"Command written to file: {command_str}")
        return True
    except Exception as e:
        log.error(f"Failed to write command file: {e}")
        return False

def format_reply(command_str: str) -> str:
    """Create a human-readable reply for WhatsApp confirmation."""
    if command_str == "INVALID":
        return "❌ Could not parse trade command. Please try again.\nExample: *Buy limit EURUSD at 1.0850 lot 0.1 SL 1.080 TP 1.090*"

    parts = dict(p.split("=", 1) for p in command_str.split("|") if "=" in p)
    action = parts.get("ACTION", "?")
    symbol = parts.get("SYMBOL", "?")
    price  = parts.get("PRICE", "market")
    lot    = parts.get("LOT", "?")
    sl     = parts.get("SL", "0")
    tp     = parts.get("TP", "0")
    cmd_id = parts.get("ID", "?")

    if action in ("CLOSE_ALL", "CANCEL_ALL", "STATUS"):
        return f"✅ Command sent to MT5:\n*{action}* on {symbol if symbol else 'ALL'}\nID: {cmd_id}"

    return (
        f"✅ Order sent to MT5:\n"
        f"*{action}* {symbol}\n"
        f"Price: {price} | Lot: {lot}\n"
        f"SL: {sl} | TP: {tp}\n"
        f"ID: {cmd_id}"
    )

# ─── FLASK APP ────────────────────────────────────────────────────────────────
app = Flask(__name__)

@app.route("/webhook", methods=["POST"])
def webhook():
    """Twilio WhatsApp webhook endpoint."""
    sender  = request.form.get("From", "")
    message = request.form.get("Body", "").strip()
    resp    = MessagingResponse()

    log.info(f"Incoming from {sender}: {message}")

    # Security: only allow whitelisted numbers
    clean_sender = sender.replace("whatsapp:", "")
    if ALLOWED_NUMBERS and clean_sender not in ALLOWED_NUMBERS:
        log.warning(f"Blocked unauthorized sender: {sender}")
        resp.message("⛔ Unauthorized. Your number is not whitelisted.")
        return str(resp)

    if not message:
        resp.message("❓ Empty message received.")
        return str(resp)

    # Parse via Claude
    command_str = parse_with_claude(message)

    if command_str == "INVALID":
        resp.message(format_reply("INVALID"))
        return str(resp)

    # Inject unique ID if Claude didn't add one
    if "ID=" not in command_str:
        short_id = "cmd_" + uuid.uuid4().hex[:6]
        command_str += f"|ID={short_id}"

    # Write to MT5 command file
    if write_command(command_str):
        resp.message(format_reply(command_str))
    else:
        resp.message("⚠️ Command parsed but failed to write to MT5. Check bridge logs.")

    return str(resp)

@app.route("/status", methods=["GET"])
def status():
    """Health check endpoint."""
    return {"status": "running", "timestamp": datetime.now().isoformat()}, 200

@app.route("/manual", methods=["POST"])
def manual():
    """
    Manual test endpoint (no Twilio needed).
    POST JSON: {"message": "buy limit EURUSD at 1.0850 lot 0.1"}
    """
    import json
    body = request.get_json()
    if not body or "message" not in body:
        return {"error": "Send JSON with 'message' key"}, 400

    command_str = parse_with_claude(body["message"])
    if command_str != "INVALID":
        if "ID=" not in command_str:
            command_str += f"|ID=cmd_{uuid.uuid4().hex[:6]}"
        write_command(command_str)

    return {"command": command_str, "written": command_str != "INVALID"}, 200

# ─── ENTRY POINT ─────────────────────────────────────────────────────────────
if __name__ == "__main__":
    os.makedirs(r"C:\MT5_Bridge", exist_ok=True)
    print("=" * 55)
    print("  WhatsApp → Claude → MT5 Bridge  |  Port: 5000")
    print("=" * 55)
    print(f"  Command file : {COMMAND_FILE}")
    print(f"  Log file     : {LOG_FILE}")
    print(f"  Webhook URL  : http://localhost:5000/webhook")
    print(f"  Manual test  : POST http://localhost:5000/manual")
    print("=" * 55)
    app.run(host="0.0.0.0", port=5000, debug=False)
