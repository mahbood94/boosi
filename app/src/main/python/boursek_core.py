#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Boursek DataCore - local-first market data ingestion and SQLite archive.

Python 3.10+; standard library only. Windows DPAPI encrypts credentials at rest.
The script never prints API keys or full request URLs.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import math
import os
import sqlite3
import sys
import time
from ctypes import wintypes
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote
from urllib.request import Request, build_opener, ProxyHandler

APP_NAME = "Boursek"
API_BASE_FUNDAI = "https://fundai.ir/api/data/v1"
API_BASE_BRS = "https://api.brsapi.ir"
TIMEOUT_SECONDS = 35
USER_AGENT_BRS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 OPR/106.0.0.0"
)


def app_dir() -> Path:
    # BOURSEK_HOME makes the same engine portable across Windows, Linux and containers.
    # On a VPS/container it should point to a persistent mounted directory.
    configured = os.environ.get("BOURSEK_HOME")
    if configured:
        path = Path(configured).expanduser().resolve()
    else:
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            base = str(Path.home() / ".local" / "share")
        path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    data_dir = app_dir() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "boursek.sqlite3"


def secrets_path() -> Path:
    return app_dir() / "secrets.dpapi"


def local_secrets_path() -> Path:
    # Android/Termux and other non-Windows local installs keep credentials inside
    # the app-private home directory with owner-only filesystem permissions.
    return app_dir() / "secrets.local.json"


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi_encrypt(raw: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("ذخیره رمزگذاری‌شده کلیدها در این بسته فقط روی Windows فعال است.")
    crypt32 = ctypes.WinDLL("Crypt32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
    in_buf = ctypes.create_string_buffer(raw)
    blob_in = DATA_BLOB(len(raw), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_ubyte)))
    blob_out = DATA_BLOB()
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in), "Boursek API credentials", None, None, None,
        0x1, ctypes.byref(blob_out)
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def _dpapi_decrypt(encrypted: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("بازیابی کلیدهای DPAPI فقط روی همان حساب Windows ممکن است.")
    crypt32 = ctypes.WinDLL("Crypt32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
    in_buf = ctypes.create_string_buffer(encrypted)
    blob_in = DATA_BLOB(len(encrypted), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_ubyte)))
    blob_out = DATA_BLOB()
    description = wintypes.LPWSTR()
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR),
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), ctypes.byref(description), None, None, None,
        0x1, ctypes.byref(blob_out)
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))
        if description:
            kernel32.LocalFree(ctypes.cast(description, ctypes.c_void_p))


def save_secrets(brs_key: str, fundai_key: str) -> None:
    payload = {
        "brs_api_key": brs_key.strip(),
        "fundai_api_key": fundai_key.strip(),
        "created_at": utc_now(),
    }
    if os.name == "nt":
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        target = secrets_path()
        temp = target.with_suffix(".tmp")
        temp.write_bytes(_dpapi_encrypt(raw))
        os.replace(temp, target)
        return

    # On Android, Termux's private app sandbox is the primary access boundary.
    # This file is NOT placed in shared storage, SQLite, logs, or the web client.
    target = local_secrets_path()
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(temp, 0o600)
    except OSError:
        pass
    os.replace(temp, target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass


def _read_secret_env(name: str) -> str:
    """Read a secret from an explicit *_FILE mount or direct environment variable."""
    file_name = os.environ.get(name + "_FILE", "").strip()
    if file_name:
        secret_path = Path(file_name)
        if not secret_path.is_file():
            raise RuntimeError(f"فایل secret برای {name} پیدا نشد.")
        return secret_path.read_text(encoding="utf-8").strip()
    return os.environ.get(name, "").strip()


def load_secrets(require_fundai: bool = True) -> dict[str, str]:
    # Server/container deployments should use mounted secrets. They are never logged,
    # written to SQLite, or included in reports. Windows desktop can retain DPAPI.
    env_brs = _read_secret_env("BOURSEK_BRS_API_KEY")
    env_fundai = _read_secret_env("BOURSEK_FUNDAI_API_KEY")
    if env_brs or env_fundai:
        if not env_brs:
            raise RuntimeError("کلید BRS در secrets/environment تنظیم نشده است.")
        if require_fundai and not env_fundai:
            raise RuntimeError("کلید Fundai در secrets/environment تنظیم نشده است.")
        return {"brs_api_key": env_brs, "fundai_api_key": env_fundai}

    if os.name != "nt":
        path = local_secrets_path()
        if not path.exists():
            raise RuntimeError("کلیدها ذخیره نشده‌اند. دستور setup-local را اجرا کنید.")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise RuntimeError("فایل محلی کلیدها قابل خواندن نیست؛ دوباره setup-local را اجرا کنید.") from exc
        if not isinstance(payload, dict) or not payload.get("brs_api_key") or (require_fundai and not payload.get("fundai_api_key")):
            raise RuntimeError("فایل کلیدها ناقص است؛ دوباره setup-local را اجرا کنید.")
        payload.setdefault("fundai_api_key", "")
        return payload

    path = secrets_path()
    if not path.exists():
        raise RuntimeError("کلیدها ذخیره نشده‌اند. ابتدا دستور setup را اجرا کنید.")
    payload = json.loads(_dpapi_decrypt(path.read_bytes()).decode("utf-8"))
    if not payload.get("brs_api_key") or (require_fundai and not payload.get("fundai_api_key")):
        raise RuntimeError("فایل کلیدها ناقص است؛ دوباره setup را اجرا کنید.")
    payload.setdefault("fundai_api_key", "")
    return payload


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")



def normalize_symbol(value: Any) -> str:
    return str(value or "").strip().replace("ي", "ی").replace("ك", "ک").replace("‌", "")


def as_num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        num = float(value)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def extract_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        for key in ("data", "result", "items", "rows"):
            value = payload.get(key)
            if isinstance(value, list):
                return [r for r in value if isinstance(r, dict)]
            if isinstance(value, dict):
                try:
                    return extract_rows(value)
                except ValueError:
                    pass
    raise ValueError("ساختار پاسخ JSON شناخته نشد؛ پاسخ خام ذخیره نشد.")


class ApiError(RuntimeError):
    def __init__(self, source: str, status: int | None, message: str,
                 response_status: str | None = None, quota: dict[str, Any] | None = None):
        self.source = source
        self.status = status
        self.response_status = response_status
        self.quota = quota
        super().__init__(f"{source}: {message}")


class DirectJsonClient:
    """Direct-only urllib client. It deliberately ignores system/environment proxies."""
    def __init__(self, source: str):
        self.source = source
        self.opener = build_opener(ProxyHandler({}))

    def get(self, url: str, headers: dict[str, str]) -> tuple[Any, dict[str, str], float]:
        started = time.perf_counter()
        req = Request(url, headers=headers, method="GET")
        try:
            with self.opener.open(req, timeout=TIMEOUT_SECONDS) as response:
                raw = response.read()
                elapsed = (time.perf_counter() - started) * 1000
                try:
                    payload = json.loads(raw.decode("utf-8-sig", errors="replace"))
                except json.JSONDecodeError as exc:
                    raise ApiError(self.source, response.status, "پاسخ JSON معتبر نبود.") from exc
                return payload, {k.lower(): v for k, v in response.headers.items()}, elapsed
        except HTTPError as exc:
            # Never include URL: BRS key is carried as a query parameter.
            body = exc.read(4000).decode("utf-8", errors="replace")
            response_status = None
            quota = None
            try:
                error_payload = json.loads(body)
            except json.JSONDecodeError:
                error_payload = None
            if self.source == "BRS" and isinstance(error_payload, dict):
                response_status = str(error_payload.get("status")) if error_payload.get("status") is not None else None
                try:
                    from brs_services import _quota
                    quota = _quota(error_payload)
                except Exception:
                    quota = None
            if exc.code == 429 or response_status == "rate_limit":
                message = "سهمیه درخواست BRS پر شده است (HTTP 429)."
            elif exc.code == 402 or response_status == "payment_required":
                message = "سهمیه روزانه این سرویس به پایان رسیده یا اشتراک لازم است."
            else:
                message = f"HTTP {exc.code}; پاسخ سرور: {body[:300]}"
            raise ApiError(self.source, exc.code, message, response_status, quota) from exc
        except URLError as exc:
            raise ApiError(self.source, None, f"خطای شبکه: {exc.reason}") from exc
        except TimeoutError as exc:
            raise ApiError(self.source, None, "مهلت اتصال تمام شد.") from exc


class BRSClient:
    def __init__(self, key: str):
        self.key = key
        self.client = DirectJsonClient("BRS")
        self.headers = {
            "User-Agent": USER_AGENT_BRS,
            "Accept": "application/json, text/plain, */*",
        }

    def all_symbols(self) -> tuple[list[dict[str, Any]], float]:
        from brs_services import run_rate_limited
        qs = urlencode({"key": self.key, "type": 1})
        try:
            payload, _, latency = run_rate_limited(lambda: self.client.get(
                f"{API_BASE_BRS}/Tsetmc/AllSymbols.php?{qs}", self.headers
            ))
        except ApiError as exc:
            if exc.quota:
                try:
                    from brs_services import store_quota_event
                    con = connect_db()
                    try:
                        store_quota_event(con, "all_symbols", exc.quota, http_status=exc.status,
                                          response_status=exc.response_status)
                    finally:
                        con.close()
                except Exception:
                    pass
            raise ApiError(exc.source, exc.status, str(exc).replace(self.key, "[REDACTED]"),
                           exc.response_status, exc.quota) from exc
        # AllSymbols is normalized by the established DataCore path; also retain
        # its redacted raw payload/account quota for the API diagnostics screen.
        try:
            from brs_services import store_external_snapshot
            con = connect_db()
            try:
                store_external_snapshot(con, "all_symbols", payload, key=self.key, latency_ms=latency)
            finally:
                con.close()
        except Exception:
            # The market sync must not fail solely because optional diagnostics storage failed.
            pass
        return extract_rows(payload), latency

    def history(self, symbol: str, history_type: int) -> tuple[list[dict[str, Any]], float]:
        if history_type not in (0, 1):
            raise ValueError("نوع تاریخچه باید ۰ یا ۱ باشد.")
        from brs_services import run_rate_limited
        qs = urlencode({"key": self.key, "type": history_type, "l18": symbol})
        try:
            payload, _, latency = run_rate_limited(lambda: self.client.get(
                f"{API_BASE_BRS}/Tsetmc/History.php?{qs}", self.headers
            ))
        except ApiError as exc:
            raise ApiError(exc.source, exc.status, str(exc).replace(self.key, "[REDACTED]"),
                           exc.response_status, exc.quota) from exc
        return extract_rows(payload), latency


class FundaiClient:
    def __init__(self, key: str):
        self.key = key
        self.client = DirectJsonClient("Fundai")
        self.headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": "Boursek-DataCore/0.1.0",
        }

    def get(self, path: str, params: dict[str, Any] | None = None):
        query = "?" + urlencode(params) if params else ""
        payload, headers, latency = self.client.get(
            f"{API_BASE_FUNDAI}{path}{query}", self.headers
        )
        return payload, headers, latency


