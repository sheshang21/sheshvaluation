"""
JSON API for the real-time spreadsheet UI (React frontend).

Each mode is split into two calls, mirroring the fetch/calc split in
listed_service.py:

  POST /api/listed/fetch  -- slow, external (Yahoo Finance). Returns a
                              bundle_id; the bundle itself is cached
                              server-side, never sent to the client.
  POST /api/listed/calc   -- fast, pure recompute from a cached bundle_id
                              plus whatever inputs the user has currently
                              dialed in. Call this on every input change.

Unlisted and Screener mode will get the same two endpoints once their
services are split the same way (see MIGRATION_SUPABASE.md / project
notes for status) -- for now only Listed is wired up end-to-end as the
reference implementation.

Bundles are cached in-process via Flask-Caching (SimpleCache, see
app/extensions.py) keyed by user + a random id, so a bundle is never
usable by anyone but the user who fetched it. This is fine as long as
the app runs a single worker (WEB_CONCURRENCY=1 in start.sh, chosen for
free-tier RAM) -- if that ever changes to multiple workers/instances,
this cache needs to move to something shared (e.g. a Supabase table or
Redis), since SimpleCache is per-process memory only.
"""
import logging
import uuid
from datetime import datetime as _dt

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from app.dcf.errors import ValuationError
from app.dcf.json_utils import to_jsonable
from app.dcf.listed_service import calc_listed_valuation, defaults_for_exchange, fetch_listed_data
from app.extensions import cache

bp = Blueprint("api", __name__, url_prefix="/api")
logger = logging.getLogger(__name__)

BUNDLE_TIMEOUT = 2 * 60 * 60  # 2 hours -- long enough for a working session


def _bundle_key(bundle_id: str) -> str:
    return f"bundle:{current_user.id}:{bundle_id}"


def _parse_date(raw):
    if not raw:
        return None
    try:
        return _dt.strptime(raw, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _num(body, name, default=0.0):
    try:
        val = body.get(name, default)
        return float(val) if val not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _int(body, name, default=0):
    try:
        val = body.get(name, default)
        return int(val) if val not in (None, "") else default
    except (TypeError, ValueError):
        return default


@bp.route("/listed/defaults/<exchange>", methods=["GET"])
@login_required
def listed_defaults(exchange):
    return jsonify(defaults_for_exchange(exchange))


@bp.route("/listed/fetch", methods=["POST"])
@login_required
def listed_fetch():
    body = request.get_json(silent=True) or {}
    ticker = (body.get("ticker") or "").strip()
    if not ticker:
        return jsonify({"error": "Ticker is required."}), 400

    fetch_params = {
        "ticker": ticker,
        "exchange": body.get("exchange", "NSE"),
        "historical_years": _int(body, "historical_years", 3),
        "beta_start_date": _parse_date(body.get("beta_start_date")),
        "beta_end_date": _parse_date(body.get("beta_end_date")),
        "manual_shares_override": _int(body, "manual_shares_override", 0),
    }

    try:
        bundle = fetch_listed_data(fetch_params)
    except ValuationError as e:
        return jsonify({"error": str(e)}), 422
    except Exception:
        logger.exception("Unexpected error fetching listed data for %s", ticker)
        return jsonify({"error": "Something went wrong fetching that ticker. Check it and try again."}), 500

    bundle_id = uuid.uuid4().hex
    cache.set(_bundle_key(bundle_id), bundle, timeout=BUNDLE_TIMEOUT)

    return jsonify({
        "bundle_id": bundle_id,
        "ticker": bundle["ticker"],
        "exchange": bundle["exchange"],
        "company_name": bundle["company_name"],
        "csym": bundle["csym"],
        "shares": bundle["shares"],
        "shares_source": bundle["shares_source"],
        "current_price": to_jsonable(bundle["current_price"]),
        "classification": to_jsonable(bundle["classification"]),
        "is_bank_like": bundle["is_bank_like"],
        "beta": to_jsonable(bundle["beta"]),
        "financials": to_jsonable(bundle["financials"]),
        "defaults": defaults_for_exchange(bundle["exchange"]),
    })


@bp.route("/listed/calc", methods=["POST"])
@login_required
def listed_calc():
    body = request.get_json(silent=True) or {}
    bundle_id = body.get("bundle_id")
    if not bundle_id:
        return jsonify({"error": "bundle_id is required -- call /api/listed/fetch first."}), 400

    bundle = cache.get(_bundle_key(bundle_id))
    if bundle is None:
        return jsonify({"error": "This session has expired. Please re-fetch the ticker.", "expired": True}), 410

    calc_params = {
        "tax_rate": _num(body, "tax_rate", 25.0),
        "terminal_growth": _num(body, "terminal_growth", 4.0),
        "projection_years": _int(body, "projection_years", 5),
        "manual_rf_rate": _num(body, "manual_rf_rate", 6.83),
        "manual_rm_rate": _num(body, "manual_rm_rate", 12.0),
        "manual_discount_rate": _num(body, "manual_discount_rate", 0),
        "manual_shares_override": _int(body, "manual_shares_override", 0),
        "peer_tickers": (body.get("peer_tickers") or "").strip(),
        "beta_start_date": _parse_date(body.get("beta_start_date")),
        "beta_end_date": _parse_date(body.get("beta_end_date")),
        "rev_growth_override": _num(body, "rev_growth_override", 0),
        "opex_margin_override": _num(body, "opex_margin_override", 0),
        "ebitda_margin_override": _num(body, "ebitda_margin_override", 0),
        "capex_ratio_override": _num(body, "capex_ratio_override", 0),
        "depreciation_rate_override": _num(body, "depreciation_rate_override", 0),
        "depreciation_method": body.get("depreciation_method", "Auto"),
        "inventory_days_override": _num(body, "inventory_days_override", 0),
        "debtor_days_override": _num(body, "debtor_days_override", 0),
        "creditor_days_override": _num(body, "creditor_days_override", 0),
        "interest_rate_override": _num(body, "interest_rate_override", 0),
        "working_capital_pct_override": _num(body, "working_capital_pct_override", 0),
        "car_ratio": _num(body, "car_ratio", 14.0),
        "rwa_percentage": _num(body, "rwa_percentage", 75.0),
    }

    try:
        result = calc_listed_valuation(bundle, calc_params)
    except ValuationError as e:
        return jsonify({"error": str(e)}), 422
    except Exception:
        logger.exception("Unexpected error calculating listed valuation for bundle %s", bundle_id)
        return jsonify({"error": "Something went wrong running that calculation."}), 500

    return jsonify(to_jsonable(result))
