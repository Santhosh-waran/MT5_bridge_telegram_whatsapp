# -*- coding: utf-8 -*-
"""
MT5 helper functions — robust symbol resolution, auto-reconnect,
filling-mode fallback, and detailed error reporting.
"""
import time
import MetaTrader5 as mt5
import logging

log = logging.getLogger(__name__)

MAGIC       = 202501
_MAX_RETRY  = 3          # reconnect attempts
_RETRY_WAIT = 1.5        # seconds between retries

# ═══════════════════════════════════════════════════════════════════════
#  CONNECTION
# ═══════════════════════════════════════════════════════════════════════
def ensure_connected() -> bool:
    """Ensure MT5 terminal is alive; retry up to _MAX_RETRY times."""
    for attempt in range(1, _MAX_RETRY + 1):
        if mt5.terminal_info() is not None:
            return True
        log.warning(f"MT5 not connected — attempt {attempt}/{_MAX_RETRY}")
        if mt5.initialize():
            log.info("MT5 re-connected successfully.")
            return True
        time.sleep(_RETRY_WAIT)
    log.error(f"MT5 connection failed after {_MAX_RETRY} attempts: {mt5.last_error()}")
    return False


# ═══════════════════════════════════════════════════════════════════════
#  SYMBOL RESOLUTION
# ═══════════════════════════════════════════════════════════════════════
# Common broker suffixes — extend if your broker uses different ones
# .m is listed first — this broker uses XAUUSD.m, EURUSD.m etc.
_SUFFIXES = [".m", "", ".c", ".r", "m", "pro", ".pro", ".ecn", "z", ".z", "+", "-"]

def resolve_symbol(raw: str) -> str | None:
    """
    Find the exact broker symbol name for a user-typed symbol.
    Tries the raw name first, then common broker suffixes.
    Enables the symbol in MarketWatch automatically.
    Returns None if not found at all.
    """
    if not ensure_connected():
        return None

    candidates = [raw.upper()] + [raw.upper() + s for s in _SUFFIXES if s]

    for sym in candidates:
        info = mt5.symbol_info(sym)
        if info is not None:
            if not info.visible:
                mt5.symbol_select(sym, True)
                time.sleep(0.1)          # give terminal a moment
            log.info(f"Symbol resolved: {raw!r} → {sym!r}")
            return sym

    # Last-ditch: search all available symbols for partial match
    all_syms = mt5.symbols_get()
    if all_syms:
        raw_up = raw.upper()
        for s in all_syms:
            if s.name.upper().startswith(raw_up):
                if not s.visible:
                    mt5.symbol_select(s.name, True)
                    time.sleep(0.1)
                log.info(f"Symbol fuzzy-matched: {raw!r} → {s.name!r}")
                return s.name

    log.error(f"Symbol not found on this broker: {raw!r}")
    return None


def _get_filling_mode(symbol: str) -> int:
    """
    Return ORDER_FILLING_FOK for this broker (fixes error 10030).
    Falls back to IOC or RETURN only if FOK is not in the symbol flags.
    """
    info = mt5.symbol_info(symbol)
    if info is None:
        return mt5.ORDER_FILLING_FOK          # default to FOK
    filling_flags = info.filling_mode         # bitmask
    # FOK = 1, IOC = 2, RETURN = 4
    if filling_flags & 1:                     # FOK supported
        return mt5.ORDER_FILLING_FOK
    if filling_flags & 2:                     # IOC supported
        return mt5.ORDER_FILLING_IOC
    return mt5.ORDER_FILLING_RETURN           # exchange/return mode


# ═══════════════════════════════════════════════════════════════════════
#  PIP VALUE
# ═══════════════════════════════════════════════════════════════════════
def get_pip_value(symbol: str, lot: float = 1.0) -> float:
    """
    Return the $ value of 1 pip for the given symbol and lot size.
    Uses MT5 tick value data for accuracy.
    Returns 10.0 as safe fallback.
    """
    broker_sym = resolve_symbol(symbol)
    if not broker_sym:
        return 10.0
    info = mt5.symbol_info(broker_sym)
    if not info or info.trade_tick_size == 0:
        return 10.0
    pip_size  = info.point * 10 if info.digits in (3, 5) else info.point
    pip_value = info.trade_tick_value * (pip_size / info.trade_tick_size) * lot
    return round(max(pip_value, 0.001), 6)


