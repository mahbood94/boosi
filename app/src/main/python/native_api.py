# -*- coding: utf-8 -*-
"""Native Android bridge for Boursek. No local HTTP server or Termux required."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
from pathlib import Path
from typing import Any

import boursek_core as core
import boursek_mobile as mobile
import boursek_intelligence as intelligence
import brs_services

_monitor_lock = threading.RLock()
_monitor_thread: threading.Thread | None = None
_monitor_stop: threading.Event | None = None


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=mobile._json_default, separators=(",", ":"))


def configure(home: str, brs_key: str, fundai_key: str = "") -> str:
    """Set runtime paths/credentials in memory and initialize the private SQLite DB."""
    if not brs_key or len(brs_key.strip()) < 8:
        raise ValueError("کلید BRS وارد نشده یا بیش از حد کوتاه است.")
    root = Path(home).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    os.environ["BOURSEK_HOME"] = str(root)
    os.environ["BOURSEK_RUNTIME_MODE"] = "android-native"
    os.environ["BOURSEK_BRS_API_KEY"] = brs_key.strip()
    os.environ.pop("BOURSEK_BRS_API_KEY_FILE", None)
    if fundai_key and fundai_key.strip():
        os.environ["BOURSEK_FUNDAI_API_KEY"] = fundai_key.strip()
    else:
        os.environ.pop("BOURSEK_FUNDAI_API_KEY", None)
    os.environ.pop("BOURSEK_FUNDAI_API_KEY_FILE", None)
    db = core.init_db()
    con = core.connect_db()
    try:
        brs_services.ensure_tables(con)
    finally:
        con.close()
    return _json({"ok": True, "db_path": str(db), "runtime": "android-native", "version": "0.6.4"})


def health_json() -> str:
    import platform
    con = core.connect_db()
    try:
        integrity = con.execute("PRAGMA quick_check").fetchone()[0]
        tables = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    finally:
        con.close()
    return _json({"ok": integrity == "ok", "python": platform.python_version(),
                  "sqlite": sqlite3.sqlite_version, "integrity": integrity,
                  "tables": tables, "runtime": "android-native"})


def summary_json() -> str:
    return _json(mobile.mobile_summary())


def symbols_json(query: str = "", limit: int = 200) -> str:
    return _json(mobile.mobile_symbols(query, limit))


def opportunities_json(limit: int = 40) -> str:
    return _json(mobile.mobile_opportunities(limit))


def symbol_detail_json(symbol: str) -> str:
    return _json(mobile.mobile_symbol_detail(symbol))


def portfolio_json(mode: str = "") -> str:
    return _json(mobile.mobile_portfolio(mode or None))


def monitor_json() -> str:
    return _json(mobile.mobile_monitor())


def sync_and_analyze_json() -> str:
    keys = core.load_secrets(require_fundai=False)
    result = intelligence.run_monitor_cycle(keys)
    return _json({"ok": True, "result": result, "summary": mobile.mobile_summary()})


def _market_is_open() -> tuple[bool, str]:
    con = core.connect_db()
    try:
        state = intelligence.market_session_state(con, market_close="12:15")
        return bool(state.get("is_market_open")), str(state.get("state", "unknown"))
    finally:
        con.close()


def start_monitor() -> str:
    global _monitor_thread, _monitor_stop
    with _monitor_lock:
        if _monitor_thread is not None and _monitor_thread.is_alive():
            return _json({"ok": True, "already_running": True})
        is_open, state = _market_is_open()
        if not is_open:
            return _json({"ok": False, "error": "market_closed", "market_state": state,
                           "message": "پایش پیوسته فقط در ساعات بازبودن بازار شروع می‌شود."})
        keys = core.load_secrets(require_fundai=False)
        stop_event = threading.Event()
        _monitor_stop = stop_event

        def runner():
            try:
                intelligence.monitor_loop(keys, interval_seconds=300, market_close="12:15",
                                          stop_event=stop_event, stop_after_market_close=True)
            except Exception as exc:
                # The engine stores cycle errors in the database. Keep a safe summary only.
                print("Boursek native monitor stopped:", type(exc).__name__)

        _monitor_thread = threading.Thread(target=runner, name="BoursekMarketMonitor", daemon=True)
        _monitor_thread.start()
        return _json({"ok": True, "started": True, "interval_seconds": 300,
                      "stop_policy": "market-close"})


def stop_monitor() -> str:
    global _monitor_thread, _monitor_stop
    with _monitor_lock:
        if _monitor_stop is not None:
            _monitor_stop.set()
        thread = _monitor_thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=3.0)
    return _json({"ok": True, "active": bool(thread and thread.is_alive())})


def monitor_active() -> bool:
    with _monitor_lock:
        return bool(_monitor_thread is not None and _monitor_thread.is_alive())


def backup_database(destination: str) -> str:
    target = Path(destination).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    source_con = core.connect_db()
    dest_con = sqlite3.connect(str(target))
    try:
        source_con.backup(dest_con)
        result = dest_con.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError("اعتبار نسخه پشتیبان SQLite تأیید نشد.")
    finally:
        dest_con.close()
        source_con.close()
    return str(target)


def restore_database(source: str) -> str:
    if monitor_active():
        raise RuntimeError("ابتدا پایش بازار را متوقف کنید و سپس بازیابی را انجام دهید.")
    source_path = Path(source).expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError("فایل پشتیبان پیدا نشد.")
    check = sqlite3.connect(str(source_path))
    try:
        integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError("فایل پشتیبان سالم نیست.")
        has_schema = check.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'").fetchone()
        if not has_schema:
            raise RuntimeError("این فایل، دیتابیس معتبر بورسک نیست.")
    finally:
        check.close()
    destination = core.db_path()
    src = sqlite3.connect(str(source_path))
    dst = sqlite3.connect(str(destination))
    try:
        src.backup(dst)
        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError("بازیابی انجام شد اما اعتبار دیتابیس تأیید نشد.")
    finally:
        dst.close()
        src.close()
    return str(destination)


def export_report(destination: str, days: int = 30) -> str:
    from boursek_intelligence import export_report_bundle
    con = core.connect_db()
    try:
        path = export_report_bundle(con, days=max(1, min(3650, int(days))), output=destination)
        return str(path)
    finally:
        con.close()



def brs_api_catalog_json() -> str:
    return _json(brs_services.catalog_json())


def brs_api_usage_json() -> str:
    con = core.connect_db()
    try:
        return _json(brs_services.usage_summary(con))
    finally:
        con.close()


def brs_api_fetch_json(dataset: str, symbol: str = "", date: str = "",
                      date_start: str = "", date_end: str = "", page: int = 1,
                      title: str = "", company: str = "", date_field: str = "date_send",
                      count: int = 300) -> str:
    """Fetch one BRS dataset on demand and persist a redacted raw snapshot."""
    try:
        keys = core.load_secrets(require_fundai=False)
        if dataset == "all_symbols":
            # AllSymbols must pass through the normalized DataCore ingestion path,
            # not remain only as a raw diagnostic snapshot.
            received, inserted = core.sync_brs_market(keys)
            con = core.connect_db()
            try:
                usage = brs_services.usage_summary(con)
                latest_latency = (usage.get("latest") or {}).get("latency_ms")
                return _json({"ok": True, "dataset": dataset, "title": brs_services.API_CATALOG[dataset]["title"],
                              "http_status": 200, "response_status": "success", "row_count": received,
                              "stored_instruments": inserted, "normalized": True,
                              "latency_ms": latest_latency, "usage": usage})
            finally:
                con.close()
        con = core.connect_db()
        try:
            result = brs_services.fetch_and_store(
                con, dataset, key=keys["brs_api_key"], symbol=symbol, date=date,
                date_start=date_start, date_end=date_end, page=page, title=title,
                company=company, date_field=date_field, count=count
            )
            return _json(result)
        finally:
            con.close()
    except Exception as exc:
        # Persist only non-secret quota metadata from provider rejections.
        if isinstance(exc, brs_services.BRSServiceError) and exc.quota:
            try:
                con = core.connect_db()
                try:
                    brs_services.store_quota_event(
                        con, dataset, exc.quota, http_status=exc.http_status,
                        response_status=exc.response_status
                    )
                finally:
                    con.close()
            except Exception:
                pass
        # Never pass request URLs, headers or secret values to the UI.
        safe = str(exc).replace(keys.get("brs_api_key", "") if 'keys' in locals() else "\0", "[REDACTED]")
        result: dict[str, Any] = {"ok": False, "error": safe[:300], "dataset": dataset}
        if isinstance(exc, brs_services.BRSServiceError):
            result["http_status"] = exc.http_status
            result["response_status"] = exc.response_status
            result["quota"] = exc.quota
        return _json(result)


def sync_brs_market_json() -> str:
    try:
        keys = core.load_secrets(require_fundai=False)
        total, inserted = core.sync_brs_market(keys)
        con = core.connect_db()
        try:
            brs_services.ensure_tables(con)
            return _json({"ok": True, "dataset": "all_symbols", "row_count": total,
                          "stored_instruments": inserted, "usage": brs_services.usage_summary(con)})
        finally:
            con.close()
    except Exception as exc:
        key = keys.get("brs_api_key", "") if 'keys' in locals() else ""
        result: dict[str, Any] = {"ok": False, "error": str(exc).replace(key, "[REDACTED]")[:300],
                                  "dataset": "all_symbols"}
        if isinstance(exc, core.ApiError):
            result["http_status"] = exc.status
            result["response_status"] = exc.response_status
            result["quota"] = exc.quota
        return _json(result)


def monitor_active_json() -> str:
    return _json({"active": monitor_active()})
