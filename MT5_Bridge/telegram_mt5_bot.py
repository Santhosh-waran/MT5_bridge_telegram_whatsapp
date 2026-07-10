# -*- coding: utf-8 -*-
"""
Telegram MT5 Interactive Trading Bot — Button Based
Uses python-telegram-bot + MetaTrader5 Python API
"""
import os, json, logging
import MetaTrader5 as mt5
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters, ContextTypes,
)
from mt5_helpers import (
    ensure_connected, get_status, get_positions,
    execute_trade, close_position, close_all_positions,
    modify_sl_tp, set_breakeven, get_price, get_pip_value,
    execute_martingale, get_recommended_layers, martingale_summary,
    MARTINGALE_TABLE,
)

# ═══════════════════ CONFIG ════════════════════════════════════════════
BOT_TOKEN   = os.getenv("TG_BOT_TOKEN", "8677065135:AAHK0XtjZskfowuBMcDWklY5WPVsbK9mXRE")
ALLOWED_IDS = [int(x) for x in os.getenv("TG_ALLOWED", "2132645233").split(",") if x.strip()]
RISK_FILE   = os.path.join(os.path.dirname(os.path.abspath(__file__)), "risk_settings.json")

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s | %(message)s")
log = logging.getLogger(__name__)

# ═══════════════════ MT5 INIT ══════════════════════════════════════════
if not mt5.initialize():
    log.error(f"MT5 init failed: {mt5.last_error()}")
else:
    log.info("MT5 connected!")

# ═══════════════════ SESSION & RISK ════════════════════════════════════
SESSIONS  = {}

# Trade-event notification toggles
ALERT_CFG = {"trade_opened": True, "trade_closed": True,
             "tp_hit": True, "sl_hit": True, "connection_lost": True}

# Price-crossover alerts: { alert_id: {uid, symbol, price, direction, label} }
# direction: "above" | "below"
PRICE_ALERTS: dict[str, dict] = {}
_alert_counter = 0

def _new_alert_id() -> str:
    global _alert_counter
    _alert_counter += 1
    return f"pa{_alert_counter}"

def add_price_alert(uid: int, symbol: str, price: float, direction: str) -> str:
    """Register a new price alert; returns its ID."""
    aid = _new_alert_id()
    PRICE_ALERTS[aid] = {
        "uid": uid, "symbol": symbol.upper(),
        "price": price, "direction": direction,
        "triggered": False,
    }
    log.info(f"Alert {aid} set: {symbol} {direction} {price}")
    return aid

def remove_price_alert(aid: str) -> bool:
    return PRICE_ALERTS.pop(aid, None) is not None

def user_alerts(uid: int) -> list[tuple[str, dict]]:
    return [(aid, a) for aid, a in PRICE_ALERTS.items() if a["uid"] == uid]

def load_risk():
    try:
        with open(RISK_FILE) as f: return json.load(f)
    except Exception:
        return {"fixed_lot": 0.01, "risk_pct": 1.0, "layer_count": 1,
                "layer_distance": 200, "max_daily_loss": 5.0, "max_open_trades": 5}

def save_risk(d):
    with open(RISK_FILE, "w") as f: json.dump(d, f, indent=2)

RISK = load_risk()

def S(uid):
    if uid not in SESSIONS:
        SESSIONS[uid] = {"state": "MAIN", "data": {}}
    return SESSIONS[uid]

def reset(uid):
    SESSIONS[uid] = {"state": "MAIN", "data": {}}

def authorized(uid): return not ALLOWED_IDS or uid in ALLOWED_IDS

# ═══════════════════ LOT & SL/TP STEPS ════════════════════════════════
LOT_STEPS = [0.01, 0.05, 0.10, 0.25, 0.50, 1.00, 2.00, 5.00,
             10.00, 20.00, 50.00]

MG_DIST_STEPS = [50, 100, 200, 300, 500, 750, 1000,
                 1500, 2000, 3000, 5000]

# Per-mode step lists for SL & TP
SL_STEPS = {
    'pips': [10, 25, 50, 100, 200, 300, 500, 750,
             1000, 1500, 2000, 3000, 5000],
    'pct':  [0.5, 1.0, 1.5, 2.0, 3.0, 5.0, 7.0, 10.0],
    'usd':  [10, 25, 50, 100, 200, 500, 1000,
             2000, 3000, 5000],
}
TP_STEPS = {
    'pips': [25, 50, 100, 200, 300, 500, 750, 1000,
             1500, 2000, 3000, 5000],
    'pct':  [1.0, 2.0, 3.0, 5.0, 7.0, 10.0, 15.0, 20.0],
    'usd':  [25, 50, 100, 200, 500, 1000, 2000,
             3000, 5000, 10000],
}
MODE_UNIT = {'pips': 'pips', 'pct': '%', 'usd': '$'}

def step_up(val, steps):
    for s in steps:
        if s > val + 1e-9: return s
    return steps[-1]

def step_down(val, steps):
    for s in reversed(steps):
        if s < val - 1e-9: return s
    return steps[0]

def to_pips(val: float, mode: str, symbol: str, lot: float, balance: float) -> float:
    """Convert SL/TP from its mode unit to pips."""
    if mode == 'pips' or val == 0:
        return val
    pv = get_pip_value(symbol, lot)
    if pv <= 0:
        return val
    if mode == 'usd':
        return round(val / pv, 1)
    if mode == 'pct':
        return round((val / 100.0 * balance) / pv, 1)
    return val