# ═══════════════════════════════════════════════════════════════════════
#  ACCOUNT STATUS
# ═══════════════════════════════════════════════════════════════════════
def get_status() -> dict | None:
    """Return account status dict, or None if disconnected."""
    if not ensure_connected():
        return None
    info = mt5.account_info()
    if not info:
        return None
    return {
        "balance":      info.balance,
        "equity":       info.equity,
        "profit":       info.profit,
        "margin":       info.margin,
        "margin_level": info.margin_level if info.margin_level else 0.0,
        "positions":    mt5.positions_total(),
        "orders":       mt5.orders_total(),
        "currency":     info.currency,
        "server":       info.server,
        "leverage":     info.leverage,
    }


# ═══════════════════════════════════════════════════════════════════════
#  OPEN POSITIONS
# ═══════════════════════════════════════════════════════════════════════
def get_positions() -> list[dict]:
    """Return list of open position dicts."""
    if not ensure_connected():
        return []
    positions = mt5.positions_get()
    if positions is None:
        return []
    return [
        {
            "ticket":     p.ticket,
            "symbol":     p.symbol,
            "type":       "BUY" if p.type == 0 else "SELL",
            "volume":     p.volume,
            "price_open": p.price_open,
            "price_cur":  p.price_current,
            "sl":         p.sl,
            "tp":         p.tp,
            "profit":     p.profit,
            "magic":      p.magic,
            "comment":    p.comment,
        }
        for p in positions
    ]


