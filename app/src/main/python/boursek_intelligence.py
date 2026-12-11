#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Boursek performance audit, portfolio ledger and continuous local market monitor.

This module is deliberately local-only and uses only the Python standard library.
It does not place orders. Rotation results are research prompts, not trade commands.
"""
from __future__ import annotations

import csv
import ctypes
import html
import json
import math
import os
import sqlite3
import time
import zipfile
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

EXT_VERSION = "0.2.1"
MODEL_VERSION = "boursek-hybrid-0.1"
RULESET_VERSION = "rotation-guarded-0.1"
IRAN_TZ = timezone(timedelta(hours=3, minutes=30), name="Asia/Tehran-fixed")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def iran_now() -> datetime:
    return datetime.now(IRAN_TZ)


def ensure_extensions(con: sqlite3.Connection) -> None:
    sql_path = Path(__file__).with_name("extensions_v0.2.sql")
    if not sql_path.exists():
        raise RuntimeError("extensions_v0.2.sql beside the application was not found")
    con.executescript(sql_path.read_text(encoding="utf-8"))


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _num(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def app_setting(con: sqlite3.Connection, key: str, default: str = "") -> str:
    row = con.execute("SELECT setting_value FROM app_settings WHERE setting_key=?", (key,)).fetchone()
    return str(row[0]) if row else default


def market_session_state(con: sqlite3.Connection, now: datetime | None = None,
                         market_open: str | None = None, market_close: str | None = None) -> dict[str, Any]:
    local = (now or iran_now()).astimezone(IRAN_TZ)
    date_key = local.date().isoformat()
    calendar_row = con.execute(
        "SELECT is_trading_day,session_open,session_close,market_note FROM market_calendar WHERE calendar_date=?",
        (date_key,),
    ).fetchone()
    if calendar_row:
        is_trading_day = bool(calendar_row["is_trading_day"])
        open_text = market_open or calendar_row["session_open"] or app_setting(con, "monitor_market_open", "09:00")
        close_text = market_close or calendar_row["session_close"] or app_setting(con, "monitor_market_close", "12:30")
        calendar_confidence = "configured_calendar"
        note = calendar_row["market_note"]
    else:
        # Iranian trading week: Saturday through Wednesday. Holidays require an explicit calendar entry.
        is_trading_day = local.weekday() in {5, 6, 0, 1, 2}
        open_text = market_open or app_setting(con, "monitor_market_open", "09:00")
        close_text = market_close or app_setting(con, "monitor_market_close", "12:30")
        calendar_confidence = "weekday_fallback_holiday_not_verified"
        note = "تقویم تعطیلات کامل ثبت نشده؛ روز معاملاتی از روی روز هفته تخمین زده شده است."
    try:
        oh, om = [int(x) for x in open_text.split(":", 1)]
        ch, cm = [int(x) for x in close_text.split(":", 1)]
        start = local.replace(hour=oh, minute=om, second=0, microsecond=0)
        end = local.replace(hour=ch, minute=cm, second=0, microsecond=0)
    except Exception:
        raise ValueError("ساعت بازار باید با قالب HH:MM تنظیم شود.")
    is_open = bool(is_trading_day and start <= local <= end)
    if not is_trading_day:
        state = "non_trading_day"
    elif local < start:
        state = "pre_open"
    elif local > end:
        state = "closed"
    else:
        state = "open"
    return {
        "state": state,
        "is_market_open": is_open,
        "is_trading_day": is_trading_day,
        "local_time": local.isoformat(timespec="seconds"),
        "market_date": date_key,
        "session_open": open_text,
        "session_close": close_text,
        "calendar_confidence": calendar_confidence,
        "note": note,
    }


def _rsi_wilder(closes: list[float], period: int = 14) -> float | None:
    if len(closes) <= period:
        return None
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(changes)):
        avg_gain = ((avg_gain * (period - 1)) + gains[i]) / period
        avg_loss = ((avg_loss * (period - 1)) + losses[i]) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def _score_instrument(con: sqlite3.Connection, row: sqlite3.Row, history: list[sqlite3.Row],
                      source_brs: int, now_utc: datetime, stale_minutes: int) -> dict[str, Any]:
    history = list(reversed(history))  # oldest -> newest
    history_fetch_times = [_parse_dt(x["fetched_at"]) for x in history if x["fetched_at"]]
    latest_history_fetch = max(history_fetch_times) if history_fetch_times else None
    history_age_hours = ((now_utc - latest_history_fetch).total_seconds() / 3600) if latest_history_fetch else None
    history_fresh = history_age_hours is not None and -0.1 <= history_age_hours <= 72
    closes = [_num(x["close_price"]) for x in history]
    volumes = [_num(x["volume"]) for x in history]
    closes = [x for x in closes if x is not None and x > 0]
    volumes_valid = [x for x in volumes if x is not None and x >= 0]
    hist_count = len(closes)
    freshness_dt = _parse_dt(row["fetched_at"])
    fetch_age_minutes = ((now_utc - freshness_dt).total_seconds() / 60) if freshness_dt else None
    source_age_minutes = None
    source_time_text = str(row["source_time_text"] or "").strip()
    if source_time_text:
        try:
            # BRS AllSymbols commonly supplies a time-of-day. During the live session,
            # compare it with Tehran local time instead of trusting fetch time alone.
            hh, mm, *tail = source_time_text.split(":")
            ss = int(tail[0]) if tail else 0
            local_now = now_utc.astimezone(IRAN_TZ)
            source_dt = local_now.replace(hour=int(hh), minute=int(mm), second=ss, microsecond=0)
            source_age_minutes = (local_now - source_dt).total_seconds() / 60
        except (ValueError, TypeError):
            source_age_minutes = None
    if source_age_minutes is not None:
        is_fresh = -2 <= source_age_minutes <= stale_minutes and fetch_age_minutes is not None and fetch_age_minutes <= stale_minutes
        freshness_basis = "source_time_and_fetch_time"
        age_minutes = max(0.0, source_age_minutes)
    else:
        is_fresh = False
        freshness_basis = "source_time_missing_or_unparsed"
        age_minutes = fetch_age_minutes
    reasons: list[str] = []
    components: dict[str, float] = {}
    metrics: dict[str, Any] = {}

    if hist_count >= 20:
        current = _num(row["last_price"]) or closes[-1]
        sma20 = sum(closes[-20:]) / 20
        trend_score = 0.0
        trend_score += 50.0 if current > sma20 else 15.0
        if hist_count >= 50:
            sma50 = sum(closes[-50:]) / 50
            trend_score += 50.0 if sma20 > sma50 else 10.0
            metrics["sma50"] = sma50
        else:
            trend_score += 25.0
            reasons.append("تاریخچه برای میانگین ۵۰روزه کافی نیست")
        components["trend"] = trend_score
        metrics["sma20"] = sma20
        metrics["last_price"] = current
        if current > sma20:
            reasons.append("قیمت بالاتر از میانگین ۲۰روزه است")
        else:
            reasons.append("قیمت زیر میانگین ۲۰روزه است")

        if hist_count >= 21:
            base5 = closes[-6] if len(closes) >= 6 else None
            base20 = closes[-21] if len(closes) >= 21 else None
            ret5 = ((closes[-1] / base5) - 1) * 100 if base5 and base5 > 0 else None
            ret20 = ((closes[-1] / base20) - 1) * 100 if base20 and base20 > 0 else None
            momentum = 0.0
            available_momentum = 0
            if ret5 is not None:
                momentum += 50 if ret5 >= 3 else 35 if ret5 > 0 else 10 if ret5 > -2 else 0
                available_momentum += 1
            if ret20 is not None:
                momentum += 50 if ret20 >= 5 else 35 if ret20 > 0 else 10 if ret20 > -4 else 0
                available_momentum += 1
            if available_momentum:
                components["momentum"] = momentum / available_momentum
            metrics["return_5d_pct"] = ret5
            metrics["return_20d_pct"] = ret20
            if ret5 is not None and ret20 is not None and ret5 > 0 and ret20 > 0:
                reasons.append("شتاب ۵ و ۲۰ جلسه مثبت است")
            metrics["rsi14_wilder"] = _rsi_wilder(closes, 14)

        avg_volume = (sum(volumes_valid[-20:]) / len(volumes_valid[-20:])) if volumes_valid[-20:] else None
        current_volume = _num(row["volume"])
        volume_ratio = current_volume / avg_volume if avg_volume and current_volume is not None else None
        if volume_ratio is not None:
            volume_score = 100 if volume_ratio >= 2 else 80 if volume_ratio >= 1.5 else 65 if volume_ratio >= 1.2 else 45 if volume_ratio >= 1 else 15
            components["volume"] = volume_score
            reasons.append(f"حجم جاری {volume_ratio:.2f} برابر میانگین ۲۰جلسه است")
        metrics["average_volume_20"] = avg_volume
        metrics["relative_volume"] = volume_ratio
    else:
        reasons.append(f"تاریخچه ناکافی: {hist_count} جلسه؛ حداقل ۲۰ جلسه لازم است")

    # Intraday buyer power must come from the latest AllSymbols client-type snapshot,
    # not from a possibly old daily history row. BRS AllSymbols does not provide
    # actual traded values in every response, so we never synthesize net money flow
    # from volume * last price.
    flow_snapshot = con.execute(
        "SELECT * FROM client_type_snapshots WHERE instrument_id=? AND source_id=? "
        "ORDER BY observed_at DESC LIMIT 1",
        (row["instrument_id"], source_brs),
    ).fetchone()
    snapshot_flow_fresh = False
    snapshot_flow_age = None
    if flow_snapshot:
        snap_fetch = _parse_dt(flow_snapshot["observed_at"])
        snapshot_flow_age = ((now_utc - snap_fetch).total_seconds() / 60) if snap_fetch else None
        snap_source_age = None
        snap_time_text = str(flow_snapshot["source_time_text"] or "").strip()
        if snap_time_text:
            try:
                hh, mm, *tail = snap_time_text.split(":")
                ss = int(tail[0]) if tail else 0
                local_now = now_utc.astimezone(IRAN_TZ)
                snap_dt = local_now.replace(hour=int(hh), minute=int(mm), second=ss, microsecond=0)
                snap_source_age = (local_now - snap_dt).total_seconds() / 60
            except (ValueError, TypeError):
                snap_source_age = None
        snapshot_flow_fresh = (
            snapshot_flow_age is not None and -0.1 <= snapshot_flow_age <= stale_minutes
            and snap_source_age is not None and -2 <= snap_source_age <= stale_minutes
        )
        metrics["buyer_power_snapshot_age_minutes"] = round(snapshot_flow_age, 1) if snapshot_flow_age is not None else None
    buyer_power = None
    if flow_snapshot and snapshot_flow_fresh:
        buy_count = _num(flow_snapshot["individual_buy_count"])
        sell_count = _num(flow_snapshot["individual_sell_count"])
        buy_vol = _num(flow_snapshot["individual_buy_volume"])
        sell_vol = _num(flow_snapshot["individual_sell_volume"])
        if buy_count and sell_count and buy_vol is not None and sell_vol is not None and sell_vol > 0:
            buyer_power = (buy_vol / buy_count) / (sell_vol / sell_count)
            components["buyer_power"] = 100 if buyer_power >= 2 else 80 if buyer_power >= 1.5 else 65 if buyer_power >= 1.2 else 45 if buyer_power >= 1 else 10
            metrics["buyer_power"] = buyer_power
            metrics["buyer_power_source"] = "BRS_AllSymbols_client_type_snapshot"
            reasons.append(f"قدرت خریدار حقیقی تازه {buyer_power:.2f} است")
    elif flow_snapshot:
        reasons.append("snapshot حقیقی/حقوقی تازه نیست؛ قدرت خریدار وارد امتیاز نشده است")

    # Net money flow is read only from the daily provider actual traded-value fields.
    # raw_records.fetched_at supplies freshness because the normalized daily table
    # intentionally stores the source trade date rather than a second fetch time.
    flow = con.execute(
        "SELECT f.individual_net_flow_native,f.value_unit,f.unit_validation,f.trade_date,r.fetched_at AS flow_fetched_at "
        "FROM client_type_daily f LEFT JOIN raw_records r ON r.raw_record_id=f.raw_record_id "
        "WHERE f.instrument_id=? AND f.source_id=? ORDER BY f.trade_date DESC LIMIT 1",
        (row["instrument_id"], source_brs),
    ).fetchone()
    net_flow = None
    if flow:
        flow_fetch = _parse_dt(flow["flow_fetched_at"])
        flow_age_hours = ((now_utc - flow_fetch).total_seconds() / 3600) if flow_fetch else None
        if flow_age_hours is not None and -0.1 <= flow_age_hours <= 72:
            net_flow = _num(flow["individual_net_flow_native"])
            if net_flow is not None:
                components["net_flow"] = 100 if net_flow > 0 else 0 if net_flow < 0 else 50
                metrics["individual_net_flow_native"] = net_flow
                metrics["flow_unit_validation"] = flow["unit_validation"]
                metrics["net_flow_trade_date"] = flow["trade_date"]
                metrics["net_flow_age_hours"] = round(flow_age_hours, 1)
                reasons.append("خالص ارزش خرید حقیقی تاریخی مثبت است" if net_flow > 0 else "خالص ارزش خرید حقیقی تاریخی منفی است" if net_flow < 0 else "خالص ارزش خرید حقیقی تاریخی خنثی است")
        else:
            reasons.append("داده ارزش واقعی خریدوفروش حقیقی تازه نیست؛ جریان پول وارد امتیاز نشده است")

    weights = {"trend": 25, "momentum": 25, "volume": 20, "buyer_power": 15, "net_flow": 15}
    weight_available = sum(weights[k] for k in components)
    score = (sum(components[k] * weights[k] for k in components) / weight_available) if weight_available else None
    coverage = weight_available
    if not is_fresh:
        reasons.append("snapshot تازه نیست؛ برای پیشنهاد اجرایی قابل استفاده نیست")
    if coverage < 85:
        reasons.append("پوشش داده کمتر از ۸۵٪ است؛ برای نامزد معاملاتی کافی نیست")
    if hist_count < 20:
        reasons.append("برای امتیازدهی روند، تاریخچه بیشتری لازم است")
    if not history_fresh:
        reasons.append("تاریخچه بیش از ۷۲ ساعت به‌روزرسانی نشده یا زمان دریافت آن نامشخص است")
    confidence = min(coverage, 100.0) * (1.0 if is_fresh and history_fresh else 0.4)
    return {
        "instrument_id": int(row["instrument_id"]),
        "symbol": row["symbol"],
        "name": row["name"],
        "sector_name": row["sector_name"],
        "score": round(score, 2) if score is not None else None,
        "coverage_pct": coverage,
        "confidence": round(confidence, 2),
        "history_sessions": hist_count,
        "history_age_hours": round(history_age_hours, 1) if history_age_hours is not None else None,
        "history_fresh": history_fresh,
        "snapshot_age_minutes": round(age_minutes, 1) if age_minutes is not None else None,
        "freshness_basis": freshness_basis,
        "source_time_text": source_time_text or None,
        "is_fresh": is_fresh,
        "eligible": bool(score is not None and score >= 65 and coverage >= 85 and hist_count >= 20 and is_fresh and history_fresh),
        "metrics": metrics,
        "rationale": reasons,
    }


def scan_market(con: sqlite3.Connection, *, stale_minutes: int = 20, top_n: int = 100,
                create_decisions: bool = True) -> dict[str, Any]:
    brs = con.execute("SELECT source_id FROM data_sources WHERE code='BRS'").fetchone()
    if not brs:
        raise RuntimeError("منبع BRS در پایگاه داده ثبت نشده است")
    source_brs = int(brs[0])
    now = datetime.now(timezone.utc)
    min_score_setting = float(app_setting(con, "rotation_min_score", "65"))
    latest_quotes = con.execute("""
      SELECT * FROM (
        SELECT q.*,i.symbol,i.name,i.sector_name,
               ROW_NUMBER() OVER(PARTITION BY q.instrument_id ORDER BY q.quote_time DESC,q.snapshot_id DESC) AS rn
        FROM quote_snapshots q JOIN instruments i USING(instrument_id)
        WHERE q.source_id=?
      ) WHERE rn=1
    """, (source_brs,)).fetchall()
    if not latest_quotes:
        return {"scored": 0, "eligible": [], "all": [], "reason": "هیچ snapshot از BRS وجود ندارد"}
    instrument_ids = [int(x["instrument_id"]) for x in latest_quotes]
    placeholders = ",".join("?" for _ in instrument_ids)
    histories = con.execute(f"""
      SELECT * FROM (
        SELECT b.instrument_id,b.trade_date,b.close_price,b.volume,b.fetched_at,
               ROW_NUMBER() OVER(PARTITION BY b.instrument_id ORDER BY b.trade_date DESC) AS rn
        FROM daily_bars b
        WHERE b.source_id=? AND b.price_basis='raw' AND b.instrument_id IN ({placeholders})
      ) WHERE rn<=60 ORDER BY instrument_id,trade_date DESC
    """, [source_brs, *instrument_ids]).fetchall()
    hist_map: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in histories:
        hist_map[int(row["instrument_id"])].append(row)
    scored = [_score_instrument(con, q, hist_map.get(int(q["instrument_id"]), []), source_brs, now, stale_minutes) for q in latest_quotes]
    scored.sort(key=lambda x: (x["eligible"], x["score"] if x["score"] is not None else -1, x["coverage_pct"]), reverse=True)
    eligible = [x for x in scored if x["eligible"] and x["score"] is not None and x["score"] >= min_score_setting][:top_n]
    if create_decisions:
        for item in scored[:min(top_n, 30)]:
            if item["score"] is None:
                continue
            decision_type = "BUY_CANDIDATE" if item["eligible"] and item["score"] >= 75 and item["coverage_pct"] >= 85 else "WATCH"
            latest_bar = con.execute(
                "SELECT trade_date FROM daily_bars WHERE instrument_id=? AND source_id=? AND price_basis='raw' ORDER BY trade_date DESC LIMIT 1",
                (item["instrument_id"], source_brs),
            ).fetchone()
            signal_trade_date = latest_bar[0] if latest_bar else None
            duplicate = con.execute(
                "SELECT decision_id,score FROM strategy_decisions WHERE instrument_id=? AND decision_type=? AND decision_at>=? ORDER BY decision_at DESC LIMIT 1",
                (item["instrument_id"], decision_type, (now - timedelta(minutes=30)).isoformat()),
            ).fetchone()
            if duplicate and duplicate["score"] is not None and abs(float(duplicate["score"]) - float(item["score"])) < 5:
                continue
            qprice = item["metrics"].get("last_price")
            con.execute(
                "INSERT INTO strategy_decisions(model_version,rule_set_version,decision_at,decision_type,instrument_id,score,reference_price,signal_trade_date,confidence,data_coverage_pct,data_freshness,rationale_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (MODEL_VERSION, RULESET_VERSION, now.isoformat(timespec="seconds"), decision_type, item["instrument_id"],
                 item["score"], qprice, signal_trade_date, item["confidence"], item["coverage_pct"],
                 "fresh" if item["is_fresh"] else "stale", _json({"reasons": item["rationale"], "metrics": item["metrics"], "note": "نامزد بررسی است؛ دستور خرید یا تضمین بازده نیست."})),
            )
    _update_decision_outcomes(con, source_brs)
    con.commit()
    return {"scored": len(scored), "eligible": eligible, "all": scored, "stale_count": sum(1 for x in scored if not x["is_fresh"]),
            "insufficient_history_count": sum(1 for x in scored if x["history_sessions"] < 20)}



def _update_decision_outcomes(con: sqlite3.Connection, source_brs: int) -> int:
    """Evaluate forward 5/10/20-session returns for BUY_CANDIDATE decisions only.

    This is a research outcome, not an actual fill or portfolio return. Entry price is
    the source-native quote recorded at signal time; source-native percentage returns
    are valid only when price basis is consistent within the same provider.
    """
    decisions = con.execute("""
      SELECT d.decision_id,d.instrument_id,d.signal_trade_date,d.reference_price
      FROM strategy_decisions d
      WHERE d.decision_type='BUY_CANDIDATE' AND d.signal_trade_date IS NOT NULL AND d.reference_price>0
    """).fetchall()
    updated = 0
    for decision in decisions:
        bars = con.execute("""
          SELECT trade_date,close_price FROM daily_bars
          WHERE instrument_id=? AND source_id=? AND price_basis='raw' AND trade_date>?
            AND close_price IS NOT NULL AND close_price>0
          ORDER BY trade_date ASC LIMIT 20
        """, (decision["instrument_id"], source_brs, decision["signal_trade_date"])).fetchall()
        for horizon in (5, 10, 20):
            if len(bars) < horizon:
                continue
            out = bars[horizon - 1]
            entry = float(decision["reference_price"])
            exit_price = float(out["close_price"])
            ret = (exit_price / entry - 1) * 100
            con.execute("""
              INSERT INTO decision_outcomes(decision_id,horizon_sessions,signal_trade_date,outcome_trade_date,entry_price,outcome_price,return_pct,source_id,quality_status)
              VALUES(?,?,?,?,?,?,?,?, 'same_source_native_return')
              ON CONFLICT(decision_id,horizon_sessions) DO UPDATE SET
                outcome_trade_date=excluded.outcome_trade_date,outcome_price=excluded.outcome_price,
                return_pct=excluded.return_pct,evaluated_at=CURRENT_TIMESTAMP
            """, (decision["decision_id"], horizon, decision["signal_trade_date"], out["trade_date"], entry, exit_price, ret, source_brs))
            updated += 1
    return updated


def _update_rotation_outcomes(con: sqlite3.Connection, source_brs: int) -> int:
    """Evaluate whether the suggested replacement outperformed the held symbol.

    This is a same-provider, source-native price comparison. It is not net PnL
    unless a round-trip cost has been configured; no execution is assumed.
    """
    refs = con.execute("""
      SELECT rr.rotation_id,rr.estimated_round_trip_cost_pct,
             ref.held_trade_date,ref.candidate_trade_date,
             ref.held_reference_price,ref.candidate_reference_price
      FROM rotation_reviews rr JOIN rotation_trade_references ref USING(rotation_id)
      ORDER BY rr.rotation_id
    """).fetchall()
    updated = 0
    for ref in refs:
        held_bars = con.execute("""
          SELECT trade_date,close_price FROM daily_bars
          WHERE instrument_id=(SELECT held_instrument_id FROM rotation_reviews WHERE rotation_id=?)
            AND source_id=? AND price_basis='raw' AND trade_date>?
            AND close_price IS NOT NULL AND close_price>0
          ORDER BY trade_date ASC LIMIT 20
        """, (ref["rotation_id"], source_brs, ref["held_trade_date"])).fetchall()
        candidate_bars = con.execute("""
          SELECT trade_date,close_price FROM daily_bars
          WHERE instrument_id=(SELECT candidate_instrument_id FROM rotation_reviews WHERE rotation_id=?)
            AND source_id=? AND price_basis='raw' AND trade_date>?
            AND close_price IS NOT NULL AND close_price>0
          ORDER BY trade_date ASC LIMIT 20
        """, (ref["rotation_id"], source_brs, ref["candidate_trade_date"])).fetchall()
        for horizon in (5, 10, 20):
            if len(held_bars) < horizon or len(candidate_bars) < horizon:
                continue
            held_out = held_bars[horizon - 1]
            candidate_out = candidate_bars[horizon - 1]
            held_return = (float(held_out["close_price"]) / float(ref["held_reference_price"]) - 1) * 100
            candidate_return = (float(candidate_out["close_price"]) / float(ref["candidate_reference_price"]) - 1) * 100
            relative = candidate_return - held_return
            cost = _num(ref["estimated_round_trip_cost_pct"])
            after_cost = relative - cost if cost is not None else None
            con.execute("""
              INSERT INTO rotation_outcomes(rotation_id,horizon_sessions,held_outcome_date,candidate_outcome_date,
                held_outcome_price,candidate_outcome_price,held_return_pct,candidate_return_pct,
                relative_outperformance_pct,estimated_round_trip_cost_pct,relative_after_cost_pct,quality_status)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,'same_source_native_returns')
              ON CONFLICT(rotation_id,horizon_sessions) DO UPDATE SET
                held_outcome_date=excluded.held_outcome_date,candidate_outcome_date=excluded.candidate_outcome_date,
                held_outcome_price=excluded.held_outcome_price,candidate_outcome_price=excluded.candidate_outcome_price,
                held_return_pct=excluded.held_return_pct,candidate_return_pct=excluded.candidate_return_pct,
                relative_outperformance_pct=excluded.relative_outperformance_pct,
                estimated_round_trip_cost_pct=excluded.estimated_round_trip_cost_pct,
                relative_after_cost_pct=excluded.relative_after_cost_pct,evaluated_at=CURRENT_TIMESTAMP
            """, (ref["rotation_id"], horizon, held_out["trade_date"], candidate_out["trade_date"],
                  float(held_out["close_price"]), float(candidate_out["close_price"]), held_return,
                  candidate_return, relative, cost, after_cost))
            updated += 1
    return updated


def reconstruct_positions(con: sqlite3.Connection, mode: str | None = None) -> dict[str, Any]:
    query = """SELECT t.*,i.symbol FROM portfolio_transactions t JOIN instruments i USING(instrument_id)"""
    params: list[Any] = []
    if mode:
        query += " WHERE t.mode=?"
        params.append(mode)
    query += " ORDER BY t.mode,t.instrument_id,t.currency,t.price_unit,t.executed_at,t.transaction_id"
    rows = con.execute(query, params).fetchall()
    lots: dict[tuple[int, str, str, str], deque[dict[str, float]]] = defaultdict(deque)
    realized: list[dict[str, Any]] = []
    total_fees = 0.0
    unmatched_sells: list[dict[str, Any]] = []
    for tx in rows:
        iid, tx_mode = int(tx["instrument_id"]), tx["mode"]
        key = (iid, tx_mode, tx["currency"], tx["price_unit"])
        qty, price = float(tx["quantity"]), float(tx["unit_price"])
        fees = float(tx["fees"] or 0) + float(tx["taxes"] or 0)
        total_fees += fees
        if tx["side"] == "BUY":
            lots[key].append({"quantity": qty, "unit_cost": price + (fees / qty)})
        else:
            proceeds_per_unit = price - (fees / qty)
            remaining = qty
            cost_total = 0.0
            matched_qty = 0.0
            while remaining > 1e-9 and lots[key]:
                lot = lots[key][0]
                take = min(remaining, lot["quantity"])
                cost_total += take * lot["unit_cost"]
                matched_qty += take
                remaining -= take
                lot["quantity"] -= take
                if lot["quantity"] <= 1e-9:
                    lots[key].popleft()
            if matched_qty > 0:
                proceeds = matched_qty * proceeds_per_unit
                pnl = proceeds - cost_total
                realized.append({
                    "symbol": tx["symbol"], "mode": tx_mode, "quantity": matched_qty,
                    "cost_basis": cost_total, "net_proceeds": proceeds, "realized_pnl": pnl,
                    "return_pct": (pnl / cost_total * 100) if cost_total else None,
                    "executed_at": tx["executed_at"], "currency": tx["currency"], "price_unit": tx["price_unit"],
                })
            if remaining > 1e-9:
                unmatched_sells.append({"symbol": tx["symbol"], "mode": tx_mode, "unmatched_quantity": remaining, "executed_at": tx["executed_at"]})
    positions: list[dict[str, Any]] = []
    for key, queue in lots.items():
        remaining_qty = sum(x["quantity"] for x in queue)
        if remaining_qty <= 1e-9:
            continue
        cost = sum(x["quantity"] * x["unit_cost"] for x in queue)
        iid, tx_mode, currency, unit = key
        name = con.execute("SELECT symbol FROM instruments WHERE instrument_id=?", (iid,)).fetchone()[0]
        positions.append({"instrument_id": iid, "symbol": name, "mode": tx_mode, "quantity": remaining_qty,
                          "average_cost": cost / remaining_qty, "cost_basis": cost, "currency": currency, "price_unit": unit})
    realized_total = sum(x["realized_pnl"] for x in realized)
    wins = [x for x in realized if x["realized_pnl"] > 0]
    losses = [x for x in realized if x["realized_pnl"] < 0]
    gross_profit = sum(x["realized_pnl"] for x in wins)
    gross_loss = abs(sum(x["realized_pnl"] for x in losses))
    summary = {
        "open_positions": len(positions), "closed_matches": len(realized), "realized_pnl": realized_total,
        "win_rate_pct": (len(wins) / len(realized) * 100) if realized else None,
        "profit_factor": (gross_profit / gross_loss) if gross_loss > 0 else (None if gross_profit == 0 else "no_losses_recorded"),
        "gross_profit": gross_profit, "gross_loss": gross_loss, "fees_and_taxes": total_fees,
        "unmatched_sell_count": len(unmatched_sells),
    }
    by_mode: dict[str, Any] = {}
    for mode_name in ("real", "paper"):
        mode_trades = [x for x in realized if x["mode"] == mode_name]
        mode_wins = [x for x in mode_trades if x["realized_pnl"] > 0]
        mode_losses = [x for x in mode_trades if x["realized_pnl"] < 0]
        gp = sum(x["realized_pnl"] for x in mode_wins)
        gl = abs(sum(x["realized_pnl"] for x in mode_losses))
        by_mode[mode_name] = {
            "open_positions": sum(1 for x in positions if x["mode"] == mode_name),
            "closed_matches": len(mode_trades),
            "realized_pnl": sum(x["realized_pnl"] for x in mode_trades),
            "win_rate_pct": len(mode_wins) / len(mode_trades) * 100 if mode_trades else None,
            "profit_factor": gp / gl if gl > 0 else (None if gp == 0 else "no_losses_recorded"),
        }
    summary["by_mode"] = by_mode
    return {"positions": positions, "realized_trades": realized, "unmatched_sells": unmatched_sells, "summary": summary}


def record_rotation_reviews(con: sqlite3.Connection, scan: dict[str, Any], *, min_gap: float | None = None,
                            min_score: float | None = None, fraction_pct: float | None = None) -> int:
    min_gap = float(app_setting(con, "rotation_min_score_gap", "15")) if min_gap is None else min_gap
    min_score = float(app_setting(con, "rotation_min_score", "65")) if min_score is None else min_score
    fraction_pct = float(app_setting(con, "rotation_fraction_pct", "25")) if fraction_pct is None else fraction_pct
    persistence_required = max(1, int(app_setting(con, "rotation_persistence_cycles", "3")))
    if not scan.get("eligible"):
        return 0
    holdings = reconstruct_positions(con, mode="real")["positions"]
    if not holdings:
        # No holdings are recorded: do not fabricate rotation suggestions.
        return 0
    scored = {x["instrument_id"]: x for x in scan.get("all", []) if x.get("score") is not None}
    candidate_pool = [x for x in scan["eligible"] if x["score"] >= min_score]
    held_ids = {x["instrument_id"] for x in holdings}
    candidate_pool = [x for x in candidate_pool if x["instrument_id"] not in held_ids]
    if not candidate_pool:
        return 0
    candidate_pool.sort(key=lambda x: x["score"], reverse=True)
    best = candidate_pool[0]
    created = 0
    cost_raw = app_setting(con, "rotation_round_trip_cost_pct", "").strip()
    cost = _num(cost_raw) if cost_raw else None
    for holding in holdings:
        held = scored.get(holding["instrument_id"])
        if (not held or held.get("score") is None or not held.get("is_fresh")
                or not held.get("history_fresh") or held.get("coverage_pct", 0) < 85
                or held.get("history_sessions", 0) < 20):
            # Never recommend rotating away from a holding using stale or incomplete data.
            continue
        gap = float(best["score"]) - float(held["score"])
        if gap < min_gap:
            continue
        recent = con.execute(
            "SELECT COUNT(*) FROM rotation_reviews WHERE held_instrument_id=? AND candidate_instrument_id=? AND score_gap>=? AND observed_at>=?",
            (holding["instrument_id"], best["instrument_id"], min_gap, (datetime.now(timezone.utc)-timedelta(minutes=30)).isoformat()),
        ).fetchone()[0]
        persistence = int(recent) + 1
        status = "cost_unconfigured" if cost is None else "persistent_candidate" if persistence >= persistence_required else "watch"
        rationale = {
            "held_symbol": holding["symbol"], "candidate_symbol": best["symbol"],
            "held_score": held["score"], "candidate_score": best["score"], "score_gap": round(gap, 2),
            "candidate_reasons": best["rationale"], "held_reasons": held["rationale"],
            "transaction_cost_pct_configured": cost,
            "interpretation": "برتری امتیاز به‌تنهایی بازده موردانتظار را تضمین نمی‌کند؛ هزینه معامله، صنعت، همبستگی و نقدشوندگی باید بررسی شوند.",
        }
        rotation_cur = con.execute(
            "INSERT INTO rotation_reviews(observed_at,held_instrument_id,candidate_instrument_id,held_score,candidate_score,score_gap,candidate_momentum_5d,candidate_momentum_20d,held_momentum_5d,held_momentum_20d,estimated_round_trip_cost_pct,proposed_fraction_pct,persistence_cycles,status,rationale_json,model_version) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (utc_now(), holding["instrument_id"], best["instrument_id"], held["score"], best["score"], gap,
             best["metrics"].get("return_5d_pct"), best["metrics"].get("return_20d_pct"),
             held["metrics"].get("return_5d_pct"), held["metrics"].get("return_20d_pct"),
             cost, fraction_pct, persistence, status, _json(rationale), MODEL_VERSION),
        )
        rotation_id = int(rotation_cur.lastrowid)
        held_bar = con.execute(
            "SELECT trade_date FROM daily_bars WHERE instrument_id=? AND source_id=(SELECT source_id FROM data_sources WHERE code='BRS') AND price_basis='raw' ORDER BY trade_date DESC LIMIT 1",
            (holding["instrument_id"],),
        ).fetchone()
        candidate_bar = con.execute(
            "SELECT trade_date FROM daily_bars WHERE instrument_id=? AND source_id=(SELECT source_id FROM data_sources WHERE code='BRS') AND price_basis='raw' ORDER BY trade_date DESC LIMIT 1",
            (best["instrument_id"],),
        ).fetchone()
        held_reference = _num(held["metrics"].get("last_price"))
        candidate_reference = _num(best["metrics"].get("last_price"))
        if held_bar and candidate_bar and held_reference and candidate_reference:
            brs_source = con.execute("SELECT source_id FROM data_sources WHERE code='BRS'").fetchone()[0]
            con.execute(
                "INSERT OR REPLACE INTO rotation_trade_references(rotation_id,held_trade_date,candidate_trade_date,held_reference_price,candidate_reference_price,source_id,captured_at) VALUES(?,?,?,?,?,?,?)",
                (rotation_id, held_bar["trade_date"], candidate_bar["trade_date"], held_reference, candidate_reference, brs_source, utc_now()),
            )
        con.execute(
            "INSERT INTO strategy_decisions(model_version,rule_set_version,decision_at,decision_type,instrument_id,related_instrument_id,score,related_score,score_gap,confidence,data_coverage_pct,data_freshness,rationale_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (MODEL_VERSION, RULESET_VERSION, utc_now(), "ROTATION_REVIEW", holding["instrument_id"], best["instrument_id"],
             held["score"], best["score"], gap, min(held["confidence"], best["confidence"]),
             min(held["coverage_pct"], best["coverage_pct"]), "fresh",
             _json({"status": status, "proposed_fraction_pct": fraction_pct, "details": rationale})),
        )
        created += 1
    con.commit()
    return created


def _set_monitor_runtime(con: sqlite3.Connection, state: str, interval_seconds: int,
                         last_error: str | None = None, started_at: str | None = None) -> None:
    con.execute("""
      UPDATE monitor_runtime SET process_id=?,started_at=COALESCE(?,started_at),heartbeat_at=?,
        interval_seconds=?,state=?,last_error=? WHERE singleton_id=1
    """, (os.getpid(), started_at, utc_now(), interval_seconds, state, last_error))
    con.commit()


def latest_monitor_status(con: sqlite3.Connection) -> dict[str, Any]:
    row = con.execute("SELECT * FROM monitor_cycles ORDER BY cycle_id DESC LIMIT 1").fetchone()
    runtime = con.execute("SELECT * FROM monitor_runtime WHERE singleton_id=1").fetchone()
    market = market_session_state(con)
    runtime_data = dict(runtime) if runtime else {"state": "stopped"}
    heartbeat = _parse_dt(runtime_data.get("heartbeat_at"))
    age = (datetime.now(timezone.utc) - heartbeat).total_seconds() if heartbeat else None
    active_limit = max(180, int(runtime_data.get("interval_seconds") or 300) * 2 + 30)
    is_running = runtime_data.get("state") in {"running", "waiting"} and age is not None and age <= active_limit
    return {"market": market, "last_cycle": dict(row) if row else None,
            "runtime": {"state": runtime_data.get("state"), "is_running": is_running,
                        "heartbeat_at": runtime_data.get("heartbeat_at"), "heartbeat_age_seconds": round(age, 1) if age is not None else None,
                        "interval_seconds": runtime_data.get("interval_seconds"), "last_error": runtime_data.get("last_error")},
            "note": "پایش خودکار فقط تا وقتی سرویس پایش روی دستگاه فعال است ادامه دارد."}


def latest_rotations(con: sqlite3.Connection, limit: int = 15) -> list[dict[str, Any]]:
    limit = max(1, min(100, int(limit)))
    rows = con.execute("""
      SELECT r.*,h.symbol AS held_symbol,c.symbol AS candidate_symbol
      FROM rotation_reviews r
      JOIN instruments h ON h.instrument_id=r.held_instrument_id
      JOIN instruments c ON c.instrument_id=r.candidate_instrument_id
      ORDER BY r.rotation_id DESC LIMIT ?
    """, (limit,)).fetchall()
    return [dict(x) for x in rows]



def backfill_history_batch(keys: dict[str, str], *, max_symbols: int = 80, min_bars: int = 20,
                           request_gap_seconds: float = 1.05) -> dict[str, Any]:
    """Fetch price/flow histories for high-turnover symbols that lack history.

    Each symbol uses two BRS requests. max_symbols is capped at 100 (200 requests),
    and at least ~1.05 seconds are left between requests to respect a 300/5-minute
    ordinary-key limit. This is intentionally a manual, bounded backfill job.
    """
    import boursek_core as core
    max_symbols = max(1, min(100, int(max_symbols)))
    min_bars = max(10, min(250, int(min_bars)))
    con = core.connect_db()
    session = market_session_state(con)
    if not session["is_trading_day"]:
        con.close()
        return {
            "selected": 0, "succeeded": 0, "partial": 0, "failed": 0,
            "approx_brs_requests": 0, "request_gap_seconds": request_gap_seconds,
            "max_symbols_cap": 100, "minimum_history_sessions": min_bars,
            "details": [],
            "note": "Backfill به‌علت روز غیرمعاملاتی اجرا نشد؛ در روز معاملاتی بعدی دوباره اجرا کنید.",
        }
    brs_id = core.source_id(con, "BRS")
    now = utc_now()
    candidates = con.execute("""
      SELECT i.instrument_id,i.symbol,
        COALESCE(q.traded_value,0) AS priority_value,
        COALESCE(q.volume,0) AS priority_volume,
        (SELECT COUNT(*) FROM daily_bars b WHERE b.instrument_id=i.instrument_id AND b.source_id=? AND b.price_basis='raw') AS price_rows,
        (SELECT COUNT(*) FROM client_type_daily f WHERE f.instrument_id=i.instrument_id AND f.source_id=?) AS flow_rows,
        st.status AS backfill_status,st.next_retry_at
      FROM instruments i
      LEFT JOIN quote_snapshots q ON q.snapshot_id=(
        SELECT q2.snapshot_id FROM quote_snapshots q2 WHERE q2.instrument_id=i.instrument_id AND q2.source_id=? ORDER BY q2.quote_time DESC LIMIT 1)
      LEFT JOIN history_backfill_state st ON st.instrument_id=i.instrument_id
      WHERE COALESCE(i.instrument_type,'equity') NOT IN ('index')
        AND ((SELECT COUNT(*) FROM daily_bars b WHERE b.instrument_id=i.instrument_id AND b.source_id=? AND b.price_basis='raw')<?
          OR (SELECT COUNT(*) FROM client_type_daily f WHERE f.instrument_id=i.instrument_id AND f.source_id=?)<1
          OR st.last_success_at IS NULL OR st.last_success_at < datetime('now','-1 day'))
        AND (st.next_retry_at IS NULL OR st.next_retry_at<=?)
      ORDER BY CASE WHEN (SELECT COUNT(*) FROM daily_bars b WHERE b.instrument_id=i.instrument_id AND b.source_id=? AND b.price_basis='raw')<? THEN 0 ELSE 1 END,
               COALESCE(q.traded_value,0) DESC,COALESCE(q.volume,0) DESC,i.symbol
      LIMIT ?
    """, (brs_id, brs_id, brs_id, brs_id, min_bars, brs_id, now, brs_id, min_bars, max_symbols)).fetchall()
    con.close()
    successes = partials = failures = 0
    details: list[dict[str, Any]] = []
    last_request_at = None
    for item in candidates:
        if last_request_at is not None:
            elapsed = time.monotonic() - last_request_at
            if elapsed < request_gap_seconds:
                time.sleep(request_gap_seconds - elapsed)
        attempted = utc_now()
        con = core.connect_db()
        con.execute("""
          INSERT INTO history_backfill_state(instrument_id,status,attempt_count,last_attempted_at,updated_at)
          VALUES(?,'queued',1,?,CURRENT_TIMESTAMP)
          ON CONFLICT(instrument_id) DO UPDATE SET status='queued',attempt_count=history_backfill_state.attempt_count+1,
            last_attempted_at=excluded.last_attempted_at,updated_at=CURRENT_TIMESTAMP,error_message=NULL
        """, (item["instrument_id"], attempted))
        con.commit(); con.close()
        try:
            result = core.sync_brs_history(keys, item["symbol"])
            # The core history sync enforces 1.05s between its own type=0 and type=1 calls.
            last_request_at = time.monotonic()
            price_rows = int(result.get("price_rows", 0))
            flow_rows = int(result.get("flow_rows", 0))
            enough = price_rows >= min_bars and flow_rows >= 1
            status = "success" if enough else "partial"
            if enough:
                successes += 1
            else:
                partials += 1
            con = core.connect_db()
            con.execute("""
              INSERT INTO history_backfill_state(instrument_id,status,price_rows,flow_rows,attempt_count,last_attempted_at,last_success_at,next_retry_at,error_message,updated_at)
              VALUES(?,?,?,?,1,?,?,NULL,NULL,CURRENT_TIMESTAMP)
              ON CONFLICT(instrument_id) DO UPDATE SET status=excluded.status,price_rows=excluded.price_rows,
                flow_rows=excluded.flow_rows,last_success_at=CASE WHEN excluded.status='success' THEN excluded.last_success_at ELSE history_backfill_state.last_success_at END,
                next_retry_at=NULL,error_message=NULL,updated_at=CURRENT_TIMESTAMP
            """, (item["instrument_id"], status, price_rows, flow_rows, attempted, utc_now() if enough else None))
            con.commit(); con.close()
            details.append({"symbol": item["symbol"], "status": status, "price_rows": price_rows, "flow_rows": flow_rows})
        except Exception as exc:
            failures += 1
            last_request_at = time.monotonic()
            retry = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(timespec="seconds")
            con = core.connect_db()
            con.execute("""
              INSERT INTO history_backfill_state(instrument_id,status,attempt_count,last_attempted_at,next_retry_at,error_message,updated_at)
              VALUES(?,'failed',1,?,?,?,CURRENT_TIMESTAMP)
              ON CONFLICT(instrument_id) DO UPDATE SET status='failed',next_retry_at=excluded.next_retry_at,
                error_message=excluded.error_message,updated_at=CURRENT_TIMESTAMP
            """, (item["instrument_id"], attempted, retry, str(exc)[:500]))
            con.commit(); con.close()
            details.append({"symbol": item["symbol"], "status": "failed", "error": str(exc)[:300]})
    return {
        "selected": len(candidates), "succeeded": successes, "partial": partials, "failed": failures,
        "approx_brs_requests": len(candidates) * 2, "request_gap_seconds": request_gap_seconds,
        "max_symbols_cap": 100, "minimum_history_sessions": min_bars,
        "details": details,
        "note": "Backfill is bounded and manual. Run again to continue with the next high-turnover symbols; no Fundai credits are consumed.",
    }


def run_monitor_cycle(keys: dict[str, str], *, stale_minutes: int = 20) -> dict[str, Any]:
    # Import the existing ingestion engine lazily to avoid module initialization cycles.
    import boursek_core as core
    started = time.perf_counter()
    start_iso = utc_now()
    con = core.connect_db()
    state = market_session_state(con)
    cur = con.execute(
        "INSERT INTO monitor_cycles(started_at,mode,market_state,status) VALUES(?,?,?,'running')",
        (start_iso, "brs_polling", state["state"]),
    )
    cycle_id = int(cur.lastrowid)
    con.commit()
    con.close()
    con = None
    try:
        received, inserted = core.sync_brs_market(keys)
        con = core.connect_db()
        scan = scan_market(con, stale_minutes=stale_minutes, create_decisions=True)
        rotations = record_rotation_reviews(con, scan)
        rotation_outcomes_updated = _update_rotation_outcomes(con, core.source_id(con, "BRS"))
        duration = (time.perf_counter() - started) * 1000
        con.execute(
            "UPDATE monitor_cycles SET finished_at=?,rows_received=?,instruments_scored=?,eligible_candidates=?,rotation_reviews=?,stale_instruments=?,status='success',duration_ms=? WHERE cycle_id=?",
            (utc_now(), received, scan["scored"], len(scan["eligible"]), rotations, scan.get("stale_count", 0), duration, cycle_id),
        )
        con.commit()
        result = {"cycle_id": cycle_id, "received": received, "inserted": inserted,
                  "scored": scan["scored"], "eligible": len(scan["eligible"]), "rotations": rotations,
                  "rotation_outcomes_updated": rotation_outcomes_updated,
                  "stale": scan.get("stale_count", 0), "duration_ms": round(duration, 1), "market_state": state["state"]}
        con.close(); con = None
        return result
    except Exception as exc:
        if con is not None:
            con.close(); con = None
        error_con = core.connect_db()
        error_con.execute("UPDATE monitor_cycles SET finished_at=?,status='failed',error_message=?,duration_ms=? WHERE cycle_id=?",
                    (utc_now(), str(exc)[:1000], (time.perf_counter() - started) * 1000, cycle_id))
        error_con.commit()
        error_con.close()
        raise


def _pid_is_alive(pid: int | None) -> bool:
    if not pid or int(pid) <= 0:
        return False
    if os.name == "nt":
        # PROCESS_QUERY_LIMITED_INFORMATION is sufficient to test process existence.
        kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x1000, 0, int(pid))
        if handle:
            kernel32.CloseHandle(handle)
            return True
        # ERROR_INVALID_PARAMETER means no process with this PID; access denied
        # is treated as alive rather than risking a duplicate monitor.
        return ctypes.get_last_error() != 87
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return False


def _claim_monitor_runtime(con: sqlite3.Connection, interval_seconds: int) -> None:
    """Atomically prevent a second local market monitor from polling BRS."""
    con.execute("BEGIN IMMEDIATE")
    row = con.execute("SELECT process_id,heartbeat_at,state,interval_seconds FROM monitor_runtime WHERE singleton_id=1").fetchone()
    if row:
        heartbeat = _parse_dt(row["heartbeat_at"])
        age = (datetime.now(timezone.utc) - heartbeat).total_seconds() if heartbeat else None
        max_age = max(180, int(row["interval_seconds"] or 300) * 2 + 30)
        fresh_heartbeat = age is not None and age <= max_age
        if row["state"] in {"running", "waiting"} and fresh_heartbeat and _pid_is_alive(row["process_id"]):
            con.rollback()
            raise RuntimeError("یک نمونه دیگر از پایش بورسک در حال اجراست؛ برای جلوگیری از درخواست تکراری BRS، نمونه دوم اجرا نشد.")
    _set_monitor_runtime(con, "waiting", interval_seconds, started_at=utc_now())


def monitor_loop(keys: dict[str, str], interval_seconds: int = 300, *, once: bool = False,
                 market_open: str | None = None, market_close: str | None = None,
                 stale_minutes: int = 20, stop_event=None,
                 stop_after_market_close: bool = False) -> int:
    import boursek_core as core
    if interval_seconds < 300:
        raise ValueError("برای جلوگیری از فشار غیرضروری به منبع، فاصله پایش کمتر از ۳۰۰ ثانیه مجاز نیست.")
    con = core.connect_db()
    try:
        _claim_monitor_runtime(con, interval_seconds)
    finally:
        con.close()
    print("Boursek Market Monitor | BRS polling | no order execution")
    print(f"فاصله پایش: {interval_seconds} ثانیه | ساعات بازار: {market_open or '09:00'} تا {market_close or '12:30'} تهران")
    print("Fundai streams are disabled by default to protect credits. Ctrl+C to stop.")
    has_seen_market_open = False
    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                return 0
            con = core.connect_db()
            state = market_session_state(con, market_open=market_open, market_close=market_close)
            interval_setting = max(300, int(app_setting(con, "monitor_interval_seconds", str(interval_seconds))))
            stale_setting = int(app_setting(con, "monitor_stale_after_minutes", str(stale_minutes)))
            _set_monitor_runtime(con, "waiting", interval_setting)
            con.close()
            if not state["is_market_open"]:
                print(f"[{state['local_time']}] بازار بسته/غیرروز معاملاتی ({state['state']})؛ پایش در حالت انتظار.")
                if once or (stop_after_market_close and has_seen_market_open):
                    return 0
                wait_seconds = 60
            else:
                has_seen_market_open = True
                con = core.connect_db()
                _set_monitor_runtime(con, "running", interval_setting)
                con.close()
                try:
                    result = run_monitor_cycle(keys, stale_minutes=stale_setting)
                    print(f"[{iran_now().strftime('%H:%M:%S')}] نمادها={result['received']} | تاریخچه کافی={result['scored']} | نامزد مناسب={result['eligible']} | بررسی جابه‌جایی={result['rotations']} | ارزیابی گردش={result['rotation_outcomes_updated']} | داده کهنه={result['stale']} | {result['duration_ms']}ms")
                    con = core.connect_db()
                    _set_monitor_runtime(con, "waiting", interval_setting)
                    con.close()
                except Exception as exc:
                    con = core.connect_db()
                    _set_monitor_runtime(con, "error", interval_setting, last_error=str(exc)[:500])
                    con.close()
                    print(f"خطای چرخه پایش: {exc}")
                    con = core.connect_db()
                    _set_monitor_runtime(con, "waiting", interval_setting, last_error=str(exc)[:500])
                    con.close()
                if once:
                    return 0
                wait_seconds = interval_setting
            # Refresh heartbeat during sleep so the dashboard can distinguish running from abandoned.
            end_at = time.monotonic() + wait_seconds
            while time.monotonic() < end_at:
                sleep_for = min(10, max(1, end_at - time.monotonic()))
                if stop_event is not None:
                    if stop_event.wait(sleep_for):
                        return 0
                else:
                    time.sleep(sleep_for)
                con = core.connect_db()
                _set_monitor_runtime(con, "waiting", interval_setting)
                con.close()
    finally:
        try:
            con = core.connect_db()
            con.execute("UPDATE monitor_runtime SET state='stopped',heartbeat_at=?,last_error=NULL WHERE singleton_id=1", (utc_now(),))
            con.commit()
            con.close()
        except Exception:
            pass


def _rows_as_dicts(con: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in con.execute(sql, params).fetchall()]


def _csv_bytes(rows: list[dict[str, Any]]) -> bytes:
    import io
    if not rows:
        return "\ufeff".encode("utf-8")
    buffer = io.StringIO(newline="")
    fields: list[str] = []
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    def spreadsheet_safe(value: Any) -> Any:
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value
    writer.writerows({k: spreadsheet_safe(v) for k, v in row.items()} for row in rows)
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def build_performance_report(con: sqlite3.Connection, days: int = 30) -> dict[str, Any]:
    days = max(1, min(3650, int(days)))
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    until = now.isoformat(timespec="seconds")
    decisions = _rows_as_dicts(con, """
      SELECT d.decision_id,d.model_version,d.rule_set_version,d.decision_at,d.decision_type,
             i.symbol,i.name,ri.symbol AS related_symbol,d.score,d.related_score,d.score_gap,
             d.reference_price,d.confidence,d.data_coverage_pct,d.data_freshness,d.rationale_json,
             d.action_status
      FROM strategy_decisions d LEFT JOIN instruments i ON i.instrument_id=d.instrument_id
      LEFT JOIN instruments ri ON ri.instrument_id=d.related_instrument_id
      WHERE d.decision_at>=? ORDER BY d.decision_at
    """, (since,))
    rotations = _rows_as_dicts(con, """
      SELECT r.rotation_id,r.observed_at,h.symbol AS held_symbol,c.symbol AS candidate_symbol,
             r.held_score,r.candidate_score,r.score_gap,r.candidate_momentum_5d,r.candidate_momentum_20d,
             r.held_momentum_5d,r.held_momentum_20d,r.estimated_round_trip_cost_pct,r.proposed_fraction_pct,
             r.persistence_cycles,r.status,r.rationale_json,r.model_version
      FROM rotation_reviews r JOIN instruments h ON h.instrument_id=r.held_instrument_id
      JOIN instruments c ON c.instrument_id=r.candidate_instrument_id
      WHERE r.observed_at>=? ORDER BY r.observed_at
    """, (since,))
    outcomes = _rows_as_dicts(con, """
      SELECT d.decision_at,d.decision_type,i.symbol,d.score,d.reference_price,d.signal_trade_date,
             o.horizon_sessions,o.outcome_trade_date,o.entry_price,o.outcome_price,o.return_pct,o.quality_status
      FROM decision_outcomes o JOIN strategy_decisions d USING(decision_id)
      LEFT JOIN instruments i ON i.instrument_id=d.instrument_id
      WHERE d.decision_at>=? ORDER BY d.decision_at,o.horizon_sessions
    """, (since,))
    rotation_outcomes = _rows_as_dicts(con, """
      SELECT rr.observed_at,h.symbol AS held_symbol,c.symbol AS candidate_symbol,
             o.horizon_sessions,o.held_outcome_date,o.candidate_outcome_date,
             o.held_return_pct,o.candidate_return_pct,o.relative_outperformance_pct,
             o.estimated_round_trip_cost_pct,o.relative_after_cost_pct,o.quality_status
      FROM rotation_outcomes o JOIN rotation_reviews rr USING(rotation_id)
      JOIN instruments h ON h.instrument_id=rr.held_instrument_id
      JOIN instruments c ON c.instrument_id=rr.candidate_instrument_id
      WHERE rr.observed_at>=? ORDER BY rr.observed_at,o.horizon_sessions
    """, (since,))
    transactions = _rows_as_dicts(con, """
      SELECT t.executed_at,i.symbol,t.side,t.quantity,t.unit_price,t.fees,t.taxes,t.currency,t.price_unit,
             t.mode
      FROM portfolio_transactions t JOIN instruments i USING(instrument_id)
      WHERE t.executed_at>=? ORDER BY t.executed_at
    """, (since,))
    cycles = _rows_as_dicts(con, """
      SELECT started_at,finished_at,mode,market_state,rows_received,instruments_scored,eligible_candidates,
             rotation_reviews,stale_instruments,status,error_message,duration_ms
      FROM monitor_cycles WHERE started_at>=? ORDER BY started_at
    """, (since,))
    quality = _rows_as_dicts(con, """
      SELECT q.detected_at,s.code AS source,q.dataset,i.symbol,q.issue_code,q.severity,q.details,q.resolved_at
      FROM data_quality_issues q JOIN data_sources s USING(source_id)
      LEFT JOIN instruments i USING(instrument_id)
      WHERE q.detected_at>=? ORDER BY q.detected_at
    """, (since,))
    health = _rows_as_dicts(con, """
      SELECT h.checked_at,s.code AS source,h.dns_ok,h.tcp_ok,h.tls_ok,h.http_status,h.latency_ms,h.success,h.error_code,h.error_message
      FROM source_health_checks h JOIN data_sources s USING(source_id)
      WHERE h.checked_at>=? ORDER BY h.checked_at
    """, (since,))
    backfill = _rows_as_dicts(con, """
      SELECT i.symbol,st.status,st.price_rows,st.flow_rows,st.attempt_count,st.last_attempted_at,
             st.last_success_at,st.next_retry_at,st.error_message
      FROM history_backfill_state st JOIN instruments i USING(instrument_id)
      ORDER BY st.updated_at DESC LIMIT 500
    """)
    positions = reconstruct_positions(con)
    counts_by_type: dict[str, int] = defaultdict(int)
    decisions_by_action_status: dict[str, int] = defaultdict(int)
    for d in decisions:
        counts_by_type[d["decision_type"]] += 1
        decisions_by_action_status[d["action_status"] or "unknown"] += 1
    successful_cycles = sum(1 for x in cycles if x["status"] == "success")
    failed_cycles = sum(1 for x in cycles if x["status"] != "success")
    stale = sum(int(x["stale_instruments"] or 0) for x in cycles)
    portfolio_summary = positions["summary"]
    outcomes_by_horizon: dict[str, Any] = {}
    for horizon in (5, 10, 20):
        samples = [float(x["return_pct"]) for x in outcomes if int(x["horizon_sessions"]) == horizon]
        wins = [x for x in samples if x > 0]
        losses = [x for x in samples if x < 0]
        outcomes_by_horizon[str(horizon)] = {
            "evaluated_signals": len(samples),
            "positive_return_rate_pct": len(wins) / len(samples) * 100 if samples else None,
            "average_return_pct": sum(samples) / len(samples) if samples else None,
            "average_positive_pct": sum(wins) / len(wins) if wins else None,
            "average_negative_pct": sum(losses) / len(losses) if losses else None,
        }
    rotation_outcomes_by_horizon: dict[str, Any] = {}
    for horizon in (5, 10, 20):
        sample = [x for x in rotation_outcomes if int(x["horizon_sessions"]) == horizon]
        relative = [float(x["relative_outperformance_pct"]) for x in sample]
        after_cost = [float(x["relative_after_cost_pct"]) for x in sample if x["relative_after_cost_pct"] is not None]
        rotation_outcomes_by_horizon[str(horizon)] = {
            "evaluated_rotations": len(sample),
            "candidate_outperformed_rate_pct": (sum(1 for x in relative if x > 0) / len(relative) * 100) if relative else None,
            "average_relative_outperformance_pct": (sum(relative) / len(relative)) if relative else None,
            "after_cost_samples": len(after_cost),
            "positive_after_cost_rate_pct": (sum(1 for x in after_cost if x > 0) / len(after_cost) * 100) if after_cost else None,
            "average_relative_after_cost_pct": (sum(after_cost) / len(after_cost)) if after_cost else None,
        }
    rotation_status_counts: dict[str, int] = defaultdict(int)
    for rotation in rotations:
        rotation_status_counts[rotation["status"]] += 1
    quality_severity_counts: dict[str, int] = defaultdict(int)
    for issue in quality:
        quality_severity_counts[issue["severity"]] += 1
    history_coverage = con.execute("""
      SELECT COUNT(*) FROM (
        SELECT instrument_id FROM daily_bars
        WHERE source_id=(SELECT source_id FROM data_sources WHERE code='BRS') AND price_basis='raw'
        GROUP BY instrument_id HAVING COUNT(*)>=20
      )
    """).fetchone()[0]
    fresh_history_cutoff = (now - timedelta(hours=72)).isoformat(timespec="seconds")
    fresh_history_coverage = con.execute("""
      SELECT COUNT(*) FROM (
        SELECT instrument_id FROM daily_bars
        WHERE source_id=(SELECT source_id FROM data_sources WHERE code='BRS') AND price_basis='raw'
        GROUP BY instrument_id HAVING COUNT(*)>=20 AND MAX(fetched_at)>=?
      )
    """, (fresh_history_cutoff,)).fetchone()[0]
    report = {
        "report_version": "1.0",
        "application": "Boursek DataCore",
        "application_version": EXT_VERSION,
        "model_version": MODEL_VERSION,
        "rule_set_version": RULESET_VERSION,
        "strategy_configuration": {
            "minimum_history_sessions": 20,
            "stale_after_minutes": int(app_setting(con, "monitor_stale_after_minutes", "20")),
            "monitor_interval_seconds": int(app_setting(con, "monitor_interval_seconds", "300")),
            "rotation_min_score": float(app_setting(con, "rotation_min_score", "65")),
            "rotation_min_score_gap": float(app_setting(con, "rotation_min_score_gap", "15")),
            "rotation_persistence_cycles": int(app_setting(con, "rotation_persistence_cycles", "3")),
            "rotation_fraction_pct": float(app_setting(con, "rotation_fraction_pct", "25")),
            "estimated_round_trip_cost_pct": app_setting(con, "rotation_round_trip_cost_pct", "") or None,
            "fundai_streams_enabled": False,
            "automatic_order_execution": False,
            "monitoring_source": "BRS AllSymbols polling",
        },
        "generated_at_utc": until,
        "period": {"from_utc": since, "to_utc": until, "days": days},
        "data_inventory": {
            "instruments": con.execute("SELECT COUNT(*) FROM instruments").fetchone()[0],
            "quotes": con.execute("SELECT COUNT(*) FROM quote_snapshots").fetchone()[0],
            "daily_bars": con.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0],
            "client_type_daily": con.execute("SELECT COUNT(*) FROM client_type_daily").fetchone()[0],
            "codal_filings": con.execute("SELECT COUNT(*) FROM codal_filings").fetchone()[0],
            "fund_nav_history": con.execute("SELECT COUNT(*) FROM fund_nav_history").fetchone()[0],
        },
        "performance": {
            "decisions_total": len(decisions), "decisions_by_type": dict(counts_by_type),
            "decisions_by_action_status": dict(decisions_by_action_status),
            "rotation_reviews": len(rotations), "monitor_cycles": len(cycles),
            "monitor_success_cycles": successful_cycles, "monitor_failed_cycles": failed_cycles,
            "monitor_success_rate_pct": (successful_cycles / len(cycles) * 100) if cycles else None,
            "stale_instrument_observations": stale,
            "history_coverage_symbols_20plus_sessions": history_coverage,
            "fresh_history_coverage_symbols_20plus_sessions": fresh_history_coverage,
            "forward_signal_outcomes_by_horizon": outcomes_by_horizon,
            "rotation_forward_outcomes_by_horizon": rotation_outcomes_by_horizon,
            "rotation_status_counts": dict(rotation_status_counts),
            "data_quality_severity_counts": dict(quality_severity_counts),
            "portfolio": portfolio_summary,
            "actual_vs_paper_separated": True,
            "unmatched_sell_records": positions["unmatched_sells"],
        },
        "latest_rotation_reviews": rotations[-20:],
        "limitations": [
            "فقط تصمیم‌ها و معاملات ثبت‌شده در دیتابیس قابل ارزیابی‌اند؛ نبود معامله ثبت‌شده به معنی سود یا زیان صفر نیست.",
            "تا وقتی تاریخچه کافی برای هر نماد همگام نشده باشد، آن نماد وارد رتبه‌بندی فرصت‌ها نمی‌شود.",
            "امتیاز فرصت، پیش‌بینی قطعی بازده نیست و به‌تنهایی دستور خرید یا فروش محسوب نمی‌شود.",
            "داده BRS با واحد provider_native تا زمان تأیید واحد نگهداری می‌شود؛ PnL بازاری با آن محاسبه نمی‌شود.",
            "گزارش هیچ API key، DPAPI secret، شناسه حساب ارائه‌دهنده، payload خام یا مسیر شخصی ویندوز را شامل نمی‌شود.",
            "پایش پیوسته فقط در زمان اجرای فرآیند محلی و روشن/بیدار بودن رایانه انجام می‌شود؛ این نسخه سرویس ابری یا اجرای پس‌زمینه توسط دستیار نیست.",
        ],
        "decisions": decisions,
        "rotations": rotations,
        "decision_outcomes": outcomes,
        "rotation_outcomes": rotation_outcomes,
        "portfolio_transactions": transactions,
        "open_positions": positions["positions"],
        "realized_trade_matches": positions["realized_trades"],
        "monitor_cycles": cycles,
        "data_quality_issues": quality,
        "source_health_checks": health,
        "history_backfill_state": backfill,
    }
    return report


def _render_report_html(report: dict[str, Any]) -> str:
    perf = report["performance"]
    port = perf["portfolio"]
    esc = lambda x: html.escape(str(x if x is not None else "—"))
    type_rows = "".join(f"<tr><td>{esc(k)}</td><td>{v}</td></tr>" for k, v in perf["decisions_by_type"].items()) or "<tr><td colspan='2'>تصمیم ثبت نشده</td></tr>"
    outcome_rows = "".join(
        f"<tr><td>{h} جلسه</td><td>{v['evaluated_signals']}</td><td>{esc(v['positive_return_rate_pct'])}</td><td>{esc(v['average_return_pct'])}</td></tr>"
        for h, v in perf["forward_signal_outcomes_by_horizon"].items()
    ) or "<tr><td colspan='4'>هنوز نتیجه پیشرو ثبت نشده است</td></tr>"
    rotation_outcome_rows = "".join(
        f"<tr><td>{h} جلسه</td><td>{v['evaluated_rotations']}</td><td>{esc(v['candidate_outperformed_rate_pct'])}</td><td>{esc(v['average_relative_outperformance_pct'])}</td><td>{esc(v['positive_after_cost_rate_pct'])}</td></tr>"
        for h, v in perf["rotation_forward_outcomes_by_horizon"].items()
    ) or "<tr><td colspan='5'>هنوز نتیجه گردش سرمایه ثبت نشده است</td></tr>"
    return f"""<!doctype html><html lang='fa' dir='rtl'><meta charset='utf-8'><title>گزارش عملکرد بورسک</title>
    <style>body{{font:14px Tahoma,sans-serif;background:#f3f6fb;color:#162238;margin:30px}}.wrap{{max-width:1100px;margin:auto}}.grid{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}}.card{{background:white;border:1px solid #dce4f0;border-radius:12px;padding:16px}}h1,h2{{color:#174dce}}table{{border-collapse:collapse;width:100%;background:#fff;margin:12px 0}}td,th{{border-bottom:1px solid #dce4f0;padding:10px;text-align:right}}small{{color:#65758d}}.warn{{background:#fff5df;padding:14px;border-radius:10px}}</style>
    <div class='wrap'><h1>گزارش ممیزی عملکرد بورسک</h1><p>نسخه {esc(report['application_version'])} · موتور {esc(report['model_version'])} · {esc(report['generated_at_utc'])}</p>
    <div class='grid'><div class='card'><small>تصمیم‌های ثبت‌شده</small><h2>{perf['decisions_total']}</h2></div><div class='card'><small>چرخه‌های پایش موفق</small><h2>{perf['monitor_success_cycles']}/{perf['monitor_cycles']}</h2></div><div class='card'><small>بررسی گردش سرمایه</small><h2>{perf['rotation_reviews']}</h2></div><div class='card'><small>موقعیت‌های باز ثبت‌شده</small><h2>{port['open_positions']}</h2></div></div>
    <h2>ترکیب تصمیم‌ها</h2><table><tr><th>نوع تصمیم</th><th>تعداد</th></tr>{type_rows}</table>
    <h2>ارزیابی پیشرو نامزدهای خرید</h2><table><tr><th>افق</th><th>نمونه ارزیابی‌شده</th><th>نرخ بازده مثبت (%)</th><th>میانگین بازده (%)</th></tr>{outcome_rows}</table>
    <p><small>این بخش بازده قیمت پس از سیگنال را روی داده همان منبع نشان می‌دهد؛ کارمزد، امکان اجرای سفارش، صف و لغزش قیمت در آن منظور نشده است.</small></p>
    <h2>ارزیابی پیشنهادهای گردش سرمایه</h2><table><tr><th>افق</th><th>نمونه</th><th>درصد دفعات برتری نامزد (%)</th><th>میانگین برتری نسبی (%)</th><th>درصد برتری پس از هزینه (%)</th></tr>{rotation_outcome_rows}</table>
    <p><small>مقایسه بر مبنای بازده نسبی نامزد نسبت به سهم نگهداری‌شده است. نتیجه پس از هزینه فقط وقتی محاسبه می‌شود که هزینه رفت‌وبرگشت تنظیم شده باشد.</small></p>
    <h2>عملکرد معاملات ثبت‌شده</h2><table><tr><th>شاخص</th><th>مقدار</th></tr><tr><td>سود/زیان تحقق‌یافته FIFO</td><td>{esc(port['realized_pnl'])}</td></tr><tr><td>نرخ معاملات سودده</td><td>{esc(port['win_rate_pct'])}</td></tr><tr><td>Profit Factor</td><td>{esc(port['profit_factor'])}</td></tr><tr><td>کارمزد و مالیات ثبت‌شده</td><td>{esc(port['fees_and_taxes'])}</td></tr><tr><td>فروش بدون موجودی متناظر</td><td>{esc(port['unmatched_sell_count'])}</td></tr></table>
    <h2>محدودیت‌ها</h2><div class='warn'><ul>{''.join('<li>'+esc(x)+'</li>' for x in report['limitations'])}</ul></div>
    <p><small>این گزارش، ممیزی فنی داده و تصمیم‌های ثبت‌شده است؛ توصیه سرمایه‌گذاری یا اثبات سودآوری آینده نیست. Actual و Paper در داده تفکیک شده‌اند.</small></p></div></html>"""


def export_report_bundle(con: sqlite3.Connection, days: int = 30, output: str | None = None) -> Path:
    report = build_performance_report(con, days)
    app_data = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local" / "share"))) / "Boursek" / "reports"
    app_data.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = Path(output).expanduser() if output else app_data / f"boursek_performance_{stamp}.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    csv_sets = {
        "decisions.csv": report["decisions"],
        "rotations.csv": report["rotations"],
        "decision_outcomes.csv": report["decision_outcomes"],
        "rotation_outcomes.csv": report["rotation_outcomes"],
        "portfolio_transactions.csv": report["portfolio_transactions"],
        "open_positions.csv": report["open_positions"],
        "realized_trade_matches.csv": report["realized_trade_matches"],
        "monitor_cycles.csv": report["monitor_cycles"],
        "data_quality_issues.csv": report["data_quality_issues"],
        "source_health.csv": report["source_health_checks"],
        "history_backfill.csv": report["history_backfill_state"],
    }
    warnings_count = len(report["limitations"]) + len(report["data_quality_issues"])
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("report.json", json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"))
        zf.writestr("report.html", _render_report_html(report).encode("utf-8"))
        for name, rows in csv_sets.items():
            zf.writestr(name, _csv_bytes(rows))
        zf.writestr("README_FA.txt", (
            "گزارش ممیزی بورسک\n"
            "report.json: گزارش کامل ساختاریافته برای بررسی فنی\n"
            "report.html: خلاصه قابل مشاهده\n"
            "CSV files: تصمیم‌ها، گردش سرمایه، معاملات و کیفیت داده\n"
            "هیچ کلید API، فایل DPAPI یا payload خام در بسته نیست.\n"
            "معاملات واقعی و آزمایشی در ستون mode از یکدیگر جدا هستند.\n"
        ).encode("utf-8"))
    con.execute(
        "INSERT INTO report_exports(report_from,report_to,report_file,included_decisions,included_rotations,included_transactions,status,warning_count) VALUES(?,?,?,?,?,?,?,?)",
        (report["period"]["from_utc"], report["period"]["to_utc"], target.name,
         len(report["decisions"]), len(report["rotations"]), len(report["portfolio_transactions"]), "success", warnings_count),
    )
    con.commit()
    return target


def add_portfolio_transaction(con: sqlite3.Connection, *, symbol: str, side: str, quantity: float,
                              unit_price: float, fees: float = 0, taxes: float = 0, mode: str = "real",
                              currency: str = "IRR", price_unit: str = "user_entered",
                              executed_at: str | None = None, note: str | None = None) -> int:
    symbol = str(symbol).strip().replace("ي", "ی").replace("ك", "ک")
    side = side.upper()
    if side not in {"BUY", "SELL"}:
        raise ValueError("side باید BUY یا SELL باشد")
    if quantity <= 0 or unit_price <= 0 or fees < 0 or taxes < 0:
        raise ValueError("تعداد و قیمت باید مثبت و هزینه‌ها نامنفی باشند")
    inst = con.execute("SELECT instrument_id FROM instruments WHERE symbol=? ORDER BY instrument_id LIMIT 1", (symbol,)).fetchone()
    if not inst:
        raise ValueError(f"نماد {symbol} در دیتابیس نیست؛ ابتدا همگام‌سازی BRS را اجرا کنید")
    iid = int(inst[0])
    if side == "SELL":
        pos = reconstruct_positions(con, mode=mode)
        held = sum(p["quantity"] for p in pos["positions"] if p["instrument_id"] == iid and p["currency"] == currency and p["price_unit"] == price_unit)
        if quantity > held + 1e-9:
            raise ValueError(f"فروش بیش از مانده ثبت‌شده مجاز نیست؛ مانده {held:g} است")
    when = executed_at or utc_now()
    cur = con.execute(
        "INSERT INTO portfolio_transactions(instrument_id,executed_at,side,quantity,unit_price,fees,taxes,currency,price_unit,mode,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (iid, when, side, quantity, unit_price, fees, taxes, currency, price_unit, mode, note),
    )
    con.commit()
    return int(cur.lastrowid)