# ── Sub-handler dispatcher ──────────────────────────────────────────────
def _dispatch(handlers: dict, data: str, *args, **kwargs):
    """Try exact match, then prefix match."""
    if data in handlers:
        return handlers[data](*args, **kwargs)
    for pfx, fn in handlers.items():
        if pfx.endswith('*') and data.startswith(pfx[:-1]):
            return fn(*args, **kwargs)
    return None

# ═══════════════════ KEYBOARD BUILDERS ═════════════════════════════════
def kb(rows):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t, callback_data=c) for t, c in row]
        for row in rows
    ])

def main_menu_kb():
    return kb([
        [("📈 Trade", "menu_trade"), ("⚙️ Risk", "menu_risk")],
        [("📊 Status", "menu_status"), ("📂 Positions", "menu_pos")],
        [("🔔 Alerts", "menu_alerts")],
    ])

def symbol_kb():
    return kb([
        [("XAUUSD 🥇", "sym_XAUUSD"), ("EURUSD 💶", "sym_EURUSD")],
        [("GBPUSD 💷", "sym_GBPUSD"), ("USDJPY 💴", "sym_USDJPY")],
        [("BTCUSD ₿", "sym_BTCUSD"), ("✏️ Custom", "sym_custom")],
        [("🔙 Back", "back_main")],
    ])

def order_kb():
    return kb([
        [("🟢 Buy", "ord_buy"),       ("🔴 Sell", "ord_sell")],
        [("🟢 Buy Limit", "ord_buy_limit"), ("🔴 Sell Limit", "ord_sell_limit")],
        [("🟢 Buy Stop",  "ord_buy_stop"),  ("🔴 Sell Stop",  "ord_sell_stop")],
        [("🔙 Back", "back_sym")],
    ])

def lot_kb(lot):
    return kb([
        [("➖ Lot", "lot_down"), (f"📦 {lot:.2f}", "lot_noop"), ("➕ Lot", "lot_up")],
        [("✅ Set Lot", "lot_confirm"), ("🔙 Back", "back_ord")],
    ])

def _mode_row(prefix, mode):
    return [
        (f"{'✓' if mode=='pips' else ''}📐Pips",  f"{prefix}_mode_pips"),
        (f"{'✓' if mode=='pct'  else ''}📉Risk%",  f"{prefix}_mode_pct"),
        (f"{'✓' if mode=='usd'  else ''}💵$Val",   f"{prefix}_mode_usd"),
    ]

def sl_kb(val, mode='pips'):
    unit  = MODE_UNIT[mode]
    disp  = f"{val:.1f}" if mode == 'pct' else str(int(val))
    return kb([
        _mode_row('sl', mode),
        [("➖", "sl_down"), (f"🛑 {disp}{unit}", "sl_noop"), ("➕", "sl_up")],
        [("⏭ Skip", "sl_skip"), ("✅ Set SL", "sl_confirm")],
    ])

def tp_kb(val, mode='pips'):
    unit  = MODE_UNIT[mode]
    disp  = f"{val:.1f}" if mode == 'pct' else str(int(val))
    return kb([
        _mode_row('tp', mode),
        [("➖", "tp_down"), (f"🎯 {disp}{unit}", "tp_noop"), ("➕", "tp_up")],
        [("⏭ Skip", "tp_skip"), ("✅ Set TP", "tp_confirm")],
    ])

def confirm_kb():
    return kb([[("✅ Confirm", "confirm_yes"), ("❌ Cancel", "confirm_no")]])

# ── Martingale step values ──────────────────────────────────────────────
MG_DIST_STEPS = [50, 100, 150, 200, 300, 500, 1000 , 2000, 3000, 4000 ,5000,10000]

def mg_enable_kb():
    """Ask: enable martingale for this trade?"""
    return kb([
        [("📊 Enable Martingale", "mg_yes"), ("⏭ Skip", "mg_no")],
    ])

def mg_layers_kb(base_lot: float, current: int, balance: float):
    """Layer selector with recommendation label."""
    rec = get_recommended_layers(balance) 
    rows = []
    row = []
    for n in range(2, 8):
        info  = MARTINGALE_TABLE.get(n, {})
        total = round(base_lot * ((2 ** n) - 1), 2)
        label = f"{'⭐' if n == rec else ''}{n}L ({info.get('risk','?')[:4]})"
        row.append((label, f"mg_layer_{n}"))
        if len(row) == 2:
            rows.append(row); row = []
    if row: rows.append(row)
    rows.append([(f"⬅ Fewer", "mg_layer_down"), (f"Selected: {current}L", "mg_noop"), ("More ➡", "mg_layer_up")])
    rows.append([("✅ Confirm Layers", "mg_layer_confirm")])
    return kb(rows)

def mg_dist_kb(dist: int):
    return kb([
        [("➖", "mg_dist_down"), (f"📏 {dist} pips", "mg_noop"), ("➕", "mg_dist_up")],
        [("✅ Set Distance", "mg_dist_confirm")],
    ])

