# -*- coding: utf-8 -*-
import sys, io
# Force UTF-8 output on Windows terminals
if hasattr(sys.stdout, 'buffer'):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

"""
WhatsApp -> MT5 Bridge (No AI API Required)
============================================
Pure regex/keyword NLP parser. No Claude, no OpenAI.

Flow:
  WhatsApp -> Twilio -> Webhook (Flask) -> Regex Parser -> command.txt -> MT5 EA

Requirements:
  pip install flask twilio requests

Setup:
  1. Fill in TWILIO credentials below (or set env vars)
  2. Add your WhatsApp number to ALLOWED_NUMBERS
  3. Run: python whatsapp_mt5_bridge.py
  4. Expose via ngrok: ngrok http 5000
  5. Paste ngrok URL into Twilio Sandbox webhook

Supported WhatsApp commands:
  buy limit eurusd at 1.0850 lot 0.1 sl 1.080 tp 1.090
  sell limit gbpusd 1.2500 0.05
  buy stop eurusd 1.0900 lot 0.1
  sell stop xauusd 2300 0.01
  close all
  close eurusd
  cancel all
  cancel eurusd
  status
  help
"""

import os
import re
import uuid
import logging
from datetime import datetime
from flask import Flask, request
from twilio.twiml.messaging_response import MessagingResponse

# ─── CONFIG ──────────────────────────────────────────────────────────────────
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "AC961d5d85b484ae11ac46a72b05db3de6")
TWILIO_AUTH_TOKEN  = os.getenv("TWILIO_AUTH_TOKEN",  "c5d6f3c9a7470a75405ea236a510caa7")

# Only these WhatsApp numbers can send trade commands (with country code)
# Leave empty list [] to allow ALL numbers (not recommended for live trading)
ALLOWED_NUMBERS = ["+919655594597"]  # e.g. "+919876543210"

# MT5 File paths — must match exactly what EA has in its input settings
# Option A: Relative path (MT5 Files sandbox) — RECOMMENDED
COMMAND_FILE = r"C:\Users\Admin\AppData\Roaming\MetaQuotes\Terminal\D0E8209F77C8CF37AD8BF550E51FF075\MQL5\Files\MT5_Bridge\command.txt"
LOG_FILE     = r"C:\Users\Admin\AppData\Roaming\MetaQuotes\Terminal\D0E8209F77C8CF37AD8BF550E51FF075\MQL5\Files\MT5_Bridge\bridge_log.txt"

# Default trade parameters (used when not specified in message)
DEFAULT_LOT    = 0.01
DEFAULT_SL     = 0      # 0 = EA auto-calculates from DefaultSL_Pips input
DEFAULT_TP     = 0      # 0 = EA auto-calculates from DefaultTP_Pips input
MAX_LOT        = 10.0

# ─── SUPPORTED SYMBOLS ───────────────────────────────────────────────────────
# Map of short names → broker symbol names
SYMBOL_MAP = {
    "eurusd": "EURUSD", "eur/usd": "EURUSD", "euro": "EURUSD",
    "gbpusd": "GBPUSD", "gbp/usd": "GBPUSD", "pound": "GBPUSD",
    "usdjpy": "USDJPY", "usd/jpy": "USDJPY", "yen": "USDJPY",
    "usdchf": "USDCHF", "usd/chf": "USDCHF",
    "audusd": "AUDUSD", "aud/usd": "AUDUSD", "aussie": "AUDUSD",
    "nzdusd": "NZDUSD", "nzd/usd": "NZDUSD", "kiwi": "NZDUSD",
    "usdcad": "USDCAD", "usd/cad": "USDCAD", "loonie": "USDCAD",
    "gbpjpy": "GBPJPY", "gbp/jpy": "GBPJPY",
    "eurjpy": "EURJPY", "eur/jpy": "EURJPY",
    "eurgbp": "EURGBP", "eur/gbp": "EURGBP",
    "xauusd": "XAUUSD", "gold": "XAUUSD",
    "xagusd": "XAGUSD", "silver": "XAGUSD",
    "wti":    "USOIL",  "oil": "USOIL", "crude": "USOIL",
    "nas100": "NAS100", "nasdaq": "NAS100", "us100": "NAS100",
    "us500":  "US500",  "sp500": "US500",  "spx": "US500",
    "dow":    "US30",   "us30": "US30",
    "btcusd": "BTCUSD", "bitcoin": "BTCUSD", "btc": "BTCUSD",
    "ethusd": "ETHUSD", "ethereum": "ETHUSD", "eth": "ETHUSD",
}