def init_db() -> Path:
    schema = Path(__file__).with_name("schema.sql")
    if not schema.exists():
        raise RuntimeError("schema.sql کنار فایل اصلی پیدا نشد.")
    path = db_path()
    con = sqlite3.connect(path)
    try:
        with con:
            con.execute("PRAGMA foreign_keys=ON")
            con.executescript(schema.read_text(encoding="utf-8"))
            from boursek_intelligence import ensure_extensions
            ensure_extensions(con)
            con.execute("UPDATE schema_meta SET value='0.2.1' WHERE key='schema_version'")
    finally:
        con.close()
    return path


def connect_db() -> sqlite3.Connection:
    path = db_path()
    if not path.exists():
        init_db()
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=5000")
    from boursek_intelligence import ensure_extensions
    ensure_extensions(con)
    con.execute("UPDATE schema_meta SET value='0.2.1' WHERE key='schema_version'")
    con.commit()
    return con


def source_id(con: sqlite3.Connection, code: str) -> int:
    row = con.execute("SELECT source_id FROM data_sources WHERE code=?", (code,)).fetchone()
    if not row:
        raise RuntimeError(f"منبع {code} در رجیستری دیتابیس وجود ندارد.")
    return int(row[0])


def start_run(con: sqlite3.Connection, src_id: int, dataset: str, credits_before: float | None = None) -> int:
    cur = con.execute(
        "INSERT INTO ingestion_runs(source_id,dataset,started_at,status,request_count,credits_before) VALUES(?,?,?,'running',1,?)",
        (src_id, dataset, utc_now(), credits_before),
    )
    con.commit()
    return int(cur.lastrowid)


def finish_run(con: sqlite3.Connection, run_id: int, status: str, rows_received: int, rows_inserted: int,
               credits_after: float | None = None, error: str | None = None) -> None:
    con.execute(
        "UPDATE ingestion_runs SET finished_at=?,status=?,rows_received=?,rows_inserted=?,credits_after=?,error_message=? WHERE run_id=?",
        (utc_now(), status, rows_received, rows_inserted, credits_after, error, run_id),
    )
    con.commit()


def store_raw(con: sqlite3.Connection, src_id: int, dataset: str, payload: Any,
              instrument_id: int | None = None, provider_record_id: str | None = None,
              event_time: str | None = None) -> int:
    text = json_dump(payload)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    con.execute(
        "INSERT OR IGNORE INTO raw_records(source_id,dataset,instrument_id,provider_record_id,event_time,payload_hash,raw_payload) VALUES(?,?,?,?,?,?,?)",
        (src_id, dataset, instrument_id, provider_record_id, event_time, digest, text),
    )
    row = con.execute(
        "SELECT raw_record_id FROM raw_records WHERE source_id=? AND dataset=? AND payload_hash=?",
        (src_id, dataset, digest),
    ).fetchone()
    return int(row[0])


def instrument_type_from(row: dict[str, Any]) -> str:
    classification = str(row.get("cs") or "")
    if "صندوق" in classification:
        return "etf"
    if "حق تقدم" in classification or "حق‌تقدم" in classification:
        return "right"
    return "equity"


def get_or_upsert_instrument(con: sqlite3.Connection, source: str, row: dict[str, Any]) -> int:
    symbol = normalize_symbol(row.get("l18") or row.get("symbol"))
    if not symbol:
        raise ValueError("رکورد بدون نماد معاملاتی است.")
    name = row.get("l30") or row.get("name") or symbol
    isin = row.get("isin") or row.get("cisin")
    inst_type = instrument_type_from(row)
    market = "unclassified"
    existing = None
    if isin:
        existing = con.execute("SELECT instrument_id FROM instruments WHERE isin=?", (str(isin),)).fetchone()
    if not existing:
        existing = con.execute(
            "SELECT instrument_id FROM instruments WHERE symbol=? AND market=? AND instrument_type=?",
            (symbol, market, inst_type),
        ).fetchone()
    now = utc_now()
    if existing:
        instrument_id = int(existing[0])
        con.execute(
            "UPDATE instruments SET isin=COALESCE(?,isin),name=COALESCE(?,name),sector_code=COALESCE(?,sector_code),sector_name=COALESCE(?,sector_name),base_volume=COALESCE(?,base_volume),last_seen_at=? WHERE instrument_id=?",
            (str(isin) if isin else None, name, str(row.get("cs_id")) if row.get("cs_id") is not None else None,
             row.get("cs"), as_num(row.get("bvol")), now, instrument_id),
        )
    else:
        cur = con.execute(
            "INSERT INTO instruments(isin,symbol,name,market,instrument_type,sector_code,sector_name,base_volume,currency,status,first_seen_at,last_seen_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(isin) if isin else None, symbol, name, market, inst_type,
             str(row.get("cs_id")) if row.get("cs_id") is not None else None,
             row.get("cs"), as_num(row.get("bvol")), "IRR", "observed", now, now),
        )
        instrument_id = int(cur.lastrowid)
    src_id = source_id(con, source)
    for id_type, id_value in (("isin", isin), ("brs_id", row.get("id"))):
        if id_value is None or str(id_value).strip() == "":
            continue
        con.execute(
            "INSERT OR IGNORE INTO instrument_identifiers(instrument_id,source_id,identifier_type,identifier_value) VALUES(?,?,?,?)",
            (instrument_id, src_id, id_type, str(id_value)),
        )
    return instrument_id


