# -*- coding: utf-8 -*-
"""Direct BRS/TSETMC, Codal and IME API integration for Boursek Android.

The API key is supplied at runtime by the Android Keystore bridge. It is never
written to SQLite, logs, reports, or GitHub build artifacts.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

BASE_URL = "https://api.brsapi.ir"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36 OPR/106.0.0.0"
)
TIMEOUT_SECONDS = 20
MIN_REQUEST_INTERVAL_SECONDS = 1.25  # Conservative against the shared 5-minute quota.
_RATE_LOCK = threading.RLock()
_LAST_REQUEST_AT = 0.0

API_CATALOG: dict[str, dict[str, Any]] = {
    "all_symbols": {"title": "همه نمادها", "path": "/Tsetmc/AllSymbols.php", "params": {"type": "1"}, "symbol": False},
    "index": {"title": "شاخص بورس", "path": "/Tsetmc/Index.php", "params": {"type": "1"}, "symbol": False},
    "index_otc": {"title": "شاخص فرابورس", "path": "/Tsetmc/Index.php", "params": {"type": "2"}, "symbol": False},
    "index_selected": {"title": "شاخص‌های منتخب", "path": "/Tsetmc/Index.php", "params": {"type": "3"}, "symbol": False},
    "symbol": {"title": "اطلاعات جامع نماد", "path": "/Tsetmc/Symbol.php", "params": {}, "symbol": True},
    "nav": {"title": "NAV صندوق ETF", "path": "/Tsetmc/Nav.php", "params": {}, "symbol": True},
    "tsetmc_option": {"title": "بازار آپشن بورس", "path": "/Tsetmc/Option.php", "params": {}, "symbol": False},
    "transaction": {"title": "ریزمعاملات نماد", "path": "/Tsetmc/Transaction.php", "params": {}, "symbol": True, "date": True},
    "history_price": {"title": "تاریخچه قیمت", "path": "/Tsetmc/History.php", "params": {"type": "0"}, "symbol": True},
    "history_flow": {"title": "تاریخچه حقیقی و حقوقی", "path": "/Tsetmc/History.php", "params": {"type": "1"}, "symbol": True},
    "candles_intraday": {"title": "کندل روز جاری", "path": "/Tsetmc/Candlestick.php", "params": {"type": "1"}, "symbol": True},
    "candles_raw": {"title": "کندل روزانه تعدیل‌نشده", "path": "/Tsetmc/Candlestick.php", "params": {"type": "2"}, "symbol": True},
    "candles_adjusted": {"title": "کندل روزانه تعدیل‌شده", "path": "/Tsetmc/Candlestick.php", "params": {"type": "3"}, "symbol": True},
    "shareholder": {"title": "سهامداران عمده", "path": "/Tsetmc/Shareholder.php", "params": {}, "symbol": True, "date": True},
    "codal": {"title": "اطلاعیه‌های کدال", "path": "/Codal/v2/Announcement.php", "params": {}, "symbol": False},
    "ime_futures": {"title": "آتی بورس کالا", "path": "/IME/Futures.php", "params": {}, "symbol": False},
    "ime_option": {"title": "آپشن بورس کالا", "path": "/IME/Option.php", "params": {}, "symbol": False},
    "ime_certificate": {"title": "گواهی سپرده کالایی", "path": "/IME/Certificate.php", "params": {}, "symbol": False},
    "ime_fund": {"title": "صندوق‌های کالایی", "path": "/IME/Fund.php", "params": {}, "symbol": False},
    "ime_physical": {"title": "معاملات فیزیکی بورس کالا", "path": "/IME/Physical.php", "params": {}, "symbol": False, "date_range": True},
}

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class BRSServiceError(RuntimeError):
    def __init__(self, message: str, http_status: int | None = None,
                 response_status: str | None = None,
                 quota: dict[str, Any] | None = None):
        self.http_status = http_status
        self.response_status = response_status
        self.quota = quota
        super().__init__(message)


def wait_for_slot() -> None:
    """Wait for the minimum start interval. Prefer run_rate_limited for real calls."""
    global _LAST_REQUEST_AT
    with _RATE_LOCK:
        now = time.monotonic()
        delay = MIN_REQUEST_INTERVAL_SECONDS - (now - _LAST_REQUEST_AT)
        if delay > 0:
            time.sleep(delay)
        _LAST_REQUEST_AT = time.monotonic()


def run_rate_limited(request):
    """Run one network request while holding the shared lock for the full call."""
    with _RATE_LOCK:
        wait_for_slot()
        return request()


def ensure_tables(con: sqlite3.Connection) -> None:
    con.execute("""
        CREATE TABLE IF NOT EXISTS brs_api_snapshots (
            snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
            dataset TEXT NOT NULL,
            symbol TEXT,
            query_hash TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            http_status INTEGER NOT NULL,
            response_status TEXT,
            latency_ms REAL NOT NULL,
            row_count INTEGER NOT NULL,
            quota_json TEXT,
            payload_hash TEXT NOT NULL,
            payload_json TEXT NOT NULL
        )
    """)
    con.execute("CREATE INDEX IF NOT EXISTS idx_brs_api_snapshots_dataset_time ON brs_api_snapshots(dataset, fetched_at DESC)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_brs_api_snapshots_symbol_time ON brs_api_snapshots(symbol, fetched_at DESC)")
    # Additive migrations for existing DataCore databases. Never rebuild or drop user data.
    metric_columns = {row[1] for row in con.execute("PRAGMA table_info(brs_security_metrics)").fetchall()}
    additions = {
        "last_price_change": "REAL",
        "last_price_change_pct": "REAL",
        "close_price_change": "REAL",
        "close_price_change_pct": "REAL",
    }
    if metric_columns:
        for name, sql_type in additions.items():
            if name not in metric_columns:
                con.execute(f"ALTER TABLE brs_security_metrics ADD COLUMN {name} {sql_type}")
    con.commit()


def _redact_payload(value: Any, secret: str = "") -> Any:
    sensitive = {"key", "apikey", "api_key", "token", "secret", "authorization", "access_token"}
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            compact = str(k).lower().replace("-", "").replace("_", "")
            if compact in {s.replace("_", "") for s in sensitive}:
                out[str(k)] = "[REDACTED]"
            else:
                out[str(k)] = _redact_payload(v, secret)
        return out
    if isinstance(value, list):
        return [_redact_payload(v, secret) for v in value]
    if isinstance(value, str) and secret and secret in value:
        return value.replace(secret, "[REDACTED]")
    return value


def _extract_rows(payload: Any) -> list[dict[str, Any]]:
    """Extract row arrays and single-record objects (e.g. Index API responses)."""
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("data", "result", "items", "rows", "announcements", "symbols", "records"):
        value = payload.get(key)
        if isinstance(value, list):
            return [r for r in value if isinstance(r, dict)]
        if isinstance(value, dict):
            nested = _extract_rows(value)
            if nested:
                return nested
    # Some BRS endpoints, notably Index, return one object at the JSON root.
    row_signals = {
        "l18", "isin", "id", "date", "date_send", "date_publish", "index",
        "index_change", "index_equalWeight", "index_equalWeight_change",
        "open", "high", "low", "close", "close_price", "volume", "tvol",
        "contract_code", "option_symbol", "shareholder_name", "product_name",
    }
    if any(key in payload for key in row_signals):
        return [payload]
    return []


def _quota(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    account = payload.get("account")
    if not isinstance(account, dict):
        return None
    names = ("type", "exp", "usage_today", "usage_today_limit", "usage_5min", "usage_5min_limit", "request_block")
    return {k: account[k] for k in names if k in account}


def _safe_params(dataset: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"dataset": dataset, **{k: v for k, v in params.items() if k.lower() not in {"key", "token", "api_key"}}}


def _validate_date(value: str, label: str) -> str:
    value = str(value or "").strip()
    digit_map = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    value = value.translate(digit_map)
    if value and not DATE_RE.fullmatch(value):
        raise ValueError(f"فرمت {label} باید YYYY-MM-DD باشد.")
    return value


def build_request(dataset: str, *, key: str, symbol: str = "", date: str = "",
                  date_start: str = "", date_end: str = "", page: int = 1,
                  title: str = "", company: str = "", date_field: str = "date_send",
                  count: int = 300) -> tuple[str, dict[str, Any]]:
    spec = API_CATALOG.get(dataset)
    if not spec:
        raise ValueError("سرویس انتخاب‌شده در فهرست BRS شناخته نشد.")
    if not key or len(key.strip()) < 8:
        raise ValueError("کلید API معتبر وارد نشده است.")
    params: dict[str, Any] = dict(spec.get("params", {}))
    symbol = str(symbol or "").strip().replace("ي", "ی").replace("ك", "ک")
    if spec.get("symbol") and not symbol:
        raise ValueError("برای این سرویس باید نماد را وارد کنید.")
    if spec.get("symbol"):
        params["l18"] = symbol
    if spec.get("date"):
        d = _validate_date(date, "تاریخ")
        if d:
            params["date"] = d
    if dataset.startswith("candles_"):
        params["count"] = max(1, min(2000, int(count)))
    if dataset == "codal":
        if symbol:
            params["l18"] = symbol
        if company.strip():
            params["l30"] = company.strip()
        if title.strip():
            params["title"] = title.strip()
        ds = _validate_date(date_start, "تاریخ شروع")
        de = _validate_date(date_end, "تاریخ پایان")
        if ds and de and ds > de:
            raise ValueError("تاریخ شروع کدال نمی‌تواند بعد از تاریخ پایان باشد.")
        if ds:
            params["date_start"] = ds
        if de:
            params["date_end"] = de
        if date_field not in {"date_send", "date_publish", "date_title"}:
            raise ValueError("نوع تاریخ کدال معتبر نیست.")
        params["date_field"] = date_field
        params["page"] = max(1, int(page))
    if dataset == "ime_physical":
        ds = _validate_date(date_start, "تاریخ شروع")
        de = _validate_date(date_end, "تاریخ پایان")
        if ds and de and ds > de:
            raise ValueError("تاریخ شروع نمی‌تواند بعد از تاریخ پایان باشد.")
        if ds:
            params["date_start"] = ds
        if de:
            params["date_end"] = de
    params["key"] = key.strip()
    return f"{BASE_URL}{spec['path']}?{urlencode(params)}", _safe_params(dataset, params)


def _http_json(url: str, key: str) -> tuple[Any, int, float]:
    opener = build_opener(ProxyHandler({}))
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"}, method="GET")
    started = time.perf_counter()
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read()
            status = int(response.status)
    except HTTPError as exc:
        body = exc.read(4000).decode("utf-8", errors="replace")
        payload: Any = None
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            payload = None
        quota = _quota(payload)
        response_status = str(payload.get("status")) if isinstance(payload, dict) and payload.get("status") is not None else None
        if response_status == "rate_limit" or exc.code == 429:
            message = "سهمیه درخواست BRS پر شده است (HTTP 429). درخواست ردشده ممکن است در شمارنده مصرف هم ثبت شده باشد."
        elif response_status == "payment_required" or exc.code == 402:
            message = "سهمیه روزانه این سرویس به پایان رسیده یا برای این درخواست اشتراک لازم است."
        elif isinstance(payload, dict):
            raw_message = payload.get("message_error") or payload.get("message") or payload.get("error") or f"HTTP {exc.code}"
            message = str(raw_message).replace(key, "[REDACTED]")[:250]
        else:
            safe_body = body.replace(key, "[REDACTED]") if key else body
            message = f"پاسخ HTTP {exc.code}: {safe_body[:250]}"
        raise BRSServiceError(message, exc.code, response_status, quota) from exc
    except URLError as exc:
        reason = str(getattr(exc, "reason", "network error"))[:160]
        raise BRSServiceError(f"خطای شبکه در اتصال به BRS: {reason}") from exc
    except TimeoutError as exc:
        raise BRSServiceError("مهلت اتصال به BRS تمام شد.") from exc
    elapsed = (time.perf_counter() - started) * 1000
    try:
        payload = json.loads(body.decode("utf-8-sig", errors="replace"))
    except json.JSONDecodeError as exc:
        raise BRSServiceError("پاسخ سرور JSON معتبر نبود.", status) from exc
    return payload, status, elapsed


def request_json(dataset: str, *, key: str, symbol: str = "", date: str = "",
                 date_start: str = "", date_end: str = "", page: int = 1,
                 title: str = "", company: str = "", date_field: str = "date_send",
                 count: int = 300) -> dict[str, Any]:
    url, safe_params = build_request(dataset, key=key, symbol=symbol, date=date,
                                     date_start=date_start, date_end=date_end, page=page,
                                     title=title, company=company, date_field=date_field, count=count)
    payload, http_status, latency = run_rate_limited(lambda: _http_json(url, key))
    response_status = str(payload.get("status", "success")) if isinstance(payload, dict) else "success"
    successful = payload.get("successful") if isinstance(payload, dict) else None
    no_data = response_status.lower() in {"no_data", "nodata", "empty"}
    quota = _quota(payload)
    if successful is False and not no_data:
        if response_status.lower() == "rate_limit":
            message = "سهمیه درخواست BRS پر شده است؛ پیش از تلاش مجدد، سهمیه را بررسی کنید."
        elif response_status.lower() == "payment_required":
            message = "سهمیه روزانه این سرویس به پایان رسیده یا اشتراک لازم است."
        else:
            message = payload.get("message_error") or payload.get("message") or payload.get("error") or "سرویس درخواست را نپذیرفت."
        message = str(message).replace(key, "[REDACTED]")[:250]
        raise BRSServiceError(message, http_status, response_status, quota)
    rows = _extract_rows(payload)
    safe_payload = _redact_payload(payload, key)
    raw_json = json.dumps(safe_payload, ensure_ascii=False, separators=(",", ":"), default=str)
    payload_hash = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()
    query_hash = hashlib.sha256(json.dumps(safe_params, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return {
        "ok": True,
        "dataset": dataset,
        "title": API_CATALOG[dataset]["title"],
        "symbol": symbol,
        "http_status": http_status,
        "response_status": response_status,
        "no_data": no_data,
        "latency_ms": round(latency, 1),
        "row_count": len(rows),
        "rows": _redact_payload(rows, key),
        "quota": quota,
        "safe_params": safe_params,
        "payload_json": raw_json,
        "payload_hash": payload_hash,
        "query_hash": query_hash,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def store_snapshot(con: sqlite3.Connection, result: dict[str, Any]) -> int:
    ensure_tables(con)
    cur = con.execute(
        "INSERT INTO brs_api_snapshots(dataset,symbol,query_hash,fetched_at,http_status,response_status,latency_ms,row_count,quota_json,payload_hash,payload_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (result["dataset"], result.get("symbol") or None, result["query_hash"], result["fetched_at"],
         result["http_status"], result["response_status"], result["latency_ms"], result["row_count"],
         json.dumps(result["quota"], ensure_ascii=False) if result.get("quota") else None,
         result["payload_hash"], result["payload_json"]),
    )
    con.commit()
    return int(cur.lastrowid)




def store_external_snapshot(con: sqlite3.Connection, dataset: str, payload: Any, *, key: str, latency_ms: float) -> int:
    """Store a redacted provider response already consumed by a DataCore adapter."""
    rows = _extract_rows(payload)
    quota = _quota(payload)
    safe_payload = _redact_payload(payload, key)
    full_json = json.dumps(safe_payload, ensure_ascii=False, separators=(",", ":"), default=str)
    # AllSymbols rows are already normalized into DataCore tables/raw_records.
    # Keep only compact metadata here to avoid duplicating the full market payload
    # every five-minute monitoring cycle.
    payload_hash = hashlib.sha256(full_json.encode("utf-8")).hexdigest()
    metadata_json = json.dumps({"snapshot_mode": "metadata_only", "row_count": len(rows),
                                "quota": quota, "content_hash": payload_hash},
                               ensure_ascii=False, separators=(",", ":"), default=str)
    safe_params = {"dataset": dataset, "adapter": "datacore"}
    query_hash = hashlib.sha256(json.dumps(safe_params, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    status = str(payload.get("status", "success")) if isinstance(payload, dict) else "success"
    result = {"dataset": dataset, "symbol": "", "query_hash": query_hash, "fetched_at": fetched_at,
              "http_status": 200, "response_status": status, "latency_ms": round(float(latency_ms), 1),
              "row_count": len(rows), "quota": quota, "payload_hash": payload_hash, "payload_json": metadata_json}
    return store_snapshot(con, result)


def store_quota_event(con: sqlite3.Connection, dataset: str, quota: dict[str, Any],
                      *, http_status: int | None, response_status: str | None) -> int:
    """Persist quota metadata from an HTTP/API rejection without storing secrets."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    payload = {"error_event": True, "quota": quota, "response_status": response_status}
    raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    safe_params = {"dataset": dataset, "event": "quota_rejection"}
    query_hash = hashlib.sha256(json.dumps(safe_params, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    payload_hash = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()
    return store_snapshot(con, {
        "dataset": dataset, "symbol": "", "query_hash": query_hash, "fetched_at": now,
        "http_status": int(http_status or 0), "response_status": response_status or "error",
        "latency_ms": 0.0, "row_count": 0, "quota": quota,
        "payload_hash": payload_hash, "payload_json": raw_json,
    })


def fetch_and_store(con: sqlite3.Connection, dataset: str, **kwargs: Any) -> dict[str, Any]:
    result = request_json(dataset, **kwargs)
    snapshot_id = store_snapshot(con, result)
    public = {k: v for k, v in result.items() if k != "payload_json"}
    public["snapshot_id"] = snapshot_id
    return public


def catalog_json() -> list[dict[str, Any]]:
    return [{"id": k, "title": v["title"], "requires_symbol": bool(v.get("symbol")),
             "supports_date": bool(v.get("date")), "supports_date_range": bool(v.get("date_range"))}
            for k, v in API_CATALOG.items()]


def usage_summary(con: sqlite3.Connection) -> dict[str, Any]:
    ensure_tables(con)
    rows = con.execute("SELECT quota_json,fetched_at FROM brs_api_snapshots WHERE quota_json IS NOT NULL ORDER BY snapshot_id DESC LIMIT 1").fetchone()
    count = con.execute("SELECT COUNT(*) FROM brs_api_snapshots").fetchone()[0]
    latest = con.execute("SELECT dataset,fetched_at,http_status,response_status,latency_ms,row_count FROM brs_api_snapshots ORDER BY snapshot_id DESC LIMIT 1").fetchone()
    quota = json.loads(rows[0]) if rows and rows[0] else None
    return {"snapshot_count": int(count), "quota": quota, "quota_at": rows[1] if rows else None,
            "latest": dict(zip(("dataset", "fetched_at", "http_status", "response_status", "latency_ms", "row_count"), latest)) if latest else None,
            "min_interval_seconds": MIN_REQUEST_INTERVAL_SECONDS}