def risk_kb():
    R = RISK
    return kb([
        [(f"📦 Lot: {R['fixed_lot']}", "risk_fixed_lot"),
         (f"📉 Risk: {R['risk_pct']}%", "risk_risk_pct")],
        [(f"🔢 Layers: {R['layer_count']}", "risk_layer_count"),
         (f"📏 Dist: {R['layer_distance']}", "risk_layer_distance")],
        [(f"🛑 Max Loss: {R['max_daily_loss']}%", "risk_max_daily_loss"),
         (f"📊 Max Trades: {R['max_open_trades']}", "risk_max_open_trades")],
        [("🔙 Back", "back_main")],
    ])

def pos_kb():
    return kb([
        [("👁 View", "pos_view"),       ("❌ Close One", "pos_close_one")],
        [("❌ Close All", "pos_close_all"), ("✏️ Modify SL/TP", "pos_modify")],
        [("⚖️ Breakeven", "pos_breakeven"), ("📐 Trailing", "pos_trailing")],
        [("🔙 Back", "back_main")],
    ])

def alert_main_kb():
    """Top-level alerts menu."""
    return kb([
        [("🔔 Price Alerts", "alerts_price"), ("📢 Trade Events", "alerts_events")],
        [("🔙 Back", "back_main")],
    ])

def alert_events_kb():
    def tag(k): return "✅" if ALERT_CFG.get(k) else "❌"
    return kb([
        [(f"{tag('trade_opened')} Opened", "alert_trade_opened"),
         (f"{tag('trade_closed')} Closed",  "alert_trade_closed")],
        [(f"{tag('tp_hit')} TP Hit",  "alert_tp_hit"),
         (f"{tag('sl_hit')} SL Hit",  "alert_sl_hit")],
        [(f"{tag('connection_lost')} Conn Lost", "alert_connection_lost")],
        [("🔙 Back", "alerts_back")],
    ])

def price_alerts_kb(uid: int):
    """Show active price alerts + Add / Back buttons."""
    alerts = user_alerts(uid)
    rows = []
    for aid, a in alerts:
        icon = "🔼" if a["direction"] == "above" else "🔽"
        rows.append([
            (f"{icon} {a['symbol']} {a['direction'].upper()} {a['price']}", "pa_noop"),
            ("🗑", f"pa_del_{aid}"),
        ])
    rows.append([("➕ New Alert", "pa_new"), ("🔙 Back", "alerts_back")])
    return kb(rows)

def pa_symbol_kb():
    return kb([
        [("XAUUSD 🥇", "pa_sym_XAUUSD"), ("EURUSD 💶", "pa_sym_EURUSD")],
        [("GBPUSD 💷", "pa_sym_GBPUSD"), ("USDJPY 💴", "pa_sym_USDJPY")],
        [("BTCUSD ₿", "pa_sym_BTCUSD"), ("✏️ Custom",  "pa_sym_custom")],
        [("🔙 Back", "alerts_price")],
    ])

def pa_dir_kb(symbol: str, price: float):
    cur = get_price(symbol)
    cur_str = f"`{cur}`" if cur else "_unavailable_"
    return kb([
        [(f"🔼 Above {price}", f"pa_dir_above"),
         (f"🔽 Below {price}", f"pa_dir_below")],
        [("🔙 Back", "alerts_price")],
    ]), cur_str

def positions_kb(prefix):
    positions = get_positions()
    if not positions: return None, []
    rows = [[(f"#{p['ticket']} {p['symbol']} {p['type']} {p['volume']} P/L:{p['profit']:.2f}",
              f"{prefix}_{p['ticket']}")] for p in positions[:8]]
    rows.append([("🔙 Back", "back_pos")])
    return kb(rows), positions

def _sltp_display(d, key):
    """Human-readable SL or TP for confirm screen."""
    raw  = d.get(f'{key}_raw', 0)
    mode = d.get(f'{key}_mode', 'pips')
    unit = MODE_UNIT.get(mode, 'pips')
    disp = f"{raw:.1f}" if mode == 'pct' else str(int(raw))
    return f"`{disp} {unit}`" if raw else "`skip`"

def confirm_trade_text(d):
    is_pending = d.get('order', '') in ('Buy Limit','Sell Limit','Buy Stop','Sell Stop')
    price_line = f"Price: `{d.get('price', 0):.5f}`\n" if is_pending else ''
    mg = d.get('mg', {})
    mg_line = (
        f"\n📊 *Martingale ON* — {mg['layers']}L @ {mg['dist']}pips"
        f" | {MARTINGALE_TABLE.get(mg['layers'],{}).get('risk','?')}"
    ) if mg.get('enabled') else '\n📊 Martingale: `OFF`'
    return (
        f"📈 *CONFIRM TRADE*\n\n"
        f"Pair: `{d.get('symbol','?')}`\n"
        f"Order: `{d.get('order','?')}`\n"
        f"Lot: `{d.get('lot', 0.01):.2f}`\n"
        f"{price_line}"
        f"SL: {_sltp_display(d, 'sl')}\n"
        f"TP: {_sltp_display(d, 'tp')}"
        f"{mg_line}"
    )