# ─── LOGGING ─────────────────────────────────────────────────────────────────
os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
logging.basicConfig(
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler()
    ],
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
log = logging.getLogger(__name__)

# ─── HELP TEXT ───────────────────────────────────────────────────────────────
HELP_TEXT = """📊 *MT5 Trade Commands*

*Place Orders:*
• `buy limit EURUSD 1.0850 lot 0.1 sl 1.080 tp 1.090`
• `sell limit GBPUSD 1.2500 0.05`
• `buy stop EURUSD 1.0900 0.1`
• `sell stop XAUUSD 2300 0.01`

*Manage:*
• `close all` — close all positions
• `close EURUSD` — close all EURUSD positions
• `cancel all` — cancel all pending orders
• `cancel EURUSD` — cancel EURUSD orders
• `status` — get account status

*Tips:*
• LOT defaults to 0.01 if not set
• SL/TP optional (EA auto-calculates)
• Symbols: EURUSD, GBPUSD, GOLD, BTCUSD, etc.

Type *help* to see this menu."""

# ─── REGEX PATTERNS ──────────────────────────────────────────────────────────

# All supported symbols joined as alternation
_SYMBOLS_RE = "|".join(re.escape(k) for k in sorted(SYMBOL_MAP.keys(), key=len, reverse=True))

# Core number pattern
_NUM = r"(\d+(?:\.\d+)?)"

# Order type patterns
_BUY_LIMIT_RE  = re.compile(
    rf"buy\s+limit\s+(?:on\s+)?({_SYMBOLS_RE})\s+(?:at\s+|@\s*)?{_NUM}"
    rf"(?:\s+lot\s+{_NUM})?(?:\s+sl\s+{_NUM})?(?:\s+tp\s+{_NUM})?",
    re.IGNORECASE
)
_SELL_LIMIT_RE = re.compile(
    rf"sell\s+limit\s+(?:on\s+)?({_SYMBOLS_RE})\s+(?:at\s+|@\s*)?{_NUM}"
    rf"(?:\s+lot\s+{_NUM})?(?:\s+sl\s+{_NUM})?(?:\s+tp\s+{_NUM})?",
    re.IGNORECASE
)
_BUY_STOP_RE   = re.compile(
    rf"buy\s+stop\s+(?:on\s+)?({_SYMBOLS_RE})\s+(?:at\s+|@\s*)?{_NUM}"
    rf"(?:\s+lot\s+{_NUM})?(?:\s+sl\s+{_NUM})?(?:\s+tp\s+{_NUM})?",
    re.IGNORECASE
)
_SELL_STOP_RE  = re.compile(
    rf"sell\s+stop\s+(?:on\s+)?({_SYMBOLS_RE})\s+(?:at\s+|@\s*)?{_NUM}"
    rf"(?:\s+lot\s+{_NUM})?(?:\s+sl\s+{_NUM})?(?:\s+tp\s+{_NUM})?",
    re.IGNORECASE
)

# Close / Cancel patterns
_CLOSE_ALL_RE    = re.compile(r"\bclose\s+all\b", re.IGNORECASE)
_CLOSE_SYM_RE    = re.compile(rf"\bclose\s+({_SYMBOLS_RE})\b", re.IGNORECASE)
_CANCEL_ALL_RE   = re.compile(r"\bcancel\s+all\b", re.IGNORECASE)
_CANCEL_SYM_RE   = re.compile(rf"\bcancel\s+({_SYMBOLS_RE})\b", re.IGNORECASE)
_STATUS_RE       = re.compile(r"\b(status|balance|equity|account)\b", re.IGNORECASE)
_HELP_RE         = re.compile(r"\b(help|\?|commands|how)\b", re.IGNORECASE)


# ─── PARSER ──────────────────────────────────────────────────────────────────

def resolve_symbol(raw: str) -> str:
    """Map user input like 'gold' → 'XAUUSD'."""
    return SYMBOL_MAP.get(raw.lower(), raw.upper())

def safe_float(val, default=0.0) -> float:
    try:
        return float(val) if val else default
    except (ValueError, TypeError):
        return default

def clamp_lot(lot: float) -> float:
    return min(max(lot, 0.01), MAX_LOT)

def new_id() -> str:
    return "cmd_" + uuid.uuid4().hex[:6]

