# -*- coding: utf-8 -*-
import sys, io
if hasattr(sys.stdout, 'buffer'):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

"""
Interactive WhatsApp MT5 Trading Bot - Button Based
Uses WhatsApp Cloud API (Meta) for native buttons & list menus.
Uses MetaTrader5 Python API for direct MT5 connection.
"""

import os
import json
import logging
from flask import Flask, request
import MetaTrader5 as mt5
from wa_api import WhatsAppAPI
from mt5_helpers import (
    ensure_connected, get_status, get_positions,
    execute_trade, close_position, close_all_positions,
    modify_sl_tp, set_breakeven,
)

# ═══════════════════════════════════════════════════════════════════════
#  CONFIG - Fill these in
# ═══════════════════════════════════════════════════════════════════════
PHONE_NUMBER_ID = os.getenv("WA_PHONE_ID", "1146033095251777")
ACCESS_TOKEN    = os.getenv("WA_TOKEN", "EAANkZBCEimUYBRTtpj7En9BZAehEvI3E6xLzm7rc5FEvtp3F8p1md0xkjz2LDMPq0GcUhjEJOwmV8Li7FmkRvmUItnZC29LXOZBxZAhU3sizj1Dd9l7hrCA5uZCeVY7puZBGBVeRWAGOV9RQusgJUXY5M1N0ahGE6vzZB4tiw8xebrul9SceIZCTVcCxoSHYZADcgqSaqQaymfgn9zC1ifZBWSoqauZCuFR7DzZCRdwtV8B7lOZBQrjYvq6jBo9X2Ynb39NPZBR5slMmUXjgujQSxstS6OZA")
VERIFY_TOKEN    = os.getenv("WA_VERIFY", "mt5bridge2025")
ALLOWED_NUMBERS = ["919655594597"]  # Without + prefix

RISK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "risk_settings.json")

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s | %(message)s")
log = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════════
#  INIT
# ═══════════════════════════════════════════════════════════════════════
wa = WhatsAppAPI(PHONE_NUMBER_ID, ACCESS_TOKEN)

if not mt5.initialize():
    log.error(f"MT5 init failed: {mt5.last_error()}")
else:
    log.info("MT5 connected!")

# ═══════════════════════════════════════════════════════════════════════
#  SESSION + RISK STORAGE
# ═══════════════════════════════════════════════════════════════════════
SESSIONS = {}
ALERT_CFG = {"trade_opened": True, "trade_closed": True, "tp_hit": True, "sl_hit": True, "connection_lost": True}

def load_risk():
    try:
        with open(RISK_FILE) as f: return json.load(f)
    except Exception:
        return {"fixed_lot": 0.01, "risk_pct": 1.0, "layer_count": 1, "layer_distance": 200, "max_daily_loss": 5.0, "max_open_trades": 5}

def save_risk(d):
    with open(RISK_FILE, "w") as f: json.dump(d, f, indent=2)

RISK = load_risk()

def S(sender):
    if sender not in SESSIONS: SESSIONS[sender] = {"state": "MAIN", "data": {}}
    return SESSIONS[sender]

def reset(sender):
    SESSIONS[sender] = {"state": "MAIN", "data": {}}

# ═══════════════════════════════════════════════════════════════════════
#  MENU SENDERS (buttons & lists)
# ═══════════════════════════════════════════════════════════════════════

def send_main_menu(to):
    wa.send_list(to, "*MAIN MENU*\nSelect an option below:", "Open Menu", [{
        "title": "Menu",
        "rows": [
            {"id": "menu_trade", "title": "Trade", "description": "Place a new order"},
            {"id": "menu_risk", "title": "Risk", "description": "Risk management settings"},
            {"id": "menu_status", "title": "Status", "description": "Account & MT5 status"},
            {"id": "menu_pos", "title": "Position Control", "description": "Manage open positions"},
            {"id": "menu_alerts", "title": "Alerts", "description": "Alert notifications"},
        ]
    }])