# ═══════════════════ REPLY HELPERS ═════════════════════════════════════
async def reply(update, text, markup=None):
    if update.callback_query:
        try:
            await update.callback_query.edit_message_text(
                text, reply_markup=markup, parse_mode="Markdown")
        except BadRequest as e:
            err = str(e).lower()
            if "message is not modified" in err:
                return   # value at min/max — silently ignore
            # 400 bad request = bad Markdown (e.g. XAUUSD.m, prices with dots)
            # Retry as plain text
            try:
                plain = text.replace("*","").replace("`","").replace("_","")
                await update.callback_query.edit_message_text(
                    plain, reply_markup=markup)
            except Exception:
                pass
        except Exception:
            # Edit failed (e.g. message deleted) — send fresh
            try:
                await update.callback_query.message.reply_text(
                    text, reply_markup=markup, parse_mode="Markdown")
            except BadRequest:
                plain = text.replace("*","").replace("`","").replace("_","")
                await update.callback_query.message.reply_text(
                    plain, reply_markup=markup)
    elif update.message:
        try:
            await update.message.reply_text(
                text, reply_markup=markup, parse_mode="Markdown")
        except BadRequest:
            plain = text.replace("*","").replace("`","").replace("_","")
            await update.message.reply_text(plain, reply_markup=markup)


async def send_fresh(update, context, text, markup=None):
    await context.bot.send_message(
        update.effective_chat.id, text, reply_markup=markup, parse_mode="Markdown")

# ═══════════════════ /start ════════════════════════════════════════════
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not authorized(uid):
        await update.message.reply_text("⛔ Unauthorized."); return
    reset(uid)
    await update.message.reply_text(
        "🤖 *MT5 Trading Bot*\nSelect an option:",
        reply_markup=main_menu_kb(), parse_mode="Markdown")