# ═══════════════════════════════════════════════════════════════════════
#  EXECUTE TRADE
# ═══════════════════════════════════════════════════════════════════════
def execute_trade(
    symbol: str,
    order_type: str,
    lot: float,
    sl: float,
    tp: float,
    price: float = 0.0,        # required for pending orders
) -> tuple[bool, str]:
    """
    Execute a trade on MT5.
    sl / tp are in PIPS for market orders; absolute price for pending.
    Returns (success, message).
    """
    if not ensure_connected():
        return False, "❌ MT5 not connected — please open MetaTrader 5"

    # ── Resolve symbol ────────────────────────────────────────────
    broker_sym = resolve_symbol(symbol)
    if broker_sym is None:
        # Give user the full list of available symbols containing the keyword
        all_syms = mt5.symbols_get()
        hint = ""
        if all_syms:
            matches = [s.name for s in all_syms if symbol.upper() in s.name.upper()][:8]
            if matches:
                hint = "\n\nDid you mean: " + ", ".join(f"`{m}`" for m in matches)
        return False, f"❌ Symbol *{symbol}* not found on this broker.{hint}"

    sym_info = mt5.symbol_info(broker_sym)
    tick     = mt5.symbol_info_tick(broker_sym)
    if tick is None:
        return False, f"❌ No tick data for *{broker_sym}* — is market open?"

    digits   = sym_info.digits
    point    = sym_info.point
    pip_size = point * 10 if digits in (3, 5) else point
    filling  = _get_filling_mode(broker_sym)

    # ── Map order type ────────────────────────────────────────────
    is_buy = "Buy" in order_type
    type_map = {
        "Buy":        (mt5.ORDER_TYPE_BUY,        mt5.TRADE_ACTION_DEAL,    tick.ask),
        "Sell":       (mt5.ORDER_TYPE_SELL,       mt5.TRADE_ACTION_DEAL,    tick.bid),
        "Buy Limit":  (mt5.ORDER_TYPE_BUY_LIMIT,  mt5.TRADE_ACTION_PENDING, price or tick.ask),
        "Sell Limit": (mt5.ORDER_TYPE_SELL_LIMIT, mt5.TRADE_ACTION_PENDING, price or tick.bid),
        "Buy Stop":   (mt5.ORDER_TYPE_BUY_STOP,   mt5.TRADE_ACTION_PENDING, price or tick.ask),
        "Sell Stop":  (mt5.ORDER_TYPE_SELL_STOP,  mt5.TRADE_ACTION_PENDING, price or tick.bid),
    }
    if order_type not in type_map:
        return False, f"❌ Invalid order type: {order_type}"

    mt5_type, action, fill_price = type_map[order_type]

    # ── SL / TP ──────────────────────────────────────────────────
    # Market orders  : sl/tp are pips → convert to absolute price
    # Pending orders : sl/tp are already absolute prices (0 = no SL/TP)
    sl_price = tp_price = 0.0
    if action == mt5.TRADE_ACTION_DEAL:
        if sl > 0:
            sl_price = round(fill_price - sl * pip_size if is_buy
                             else fill_price + sl * pip_size, digits)
        if tp > 0:
            tp_price = round(fill_price + tp * pip_size if is_buy
                             else fill_price - tp * pip_size, digits)
    else:
        sl_price = round(sl, digits) if sl > 0 else 0.0
        tp_price = round(tp, digits) if tp > 0 else 0.0

    # ── Build request (omit sl/tp when zero → no SL/TP on broker) ─
    req = {
        "action":       action,
        "symbol":       broker_sym,
        "volume":       round(lot, 2),
        "type":         mt5_type,
        "price":        round(fill_price, digits),
        "deviation":    30,
        "magic":        MAGIC,
        "comment":      "TG_Bot",
        "type_time":    mt5.ORDER_TIME_GTC,
        "type_filling": filling,
    }
    if sl_price > 0:
        req["sl"] = sl_price
    if tp_price > 0:
        req["tp"] = tp_price


    log.info(f"order_send request: {req}")
    result = mt5.order_send(req)

    if result is None:
        err = mt5.last_error()
        log.error(f"order_send returned None: {err}")
        return False, f"❌ order_send failed: {err}"

    if result.retcode == mt5.TRADE_RETCODE_DONE:
        sl_str = f"{sl_price:.{digits}f}" if sl_price else "none"
        tp_str = f"{tp_price:.{digits}f}" if tp_price else "none"
        return True, (
            f"✅ #{result.order}\n"
            f"Symbol: `{broker_sym}`\n"
            f"Price: `{fill_price:.{digits}f}`\n"
            f"SL: `{sl_str}`\n"
            f"TP: `{tp_str}`"
        )

    # Retcode errors — friendly messages
    friendly = {
        10006: "Request rejected by broker",
        10014: "Invalid lot size for this symbol",
        10015: "Invalid price",
        10016: "Invalid SL or TP price",
        10018: "Market is closed",
        10019: "Not enough money",
        10024: "Too many requests — wait a moment",
        10025: "No changes in request",
        10030: "Broker does not allow this action",
    }
    msg = friendly.get(result.retcode, result.comment or "Unknown error")
    log.error(f"Trade failed retcode={result.retcode}: {result.comment}")
    return False, f"❌ Trade failed ({result.retcode}): {msg}"


# ═══════════════════════════════════════════════════════════════════════
#  CLOSE POSITION
# ═══════════════════════════════════════════════════════════════════════
def close_position(ticket: int) -> tuple[bool, str]:
    """Close a single position by ticket number."""
    if not ensure_connected():
        return False, "MT5 not connected"

    pos = mt5.positions_get(ticket=ticket)
    if not pos:
        return False, f"Position #{ticket} not found"
    p = pos[0]

    tick = mt5.symbol_info_tick(p.symbol)
    if not tick:
        return False, f"No tick for {p.symbol}"

    filling      = _get_filling_mode(p.symbol)
    close_price  = tick.bid if p.type == 0 else tick.ask
    close_type   = mt5.ORDER_TYPE_SELL if p.type == 0 else mt5.ORDER_TYPE_BUY

    req = {
        "action":       mt5.TRADE_ACTION_DEAL,
        "position":     ticket,
        "symbol":       p.symbol,
        "volume":       p.volume,
        "type":         close_type,
        "price":        close_price,
        "deviation":    30,
        "magic":        MAGIC,
        "comment":      "TG_Close",
        "type_time":    mt5.ORDER_TIME_GTC,
        "type_filling": filling,
    }
    result = mt5.order_send(req)
    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        return True, f"Closed #{ticket} @ {close_price}"
    return False, f"Failed ({result.retcode if result else '?'}): {result.comment if result else 'Unknown'}"