def send_symbol_menu(to):
    wa.send_list(to, "*Step 1: Select Pair*", "Select Pair", [{
        "title": "Pairs",
        "rows": [
            {"id": "sym_XAUUSD", "title": "XAUUSD", "description": "Gold"},
            {"id": "sym_EURUSD", "title": "EURUSD", "description": "Euro/Dollar"},
            {"id": "sym_GBPUSD", "title": "GBPUSD", "description": "Pound/Dollar"},
            {"id": "sym_USDJPY", "title": "USDJPY", "description": "Dollar/Yen"},
            {"id": "sym_BTCUSD", "title": "BTCUSD", "description": "Bitcoin"},
            {"id": "sym_custom", "title": "Custom Symbol", "description": "Type your own symbol"},
        ]
    }])

def send_order_menu(to, symbol):
    wa.send_list(to, f"*Step 2: Order Type*\nPair: *{symbol}*", "Select Order", [{
        "title": "Order Types",
        "rows": [
            {"id": "ord_buy", "title": "Buy", "description": "Market buy order"},
            {"id": "ord_sell", "title": "Sell", "description": "Market sell order"},
            {"id": "ord_buy_limit", "title": "Buy Limit", "description": "Pending buy limit"},
            {"id": "ord_sell_limit", "title": "Sell Limit", "description": "Pending sell limit"},
            {"id": "ord_buy_stop", "title": "Buy Stop", "description": "Pending buy stop"},
            {"id": "ord_sell_stop", "title": "Sell Stop", "description": "Pending sell stop"},
        ]
    }])

def send_confirm(to, d):
    body = (
        f"*CONFIRM TRADE*\n\n"
        f"Pair: {d['symbol']}\n"
        f"Order: {d['order']}\n"
        f"Lot: {d['lot']}\n"
        f"SL: {d['sl']} pips\n"
        f"TP: {d['tp']} pips"
    )
    wa.send_buttons(to, body, [
        {"id": "confirm_yes", "title": "Confirm"},
        {"id": "confirm_no", "title": "Cancel"},
    ])

def send_risk_menu(to):
    R = RISK
    wa.send_list(to, f"*RISK SETTINGS*\nLot: {R['fixed_lot']} | Risk: {R['risk_pct']}% | Layers: {R['layer_count']}", "Edit Settings", [{
        "title": "Settings",
        "rows": [
            {"id": "risk_fixed_lot", "title": f"Fixed Lot ({R['fixed_lot']})", "description": "Change default lot size"},
            {"id": "risk_risk_pct", "title": f"Risk % ({R['risk_pct']}%)", "description": "Percent of balance to risk"},
            {"id": "risk_layer_count", "title": f"Layers ({R['layer_count']})", "description": "Number of layers"},
            {"id": "risk_layer_distance", "title": f"Layer Dist ({R['layer_distance']})", "description": "Distance between layers in pips"},
            {"id": "risk_max_daily_loss", "title": f"Max Loss ({R['max_daily_loss']}%)", "description": "Max daily loss percent"},
            {"id": "risk_max_open_trades", "title": f"Max Trades ({R['max_open_trades']})", "description": "Max open trades allowed"},
            {"id": "risk_back", "title": "Back", "description": "Return to main menu"},
        ]
    }])

def send_pos_menu(to):
    wa.send_list(to, "*POSITION CONTROL*", "Select Action", [{
        "title": "Actions",
        "rows": [
            {"id": "pos_view", "title": "View Positions", "description": "List all open positions"},
            {"id": "pos_close_one", "title": "Close Trade", "description": "Close a specific trade"},
            {"id": "pos_close_all", "title": "Close All", "description": "Close all positions"},
            {"id": "pos_modify", "title": "Modify SL/TP", "description": "Change SL or TP"},
            {"id": "pos_breakeven", "title": "Breakeven", "description": "Move SL to entry price"},
            {"id": "pos_trailing", "title": "Trailing Stop", "description": "Set trailing stop"},
            {"id": "pos_back", "title": "Back", "description": "Return to main menu"},
        ]
    }])