def record_quality(con: sqlite3.Connection, run_id: int, src_id: int, dataset: str,
                   instrument_id: int | None, issue_code: str, severity: str, details: str) -> None:
    con.execute(
        "INSERT INTO data_quality_issues(run_id,source_id,dataset,instrument_id,issue_code,severity,details) VALUES(?,?,?,?,?,?,?)",
        (run_id, src_id, dataset, instrument_id, issue_code, severity, details),
    )


def assess_bar(row: dict[str, Any], *, prefix: str = "") -> tuple[str, list[tuple[str, str]]]:
    """Basic non-destructive OHLCV validation; return status and issues."""
    def pick(primary: str, fallback: str):
        return as_num(row.get(primary) if primary in row else row.get(fallback))
    issues: list[tuple[str, str]] = []
    low, high = pick("low_rial", "pmin"), pick("high_rial", "pmax")
    open_price = pick("open_rial", "pf")
    close = pick("close_rial", "pc")
    volume = pick("volume", "tvol")
    traded_value = pick("value_rial", "tval")
    if low is not None and high is not None and low > high:
        issues.append(("low_above_high", f"low={low}, high={high}"))
    if close is not None and low is not None and close < low:
        issues.append(("close_below_low", f"close={close}, low={low}"))
    if close is not None and high is not None and close > high:
        issues.append(("close_above_high", f"close={close}, high={high}"))
    if open_price is not None and open_price < 0:
        issues.append(("negative_open", f"open={open_price}"))
    if volume is not None and volume < 0:
        issues.append(("negative_volume", f"volume={volume}"))
    if traded_value is not None and traded_value < 0:
        issues.append(("negative_traded_value", f"value={traded_value}"))
    return ("flagged" if issues else "basic_validated"), issues


def sync_brs_market(keys: dict[str, str]) -> tuple[int, int]:
    rows, latency = BRSClient(keys["brs_api_key"]).all_symbols()
    con = connect_db()
    # Ensure additive BRS metric columns exist before writing new AllSymbols fields.
    from brs_services import ensure_tables as ensure_brs_tables
    ensure_brs_tables(con)
    src_id = source_id(con, "BRS")
    run_id = start_run(con, src_id, "all_symbols")
    inserted = 0
    observed = utc_now()
    con.execute("INSERT INTO source_health_checks(source_id,checked_at,dns_ok,tcp_ok,tls_ok,http_status,latency_ms,success) VALUES(?,?,1,1,1,200,?,1)", (src_id, observed, latency))
    try:
        for row in rows:
            try:
                iid = get_or_upsert_instrument(con, "BRS", row)
            except Exception as exc:
                record_quality(con, run_id, src_id, "all_symbols", None, "invalid_instrument", "warning", str(exc))
                continue
            raw_id = store_raw(con, src_id, "all_symbols", row, iid, str(row.get("id") or "") or None,
                               f"{observed} {row.get('time') or ''}".strip())
            con.execute(
                "INSERT OR REPLACE INTO brs_security_metrics(instrument_id,source_id,observed_at,source_time_text,shares_outstanding,base_volume,market_value_native,eps_native,pe_ratio,last_price_change,last_price_change_pct,close_price_change,close_price_change_pct,allowed_min_price,allowed_max_price,metrics_unit,unit_validation,raw_record_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (iid, src_id, observed, str(row.get("time") or ""), as_num(row.get("z")),
                 as_num(row.get("bvol")), as_num(row.get("mv")), as_num(row.get("eps")),
                 as_num(row.get("pe")), as_num(row.get("plc")), as_num(row.get("plp")),
                 as_num(row.get("pcc")), as_num(row.get("pcp")), as_num(row.get("tmin")),
                 as_num(row.get("tmax")), "provider_native", "unverified", raw_id),
            )
            con.execute(
                "INSERT OR IGNORE INTO quote_snapshots(instrument_id,source_id,quote_time,last_price,close_price,previous_close,open_price,high_price,low_price,volume,traded_value,trade_count,status,source_time_text,fetched_at,raw_record_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (iid, src_id, observed, as_num(row.get("pl")), as_num(row.get("pc")), as_num(row.get("py")),
                 as_num(row.get("pf")), as_num(row.get("pmax")), as_num(row.get("pmin")), as_num(row.get("tvol")),
                 as_num(row.get("tval")), int(row.get("tno") or 0) if row.get("tno") is not None else None,
                 "market_snapshot", str(row.get("time") or ""), observed, raw_id),
            )
            snap = con.execute("SELECT snapshot_id FROM quote_snapshots WHERE instrument_id=? AND source_id=? AND quote_time=?", (iid, src_id, observed)).fetchone()
            if snap:
                snapshot_id = int(snap[0])
                for level in range(1, 6):
                    for side, price_prefix, volume_prefix, count_prefix in (("bid", "pd", "qd", "zd"), ("ask", "po", "qo", "zo")):
                        price = as_num(row.get(f"{price_prefix}{level}"))
                        volume = as_num(row.get(f"{volume_prefix}{level}"))
                        order_count = as_num(row.get(f"{count_prefix}{level}"))
                        if price is not None or volume is not None or order_count is not None:
                            con.execute("INSERT OR REPLACE INTO orderbook_levels(snapshot_id,side,level,price,quantity,order_count) VALUES(?,?,?,?,?,?)",
                                        (snapshot_id, side, level, price, volume, int(order_count) if order_count is not None else None))
            if any(as_num(row.get(k)) is not None for k in ("Buy_CountI", "Buy_I_Volume", "Sell_I_Volume")):
                bi_count = as_num(row.get("Buy_CountI")) or 0.0
                si_count = as_num(row.get("Sell_CountI")) or 0.0
                bi_volume = as_num(row.get("Buy_I_Volume"))
                si_volume = as_num(row.get("Sell_I_Volume"))
                buyer_power = None
                if bi_count > 0 and si_count > 0 and bi_volume is not None and si_volume is not None and si_volume > 0:
                    avg_buy = bi_volume / bi_count
                    avg_sell = si_volume / si_count
                    if avg_sell > 0:
                        buyer_power = avg_buy / avg_sell
                con.execute(
                    "INSERT OR IGNORE INTO client_type_snapshots(instrument_id,source_id,observed_at,individual_buy_count,individual_sell_count,institutional_buy_count,institutional_sell_count,individual_buy_volume,individual_sell_volume,institutional_buy_volume,institutional_sell_volume,individual_buy_value,individual_sell_value,individual_net_flow_rial,individual_buyer_power,value_unit,unit_validation,source_time_text,raw_record_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (iid, src_id, observed, row.get("Buy_CountI"), row.get("Sell_CountI"), row.get("Buy_CountN"), row.get("Sell_CountN"),
                     row.get("Buy_I_Volume"), row.get("Sell_I_Volume"), row.get("Buy_N_Volume"), row.get("Sell_N_Volume"),
                     as_num(row.get("Buy_I_Value")), as_num(row.get("Sell_I_Value")), None, buyer_power,
                     "provider_native", "unverified", str(row.get("time") or ""), raw_id),
                )
            # Basic validity checks; do not silently discard or repair suspect source values.
            low, high = as_num(row.get("pmin")), as_num(row.get("pmax"))
            if low is not None and high is not None and low > high:
                record_quality(con, run_id, src_id, "all_symbols", iid, "low_above_high", "error", f"pmin={low}, pmax={high}")
            vol = as_num(row.get("tvol"))
            if vol is not None and vol < 0:
                record_quality(con, run_id, src_id, "all_symbols", iid, "negative_volume", "error", f"tvol={vol}")
            inserted += 1
        advances = declines = unchanged = traded = 0
        total_value = total_volume = 0.0
        for row in rows:
            last_price, previous_close = as_num(row.get("pl")), as_num(row.get("py"))
            row_volume = as_num(row.get("tvol")) or 0.0
            row_value = as_num(row.get("tval")) or 0.0
            has_traded = row_volume > 0 or (as_num(row.get("tno")) or 0) > 0
            total_volume += row_volume
            total_value += row_value
            if has_traded:
                traded += 1
                if last_price is not None and previous_close is not None:
                    if last_price > previous_close: advances += 1
                    elif last_price < previous_close: declines += 1
                    else: unchanged += 1
        con.execute(
            "INSERT OR REPLACE INTO market_breadth_snapshots(source_id,observed_at,market_code,total_symbols,traded_symbols,advancers,decliners,unchanged,total_traded_value_native,traded_value_unit,traded_value_unit_validation,total_traded_volume,fetched_at) VALUES(?,?,'all',?,?,?,?,?,?,'provider_native','unverified',?,?)",
            (src_id, observed, len(rows), traded, advances, declines, unchanged, total_value, total_volume, observed),
        )
        con.commit()
        finish_run(con, run_id, "success", len(rows), inserted)
    except Exception as exc:
        con.rollback()
        finish_run(con, run_id, "failed", len(rows), inserted, error=str(exc))
        raise
    finally:
        con.close()
    return len(rows), inserted


