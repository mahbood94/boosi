#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Boursek hybrid mobile PWA gateway. Read-only API; market worker is a separate process."""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import secrets
import sqlite3
import tempfile
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import boursek_core as core

APP_VERSION = "0.6.4"
SESSION_COOKIE = "boursek_session"
SESSION_MAX_AGE = 12 * 60 * 60
PBKDF2_ITERATIONS = 420_000
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_MAX_FAILURES = 5
_login_attempts: dict[str, deque[float]] = defaultdict(deque)
_login_lock = threading.Lock()


def auth_path() -> Path:
    return core.app_dir() / "mobile_auth.json"


def _read_auth() -> dict[str, str]:
    p = auth_path()
    if not p.exists():
        raise RuntimeError("رمز ورود موبایل تنظیم نشده است؛ ابتدا init-auth را اجرا کنید.")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        required = {"salt", "password_hash", "session_secret"}
        if not required.issubset(data):
            raise ValueError("missing auth fields")
        return data
    except Exception as exc:
        raise RuntimeError("فایل تنظیمات ورود موبایل معتبر نیست.") from exc


def initialize_auth(reset: bool = False) -> Path:
    target = auth_path()
    if target.exists() and not reset:
        raise RuntimeError("تنظیمات ورود قبلاً ساخته شده است؛ برای جایگزینی از --reset استفاده کنید.")
    from getpass import getpass
    password = getpass("رمز ورود بورسک روی گوشی (حداقل ۱۲ نویسه): ")
    confirm = getpass("تکرار رمز ورود: ")
    if len(password) < 12:
        raise ValueError("رمز باید حداقل ۱۲ نویسه داشته باشد.")
    if not hmac.compare_digest(password, confirm):
        raise ValueError("دو رمز یکسان نیستند.")
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS, dklen=32)
    payload = {
        "version": 1,
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "password_hash": base64.b64encode(derived).decode("ascii"),
        "session_secret": secrets.token_hex(32),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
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
    return target


def _verify_password(candidate: str, cfg: dict[str, str]) -> bool:
    try:
        salt = base64.b64decode(cfg["salt"])
        expected = base64.b64decode(cfg["password_hash"])
        iterations = int(cfg.get("iterations", PBKDF2_ITERATIONS))
        actual = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), salt, iterations, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _issue_session(cfg: dict[str, str]) -> str:
    payload = f"{int(time.time())}.{secrets.token_urlsafe(24)}"
    sig = hmac.new(bytes.fromhex(cfg["session_secret"]), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}.{sig}".encode("ascii")).decode("ascii").rstrip("=")