def send_alert_menu(to):
    def tag(k): return "ON" if ALERT_CFG.get(k) else "OFF"
    wa.send_list(to, "*ALERTS*\nTap to toggle ON/OFF", "View Alerts", [{
        "title": "Alerts",
        "rows": [
            {"id": "alert_trade_opened", "title": f"Trade Opened [{tag('trade_opened')}]"},
            {"id": "alert_trade_closed", "title": f"Trade Closed [{tag('trade_closed')}]"},
            {"id": "alert_tp_hit", "title": f"TP Hit [{tag('tp_hit')}]"},
            {"id": "alert_sl_hit", "title": f"SL Hit [{tag('sl_hit')}]"},
            {"id": "alert_connection_lost", "title": f"Connection Lost [{tag('connection_lost')}]"},
            {"id": "alert_back", "title": "Back", "description": "Return to main menu"},
        ]
    }])

def send_positions_list(to, action_prefix):
    """Build and send a list of open positions for selection."""
    positions = get_positions()
    if not positions:
        wa.send_text(to, "No open positions.")
        send_pos_menu(to)
        return None
    rows = []
    for p in positions[:10]:
        rows.append({
            "id": f"{action_prefix}_{p['ticket']}",
            "title": f"#{p['ticket']} {p['symbol']}",
            "description": f"{p['type']} {p['volume']} P/L: {p['profit']:.2f}",
        })
    wa.send_list(to, "*Select a Position*", "Select", [{"title": "Positions", "rows": rows}])
    return positions

# ═══════════════════════════════════════════════════════════════════════
#  MESSAGE HANDLER
# ═══════════════════════════════════════════════════════════════════════