def sync_brs_history(keys: dict[str, str], symbol: str) -> dict[str, int]:
    client = BRSClient(keys["brs_api_key"])
    price_rows, latency0 = client.history(symbol, 0)
    # BRS ordinary-key limit is 300 requests per five minutes; keep >=1 second between calls.
    flow_rows, latency1 = client.history(symbol, 1)
    con = connect_db()
    src_id = source_id(con, "BRS")
    inst_row = con.execute("SELECT instrument_id FROM instruments WHERE symbol=? ORDER BY instrument_id LIMIT 1", (normalize_symbol(symbol),)).fetchone()
    if not inst_row:
        # Seed instrument from a matching item only if symbol history arrives before market snapshot.
        inst_id = get_or_upsert_instrument(con, "BRS", {"l18": symbol, "l30": symbol, "cs": "نامشخص"})
    else:
        inst_id = int(inst_row[0])
    run_id = start_run(con, src_id, f"history:{symbol}")
    now = utc_now()
    inserted = 0
    inserted_flow = 0
    try:
        for row in price_rows:
            d = str(row.get("date") or "")
            if not d:
                record_quality(con, run_id, src_id, "history_price", inst_id, "missing_trade_date", "warning", json_dump(row)[:500])
                continue
            raw_id = store_raw(con, src_id, "history_price", row, inst_id, None,
                               f"{d} {row.get('time') or ''}".strip())
            quality_status, issues = assess_bar(row)
            con.execute(
                "INSERT INTO daily_bars(instrument_id,trade_date,trade_date_calendar,source_id,price_basis,open_price,high_price,low_price,close_price,last_price,previous_close,volume,traded_value,trade_count,currency,price_unit,value_unit,unit_validation,source_updated_at,quality_status,raw_record_id) VALUES(?,?, 'jalali',?,'raw',?,?,?,?,?,?,?,?,?,'IRR','provider_native','provider_native','unverified',?,?,?) ON CONFLICT(instrument_id,trade_date,source_id,price_basis) DO UPDATE SET open_price=excluded.open_price,high_price=excluded.high_price,low_price=excluded.low_price,close_price=excluded.close_price,last_price=excluded.last_price,previous_close=excluded.previous_close,volume=excluded.volume,traded_value=excluded.traded_value,trade_count=excluded.trade_count,source_updated_at=excluded.source_updated_at,quality_status=excluded.quality_status,fetched_at=CURRENT_TIMESTAMP,raw_record_id=excluded.raw_record_id",
                (inst_id, d, src_id, as_num(row.get("pf")), as_num(row.get("pmax")), as_num(row.get("pmin")),
                 as_num(row.get("pc")), as_num(row.get("pl")), as_num(row.get("py")), as_num(row.get("tvol")),
                 as_num(row.get("tval")), row.get("tno"), f"{d} {row.get('time') or ''}".strip(), quality_status, raw_id),
            )
            for issue_code, details in issues:
                record_quality(con, run_id, src_id, "history_price", inst_id, issue_code, "warning", f"{d}: {details}")
            inserted += 1
        for row in flow_rows:
            d = str(row.get("date") or "")
            if not d:
                continue
            raw_id = store_raw(con, src_id, "history_flow", row, inst_id, None, d)
            con.execute(
                "INSERT INTO client_type_daily(instrument_id,trade_date,trade_date_calendar,source_id,individual_buy_count,individual_sell_count,institutional_buy_count,institutional_sell_count,individual_buy_volume,individual_sell_volume,institutional_buy_volume,institutional_sell_volume,individual_buy_value,individual_sell_value,institutional_buy_value,institutional_sell_value,individual_buy_value_traded,individual_sell_value_traded,institutional_buy_value_traded,institutional_sell_value_traded,individual_buyer_power,individual_net_flow_rial,individual_net_flow_native,net_flow_basis,value_basis,currency,value_unit,unit_validation,raw_record_id) VALUES(?,?, 'jalali',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'traded_value','IRR','provider_native','unverified',?) ON CONFLICT(instrument_id,trade_date,source_id) DO UPDATE SET individual_buy_count=excluded.individual_buy_count,individual_sell_count=excluded.individual_sell_count,institutional_buy_count=excluded.institutional_buy_count,institutional_sell_count=excluded.institutional_sell_count,individual_buy_volume=excluded.individual_buy_volume,individual_sell_volume=excluded.individual_sell_volume,institutional_buy_volume=excluded.institutional_buy_volume,institutional_sell_volume=excluded.institutional_sell_volume,individual_buy_value=excluded.individual_buy_value,individual_sell_value=excluded.individual_sell_value,institutional_buy_value=excluded.institutional_buy_value,institutional_sell_value=excluded.institutional_sell_value,individual_buy_value_traded=excluded.individual_buy_value_traded,individual_sell_value_traded=excluded.individual_sell_value_traded,institutional_buy_value_traded=excluded.institutional_buy_value_traded,institutional_sell_value_traded=excluded.institutional_sell_value_traded,individual_buyer_power=excluded.individual_buyer_power,individual_net_flow_rial=excluded.individual_net_flow_rial,individual_net_flow_native=excluded.individual_net_flow_native,net_flow_basis=excluded.net_flow_basis,value_unit=excluded.value_unit,unit_validation=excluded.unit_validation,raw_record_id=excluded.raw_record_id",
                (inst_id, d, src_id, row.get("Buy_CountI"), row.get("Sell_CountI"), row.get("Buy_CountN"), row.get("Sell_CountN"),
                 as_num(row.get("Buy_I_Volume")), as_num(row.get("Sell_I_Volume")), as_num(row.get("Buy_N_Volume")), as_num(row.get("Sell_N_Volume")),
                 as_num(row.get("Buy_I_Value")), as_num(row.get("Sell_I_Value")), as_num(row.get("Buy_N_Value")), as_num(row.get("Sell_N_Value")),
                 as_num(row.get("Buy_I_Value")), as_num(row.get("Sell_I_Value")), as_num(row.get("Buy_N_Value")), as_num(row.get("Sell_N_Value")),
                 ((as_num(row.get("Buy_I_Value")) / as_num(row.get("Buy_CountI"))) / (as_num(row.get("Sell_I_Value")) / as_num(row.get("Sell_CountI")))) if as_num(row.get("Buy_I_Value")) is not None and as_num(row.get("Sell_I_Value")) not in (None, 0) and as_num(row.get("Buy_CountI")) not in (None, 0) and as_num(row.get("Sell_CountI")) not in (None, 0) else None,
                 None,
                 (as_num(row.get("Buy_I_Value")) - as_num(row.get("Sell_I_Value"))) if as_num(row.get("Buy_I_Value")) is not None and as_num(row.get("Sell_I_Value")) is not None else None,
                 "brs_actual_traded_values", raw_id),
            )
            inserted_flow += 1
        con.commit()
        finish_run(con, run_id, "success", len(price_rows) + len(flow_rows), inserted + inserted_flow)
    except Exception as exc:
        con.rollback()
        finish_run(con, run_id, "failed", len(price_rows) + len(flow_rows), inserted + inserted_flow, error=str(exc))
        raise
    finally:
        con.close()
    return {"price_rows": len(price_rows), "flow_rows": len(flow_rows),
            "inserted_price_rows": inserted, "inserted_flow_rows": inserted_flow,
            "inserted_total_rows": inserted + inserted_flow}


def fundai_get_balance(client: FundaiClient) -> tuple[float | None, dict[str, Any]]:
    payload, _, _ = client.get("/me/")
    data = payload.get("data", payload) if isinstance(payload, dict) else {}
    credits = as_num(data.get("credits")) if isinstance(data, dict) else None
    return credits, data if isinstance(data, dict) else {}