def close_all_positions() -> tuple[int, int]:
    """Close every open position. Returns (closed_count, total_count)."""
    positions = get_positions()
    closed = sum(1 for p in positions if close_position(p["ticket"])[0])
    return closed, len(positions)


# ═══════════════════════════════════════════════════════════════════════
#  MODIFY SL/TP
# ═══════════════════════════════════════════════════════════════════════
def modify_sl_tp(ticket: int, new_sl: float, new_tp: float) -> tuple[bool, str]:
    """Modify SL/TP of an existing position (absolute prices)."""
    if not ensure_connected():
        return False, "MT5 not connected"

    pos = mt5.positions_get(ticket=ticket)
    if not pos:
        return False, f"Position #{ticket} not found"
    p        = pos[0]
    sym_info = mt5.symbol_info(p.symbol)
    digits   = sym_info.digits if sym_info else 5

    req = {
        "action":   mt5.TRADE_ACTION_SLTP,
        "position": ticket,
        "symbol":   p.symbol,
        "sl":       round(new_sl, digits),
        "tp":       round(new_tp, digits),
    }
    result = mt5.order_send(req)
    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        return True, f"SL/TP updated on #{ticket}"
    return False, f"Failed ({result.retcode if result else '?'}): {result.comment if result else 'Unknown'}"


# ═══════════════════════════════════════════════════════════════════════
#  BREAKEVEN
# ═══════════════════════════════════════════════════════════════════════
def set_breakeven(ticket: int) -> tuple[bool, str]:
    """Move SL to the entry price (breakeven)."""
    if not ensure_connected():
        return False, "MT5 not connected"
    pos = mt5.positions_get(ticket=ticket)
    if not pos:
        return False, "Position not found"
    p = pos[0]
    ok, msg = modify_sl_tp(ticket, p.price_open, p.tp)
    return ok, msg


# ═══════════════════════════════════════════════════════════════════════
#  PRICE FEED
# ═══════════════════════════════════════════════════════════════════════
def get_price(symbol: str) -> float | None:
    """
    Return the current mid-price for a symbol.
    Auto-resolves broker suffix (XAUUSD → XAUUSD.m etc.).
    Returns None if unavailable.
    """
    if not ensure_connected():
        return None
    broker_sym = resolve_symbol(symbol)
    if broker_sym is None:
        return None
    tick = mt5.symbol_info_tick(broker_sym)
    if tick is None:
        return None
    return round((tick.bid + tick.ask) / 2, mt5.symbol_info(broker_sym).digits)


# ═══════════════════════════════════════════════════════════════════════
#  MARTINGALE
# ═══════════════════════════════════════════════════════════════════════

# Standard compounding table (2× multiplier)
MARTINGALE_TABLE = {
    2: {"total_mult": 3,   "risk": "Conservative"},
    3: {"total_mult": 7,   "risk": "Moderate"},
    4: {"total_mult": 15,  "risk": "Aggressive"},
    5: {"total_mult": 31,  "risk": "Very Aggressive"},
    6: {"total_mult": 63,  "risk": "Extreme"},
    7: {"total_mult": 127, "risk": "Max Risk"},
}

def get_recommended_layers(balance: float) -> int:
    """Suggest safe layer count based on account balance."""
    if balance < 300:   return 2
    if balance < 700:   return 3
    if balance < 2000:  return 4
    if balance < 8000:  return 5
    if balance < 20000: return 6
    return 7