def process_message(sender: str, msg_id: str, body: str):
    """Route incoming message based on session state."""
    wa.mark_read(msg_id)
    s = S(sender)
    state = s["state"]
    d = s["data"]
    low = body.lower().strip()

    # ── Global reset ─────────────────────────────────────────────────
    if low in ("menu", "home", "hi", "start", "reset"):
        reset(sender)
        send_main_menu(sender)
        return

    # ── MAIN MENU ────────────────────────────────────────────────────
    if state == "MAIN":
        if body == "menu_trade":
            s["state"] = "T_SYM"
            send_symbol_menu(sender)
        elif body == "menu_risk":
            s["state"] = "RISK"
            send_risk_menu(sender)
        elif body == "menu_status":
            st = get_status()
            if st:
                wa.send_text(sender,
                    f"*MT5 STATUS*\n"
                    f"Status: Connected\n"
                    f"Balance: {st['balance']:.2f}\n"
                    f"Equity: {st['equity']:.2f}\n"
                    f"Open Trades: {st['positions']}\n"
                    f"Floating P/L: {st['profit']:.2f}\n"
                    f"Margin Level: {st['margin_level']:.1f}%"
                )
            else:
                wa.send_text(sender, "MT5 Status: DISCONNECTED")
            send_main_menu(sender)
        elif body == "menu_pos":
            s["state"] = "POS"
            send_pos_menu(sender)
        elif body == "menu_alerts":
            s["state"] = "ALERT"
            send_alert_menu(sender)
        else:
            send_main_menu(sender)
        return

    # ── TRADE FLOW ───────────────────────────────────────────────────
    if state == "T_SYM":
        if body.startswith("sym_"):
            sym = body.replace("sym_", "")
            if sym == "custom":
                s["state"] = "T_SYM_CUSTOM"
                wa.send_text(sender, "Type the symbol name (e.g. NAS100):")
            else:
                d["symbol"] = sym
                s["state"] = "T_ORD"
                send_order_menu(sender, sym)
        else:
            send_symbol_menu(sender)
        return

    if state == "T_SYM_CUSTOM":
        d["symbol"] = body.upper()
        s["state"] = "T_ORD"
        send_order_menu(sender, d["symbol"])
        return

    if state == "T_ORD":
        order_map = {
            "ord_buy": "Buy", "ord_sell": "Sell",
            "ord_buy_limit": "Buy Limit", "ord_sell_limit": "Sell Limit",
            "ord_buy_stop": "Buy Stop", "ord_sell_stop": "Sell Stop",
        }
        if body in order_map:
            d["order"] = order_map[body]
            s["state"] = "T_LOT"
            wa.send_text(sender, f"Order: *{d['order']}*\n\nEnter Lot Size (e.g. 0.10):")
        else:
            send_order_menu(sender, d.get("symbol", ""))
        return

    if state == "T_LOT":
        try:
            d["lot"] = round(float(body), 2)
            s["state"] = "T_SL"
            wa.send_text(sender, "Enter Stop Loss in pips (0 = auto):")
        except ValueError:
            wa.send_text(sender, "Invalid. Enter lot size (e.g. 0.10):")
        return

    if state == "T_SL":
        try:
            d["sl"] = float(body)
            s["state"] = "T_TP"
            wa.send_text(sender, "Enter Take Profit in pips (0 = auto):")
        except ValueError:
            wa.send_text(sender, "Invalid. Enter SL in pips:")
        return

    if state == "T_TP":
        try:
            d["tp"] = float(body)
            s["state"] = "T_CONFIRM"
            send_confirm(sender, d)
        except ValueError:
            wa.send_text(sender, "Invalid. Enter TP in pips:")
        return

    if state == "T_CONFIRM":
        if body == "confirm_yes":
            ok, info = execute_trade(d["symbol"], d["order"], d["lot"], d["sl"], d["tp"])
            reset(sender)
            if ok:
                wa.send_text(sender, f"Trade Executed!\n{d['order']} {d['lot']} {d['symbol']}\n{info}")
            else:
                wa.send_text(sender, f"Trade Failed: {info}")
            send_main_menu(sender)
        elif body == "confirm_no":
            reset(sender)
            wa.send_text(sender, "Trade cancelled.")
            send_main_menu(sender)
        else:
            send_confirm(sender, d)
        return

    # ── RISK FLOW ────────────────────────────────────────────────────
    if state == "RISK":
        if body == "risk_back":
            reset(sender)
            send_main_menu(sender)
        elif body.startswith("risk_"):
            key = body.replace("risk_", "")
            if key in RISK:
                d["risk_key"] = key
                s["state"] = "RISK_SET"
                wa.send_text(sender, f"Enter new value for *{key}*:")
            else:
                send_risk_menu(sender)
        else:
            send_risk_menu(sender)
        return

    if state == "RISK_SET":
        try:
            key = d["risk_key"]
            val = float(body)
            if key in ("layer_count", "max_open_trades"):
                val = int(val)
            RISK[key] = val
            save_risk(RISK)
            s["state"] = "RISK"
            wa.send_text(sender, f"Updated *{key}* = {val}")
            send_risk_menu(sender)
        except ValueError:
            wa.send_text(sender, "Invalid number. Try again:")
        return

    # ── POSITION CONTROL FLOW ────────────────────────────────────────
    if state == "POS":
        if body == "pos_back":
            reset(sender)
            send_main_menu(sender)
        elif body == "pos_view":
            positions = get_positions()
            if not positions:
                wa.send_text(sender, "No open positions.")
            else:
                lines = ["*OPEN POSITIONS*"]
                for p in positions:
                    lines.append(
                        f"#{p['ticket']} {p['symbol']} {p['type']} "
                        f"{p['volume']} @ {p['price_open']:.5f} "
                        f"P/L: {p['profit']:.2f}"
                    )
                wa.send_text(sender, "\n".join(lines))
            send_pos_menu(sender)
        elif body == "pos_close_one":
            s["state"] = "POS_CLOSE"
            send_positions_list(sender, "close")
        elif body == "pos_close_all":
            closed, total = close_all_positions()
            wa.send_text(sender, f"Closed {closed}/{total} positions.")
            send_pos_menu(sender)
        elif body == "pos_modify":
            s["state"] = "POS_MOD"
            send_positions_list(sender, "mod")
        elif body == "pos_breakeven":
            s["state"] = "POS_BE"
            send_positions_list(sender, "be")
        elif body == "pos_trailing":
            wa.send_text(sender, "Trailing Stop: Coming soon.")
            send_pos_menu(sender)
        else:
            send_pos_menu(sender)
        return

    if state == "POS_CLOSE" and body.startswith("close_"):
        ticket = int(body.replace("close_", ""))
        ok, info = close_position(ticket)
        wa.send_text(sender, f"{'Closed' if ok else 'Failed'}: {info}")
        s["state"] = "POS"
        send_pos_menu(sender)
        return

    if state == "POS_MOD" and body.startswith("mod_"):
        d["mod_ticket"] = int(body.replace("mod_", ""))
        s["state"] = "POS_MOD_SL"
        wa.send_text(sender, f"Modifying #{d['mod_ticket']}\nEnter new SL price (0 = no change):")
        return

    if state == "POS_MOD_SL":
        try:
            d["new_sl"] = float(body)
            s["state"] = "POS_MOD_TP"
            wa.send_text(sender, "Enter new TP price (0 = no change):")
        except ValueError:
            wa.send_text(sender, "Invalid. Enter SL price:")
        return

    if state == "POS_MOD_TP":
        try:
            ok, info = modify_sl_tp(d["mod_ticket"], d["new_sl"], float(body))
            wa.send_text(sender, f"{'Modified' if ok else 'Failed'}: {info}")
        except ValueError:
            wa.send_text(sender, "Invalid. Enter TP price:")
            return
        s["state"] = "POS"
        send_pos_menu(sender)
        return

    if state == "POS_BE" and body.startswith("be_"):
        ticket = int(body.replace("be_", ""))
        ok, info = set_breakeven(ticket)
        wa.send_text(sender, f"{'Breakeven set' if ok else 'Failed'}: {info}")
        s["state"] = "POS"
        send_pos_menu(sender)
        return

    # ── ALERTS FLOW ──────────────────────────────────────────────────
    if state == "ALERT":
        if body == "alert_back":
            reset(sender)
            send_main_menu(sender)
        elif body.startswith("alert_"):
            key = body.replace("alert_", "")
            if key in ALERT_CFG:
                ALERT_CFG[key] = not ALERT_CFG[key]
                status = "ON" if ALERT_CFG[key] else "OFF"
                wa.send_text(sender, f"*{key}* is now *{status}*")
            send_alert_menu(sender)
        else:
            send_alert_menu(sender)
        return

    # ── Fallback ─────────────────────────────────────────────────────
    reset(sender)
    send_main_menu(sender)