def sync_fundai_catalog(client: FundaiClient) -> int:
    payload, _, _ = client.get("/datasets/")
    rows = extract_rows(payload)
    con = connect_db()
    src_id = source_id(con, "FUNDAI")
    count = 0
    for row in rows:
        key = row.get("key")
        path = row.get("path")
        if not key or not path:
            continue
        con.execute(
            "INSERT INTO provider_dataset_catalog(source_id,dataset_key,http_method,endpoint_path,dataset_kind,unit_name,cost_credits,per_units,max_limit,available,raw_definition) VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source_id,dataset_key) DO UPDATE SET http_method=excluded.http_method,endpoint_path=excluded.endpoint_path,dataset_kind=excluded.dataset_kind,unit_name=excluded.unit_name,cost_credits=excluded.cost_credits,per_units=excluded.per_units,max_limit=excluded.max_limit,available=excluded.available,last_checked_at=CURRENT_TIMESTAMP,raw_definition=excluded.raw_definition",
            (src_id, str(key), str(row.get("method") or "GET"), str(path), row.get("kind"), row.get("unit"),
             as_num(row.get("cost")), row.get("per_rows"), row.get("max_limit"),
             1 if row.get("available") else 0, json_dump(row)),
        )
        count += 1
    con.commit(); con.close()
    return count


def sync_fundai_prices(keys: dict[str, str], company: str, limit: int, symbol_hint: str | None = None) -> dict[str, Any]:
    if limit < 1 or limit > 1000:
        raise ValueError("limit باید بین ۱ تا ۱۰۰۰ باشد.")
    client = FundaiClient(keys["fundai_api_key"])
    credits_before, account = fundai_get_balance(client)
    datasets_payload, _, _ = client.get("/datasets/")
    datasets = extract_rows(datasets_payload)
    price_ds = next((x for x in datasets if x.get("key") == "prices"), None)
    if not price_ds or not price_ds.get("available"):
        raise RuntimeError("داده prices در حساب Fundai در دسترس نیست.")
    per_units = int(price_ds.get("per_rows") or 10)
    unit_cost = float(price_ds.get("cost") or 1)
    estimate = math.ceil(limit / per_units) * unit_cost
    print(f"\nFundai: {company} | limit={limit}")
    print(f"اعتبار فعلی: {credits_before}; برآورد هزینه براساس /datasets/: حدود {estimate:g} اعتبار")
    print("کلید و URL درخواست نمایش یا ذخیره نمی‌شوند.")
    if input("برای ارسال درخواست پولی بنویسید بله: ").strip() != "بله":
        print("لغو شد؛ درخواست قیمت ارسال نشد.")
        return {"cancelled": True, "estimated_credits": estimate}

    src_id = None
    con = connect_db()
    src_id = source_id(con, "FUNDAI")
    run_id = start_run(con, src_id, f"prices:{company}", credits_before)
    try:
        payload, headers, latency = client.get(f"/companies/{quote(company, safe='')}/prices/", {"limit": limit})
        rows = extract_rows(payload)
        credits_charged = as_num(headers.get("x-credits-charged"))
        meta = payload.get("meta", {}) if isinstance(payload, dict) else {}
        credits_after, _ = fundai_get_balance(client)
        symbol = normalize_symbol(symbol_hint) if symbol_hint else None
        # Company slug is not necessarily the display symbol; use the explicit BRS symbol mapping when supplied.
        for r in rows:
            symbol = symbol or normalize_symbol(r.get("symbol"))
        symbol = symbol or company
        iid_row = con.execute("SELECT instrument_id FROM instruments WHERE symbol=? ORDER BY instrument_id LIMIT 1", (normalize_symbol(symbol),)).fetchone()
        if iid_row:
            iid = int(iid_row[0])
        else:
            iid = get_or_upsert_instrument(con, "FUNDAI", {"l18": symbol, "l30": symbol, "cs": "نامشخص"})
        con.execute(
            "INSERT OR IGNORE INTO instrument_identifiers(instrument_id,source_id,identifier_type,identifier_value) VALUES(?,?,?,?)",
            (iid, src_id, "fundai_slug", company),
        )
        inserted = 0
        for row in rows:
            d = str(row.get("date_jalali") or row.get("date") or "")
            if not d:
                continue
            calendar = "jalali" if row.get("date_jalali") else "gregorian"
            raw_id = store_raw(con, src_id, "prices", row, iid, None, str(row.get("date") or d))
            con.execute(
                "INSERT INTO daily_bars(instrument_id,trade_date,trade_date_calendar,trade_date_gregorian,source_id,price_basis,open_price,high_price,low_price,close_price,last_price,previous_close,volume,traded_value,trade_count,currency,price_unit,value_unit,unit_validation,source_updated_at,quality_status,raw_record_id) VALUES(?,?,?,?,?,'raw',?,?,?,?,?,?,?,?,?,'IRR','IRR','IRR','documented',?,?,?) ON CONFLICT(instrument_id,trade_date,source_id,price_basis) DO UPDATE SET open_price=excluded.open_price,high_price=excluded.high_price,low_price=excluded.low_price,close_price=excluded.close_price,last_price=excluded.last_price,previous_close=excluded.previous_close,volume=excluded.volume,traded_value=excluded.traded_value,trade_count=excluded.trade_count,currency='IRR',price_unit='IRR',value_unit='IRR',unit_validation='documented',source_updated_at=excluded.source_updated_at,quality_status=excluded.quality_status,fetched_at=CURRENT_TIMESTAMP,raw_record_id=excluded.raw_record_id",
                (iid, d, calendar, row.get("date") if calendar == "jalali" else None, src_id,
                 as_num(row.get("open_rial")), as_num(row.get("high_rial")), as_num(row.get("low_rial")),
                 as_num(row.get("close_rial")), as_num(row.get("last_rial")), as_num(row.get("previous_close_rial")),
                 as_num(row.get("volume")), as_num(row.get("value_rial")), row.get("trades"),
                 (meta.get("updated_at") if isinstance(meta, dict) else None), assess_bar(row)[0], raw_id),
            )
            _, fundai_issues = assess_bar(row)
            for issue_code, details in fundai_issues:
                record_quality(con, run_id, src_id, "prices", iid, issue_code, "warning", f"{d}: {details}")
            # Store daily client type using explicit traded value where published.
            con.execute(
                "INSERT INTO client_type_daily(instrument_id,trade_date,trade_date_calendar,trade_date_gregorian,source_id,individual_buy_count,individual_sell_count,institutional_buy_count,institutional_sell_count,individual_buy_volume,individual_sell_volume,institutional_buy_volume,institutional_sell_volume,individual_buy_value,individual_sell_value,institutional_buy_value,institutional_sell_value,individual_buy_value_close,individual_sell_value_close,institutional_buy_value_close,institutional_sell_value_close,individual_buy_value_traded,individual_sell_value_traded,institutional_buy_value_traded,institutional_sell_value_traded,individual_buy_per_trader,individual_sell_per_trader,individual_buyer_power,individual_net_flow_rial,net_flow_basis,value_basis,currency,raw_record_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'IRR',?) ON CONFLICT(instrument_id,trade_date,source_id) DO UPDATE SET individual_buy_count=excluded.individual_buy_count,individual_sell_count=excluded.individual_sell_count,institutional_buy_count=excluded.institutional_buy_count,institutional_sell_count=excluded.institutional_sell_count,individual_buy_volume=excluded.individual_buy_volume,individual_sell_volume=excluded.individual_sell_volume,institutional_buy_volume=excluded.institutional_buy_volume,institutional_sell_volume=excluded.institutional_sell_volume,individual_buy_value=excluded.individual_buy_value,individual_sell_value=excluded.individual_sell_value,institutional_buy_value=excluded.institutional_buy_value,institutional_sell_value=excluded.institutional_sell_value,individual_buy_value_close=excluded.individual_buy_value_close,individual_sell_value_close=excluded.individual_sell_value_close,institutional_buy_value_close=excluded.institutional_buy_value_close,institutional_sell_value_close=excluded.institutional_sell_value_close,individual_buy_value_traded=excluded.individual_buy_value_traded,individual_sell_value_traded=excluded.individual_sell_value_traded,institutional_buy_value_traded=excluded.institutional_buy_value_traded,institutional_sell_value_traded=excluded.institutional_sell_value_traded,individual_buy_per_trader=excluded.individual_buy_per_trader,individual_sell_per_trader=excluded.individual_sell_per_trader,individual_buyer_power=excluded.individual_buyer_power,individual_net_flow_rial=excluded.individual_net_flow_rial,individual_net_flow_native=excluded.individual_net_flow_native,net_flow_basis=excluded.net_flow_basis,value_basis=excluded.value_basis,raw_record_id=excluded.raw_record_id",
                (iid, d, calendar, row.get("date") if calendar == "jalali" else None, src_id,
                 row.get("individual_buyers"), row.get("individual_sellers"), row.get("institutional_buyers"), row.get("institutional_sellers"),
                 as_num(row.get("individual_buy_volume")), as_num(row.get("individual_sell_volume")),
                 as_num(row.get("institutional_buy_volume")), as_num(row.get("institutional_sell_volume")),
                 as_num(row.get("individual_buy_traded_value_rial")) if row.get("individual_buy_traded_value_rial") is not None else as_num(row.get("individual_buy_value_rial")),
                 as_num(row.get("individual_sell_traded_value_rial")) if row.get("individual_sell_traded_value_rial") is not None else as_num(row.get("individual_sell_value_rial")),
                 as_num(row.get("institutional_buy_traded_value_rial")) if row.get("institutional_buy_traded_value_rial") is not None else as_num(row.get("institutional_buy_value_rial")),
                 as_num(row.get("institutional_sell_traded_value_rial")) if row.get("institutional_sell_traded_value_rial") is not None else as_num(row.get("institutional_sell_value_rial")),
                 as_num(row.get("individual_buy_value_rial")), as_num(row.get("individual_sell_value_rial")),
                 as_num(row.get("institutional_buy_value_rial")), as_num(row.get("institutional_sell_value_rial")),
                 as_num(row.get("individual_buy_traded_value_rial")), as_num(row.get("individual_sell_traded_value_rial")),
                 as_num(row.get("institutional_buy_traded_value_rial")), as_num(row.get("institutional_sell_traded_value_rial")),
                 as_num(row.get("individual_buy_per_trader_rial")), as_num(row.get("individual_sell_per_trader_rial")),
                 as_num(row.get("individual_buyer_power")), as_num(row.get("individual_net_flow_rial")),
                 "fundai_close_price_formula", ("traded_value" if all(row.get(k) is not None for k in ("individual_buy_traded_value_rial", "individual_sell_traded_value_rial", "institutional_buy_traded_value_rial", "institutional_sell_traded_value_rial")) else "close_price_estimate"), raw_id),
            )
            inserted += 1
        con.commit()
        finish_run(con, run_id, "success", len(rows), inserted, credits_after)
        return {"rows": len(rows), "inserted": inserted, "credits_before": credits_before,
                "credits_charged": credits_charged, "credits_after": credits_after, "latency_ms": round(latency, 1)}
    except Exception as exc:
        con.rollback()
        finish_run(con, run_id, "failed", 0, 0, error=str(exc))
        raise
    finally:
        con.close()