def _verify_session(cookie: str | None, cfg: dict[str, str]) -> bool:
    if not cookie:
        return False
    try:
        raw = base64.urlsafe_b64decode(cookie + "=" * (-len(cookie) % 4)).decode("ascii")
        payload, supplied_sig = raw.rsplit(".", 1)
        issued = int(payload.split(".", 1)[0])
        now = int(time.time())
        if issued > now + 60 or now - issued > SESSION_MAX_AGE:
            return False
        expected_sig = hmac.new(bytes.fromhex(cfg["session_secret"]), payload.encode("ascii"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(supplied_sig, expected_sig)
    except Exception:
        return False


def _json_default(value: Any):
    if isinstance(value, sqlite3.Row):
        return dict(value)
    raise TypeError(f"Not JSON serializable: {type(value).__name__}")


def _dict(row):
    return dict(row) if row is not None else None


def mobile_summary() -> dict[str, Any]:
    from boursek_intelligence import latest_monitor_status
    con = core.connect_db()
    try:
        count_tables = [
            "instruments", "quote_snapshots", "daily_bars", "strategy_decisions",
            "portfolio_transactions", "data_quality_issues", "codal_filings", "fund_nav_history"
        ]
        counts = {table: con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in count_tables}
        breadth = con.execute("""
            SELECT b.*,s.code AS source FROM market_breadth_snapshots b
            JOIN data_sources s USING(source_id) ORDER BY b.observed_at DESC LIMIT 1
        """).fetchone()
        latest = con.execute("""
            SELECT MAX(fetched_at) AS latest_fetched_at FROM quote_snapshots
        """).fetchone()
        ingestion = con.execute("""
            SELECT s.code, MAX(r.finished_at) AS finished_at
            FROM ingestion_runs r JOIN data_sources s USING(source_id)
            GROUP BY s.code ORDER BY finished_at DESC
        """).fetchall()
        return {
            "version": APP_VERSION,
            "runtime": {
                "mode": os.environ.get("BOURSEK_RUNTIME_MODE", "hybrid"),
                "label": "اجرای محلی روی گوشی" if os.environ.get("BOURSEK_RUNTIME_MODE") in {"android-local", "android-native"} else "موتور روی سرور",
            },
            "server_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "counts": counts,
            "breadth": _dict(breadth),
            "latest_quote_fetch": latest["latest_fetched_at"],
            "last_ingestion": [_dict(x) for x in ingestion],
            "monitor": latest_monitor_status(con),
        }
    finally:
        con.close()


def mobile_symbols(query: str = "", limit: int = 120) -> list[dict[str, Any]]:
    query = core.normalize_symbol(query)
    limit = min(2500, max(1, int(limit)))
    con = core.connect_db()
    try:
        rows = con.execute("""
            SELECT i.instrument_id,i.symbol,i.name,i.market,i.instrument_type,i.sector_name,i.isin,
                   q.last_price,q.close_price,q.previous_close,q.volume,q.traded_value,q.trade_count,
                   q.quote_time,q.source_time_text,q.fetched_at
            FROM instruments i LEFT JOIN quote_snapshots q ON q.snapshot_id=(
              SELECT q2.snapshot_id FROM quote_snapshots q2 WHERE q2.instrument_id=i.instrument_id
              ORDER BY q2.quote_time DESC,q2.snapshot_id DESC LIMIT 1)
            WHERE (?='' OR i.symbol LIKE ? OR i.name LIKE ?)
            ORDER BY CASE WHEN q.snapshot_id IS NULL THEN 1 ELSE 0 END, i.symbol LIMIT ?
        """, (query, f"%{query}%", f"%{query}%", limit)).fetchall()
        return [_dict(x) for x in rows]
    finally:
        con.close()


def mobile_symbol_detail(symbol: str) -> dict[str, Any]:
    symbol = core.normalize_symbol(symbol)
    con = core.connect_db()
    try:
        inst = con.execute("SELECT * FROM instruments WHERE symbol=? ORDER BY instrument_id LIMIT 1", (symbol,)).fetchone()
        if not inst:
            return {"error": "symbol_not_found", "symbol": symbol}
        iid = int(inst["instrument_id"])
        quote = con.execute("""
            SELECT q.*,s.code AS source FROM quote_snapshots q JOIN data_sources s USING(source_id)
            WHERE q.instrument_id=? ORDER BY q.quote_time DESC,q.snapshot_id DESC LIMIT 1
        """, (iid,)).fetchone()
        bars = con.execute("""
            SELECT b.trade_date,b.trade_date_calendar,b.price_basis,b.open_price,b.high_price,b.low_price,
                   b.close_price,b.last_price,b.previous_close,b.volume,b.traded_value,b.trade_count,
                   s.code AS source,b.quality_status,b.fetched_at,b.price_unit,b.value_unit,b.unit_validation
            FROM daily_bars b JOIN data_sources s USING(source_id)
            WHERE b.instrument_id=? AND b.price_basis='raw'
            ORDER BY b.trade_date DESC LIMIT 120
        """, (iid,)).fetchall()
        levels = []
        if quote:
            levels = con.execute("SELECT side,level,price,quantity,order_count FROM orderbook_levels WHERE snapshot_id=? ORDER BY side,level", (quote["snapshot_id"],)).fetchall()
        client = con.execute("""
            SELECT * FROM client_type_snapshots WHERE instrument_id=? ORDER BY observed_at DESC LIMIT 1
        """, (iid,)).fetchone()
        market_metrics = con.execute("""
            SELECT shares_outstanding,base_volume,market_value_native,eps_native,pe_ratio,
                   last_price_change,last_price_change_pct,close_price_change,close_price_change_pct,
                   allowed_min_price,allowed_max_price,metrics_unit,unit_validation,source_time_text,observed_at
            FROM brs_security_metrics WHERE instrument_id=? ORDER BY observed_at DESC,metrics_snapshot_id DESC LIMIT 1
        """, (iid,)).fetchone()
        decisions = con.execute("""
            SELECT decision_id,decision_at,decision_type,score,confidence,data_coverage_pct,data_freshness,rationale_json,action_status
            FROM strategy_decisions WHERE instrument_id=? ORDER BY decision_at DESC LIMIT 20
        """, (iid,)).fetchall()
        parsed_decisions = []
        for d in decisions:
            item = _dict(d)
            try:
                item["rationale"] = json.loads(item.pop("rationale_json") or "{}")
            except json.JSONDecodeError:
                item["rationale"] = {}
            parsed_decisions.append(item)
        return {"instrument": _dict(inst), "quote": _dict(quote), "market_metrics": _dict(market_metrics),
                "history": [_dict(x) for x in bars], "orderbook": [_dict(x) for x in levels],
                "client_type": _dict(client), "decisions": parsed_decisions}
    finally:
        con.close()


def mobile_opportunities(limit: int = 40) -> list[dict[str, Any]]:
    limit = min(100, max(1, int(limit)))
    con = core.connect_db()
    try:
        rows = con.execute("""
            SELECT d.decision_id,d.decision_at,d.decision_type,d.score,d.confidence,d.data_coverage_pct,
                   d.data_freshness,d.reference_price,d.action_status,d.rationale_json,
                   i.symbol,i.name,i.sector_name
            FROM strategy_decisions d JOIN instruments i USING(instrument_id)
            WHERE d.decision_type IN ('BUY_CANDIDATE','WATCH','HOLD','EXIT_CANDIDATE','PARTIAL_TAKE_PROFIT','ROTATION_REVIEW')
            ORDER BY d.decision_at DESC LIMIT ?
        """, (limit,)).fetchall()
        output = []
        for row in rows:
            item = _dict(row)
            try:
                item["rationale"] = json.loads(item.pop("rationale_json") or "{}")
            except json.JSONDecodeError:
                item["rationale"] = {}
            output.append(item)
        return output
    finally:
        con.close()


def mobile_portfolio(mode: str | None = None) -> dict[str, Any]:
    from boursek_intelligence import reconstruct_positions
    con = core.connect_db()
    try:
        positions = reconstruct_positions(con, mode=mode)
        tx_sql = """
            SELECT t.transaction_id,t.executed_at,t.side,t.quantity,t.unit_price,t.fees,t.taxes,t.currency,t.price_unit,t.mode,t.note,i.symbol
            FROM portfolio_transactions t JOIN instruments i USING(instrument_id)
        """
        params: tuple[Any, ...] = ()
        if mode in {"real", "paper"}:
            tx_sql += " WHERE t.mode=?"
            params = (mode,)
        tx_sql += " ORDER BY t.executed_at DESC,t.transaction_id DESC LIMIT 100"
        transactions = con.execute(tx_sql, params).fetchall()
        # Do not compute mark-to-market P/L where BRS native units are unverified.
        for pos in positions["positions"]:
            q = con.execute("""
                SELECT last_price,close_price,quote_time,source_time_text,fetched_at
                FROM quote_snapshots q JOIN data_sources s USING(source_id)
                WHERE q.instrument_id=? AND s.code='BRS' ORDER BY quote_time DESC LIMIT 1
            """, (pos["instrument_id"],)).fetchone()
            pos["latest_quote"] = _dict(q)
            # Current BRS quote unit is still provider-native/unverified in this DataCore release.
            # Never combine it with user-entered IRR/IRT portfolio prices.
            pos["mark_to_market_available"] = False
        return {"positions": positions["positions"], "summary": positions["summary"],
                "realized_trades": positions["realized_trades"][-50:],
                "unmatched_sells": positions["unmatched_sells"],
                "transactions": [_dict(x) for x in transactions],
                "note": "ارزش‌گذاری لحظه‌ای فقط وقتی نمایش داده می‌شود که واحد قیمت منبع و واحد معامله تأیید و یکسان باشند."}
    finally:
        con.close()


def mobile_monitor() -> dict[str, Any]:
    from boursek_intelligence import latest_monitor_status, latest_rotations
    con = core.connect_db()
    try:
        return {"status": latest_monitor_status(con), "rotations": latest_rotations(con, 20)}
    finally:
        con.close()


def mobile_performance(days: int = 30) -> dict[str, Any]:
    from boursek_intelligence import build_performance_report
    con = core.connect_db()
    try:
        report = build_performance_report(con, days=min(3650, max(1, int(days))))
        return {"period": report.get("period"), "performance": report.get("performance"),
                "model_version": report.get("model_version"), "rule_set_version": report.get("rule_set_version")}
    finally:
        con.close()


class BoursekMobileServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    server_version = f"BoursekMobile/{APP_VERSION}"
    sys_version = ""

    def log_message(self, fmt, *args):
        # Never log query strings, cookies, passwords or Authorization headers.
        path = urlparse(self.path).path
        print(f"[BOURSEK-MOBILE] {self.command} {path}")

    @property
    def cookie_secure(self) -> bool:
        return os.environ.get("BOURSEK_COOKIE_SECURE", "1").strip().lower() not in {"0", "false", "no"}

    def _security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
        if self.cookie_secure:
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    def _send_bytes(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, status: int, payload: Any, extra: dict[str, str] | None = None):
        body = json.dumps(payload, ensure_ascii=False, default=_json_default, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", extra)

    def _read_json(self, max_size: int = 16_384) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0 or length > max_size:
            raise ValueError("invalid_request_size")
        raw = self.rfile.read(length)
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("invalid_json_object")
        return value

    def _cookie(self) -> str | None:
        cookie_header = self.headers.get("Cookie", "")
        for piece in cookie_header.split(";"):
            name, sep, value = piece.strip().partition("=")
            if sep and name == SESSION_COOKIE:
                return value
        return None

    def _authenticated(self) -> bool:
        try:
            return _verify_session(self._cookie(), _read_auth())
        except Exception:
            return False

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("Host", "")
        proto = self.headers.get("X-Forwarded-Proto", "https" if self.cookie_secure else "http")
        expected = f"{proto}://{host}".rstrip("/")
        return hmac.compare_digest(origin.rstrip("/"), expected)

    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/")
        if path == "/api/auth/login":
            if not self._origin_ok():
                self._send_json(403, {"error": "origin_not_allowed"}); return
            ip = self.client_address[0]
            now = time.time()
            with _login_lock:
                attempts = _login_attempts[ip]
                while attempts and now - attempts[0] > LOGIN_WINDOW_SECONDS:
                    attempts.popleft()
                if len(attempts) >= LOGIN_MAX_FAILURES:
                    self._send_json(429, {"error": "too_many_attempts", "retry_after_seconds": LOGIN_WINDOW_SECONDS}); return
            try:
                body = self._read_json()
                password = str(body.get("password", ""))
                cfg = _read_auth()
                if not _verify_password(password, cfg):
                    with _login_lock:
                        _login_attempts[ip].append(now)
                    self._send_json(401, {"error": "invalid_credentials"}); return
                with _login_lock:
                    _login_attempts.pop(ip, None)
                token = _issue_session(cfg)
                cookie = f"{SESSION_COOKIE}={token}; Path=/; Max-Age={SESSION_MAX_AGE}; HttpOnly; SameSite=Strict" + ("; Secure" if self.cookie_secure else "")
                self._send_json(200, {"ok": True, "expires_in": SESSION_MAX_AGE}, {"Set-Cookie": cookie})
            except (ValueError, RuntimeError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": str(exc)[:120]})
            return
        if path == "/api/auth/logout":
            if not self._origin_ok():
                self._send_json(403, {"error": "origin_not_allowed"}); return
            cookie = f"{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict" + ("; Secure" if self.cookie_secure else "")
            self._send_json(200, {"ok": True}, {"Set-Cookie": cookie})
            return
        self._send_json(404, {"error": "not_found"})

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        if path == "/healthz":
            self._send_json(200, {"ok": True, "service": "boursek-mobile", "version": APP_VERSION}); return

        static_files = {
            "/": ("mobile/index.html", "text/html; charset=utf-8"),
            "/index.html": ("mobile/index.html", "text/html; charset=utf-8"),
            "/mobile.css": ("mobile/mobile.css", "text/css; charset=utf-8"),
            "/mobile.js": ("mobile/mobile.js", "application/javascript; charset=utf-8"),
            "/sw.js": ("mobile/sw.js", "application/javascript; charset=utf-8"),
            "/manifest.webmanifest": ("mobile/manifest.webmanifest", "application/manifest+json; charset=utf-8"),
            "/icons/icon-192.png": ("mobile/icons/icon-192.png", "image/png"),
            "/icons/icon-512.png": ("mobile/icons/icon-512.png", "image/png"),
            "/icons/maskable-512.png": ("mobile/icons/maskable-512.png", "image/png"),
        }
        if path in static_files:
            rel, content_type = static_files[path]
            target = Path(__file__).parent / rel
            if not target.is_file():
                self._send_json(404, {"error": "asset_not_found"}); return
            headers = {"Service-Worker-Allowed": "/"} if path == "/sw.js" else None
            self._send_bytes(200, target.read_bytes(), content_type, headers); return

        if not self._authenticated():
            self._send_json(401, {"error": "authentication_required"}); return

        try:
            if path == "/api/v1/mobile/summary":
                self._send_json(200, mobile_summary()); return
            if path == "/api/v1/mobile/symbols":
                q = (qs.get("q") or [""])[0]
                limit = min(2500, max(1, int((qs.get("limit") or [2000])[0])))
                self._send_json(200, mobile_symbols(q, limit)); return
            if path.startswith("/api/v1/mobile/symbol/"):
                symbol = unquote(path[len("/api/v1/mobile/symbol/"):].strip("/"))
                if not symbol or len(symbol) > 80:
                    self._send_json(400, {"error": "invalid_symbol"}); return
                payload = mobile_symbol_detail(symbol)
                self._send_json(200 if "instrument" in payload else 404, payload); return
            if path == "/api/v1/mobile/opportunities":
                self._send_json(200, mobile_opportunities(int((qs.get("limit") or [40])[0]))); return
            if path == "/api/v1/mobile/portfolio":
                mode = (qs.get("mode") or [None])[0]
                if mode not in {None, "real", "paper"}:
                    self._send_json(400, {"error": "invalid_mode"}); return
                self._send_json(200, mobile_portfolio(mode)); return
            if path == "/api/v1/mobile/monitor":
                self._send_json(200, mobile_monitor()); return
            if path == "/api/v1/mobile/performance":
                days = min(3650, max(1, int((qs.get("days") or [30])[0])))
                self._send_json(200, mobile_performance(days)); return
            if path == "/api/v1/mobile/report/export":
                from boursek_intelligence import export_report_bundle
                days = min(3650, max(1, int((qs.get("days") or [30])[0])))
                con = core.connect_db()
                name = None
                try:
                    fd, name = tempfile.mkstemp(prefix="boursek_mobile_report_", suffix=".zip")
                    os.close(fd)
                    report_path = export_report_bundle(con, days=days, output=name)
                    body = Path(report_path).read_bytes()
                finally:
                    con.close()
                    if name:
                        try:
                            Path(name).unlink(missing_ok=True)
                        except Exception:
                            pass
                self._send_bytes(200, body, "application/zip", {"Content-Disposition": f'attachment; filename="boursek_performance_{days}d.zip"'}); return
            self._send_json(404, {"error": "not_found"})
        except ValueError:
            self._send_json(400, {"error": "invalid_query"})
        except Exception as exc:
            # Keep internal paths, SQL and provider details out of client responses.
            print(f"[BOURSEK-MOBILE] request failed: {type(exc).__name__}")
            self._send_json(500, {"error": "server_error"})

    def do_OPTIONS(self):
        self._send_json(405, {"error": "method_not_allowed"})


def serve(host: str = "127.0.0.1", port: int = 8080):
    core.init_db()
    _read_auth()
    server = BoursekMobileServer((host, port), Handler)
    print(f"Boursek Mobile gateway listening on {host}:{port}; serve through HTTPS reverse proxy only.")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("Stopping Boursek Mobile gateway...")
    finally:
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description="Boursek Hybrid Mobile PWA gateway")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init-auth", help="Create/reset mobile app password")
    p.add_argument("--reset", action="store_true")
    p = sub.add_parser("serve", help="Run the mobile API/PWA gateway; use HTTPS reverse proxy")
    p.add_argument("--host", default=os.environ.get("BOURSEK_MOBILE_HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(os.environ.get("BOURSEK_MOBILE_PORT", "8080")))
    p = sub.add_parser("healthcheck", help="Check local mobile gateway")
    p.add_argument("--port", type=int, default=int(os.environ.get("BOURSEK_MOBILE_PORT", "8080")))
    args = parser.parse_args()
    try:
        if args.command == "init-auth":
            target = initialize_auth(reset=args.reset)
            print(f"تنظیم ورود موبایل ذخیره شد: {target}")
            print("رمز اصلی ذخیره نشده است؛ فقط hash و کلید امضای نشست نگهداری می‌شود.")
            return 0
        if args.command == "serve":
            serve(args.host, args.port)
            return 0
        if args.command == "healthcheck":
            from urllib.request import urlopen
            with urlopen(f"http://127.0.0.1:{args.port}/healthz", timeout=3) as r:
                return 0 if r.status == 200 else 1
    except Exception as exc:
        print(f"خطا: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