def parse_command(text: str) -> dict | None:
    """
    Parse natural language trade message into a structured dict.
    Returns None if message is not a recognised trade command.
    """
    text = text.strip()

    # ── HELP ─────────────────────────────────────────────────────────────────
    if _HELP_RE.search(text):
        return {"action": "HELP"}

    # ── STATUS ───────────────────────────────────────────────────────────────
    if _STATUS_RE.search(text):
        return {"action": "STATUS", "symbol": "", "id": new_id()}

    # ── CLOSE ALL ────────────────────────────────────────────────────────────
    if _CLOSE_ALL_RE.search(text):
        return {"action": "CLOSE_ALL", "symbol": "", "id": new_id()}

    # ── CANCEL ALL ───────────────────────────────────────────────────────────
    if _CANCEL_ALL_RE.search(text):
        return {"action": "CANCEL_ALL", "symbol": "", "id": new_id()}

    # ── CLOSE SYMBOL ─────────────────────────────────────────────────────────
    m = _CLOSE_SYM_RE.search(text)
    if m:
        return {"action": "CLOSE_ALL", "symbol": resolve_symbol(m.group(1)), "id": new_id()}

    # ── CANCEL SYMBOL ────────────────────────────────────────────────────────
    m = _CANCEL_SYM_RE.search(text)
    if m:
        return {"action": "CANCEL_ALL", "symbol": resolve_symbol(m.group(1)), "id": new_id()}

    # ── ORDER PATTERNS ───────────────────────────────────────────────────────
    patterns = [
        ("BUY_LIMIT",  _BUY_LIMIT_RE),
        ("SELL_LIMIT", _SELL_LIMIT_RE),
        ("BUY_STOP",   _BUY_STOP_RE),
        ("SELL_STOP",  _SELL_STOP_RE),
    ]

    for action, pattern in patterns:
        m = pattern.search(text)
        if m:
            groups = m.groups()
            symbol = resolve_symbol(groups[0])
            price  = safe_float(groups[1])
            lot    = clamp_lot(safe_float(groups[2], DEFAULT_LOT))
            sl     = safe_float(groups[3], DEFAULT_SL)
            tp     = safe_float(groups[4], DEFAULT_TP)

            if price <= 0:
                return None

            return {
                "action": action,
                "symbol": symbol,
                "price":  price,
                "lot":    lot,
                "sl":     sl,
                "tp":     tp,
                "id":     new_id(),
            }

    return None  # unrecognised message

# ─── COMMAND FILE ────────────────────────────────────────────────────────────

def build_command_string(cmd: dict) -> str:
    """Format parsed command dict into the pipe-delimited string MT5 EA reads."""
    action = cmd["action"]
    symbol = cmd.get("symbol", "")

    if action in ("CLOSE_ALL", "CANCEL_ALL", "STATUS"):
        return f"ACTION={action}|SYMBOL={symbol}|ID={cmd['id']}"

    return (
        f"ACTION={action}"
        f"|SYMBOL={cmd['symbol']}"
        f"|PRICE={cmd['price']:.5f}"
        f"|LOT={cmd['lot']:.2f}"
        f"|SL={cmd['sl']:.5f}"
        f"|TP={cmd['tp']:.5f}"
        f"|ID={cmd['id']}"
    )

def write_command(command_str: str) -> bool:
    """Write the command string to the MT5 command file."""
    try:
        os.makedirs(os.path.dirname(COMMAND_FILE), exist_ok=True)
        with open(COMMAND_FILE, "w", encoding="utf-8") as f:
            f.write(command_str)
        log.info(f"Written → {command_str}")
        return True
    except Exception as e:
        log.error(f"File write error: {e}")
        return False

# ─── REPLY FORMATTER ─────────────────────────────────────────────────────────

def format_reply(cmd: dict, written: bool) -> str:
    """Build a friendly WhatsApp confirmation message."""
    if not written:
        return "⚠️ Command parsed but MT5 file write failed. Check bridge logs."

    action = cmd["action"]
    symbol = cmd.get("symbol", "ALL")

    if action == "STATUS":
        return "📊 Status request sent to MT5. Check EA dashboard or logs."
    if action == "CLOSE_ALL":
        return f"✅ *CLOSE ALL* sent to MT5\nSymbol: {symbol or 'ALL'}\nID: `{cmd['id']}`"
    if action == "CANCEL_ALL":
        return f"✅ *CANCEL ALL* sent to MT5\nSymbol: {symbol or 'ALL'}\nID: `{cmd['id']}`"

    emoji = "🟢" if "BUY" in action else "🔴"
    order_type = action.replace("_", " ")
    sl_str = f"{cmd['sl']:.5f}" if cmd.get("sl", 0) > 0 else "auto"
    tp_str = f"{cmd['tp']:.5f}" if cmd.get("tp", 0) > 0 else "auto"

    return (
        f"{emoji} *{order_type}* sent to MT5\n"
        f"Symbol : {cmd['symbol']}\n"
        f"Price  : {cmd['price']:.5f}\n"
        f"Lot    : {cmd['lot']:.2f}\n"
        f"SL     : {sl_str}\n"
        f"TP     : {tp_str}\n"
        f"ID     : `{cmd['id']}`"
    )