# ═══════════════════ CALLBACK HANDLER ══════════════════════════════════
async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    uid  = update.effective_user.id
    data = query.data

    if not authorized(uid):
        await query.edit_message_text("⛔ Unauthorized."); return

    s     = S(uid)
    state = s["state"]
    d     = s["data"]

    # ── NOOP (label buttons) ─────────────────────────────────────
    if data in ("lot_noop", "sl_noop", "tp_noop"): return

    # ── BACK BUTTONS ─────────────────────────────────────────────
    if data == "back_main":
        reset(uid)
        await reply(update, "🤖 *MAIN MENU*\nSelect an option:", main_menu_kb()); return
    if data == "back_sym":
        s["state"] = "T_SYM"
        await reply(update, "📈 *Step 1: Select Pair*", symbol_kb()); return
    if data == "back_ord":
        s["state"] = "T_ORD"
        await reply(update,
            f"📈 *Step 2: Order Type*\nPair: *{d.get('symbol','')}*", order_kb()); return
    if data == "back_pos":
        s["state"] = "POS"
        await reply(update, "📂 *POSITION CONTROL*", pos_kb()); return

    # ── MAIN MENU ─────────────────────────────────────────────────
    if data == "menu_trade":
        s["state"] = "T_SYM"
        await reply(update, "📈 *Step 1: Select Pair*", symbol_kb()); return

    if data == "menu_risk":
        s["state"] = "RISK"
        R = RISK
        await reply(update,
            f"⚙️ *RISK SETTINGS*\nLot:`{R['fixed_lot']}` Risk:`{R['risk_pct']}%` "
            f"Layers:`{R['layer_count']}` Dist:`{R['layer_distance']}`",
            risk_kb()); return

    if data == "menu_status":
        st = get_status()
        if st:
            txt = (f"📊 *MT5 STATUS*\n\n🟢 Connected\n"
                   f"💰 Balance: `{st['balance']:.2f} {st.get('currency','')}`\n"
                   f"📊 Equity: `{st['equity']:.2f}`\n"
                   f"📂 Open: `{st['positions']}` | Pending: `{st['orders']}`\n"
                   f"📈 Float P/L: `{st['profit']:.2f}`\n"
                   f"🔒 Margin: `{st['margin_level']:.1f}%`\n"
                   f"🏦 Server: `{st.get('server','')}`\n"
                   f"📐 Leverage: `1:{st.get('leverage','')}`")
        else:
            txt = "📊 *MT5 STATUS*\n\n🔴 DISCONNECTED\nOpen MetaTrader 5 and try again."
        await reply(update, txt, main_menu_kb()); return

    if data == "menu_pos":
        s["state"] = "POS"
        await reply(update, "📂 *POSITION CONTROL*", pos_kb()); return

    if data == "menu_alerts":
        s["state"] = "ALERT"
        await reply(update, "🔔 *ALERTS*", alert_main_kb()); return

    # ── ALERTS NAVIGATION ────────────────────────────────────────
    if data == "alerts_back":
        s["state"] = "ALERT"
        await reply(update, "🔔 *ALERTS*", alert_main_kb()); return

    if data == "alerts_events":
        s["state"] = "ALERT_EVENTS"
        await reply(update, "📢 *TRADE EVENT ALERTS*\nTap to toggle ON/OFF:", alert_events_kb()); return

    if data == "alerts_price":
        s["state"] = "ALERT_PRICE"
        await reply(update,
            "🔔 *PRICE ALERTS*\nFire when price crosses your level.",
            price_alerts_kb(uid)); return

    # ── NEW PRICE ALERT FLOW ─────────────────────────────────────
    if data == "pa_new":
        s["state"] = "PA_SYM"
        await reply(update, "🔔 *New Price Alert*\nSelect symbol:", pa_symbol_kb()); return

    if data == "pa_noop": return

    if data.startswith("pa_del_"):
        aid = data.replace("pa_del_", "")
        remove_price_alert(aid)
        await reply(update, "🗑 Alert removed.", price_alerts_kb(uid)); return

    if data.startswith("pa_sym_"):
        sym = data.replace("pa_sym_", "")
        if sym == "custom":
            s["state"] = "PA_SYM_CUSTOM"
            await reply(update, "✏️ Type the symbol (e.g. `XAUUSD`):")
        else:
            d["pa_symbol"] = sym
            cur = get_price(sym)
            cur_str = f"`{cur}`" if cur else "_unavailable_"
            s["state"] = "PA_PRICE"
            await reply(update,
                f"🔔 *{sym}* — current: {cur_str}\n\nEnter alert *price level*:")
        return

    if data.startswith("pa_dir_"):
        direction = data.replace("pa_dir_", "")   # "above" or "below"
        sym   = d.get("pa_symbol", "")
        price = d.get("pa_price", 0.0)
        aid   = add_price_alert(uid, sym, price, direction)
        s["state"] = "ALERT_PRICE"
        icon  = "🔼" if direction == "above" else "🔽"
        await reply(update,
            f"✅ Alert set!\n{icon} *{sym}* {direction.upper()} `{price}`",
            price_alerts_kb(uid))
        return

    # ── SYMBOL ───────────────────────────────────────────────────
    if data.startswith("sym_"):
        sym = data.replace("sym_", "")
        if sym == "custom":
            s["state"] = "T_SYM_CUSTOM"
            await reply(update, "✏️ Type the symbol (e.g. `NAS100`):"); return
        d["symbol"] = sym
        s["state"]  = "T_ORD"
        await reply(update, f"📈 *Step 2: Order Type*\nPair: *{sym}*", order_kb()); return

    # ── ORDER TYPE ────────────────────────────────────────────────
    ORDER_MAP = {
        "ord_buy": "Buy", "ord_sell": "Sell",
        "ord_buy_limit": "Buy Limit", "ord_sell_limit": "Sell Limit",
        "ord_buy_stop":  "Buy Stop",  "ord_sell_stop":  "Sell Stop",
    }
    if data in ORDER_MAP:
        d["order"]  = ORDER_MAP[data]
        d["lot"]    = RISK.get("fixed_lot", 0.01)
        is_pending  = d["order"] in ("Buy Limit","Sell Limit","Buy Stop","Sell Stop")
        if is_pending:
            s["state"] = "T_PRICE"
            await reply(update,
                f"*{d['order']}* on *{d['symbol']}*\n\n"
                f"Enter pending order *price* (e.g. `1.08500`):")
        else:
            s["state"] = "T_LOT"
            await reply(update,
                f"📦 *Step 3: Lot Size*\nPair: *{d['symbol']}* | Order: *{d['order']}*",
                lot_kb(d["lot"]))
        return

    # ── LOT +/- BUTTONS ──────────────────────────────────────────
    if data == "lot_up":
        d["lot"] = step_up(d.get("lot", 0.01), LOT_STEPS)
        await reply(update,
            f"📦 *Lot Size*\nPair: *{d['symbol']}* | Order: *{d['order']}*",
            lot_kb(d["lot"])); return

    if data == "lot_down":
        d["lot"] = step_down(d.get("lot", 0.01), LOT_STEPS)
        await reply(update,
            f"📦 *Lot Size*\nPair: *{d['symbol']}* | Order: *{d['order']}*",
            lot_kb(d["lot"])); return

    if data == 'lot_confirm':
        d['sl_raw']  = SL_STEPS['pips'][2]   # default 50 pips
        d['sl_mode'] = 'pips'
        d['tp_raw']  = TP_STEPS['pips'][2]   # default 100 pips
        d['tp_mode'] = 'pips'
        s['state']   = 'T_SL'
        await reply(update,
            f"🛑 *Step 4: Stop Loss*\nPair: *{d['symbol']}* | Lot: `{d['lot']:.2f}`",
            sl_kb(d['sl_raw'], 'pips')); return

    # ── SL +/- BUTTONS ────────────────────────────────────────────
    if data == 'sl_up':
        mode = d.get('sl_mode', 'pips')
        d['sl_raw'] = step_up(d.get('sl_raw', 50), SL_STEPS[mode])
        await reply(update, f"🛑 *Stop Loss*\nPair: *{d['symbol']}*",
            sl_kb(d['sl_raw'], mode)); return

    if data == 'sl_down':
        mode = d.get('sl_mode', 'pips')
        d['sl_raw'] = step_down(d.get('sl_raw', 50), SL_STEPS[mode])
        await reply(update, f"🛑 *Stop Loss*\nPair: *{d['symbol']}*",
            sl_kb(d['sl_raw'], mode)); return

    # ── SL mode switch ─────────────────────────────────────────────
    if data.startswith('sl_mode_'):
        mode = data.replace('sl_mode_', '')
        d['sl_mode'] = mode
        d['sl_raw']  = SL_STEPS[mode][2]   # sensible default for new mode
        await reply(update,
            f"🛑 *Stop Loss* — mode: *{MODE_UNIT[mode]}*",
            sl_kb(d['sl_raw'], mode)); return

    if data in ('sl_confirm', 'sl_skip'):
        if data == 'sl_skip': d['sl_raw'] = 0
        mode = d.get('tp_mode', 'pips')
        d['tp_raw'] = TP_STEPS[mode][3]
        s['state']  = 'T_TP'
        sl_disp = _sltp_display(d, 'sl')
        await reply(update,
            f"🎯 *Step 5: Take Profit*\nPair: *{d['symbol']}* | SL: {sl_disp}",
            tp_kb(d['tp_raw'], d.get('tp_mode', 'pips'))); return

    # ── TP +/- & mode ─────────────────────────────────────────────
    if data.startswith('tp_mode_'):
        mode = data.replace('tp_mode_', '')
        d['tp_mode'] = mode
        d['tp_raw']  = TP_STEPS[mode][2]
        await reply(update,
            f"🎯 *Take Profit* — mode: *{MODE_UNIT[mode]}*",
            tp_kb(d['tp_raw'], mode)); return

    if data == 'tp_up':
        mode = d.get('tp_mode', 'pips')
        d['tp_raw'] = step_up(d.get('tp_raw', 100), TP_STEPS[mode])
        await reply(update, f"🎯 *Take Profit*\nPair: *{d['symbol']}*",
            tp_kb(d['tp_raw'], mode)); return

    if data == 'tp_down':
        mode = d.get('tp_mode', 'pips')
        d['tp_raw'] = step_down(d.get('tp_raw', 100), TP_STEPS[mode])
        await reply(update, f"🎯 *Take Profit*\nPair: *{d['symbol']}*",
            tp_kb(d['tp_raw'], mode)); return

    if data in ('tp_confirm', 'tp_skip'):
        if data == 'tp_skip': d['tp_raw'] = 0
        st      = get_status()
        balance = st['balance'] if st else 1000.0
        rec     = get_recommended_layers(balance)
        d['mg'] = {'enabled': False, 'layers': rec, 'dist': 200}
        s['state'] = 'T_MG'
        await reply(update,
            f"📊 *Step 6: Martingale*\n"
            f"Enable auto-layer trading?\n"
            f"Recommended for balance `{balance:.0f}`: *{rec}* layers",
            mg_enable_kb()); return

    # ── MARTINGALE ENABLE / SKIP ──────────────────────────────────
    if data == "mg_no":
        d["mg"]["enabled"] = False
        s["state"] = "T_CONFIRM"
        await reply(update, confirm_trade_text(d), confirm_kb()); return

    if data == "mg_yes":
        st = get_status()
        balance = st["balance"] if st else 1000.0
        s["state"] = "T_MG_LAYERS"
        await reply(update,
            f"📊 *Martingale: Select Layers*\n"
            f"Base lot: `{d['lot']:.2f}` | Balance: `{balance:.0f}`\n"
            f"⭐ = Recommended for your balance\n\n"
            + martingale_summary(d["lot"], d["mg"]["layers"], d["mg"]["dist"]),
            mg_layers_kb(d["lot"], d["mg"]["layers"], balance)); return

    if data == "mg_noop": return

    if data.startswith("mg_layer_") and data != "mg_layer_confirm":
        cmd = data.replace("mg_layer_", "")
        if cmd == "up":
            d["mg"]["layers"] = min(d["mg"]["layers"] + 1, 7)
        elif cmd == "down":
            d["mg"]["layers"] = max(d["mg"]["layers"] - 1, 2)
        else:
            d["mg"]["layers"] = int(cmd)
        st = get_status()
        balance = st["balance"] if st else 1000.0
        await reply(update,
            f"📊 *Layers: {d['mg']['layers']}*\n"
            + martingale_summary(d["lot"], d["mg"]["layers"], d["mg"]["dist"]),
            mg_layers_kb(d["lot"], d["mg"]["layers"], balance)); return

    if data == "mg_layer_confirm":
        s["state"] = "T_MG_DIST"
        await reply(update,
            f"📏 *Martingale: Distance Between Layers*\n"
            f"Layers: `{d['mg']['layers']}` | Lot×2 each layer",
            mg_dist_kb(d["mg"]["dist"])); return

    if data == "mg_dist_up":
        d["mg"]["dist"] = step_up(d["mg"]["dist"], MG_DIST_STEPS)
        await reply(update,
            f"📏 *Layer Distance*", mg_dist_kb(d["mg"]["dist"])); return

    if data == "mg_dist_down":
        d["mg"]["dist"] = step_down(d["mg"]["dist"], MG_DIST_STEPS)
        await reply(update,
            f"📏 *Layer Distance*", mg_dist_kb(d["mg"]["dist"])); return

    if data == "mg_dist_confirm":
        d["mg"]["enabled"] = True
        s["state"] = "T_CONFIRM"
        await reply(update, confirm_trade_text(d), confirm_kb()); return

    # ── CONFIRM TRADE ─────────────────────────────────────────────
    if data == "confirm_yes":
        if not d.get("symbol") or not d.get("order") or not d.get("lot"):
            reset(uid)
            await reply(update,
                "⚠️ Session expired — please start a new trade.",
                main_menu_kb())
            return

        # Convert SL/TP from their mode (pips / risk% / $) to pips
        st      = get_status()
        balance = st["balance"] if st else 1000.0
        sl_pips = to_pips(d.get("sl_raw", 0), d.get("sl_mode", "pips"),
                          d["symbol"], d["lot"], balance)
        tp_pips = to_pips(d.get("tp_raw", 0), d.get("tp_mode", "pips"),
                          d["symbol"], d["lot"], balance)

        mg = d.get("mg", {})
        if mg.get("enabled") and mg.get("layers", 1) > 1:
            # Martingale: all layers share SL price from Layer-1 entry
            results = execute_martingale(
                d["symbol"], d["order"], d["lot"],
                sl_pips, tp_pips,
                mg["layers"], mg["dist"],
                base_price=d.get("price", 0.0),
            )
            reset(uid)
            lines = [f"📊 *Martingale — {len(results)} layers*\n"]
            for n, lot, ok, info in results:
                lines.append(f"{'✅' if ok else '❌'} L`{n}` {lot:.2f}lot: {info}")
            await reply(update, "\n".join(lines), main_menu_kb())
        else:
            # Normal single trade
            ok, info = execute_trade(
                d["symbol"], d["order"], d["lot"],
                sl_pips, tp_pips, d.get("price", 0.0)
            )
            reset(uid)
            await reply(update,
                f"{'✅ *Trade Executed!*' if ok else '❌ *Trade Failed*'}\n{info}",
                main_menu_kb())
        return

    if data == "confirm_no":
        reset(uid)
        await reply(update, "❌ Trade cancelled.", main_menu_kb()); return

    # ── RISK FLOW ─────────────────────────────────────────────────
    if data.startswith("risk_"):
        key = data.replace("risk_", "")
        if key in RISK:
            d["risk_key"] = key
            s["state"]    = "RISK_SET"
            await reply(update, f"Enter new value for *{key}*\n(current: `{RISK[key]}`):")
        else:
            await reply(update, "⚙️ *RISK SETTINGS*", risk_kb())
        return

    # ── POSITION CONTROL ──────────────────────────────────────────
    if data == "pos_view":
        positions = get_positions()
        if not positions:
            await reply(update, "📂 No open positions.", pos_kb())
        else:
            lines = ["📂 *OPEN POSITIONS*\n"]
            for p in positions:
                lines.append(
                    f"`#{p['ticket']}` {p['symbol']} *{p['type']}* "
                    f"{p['volume']} @ `{p['price_open']:.5f}`\n"
                    f"  SL:`{p['sl']}` TP:`{p['tp']}` P/L:`{p['profit']:.2f}`"
                )
            await reply(update, "\n".join(lines), pos_kb())
        return

    if data == "pos_close_one":
        s["state"] = "POS_CLOSE"
        mkup, _ = positions_kb("close")
        if mkup is None:
            await reply(update, "No open positions.", pos_kb()); s["state"] = "POS"
        else:
            await reply(update, "Select position to *close*:", mkup)
        return

    if data == "pos_close_all":
        closed, total = close_all_positions()
        await reply(update, f"Closed `{closed}/{total}` positions.", pos_kb()); return

    if data == "pos_modify":
        s["state"] = "POS_MOD"
        mkup, _ = positions_kb("mod")
        if mkup is None:
            await reply(update, "No open positions.", pos_kb()); s["state"] = "POS"
        else:
            await reply(update, "Select position to *modify*:", mkup)
        return

    if data == "pos_breakeven":
        s["state"] = "POS_BE"
        mkup, _ = positions_kb("be")
        if mkup is None:
            await reply(update, "No open positions.", pos_kb()); s["state"] = "POS"
        else:
            await reply(update, "Select position for *breakeven*:", mkup)
        return

    if data == "pos_trailing":
        await reply(update, "📐 Trailing Stop: Coming soon.", pos_kb()); return

    if data.startswith("close_"):
        ticket = int(data.replace("close_", ""))
        ok, info = close_position(ticket)
        s["state"] = "POS"
        await reply(update, f"{'✅' if ok else '❌'} {info}", pos_kb()); return

    if data.startswith("mod_"):
        d["mod_ticket"] = int(data.replace("mod_", ""))
        s["state"] = "POS_MOD_SL"
        await reply(update,
            f"Modifying `#{d['mod_ticket']}`\nEnter new *SL price* (0 = no change):")
        return

    if data.startswith("be_"):
        ticket = int(data.replace("be_", ""))
        ok, info = set_breakeven(ticket)
        s["state"] = "POS"
        await reply(update, f"{'✅ Breakeven set' if ok else '❌ Failed'}: {info}", pos_kb())
        return

    # ── TRADE EVENT ALERT TOGGLES ─────────────────────────────────
    if data.startswith("alert_"):
        key = data.replace("alert_", "")
        if key in ALERT_CFG:
            ALERT_CFG[key] = not ALERT_CFG[key]
            await send_fresh(update, context,
                f"*{key}* → *{'ON ✅' if ALERT_CFG[key] else 'OFF ❌'}*")
        await reply(update, "📢 *TRADE EVENT ALERTS*", alert_events_kb()); return

    # ── FALLBACK ──────────────────────────────────────────────────
    reset(uid)
    await reply(update, "🤖 *MAIN MENU*\nSelect an option:", main_menu_kb())


