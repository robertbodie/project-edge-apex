"""Alpaca paper-only broker adapter.

Never accepts a configurable trading URL. This module has no live-order route.
The order payload is deliberately narrow; all inputs must be validated by
an independent risk/strategy gate before calling submit_paper_bracket.
"""
import math
import os

import httpx

PAPER_BASE = "https://paper-api.alpaca.markets"
LIVE_BASE = "https://api.alpaca.markets"


def paper_credentials():
    key = os.getenv("APCA_API_KEY_ID", "").strip()
    secret = os.getenv("APCA_API_SECRET_KEY", "").strip()
    if not key or not secret:
        raise RuntimeError("Alpaca paper credentials not configured")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


def paper_bracket_payload(*, symbol, quantity, entry_limit, stop_price, target_price, client_order_id):
    """Construct a buy-limit bracket with GTC stop and target for paper execution."""
    if not isinstance(symbol, str) or not symbol or len(symbol) > 16 or not all(c.isalnum() or c in ".-" for c in symbol):
        raise ValueError("Invalid stock symbol")
    if type(quantity) is not int or quantity < 1:
        raise ValueError("Quantity must be positive whole shares")
    prices = (entry_limit, stop_price, target_price)
    if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in prices):
        raise ValueError("Prices must be positive finite numbers")
    if not stop_price < entry_limit < target_price:
        raise ValueError("Long bracket must have stop below entry and target above")
    if not isinstance(client_order_id, str) or not client_order_id.startswith("edge-paper-") or len(client_order_id) > 48:
        raise ValueError("Invalid paper-only client order ID")
    return {
        "symbol": symbol.upper(), "qty": str(quantity), "side": "buy",
        "type": "limit", "time_in_force": "gtc", "limit_price": str(entry_limit),
        "order_class": "bracket",
        "take_profit": {"limit_price": str(target_price)},
        "stop_loss": {"stop_price": str(stop_price)},
        "client_order_id": client_order_id,
    }


def paper_account(*, client=None):
    """Read paper buying power/equity; never contact a live endpoint."""
    headers = paper_credentials()
    if client is None:
        with httpx.Client(timeout=10.0, follow_redirects=False) as session:
            response = session.get(PAPER_BASE + "/v2/account", headers=headers)
    else:
        response = client.get(PAPER_BASE + "/v2/account", headers=headers)
    response.raise_for_status()
    return response.json()


def submit_paper_bracket(payload, *, client=None):
    """Paper-only POST. Callers must enforce strategy, exposure and idempotency."""
    if not isinstance(payload, dict) or payload.get("order_class") != "bracket" or payload.get("side") != "buy" or not str(payload.get("client_order_id", "")).startswith("edge-paper-"):
        raise ValueError("Only validated paper long brackets allowed")
    headers = {**paper_credentials(), "Content-Type": "application/json"}
    if client is None:
        with httpx.Client(timeout=10.0, follow_redirects=False) as session:
            response = session.post(PAPER_BASE + "/v2/orders", headers=headers, json=payload)
    else:
        response = client.post(PAPER_BASE + "/v2/orders", headers=headers, json=payload)
    response.raise_for_status()
    return response.json()