def martingale_summary(base_lot: float, layers: int, distance: int,
                       multiplier: float = 2.0) -> str:
    """Return a text compounding table for display in Telegram."""
    rows = ["*Layer | Lot    | Total Lots*"]
    total = 0.0
    for i in range(layers):
        lot = round(base_lot * (multiplier ** i), 2)
        total = round(total + lot, 2)
        rows.append(f"  `{i+1}`.   `{lot:.2f}`   →  `{total:.2f}`")
    info = MARTINGALE_TABLE.get(layers, {})
    rows.append(f"\nRisk level: *{info.get('risk','?')}*")
    rows.append(f"Dist between layers: `{distance}` pips")
    return "\n".join(rows)

def execute_martingale(
    symbol: str,
    order_type: str,
    base_lot: float,
    sl_pips: float,
    tp_pips: float,
    layers: int,
    distance: int,
    multiplier: float = 2.0,
    base_price: float = 0.0,
) -> list[tuple[int, float, bool, str]]:
    """
    Execute base market trade + (layers-1) Buy/Sell Limit pending orders.

    SL logic:
    - sl_pips is the risk in pips relative to Layer 1 ENTRY price.
    - Absolute SL price is calculated once from Layer-1 entry.
    - ALL layers share the same absolute SL price level.
    - TP is calculated the same way (absolute price from Layer-1 entry).

    Returns list of (layer_num, lot, success, message).
    """
    results = []

    # ── Resolve symbol early so we can compute absolute prices ────
    if not ensure_connected():
        return [(1, base_lot, False, "❌ MT5 not connected")]
    broker_sym = resolve_symbol(symbol)
    if broker_sym is None:
        return [(1, base_lot, False, f"❌ Symbol {symbol!r} not found")]
    sym_info = mt5.symbol_info(broker_sym)
    tick     = mt5.symbol_info_tick(broker_sym)
    if not sym_info or not tick:
        return [(1, base_lot, False, "❌ No market data")]

    digits   = sym_info.digits
    pip_size = sym_info.point * 10 if digits in (3, 5) else sym_info.point
    is_buy   = "Buy" in order_type

    # Layer-1 reference entry price (ask for buy, bid for sell)
    ref_price = base_price if base_price > 0 else (tick.ask if is_buy else tick.bid)

    # ── Compute ABSOLUTE SL / TP once from Layer-1 entry ──────────
    if sl_pips > 0:
        sl_abs = round(ref_price - sl_pips * pip_size, digits) if is_buy \
                 else round(ref_price + sl_pips * pip_size, digits)
    else:
        sl_abs = 0.0

    if tp_pips > 0:
        tp_abs = round(ref_price + tp_pips * pip_size, digits) if is_buy \
                 else round(ref_price - tp_pips * pip_size, digits)
    else:
        tp_abs = 0.0

    log.info(f"MG base entry={ref_price:.{digits}f}  "
             f"sl_pips={sl_pips} sl_abs={sl_abs}  "
             f"tp_pips={tp_pips} tp_abs={tp_abs}")

    # ── Layer 1 — market order (pips SL/TP) ──────────────────────
    ok, info = execute_trade(symbol, order_type, base_lot,
                             sl_pips, tp_pips, base_price)
    results.append((1, base_lot, ok, info))
    if not ok:
        return results

    # ── Layers 2..N — pending orders, absolute SL/TP ──────────────
    for i in range(1, layers):
        layer_lot  = max(round(base_lot * (multiplier ** i), 2), sym_info.volume_min)
        # Each layer is placed (i * distance) pips away from Layer-1 entry
        pip_offset = i * distance * pip_size

        if is_buy:
            layer_price = round(ref_price - pip_offset, digits)
            layer_type  = "Buy Limit"
        else:
            layer_price = round(ref_price + pip_offset, digits)
            layer_type  = "Sell Limit"

        # Pass 0 for SL/TP when not set — execute_trade omits them cleanly
        ok2, info2 = execute_trade(
            symbol, layer_type, layer_lot,
            sl_abs, tp_abs,
            layer_price
        )
        results.append((i + 1, layer_lot, ok2, info2))
        log.info(
            f"MG L{i+1}: {layer_type} {layer_lot:.2f}lot "
            f"@ {layer_price:.{digits}f}  SL={sl_abs or 'none'}  "
            f"TP={tp_abs or 'none'}  ok={ok2}"
        )

    return results