def command_setup(_: argparse.Namespace) -> int:
    init_db()
    print("Boursek DataCore | ثبت کلیدهای API")
    if os.name == "nt":
        print("کلیدها با Windows DPAPI و فقط برای همین حساب ویندوز رمزگذاری می‌شوند.")
    else:
        print("کلیدها فقط در فضای خصوصی برنامه ذخیره می‌شوند؛ پوشه را به اشتراک نگذارید.")
    brs_key = getpass("BRS API Key (hidden): ").strip()
    fundai_key = getpass("Fundai API Key (hidden): ").strip()
    if not brs_key or not fundai_key:
        print("هر دو کلید لازم است؛ چیزی ذخیره نشد.")
        return 2
    save_secrets(brs_key, fundai_key)
    print(f"کلیدها ذخیره شدند: {secrets_path() if os.name == 'nt' else local_secrets_path()}")
    print("کلیدها در دیتابیس، گزارش عملکرد یا رابط وب قرار نمی‌گیرند.")
    return 0


def command_setup_local(_: argparse.Namespace) -> int:
    init_db()
    print("Boursek Android | ثبت کلید منبع بازار")
    print("برای پایش روزانه فقط کلید BRS لازم است؛ Fundai اختیاری است.")
    brs_key = getpass("BRS API Key (hidden, required): ").strip()
    fundai_key = getpass("Fundai API Key (hidden, optional; Enter to skip): ").strip()
    if not brs_key:
        print("کلید BRS وارد نشد؛ چیزی ذخیره نشد.")
        return 2
    save_secrets(brs_key, fundai_key)
    print(f"کلیدها در فضای خصوصی Termux ذخیره شدند: {local_secrets_path()}")
    print("فایل با مجوز دسترسی فقط برای کاربر برنامه ساخته شده است.")
    return 0


def command_init(_: argparse.Namespace) -> int:
    path = init_db()
    print(f"پایگاه داده آماده شد: {path}")
    return 0


def command_status(_: argparse.Namespace) -> int:
    con = connect_db()
    counts = {}
    for table in ("instruments", "quote_snapshots", "daily_bars", "client_type_daily", "raw_records", "ingestion_runs", "data_quality_issues", "strategy_decisions", "decision_outcomes", "rotation_reviews", "rotation_outcomes", "monitor_cycles", "portfolio_transactions"):
        counts[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    print(f"DB: {db_path()}")
    print(json.dumps(counts, ensure_ascii=False, indent=2))
    env_brs_configured = bool(os.environ.get("BOURSEK_BRS_API_KEY") or os.environ.get("BOURSEK_BRS_API_KEY_FILE"))
    env_fundai_configured = bool(os.environ.get("BOURSEK_FUNDAI_API_KEY") or os.environ.get("BOURSEK_FUNDAI_API_KEY_FILE"))
    if env_brs_configured:
        print("API credentials: BRS server secret configured; values hidden")
    elif os.name == "nt" and secrets_path().exists():
        print("API credentials: موجود (رمزگذاری DPAPI)")
    elif local_secrets_path().exists():
        print("API credentials: موجود در فضای خصوصی محلی (فایل با مجوز 600)")
    else:
        print("API credentials: هنوز ثبت نشده")
    if env_fundai_configured:
        print("Fundai credentials: server secret configured; values hidden")
    con.close()
    return 0


def command_sync_brs_market(_: argparse.Namespace) -> int:
    keys = load_secrets(require_fundai=False)
    received, inserted = sync_brs_market(keys)
    print(f"BRS AllSymbols موفق: {received} ردیف؛ {inserted} نماد پردازش شد.")
    print(f"پایگاه داده: {db_path()}")
    return 0


def command_sync_brs_history(args: argparse.Namespace) -> int:
    keys = load_secrets(require_fundai=False)
    result = sync_brs_history(keys, args.symbol)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"پایگاه داده: {db_path()}")
    return 0


def command_fundai_catalog(_: argparse.Namespace) -> int:
    keys = load_secrets()
    client = FundaiClient(keys["fundai_api_key"])
    count = sync_fundai_catalog(client)
    print(f"کاتالوگ تعرفه Fundai ذخیره شد: {count} داده.")
    print("این دستور فقط /datasets/ رایگان را فراخوانی می‌کند.")
    return 0


def command_sync_fundai_prices(args: argparse.Namespace) -> int:
    keys = load_secrets()
    result = sync_fundai_prices(keys, args.company, args.limit, args.symbol)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"پایگاه داده: {db_path()}")
    return 0





def command_backfill_history(args: argparse.Namespace) -> int:
    from boursek_intelligence import backfill_history_batch
    keys = load_secrets(require_fundai=False)
    result = backfill_history_batch(keys, max_symbols=args.max_symbols, min_bars=args.min_bars)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def command_monitor(args: argparse.Namespace) -> int:
    from boursek_intelligence import monitor_loop
    keys = load_secrets(require_fundai=False)
    return monitor_loop(keys, interval_seconds=args.interval, once=args.once,
                        market_open=args.market_open, market_close=args.market_close,
                        stale_minutes=args.stale_minutes)


def command_export_report(args: argparse.Namespace) -> int:
    from boursek_intelligence import export_report_bundle
    con = connect_db()
    try:
        path = export_report_bundle(con, days=args.days, output=args.out)
        print(f"گزارش عملکرد بورسک ساخته شد: {path}")
        print("محتوا: JSON + HTML + CSV؛ کلید API و فایل DPAPI در گزارش نیست.")
    finally:
        con.close()
    return 0