# ═══════════════════════════════════════════════════════════════════════
#  FLASK WEBHOOK
# ═══════════════════════════════════════════════════════════════════════
app = Flask(__name__)

@app.route("/webhook", methods=["GET"])
def verify():
    """WhatsApp Cloud API webhook verification."""
    mode = request.args.get("hub.mode")
    token = request.args.get("hub.verify_token")
    challenge = request.args.get("hub.challenge")
    if mode == "subscribe" and token == VERIFY_TOKEN:
        log.info("Webhook verified!")
        return challenge, 200
    return "Forbidden", 403

@app.route("/webhook", methods=["POST"])
def webhook():
    """Receive incoming WhatsApp messages."""
    data = request.get_json(silent=True)
    if not data:
        return "OK", 200

    try:
        entry = data.get("entry", [{}])[0]
        changes = entry.get("changes", [{}])[0]
        value = changes.get("value", {})
        messages = value.get("messages", [])

        for msg in messages:
            sender = msg.get("from", "")
            msg_id = msg.get("id", "")
            msg_type = msg.get("type", "")

            # Security check
            if ALLOWED_NUMBERS and sender not in ALLOWED_NUMBERS:
                log.warning(f"Blocked: {sender}")
                continue

            # Extract message body based on type
            body = ""
            if msg_type == "text":
                body = msg.get("text", {}).get("body", "")
            elif msg_type == "interactive":
                interactive = msg.get("interactive", {})
                itype = interactive.get("type", "")
                if itype == "button_reply":
                    body = interactive.get("button_reply", {}).get("id", "")
                elif itype == "list_reply":
                    body = interactive.get("list_reply", {}).get("id", "")

            if body:
                log.info(f"MSG {sender}: {body}")
                process_message(sender, msg_id, body)

    except Exception as e:
        log.error(f"Webhook error: {e}", exc_info=True)

    return "OK", 200


# ═══════════════════════════════════════════════════════════════════════
#  ENTRY POINT
# ═══════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    print()
    print("=" * 60)
    print("  WhatsApp MT5 Interactive Bot  |  Port 5000")
    print("  Using WhatsApp Cloud API (buttons + lists)")
    print("=" * 60)
    print(f"  Verify Token : {VERIFY_TOKEN}")
    print(f"  Webhook URL  : https://YOUR_NGROK/webhook")
    print("=" * 60)
    app.run(host="0.0.0.0", port=5000, debug=False)