# ═══════════════════ TEXT HANDLER ══════════════════════════════════════
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid  = update.effective_user.id
    if not authorized(uid):
        await update.message.reply_text("⛔ Unauthorized."); return

    body = update.message.text.strip()
    low  = body.lower()

    if low in ("menu", "home", "hi", "start", "reset"):
        reset(uid)
        await update.message.reply_text(
            "🤖 *MAIN MENU*\nSelect an option:",
            reply_markup=main_menu_kb(), parse_mode="Markdown"); return

    s     = S(uid)
    state = s["state"]
    d     = s["data"]

    async def bad(msg):
        await update.message.reply_text(f"❌ {msg}", parse_mode="Markdown")

    # ── PRICE ALERT: custom symbol ────────────────────────────────
    if state == "PA_SYM_CUSTOM":
        d["pa_symbol"] = body.upper()
        cur = get_price(d["pa_symbol"])
        cur_str = f"`{cur}`" if cur else "_unavailable_"
        s["state"] = "PA_PRICE"
        await update.message.reply_text(
            f"🔔 *{d['pa_symbol']}* — current: {cur_str}\n\nEnter alert *price level*:",
            parse_mode="Markdown"); return

    # ── PRICE ALERT: enter price level ────────────────────────────
    if state == "PA_PRICE":
        try:
            d["pa_price"] = float(body)
            sym  = d["pa_symbol"]
            price = d["pa_price"]
            cur  = get_price(sym)
            s["state"] = "PA_DIR"
            cur_str = f"`{cur}`" if cur else "_unavailable_"
            mkup, _ = pa_dir_kb(sym, price)
            await update.message.reply_text(
                f"🔔 *{sym}* current: {cur_str}\nAlert at: `{price}`\n\nFire when price goes:",
                reply_markup=mkup, parse_mode="Markdown")
        except ValueError:
            await bad("Invalid price. Enter like `2350.00`:")
        return

    # Trade custom symbol
    if state == "T_SYM_CUSTOM":
        d["symbol"] = body.upper()
        s["state"]  = "T_ORD"
        await update.message.reply_text(
            f"📈 *Step 2: Order Type*\nPair: *{d['symbol']}*",
            reply_markup=order_kb(), parse_mode="Markdown"); return

    # Pending order price (typed)
    if state == "T_PRICE":
        try:
            d["price"] = float(body)
            d["lot"]   = RISK.get("fixed_lot", 0.01)
            s["state"] = "T_LOT"
            await update.message.reply_text(
                f"📦 *Step 3: Lot Size*\nPair: *{d['symbol']}* | Price: `{d['price']}`",
                reply_markup=lot_kb(d["lot"]), parse_mode="Markdown")
        except ValueError:
            await bad("Invalid price. Enter like `1.08500`:")
        return

    # Risk set (typed value)
    if state == "RISK_SET":
        try:
            key = d["risk_key"]
            val = float(body)
            if key in ("layer_count", "max_open_trades"): val = int(val)
            RISK[key] = val; save_risk(RISK)
            s["state"] = "RISK"
            await update.message.reply_text(
                f"✅ *{key}* = `{val}`\n\n⚙️ *RISK SETTINGS*",
                reply_markup=risk_kb(), parse_mode="Markdown")
        except ValueError:
            await bad("Invalid number. Try again:")
        return

    # Modify SL (position)
    if state == "POS_MOD_SL":
        try:
            d["new_sl"] = float(body); s["state"] = "POS_MOD_TP"
            await update.message.reply_text(
                "Enter new *TP price* (`0` = no change):", parse_mode="Markdown")
        except ValueError:
            await bad("Invalid SL price:")
        return

    # Modify TP (position)
    if state == "POS_MOD_TP":
        try:
            ok, info = modify_sl_tp(d["mod_ticket"], d["new_sl"], float(body))
            s["state"] = "POS"
            await update.message.reply_text(
                f"{'✅ Modified' if ok else '❌ Failed'}: {info}",
                reply_markup=pos_kb(), parse_mode="Markdown")
        except ValueError:
            await bad("Invalid TP price:")
        return

    # Fallback
    reset(uid)
    await update.message.reply_text(
        "🤖 *MAIN MENU*\nSelect an option:",
        reply_markup=main_menu_kb(), parse_mode="Markdown")