def command_portfolio_add(args: argparse.Namespace) -> int:
    from boursek_intelligence import add_portfolio_transaction
    con = connect_db()
    try:
        txid = add_portfolio_transaction(
            con, symbol=args.symbol, side=args.side, quantity=args.quantity, unit_price=args.price,
            fees=args.fees, taxes=args.taxes, mode=args.mode, currency=args.currency,
            price_unit=args.price_unit, executed_at=args.executed_at, note=args.note,
        )
        print(f"معامله ثبت شد؛ شناسه داخلی: {txid}")
        print("این ثبت فقط در دفتر داخلی بورسک است و هیچ سفارشی به کارگزاری ارسال نمی‌کند.")
    finally:
        con.close()
    return 0



def command_setting_set(args: argparse.Namespace) -> int:
    allowed = {
        "monitor_interval_seconds", "monitor_market_open", "monitor_market_close",
        "monitor_stale_after_minutes", "rotation_min_score", "rotation_min_score_gap",
        "rotation_persistence_cycles", "rotation_fraction_pct", "rotation_round_trip_cost_pct",
    }
    if args.key not in allowed:
        raise ValueError("این تنظیم قابل تغییر از CLI نیست.")
    value = str(args.value).strip()
    if args.key in {"monitor_interval_seconds"} and int(value) < 300:
        raise ValueError("فاصله پایش نباید کمتر از ۳۰۰ ثانیه باشد.")
    if args.key in {"monitor_stale_after_minutes"} and not 1 <= int(value) <= 120:
        raise ValueError("stale minutes باید بین ۱ تا ۱۲۰ باشد.")
    if args.key in {"rotation_min_score","rotation_min_score_gap","rotation_persistence_cycles","rotation_fraction_pct"}:
        numeric = float(value)
        if not math.isfinite(numeric) or numeric < 0 or numeric > 100:
            raise ValueError("مقدار عددی باید بین صفر تا ۱۰۰ باشد.")
    if args.key in {"monitor_market_open","monitor_market_close"}:
        parts = value.split(":")
        if len(parts) != 2 or not (0 <= int(parts[0]) <= 23 and 0 <= int(parts[1]) <= 59):
            raise ValueError("ساعت باید HH:MM باشد.")
    if args.key == "rotation_round_trip_cost_pct":
        if value and (not math.isfinite(float(value)) or float(value) < 0 or float(value) > 20):
            raise ValueError("هزینه رفت‌وبرگشت باید بین صفر تا ۲۰ درصد باشد.")
    con = connect_db()
    try:
        con.execute("INSERT INTO app_settings(setting_key,setting_value,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value,updated_at=CURRENT_TIMESTAMP", (args.key, value))
        con.commit()
        print(f"تنظیم {args.key} ذخیره شد.")
    finally:
        con.close()
    return 0


def command_decision_status(args: argparse.Namespace) -> int:
    if args.status not in {"accepted", "rejected", "executed", "ignored", "expired"}:
        raise ValueError("وضعیت نامعتبر است")
    con = connect_db()
    try:
        cur = con.execute("UPDATE strategy_decisions SET action_status=?,user_note=? WHERE decision_id=?",
                          (args.status, args.note, args.decision_id))
        con.commit()
        if cur.rowcount != 1:
            raise ValueError("شناسه تصمیم پیدا نشد")
        print("وضعیت تصمیم به‌روزرسانی شد.")
    finally:
        con.close()
    return 0