# ─── FLASK APP ────────────────────────────────────────────────────────────────
app = Flask(__name__)

@app.route("/webhook", methods=["POST"])
def webhook():
    """Twilio WhatsApp incoming message webhook."""
    sender  = request.form.get("From", "")
    body    = request.form.get("Body", "").strip()
    resp    = MessagingResponse()

    clean_sender = sender.replace("whatsapp:", "")
    log.info(f"MSG from {clean_sender}: {body!r}")

    # Security: whitelist check
    if ALLOWED_NUMBERS and clean_sender not in ALLOWED_NUMBERS:
        log.warning(f"Blocked: {clean_sender}")
        resp.message("⛔ Unauthorized number.")
        return str(resp)

    if not body:
        resp.message("❓ Empty message received. Type *help* for commands.")
        return str(resp)

    cmd = parse_command(body)

    if cmd is None:
        resp.message(
            "❓ Could not understand your command.\n\n"
            "Examples:\n"
            "• `buy limit EURUSD 1.0850 lot 0.1 sl 1.080 tp 1.090`\n"
            "• `close all`\n"
            "• `status`\n\n"
            "Type *help* for all commands."
        )
        return str(resp)

    if cmd["action"] == "HELP":
        resp.message(HELP_TEXT)
        return str(resp)

    command_str = build_command_string(cmd)
    written     = write_command(command_str)
    reply       = format_reply(cmd, written)

    resp.message(reply)
    return str(resp)


@app.route("/status", methods=["GET"])
def health():
    """Health check."""
    return {
        "status": "running",
        "timestamp": datetime.now().isoformat(),
        "command_file": COMMAND_FILE,
    }, 200


@app.route("/test", methods=["GET", "POST"])
def test_manual():
    """
    Quick manual test without WhatsApp.
    GET:  /test?msg=buy limit EURUSD 1.0850 lot 0.1
    POST: JSON {"message": "..."}
    """
    if request.method == "GET":
        msg = request.args.get("msg", "")
    else:
        data = request.get_json(silent=True) or {}
        msg = data.get("message", "")

    if not msg:
        return {
            "error": "Provide ?msg= in GET or JSON {message} in POST",
            "examples": [
                "/test?msg=buy limit EURUSD 1.0850 lot 0.1 sl 1.080 tp 1.090",
                "/test?msg=close all",
                "/test?msg=status",
            ]
        }, 400

    cmd = parse_command(msg)
    if cmd is None:
        return {"parsed": None, "error": "Command not recognised"}, 422

    if cmd["action"] == "HELP":
        return {"parsed": cmd, "help": HELP_TEXT}, 200

    command_str = build_command_string(cmd)
    written     = write_command(command_str)

    return {
        "input":       msg,
        "parsed":      cmd,
        "command_str": command_str,
        "written":     written,
        "reply":       format_reply(cmd, written),
    }, 200


# ─── ENTRY POINT ─────────────────────────────────────────────────────────────
if __name__ == "__main__":
    os.makedirs(os.path.dirname(COMMAND_FILE), exist_ok=True)

    print()
    print("=" * 60)
    print("  WhatsApp -> MT5 Bridge  |  Port 5000  |  No AI API")
    print("=" * 60)
    print(f"  Command file : {COMMAND_FILE}")
    print(f"  Log file     : {LOG_FILE}")
    print()
    print("  Webhook  -> POST http://localhost:5000/webhook")
    print("  Test     -> GET  http://localhost:5000/test?msg=buy limit EURUSD 1.0850 lot 0.1")
    print("  Health   -> GET  http://localhost:5000/status")
    print("=" * 60)
    print()
    print("  Quick test examples:")
    print("  curl \"http://localhost:5000/test?msg=buy limit EURUSD 1.0850 lot 0.1 sl 1.080 tp 1.090\"")
    print("  curl \"http://localhost:5000/test?msg=close all\"")
    print("  curl \"http://localhost:5000/test?msg=status\"")
    print()

    app.run(host="0.0.0.0", port=5000, debug=False)