# ═══════════════════ PRICE ALERT BACKGROUND JOB ════════════════════════
async def check_price_alerts(context: ContextTypes.DEFAULT_TYPE):
    """
    Runs every 10 s. Fires a Telegram message when a price alert triggers.
    Removes the alert after firing (one-shot).
    """
    to_remove = []
    for aid, a in list(PRICE_ALERTS.items()):
        if a.get("triggered"):
            continue
        cur = get_price(a["symbol"])
        if cur is None:
            continue
        fired = False
        if a["direction"] == "above" and cur >= a["price"]:
            fired = True
        elif a["direction"] == "below" and cur <= a["price"]:
            fired = True
        if fired:
            icon = "🔼" if a["direction"] == "above" else "🔽"
            msg  = (
                f"🔔 *PRICE ALERT TRIGGERED!*\n\n"
                f"{icon} *{a['symbol']}* crossed *{a['direction'].upper()}* `{a['price']}`\n"
                f"Current price: `{cur}`"
            )
            try:
                await context.bot.send_message(
                    a["uid"], msg, parse_mode="Markdown")
            except Exception as e:
                log.error(f"Alert send failed: {e}")
            a["triggered"] = True
            to_remove.append(aid)
            log.info(f"Alert {aid} fired: {a['symbol']} {a['direction']} {a['price']} cur={cur}")
    for aid in to_remove:
        PRICE_ALERTS.pop(aid, None)


# ═══════════════════ ENTRY POINT ═══════════════════════════════════════
def main():
    print("=" * 55)
    print("  Telegram MT5 Bot  |  Price Alerts  |  v3")
    print(f"  Allowed: {ALLOWED_IDS or 'ALL'}")
    print("=" * 55)
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    # Price alert polling every 10 seconds
    app.job_queue.run_repeating(check_price_alerts, interval=10, first=5)
    print("Bot running... Ctrl+C to stop.")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