def command_serve(_: argparse.Namespace) -> int:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import urlparse, parse_qs, unquote

    class Handler(BaseHTTPRequestHandler):
        server_version = "BoursekLocal/0.2.1"
        @staticmethod
        def _origin_allowed(origin: str) -> bool:
            if not origin:
                return True
            if origin.startswith("chrome-extension://"):
                return True
            parsed_origin = urlparse(origin)
            return parsed_origin.scheme == "http" and parsed_origin.hostname in {"127.0.0.1", "localhost"}

        def log_message(self, fmt, *args):
            # Keep logs terse; never include secrets or query strings.
            print(f"[LOCAL API] {self.command} {urlparse(self.path).path}")

        def _send(self, status: int, payload: Any):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            origin = self.headers.get("Origin", "")
            if self._origin_allowed(origin):
                self.send_header("Access-Control-Allow-Origin", origin or "null")
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            origin = self.headers.get("Origin", "")
            if not self._origin_allowed(origin):
                self._send(403, {"error": "origin_not_allowed"}); return
            self._send(200, {})

        def _send_static(self, status: int, body: bytes, content_type: str):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = parse_qs(parsed.query)
            if path == "/api/v1/report/export":
                from boursek_intelligence import export_report_bundle
                days = min(3650, max(1, int((qs.get("days") or [30])[0])))
                con = connect_db()
                try:
                    report_path = export_report_bundle(con, days=days)
                finally:
                    con.close()
                body = report_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f'attachment; filename="boursek_performance_{days}d.zip"')
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/v1/monitor/status":
                from boursek_intelligence import latest_monitor_status
                con = connect_db()
                payload = latest_monitor_status(con)
                con.close(); self._send(200, payload); return
            if path == "/api/v1/rotation/latest":
                from boursek_intelligence import latest_rotations
                con = connect_db()
                payload = latest_rotations(con, min(50, max(1, int((qs.get("limit") or [15])[0]))))
                con.close(); self._send(200, payload); return
            if path == "/api/v1/performance/summary":
                from boursek_intelligence import build_performance_report
                con = connect_db()
                payload = build_performance_report(con, days=min(3650, max(1, int((qs.get("days") or [30])[0]))))
                compact = {"period": payload["period"], "performance": payload["performance"], "model_version": payload["model_version"], "rule_set_version": payload["rule_set_version"]}
                con.close(); self._send(200, compact); return
            if path == "/":
                html = Path(__file__).with_name("dashboard.html").read_bytes()
                self._send_static(200, html, "text/html; charset=utf-8"); return
            if path.startswith("/assets/"):
                relative = Path(path.lstrip("/"))
                asset_root = Path(__file__).with_name("assets").resolve()
                target = (asset_root / relative.relative_to("assets")).resolve()
                if asset_root not in target.parents or not target.is_file():
                    self._send(404, {"error": "asset_not_found"}); return
                mime = "image/svg+xml" if target.suffix == ".svg" else "text/css; charset=utf-8" if target.suffix == ".css" else "application/octet-stream"
                self._send_static(200, target.read_bytes(), mime); return
            if path == "/health":
                self._send(200, {"ok": True, "service": "Boursek DataCore", "version": "0.2.1"}); return
            if path == "/api/v1/field-dictionary":
                con = connect_db()
                rows = con.execute("SELECT d.dataset,d.source_field,d.canonical_field,d.unit,d.semantic_status,d.notes,s.code AS source FROM field_dictionary d JOIN data_sources s USING(source_id) ORDER BY s.code,d.dataset,d.source_field").fetchall()
                con.close(); self._send(200, [dict(r) for r in rows]); return
            if path == "/api/v1/market/breadth":
                con = connect_db()
                row = con.execute("SELECT b.*,s.code AS source FROM market_breadth_snapshots b JOIN data_sources s USING(source_id) ORDER BY b.observed_at DESC LIMIT 1").fetchone()
                con.close(); self._send(200, dict(row) if row else {}); return
            if path == "/api/v1/sectors":
                con = connect_db()
                rows = con.execute("""
                    WITH latest_quote AS (
                      SELECT q.* FROM quote_snapshots q
                      JOIN (SELECT instrument_id,MAX(quote_time) AS latest_time FROM quote_snapshots GROUP BY instrument_id) x
                      ON x.instrument_id=q.instrument_id AND x.latest_time=q.quote_time
                    )
                    SELECT COALESCE(NULLIF(i.sector_name,''),'طبقه‌بندی نشده') AS sector_name,
                           COUNT(*) AS symbol_count,
                           SUM(CASE WHEN q.volume>0 OR q.trade_count>0 THEN 1 ELSE 0 END) AS traded_symbols,
                           SUM(CASE WHEN q.last_price>q.previous_close THEN 1 ELSE 0 END) AS advancers,
                           SUM(CASE WHEN q.last_price<q.previous_close THEN 1 ELSE 0 END) AS decliners,
                           SUM(CASE WHEN q.last_price=q.previous_close THEN 1 ELSE 0 END) AS unchanged,
                           AVG(CASE WHEN q.previous_close>0 THEN 100.0*(q.last_price-q.previous_close)/q.previous_close END) AS average_change_percent,
                           SUM(q.volume) AS total_volume,
                           SUM(q.traded_value) AS total_traded_value_native
                    FROM instruments i LEFT JOIN latest_quote q USING(instrument_id)
                    GROUP BY COALESCE(NULLIF(i.sector_name,''),'طبقه‌بندی نشده')
                    ORDER BY symbol_count DESC LIMIT 50
                """).fetchall()
                con.close(); self._send(200, [dict(r) for r in rows]); return
            if path == "/api/v1/sources":
                con = connect_db()
                rows = con.execute("SELECT code,display_name,source_class,authority_tier,license_status FROM data_sources ORDER BY display_name").fetchall()
                con.close(); self._send(200, [dict(r) for r in rows]); return
            if path == "/api/v1/summary":
                con = connect_db()
                names = ["instruments", "quote_snapshots", "daily_bars", "client_type_daily", "codal_filings", "fund_nav_history", "data_quality_issues", "field_dictionary", "provider_dataset_catalog", "data_sources"]
                counts = {name: con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in names}
                last = con.execute("SELECT code,MAX(finished_at) AS finished_at FROM ingestion_runs JOIN data_sources USING(source_id) GROUP BY code").fetchall()
                con.close(); self._send(200, {"counts": counts, "last_ingestion": [dict(r) for r in last]}); return
            if path == "/api/v1/symbols":
                query = normalize_symbol((qs.get("q") or [""])[0])
                limit = min(500, max(1, int((qs.get("limit") or [100])[0])))
                con = connect_db()
                rows = con.execute("""
                    SELECT i.instrument_id,i.symbol,i.name,i.market,i.instrument_type,i.sector_name,i.isin,
                           q.last_price,q.close_price,q.previous_close,q.volume,q.traded_value,q.trade_count,q.quote_time
                    FROM instruments i LEFT JOIN quote_snapshots q ON q.snapshot_id=(
                      SELECT q2.snapshot_id FROM quote_snapshots q2 WHERE q2.instrument_id=i.instrument_id ORDER BY q2.quote_time DESC LIMIT 1)
                    WHERE (?='' OR i.symbol LIKE ? OR i.name LIKE ?) ORDER BY i.symbol LIMIT ?
                """, (query, f"%{query}%", f"%{query}%", limit)).fetchall()
                con.close(); self._send(200, [dict(r) for r in rows]); return
            if path.startswith("/api/v1/symbols/") and path.endswith("/history"):
                symbol = normalize_symbol(unquote(path[len("/api/v1/symbols/"):-len("/history")].strip("/")))
                limit = min(1000, max(1, int((qs.get("limit") or [100])[0])))
                con = connect_db()
                rows = con.execute("""
                    SELECT b.trade_date,b.trade_date_calendar,b.price_basis,b.open_price,b.high_price,b.low_price,
                           b.close_price,b.last_price,b.previous_close,b.volume,b.traded_value,b.trade_count,
                           s.code AS source,b.quality_status,b.fetched_at
                    FROM daily_bars b JOIN instruments i USING(instrument_id) JOIN data_sources s USING(source_id)
                    WHERE i.symbol=? ORDER BY b.trade_date DESC LIMIT ?
                """, (symbol, limit)).fetchall()
                con.close(); self._send(200, [dict(r) for r in rows]); return
            self._send(404, {"error": "not_found", "path": path})

    host, port = "127.0.0.1", 8765
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Boursek local read-only API: http://{host}:{port}")
    print("Only loopback is bound; press Ctrl+C to stop.")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nStopping Boursek local API...")
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Boursek local-first market data engine")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init", help="ساخت پایگاه داده محلی")
    p.set_defaults(func=command_init)
    p = sub.add_parser("setup", help="ذخیره کلیدهای API؛ DPAPI در Windows و فایل خصوصی در سیستم‌های محلی")
    p.set_defaults(func=command_setup)
    p = sub.add_parser("setup-local", help="ثبت کلید BRS برای اجرای شخصی روی Android/Termux؛ Fundai اختیاری")
    p.set_defaults(func=command_setup_local)
    p = sub.add_parser("status", help="نمایش آمار دیتابیس")
    p.set_defaults(func=command_status)
    p = sub.add_parser("sync-brs-market", help="دریافت فهرست و snapshot تمام نمادها از BRS")
    p.set_defaults(func=command_sync_brs_market)
    p = sub.add_parser("sync-brs-history", help="دریافت تاریخچه یک نماد از BRS")
    p.add_argument("--symbol", default="فولاد")
    p.set_defaults(func=command_sync_brs_history)
    p = sub.add_parser("fundai-catalog", help="دریافت کاتالوگ و تعرفه رایگان Fundai")
    p.set_defaults(func=command_fundai_catalog)
    p = sub.add_parser("sync-fundai-prices", help="دریافت تاریخچه قیمت Fundai با تأیید هزینه")
    p.add_argument("--company", default="foulad", help="slug شرکت Fundai")
    p.add_argument("--symbol", default="فولاد", help="نماد فارسی متناظر در دیتابیس BRS")
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=command_sync_fundai_prices)
    p = sub.add_parser("backfill-brs-history", help="تکمیل مرحله‌ای تاریخچه نمادهای پربازدید از BRS")
    p.add_argument("--max-symbols", type=int, default=80, help="حداکثر نماد در این نوبت؛ پیش‌فرض ۸۰")
    p.add_argument("--min-bars", type=int, default=20, help="حداقل تعداد جلسه تاریخی")
    p.set_defaults(func=command_backfill_history)
    p = sub.add_parser("monitor", help="پایش پیوسته بازار در ساعات معاملات با BRS؛ بدون سفارش‌گذاری")
    p.add_argument("--interval", type=int, default=300, help="فاصله ثانیه؛ حداقل ۳۰۰")
    p.add_argument("--once", action="store_true", help="اجرای یک چرخه و خروج")
    p.add_argument("--market-open", default=None, help="ساعت شروع HH:MM تهران")
    p.add_argument("--market-close", default=None, help="ساعت پایان HH:MM تهران")
    p.add_argument("--stale-minutes", type=int, default=20)
    p.set_defaults(func=command_monitor)
    p = sub.add_parser("export-report", help="خروجی ممیزی و عملکرد بورسک در قالب ZIP")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--out", default=None)
    p.set_defaults(func=command_export_report)
    p = sub.add_parser("portfolio-add", help="ثبت خرید یا فروش اجراشده در دفتر داخلی بورسک")
    p.add_argument("--symbol", required=True)
    p.add_argument("--side", required=True, choices=["BUY", "SELL"])
    p.add_argument("--quantity", type=float, required=True)
    p.add_argument("--price", type=float, required=True)
    p.add_argument("--fees", type=float, default=0)
    p.add_argument("--taxes", type=float, default=0)
    p.add_argument("--mode", choices=["real", "paper"], default="real")
    p.add_argument("--currency", choices=["IRR", "IRT", "provider_native"], default="IRT")
    p.add_argument("--price-unit", choices=["IRR", "IRT", "provider_native", "user_entered"], default="IRT")
    p.add_argument("--executed-at", default=None, help="ISO datetime; default current UTC")
    p.add_argument("--note", default=None)
    p.set_defaults(func=command_portfolio_add)
    p = sub.add_parser("setting-set", help="تغییر تنظیم‌های مجاز پایش و گردش سرمایه")
    p.add_argument("--key", required=True)
    p.add_argument("--value", required=True)
    p.set_defaults(func=command_setting_set)
    p = sub.add_parser("decision-status", help="ثبت بازخورد کاربر روی یک پیشنهاد بورسک")
    p.add_argument("--decision-id", type=int, required=True)
    p.add_argument("--status", required=True, choices=["accepted", "rejected", "executed", "ignored", "expired"])
    p.add_argument("--note", default=None)
    p.set_defaults(func=command_decision_status)
    p = sub.add_parser("serve", help="اجرای API محلی فقط‌خواندنی برای اتصال داشبورد")
    p.set_defaults(func=command_serve)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("عملیات متوقف شد.")
        return 130
    except Exception as exc:
        print(f"خطا: {exc}")
        print("کلیدهای API را در پیام یا فایل گزارش ارسال نکنید.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
