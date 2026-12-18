#!/usr/bin/env python3
"""
Tests fuer Paket B (ED-01 & TR-09):
- cloudflare_r2_sync: strikte Trennung von auth_policy (ohne bot_token! ohne hardcoded Defaults!), R2-PUT Uploads, SHA-256 Manifest.
- manage_positions REST API: 127.0.0.1 Bindung, Host-Header-Schutz (403), strikte CORS-Origin-Pruefung,
  Bearer-Token-Auth (401 fuer GET/POST/PUT/DELETE), negative/uebergrosse Content-Length (400/413), strikter history-Filter.
- telegram_bot.check_auth: numerische Telegram-ID erzwungen (kein Username-Spoofing).
- Statische HTML-Dateien, _headers und Cloudflare Pages Functions: keine XSS-Luecken, keine Leaks, strenge Allowlists & 600s Auth-Max-Age.
"""

from __future__ import annotations

import http.client
import json
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

TRADING_DIR = Path(__file__).resolve().parent
EVCC_DIR = TRADING_DIR.parent / "evcc-dashboard"
if str(TRADING_DIR) not in sys.path:
    sys.path.insert(0, str(TRADING_DIR))

import cloudflare_r2_sync
import manage_positions
import telegram_bot


def _collect_local_sensitive_tokens() -> list[str]:
    """Liest sensible IDs/E-Mails dynamisch nur aus lokalen gitignored Konfigurationsdateien ein (ohne Hardcoding im Test)."""
    tokens: set[str] = set()
    for fname in ("telegram_config.json", "notification_config.json"):
        fpath = TRADING_DIR / fname
        if not fpath.exists():
            continue
        try:
            data = json.loads(fpath.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for cid in data.get("admin_chat_ids") or []:
            s = str(cid).strip()
            if len(s) >= 6:
                tokens.add(s)
        for admin_u in data.get("admin_usernames") or []:
            s = str(admin_u).strip().lstrip("@")
            if len(s) >= 5:
                tokens.add(s)
        if isinstance(data.get("telegram"), dict):
            chat_id = str(data["telegram"].get("chat_id", "")).strip()
            if len(chat_id) >= 6:
                tokens.add(chat_id)
        if isinstance(data.get("ntfy"), dict):
            topic = str(data["ntfy"].get("topic", "")).strip()
            if len(topic) >= 6:
                tokens.add(topic)
        if isinstance(data.get("email"), dict):
            for key in ("sender", "recipient", "smtp_user"):
                val = str(data["email"].get(key, "")).strip()
                if "@" in val and len(val) >= 6:
                    tokens.add(val)
    return sorted(tokens)


class TestCloudflareR2Sync(unittest.TestCase):
    def test_build_auth_policy_never_includes_bot_token_or_hardcoded_defaults(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_cfg = Path(tmpdir) / "nonexistent.json"
            empty_policy = cloudflare_r2_sync.build_auth_policy_payload(missing_cfg)
            self.assertEqual(empty_policy["admin_usernames"], [])
            self.assertEqual(empty_policy["admin_chat_ids"], [])
            self.assertEqual(empty_policy["authorized_users"], {})

            tg_cfg = Path(tmpdir) / "telegram_config.json"
            tg_cfg.write_text(
                json.dumps({
                    "bot_token": "123456:TOP_SECRET_BOT_TOKEN",
                    "bot_username": "testbot",
                    "admin_usernames": ["AdminUser"],
                    "admin_chat_ids": ["999"],
                    "authorized_users": {
                        "trader1": {"role": "trader", "chat_id": "111", "secret_extra": "dropme"}
                    },
                }),
                encoding="utf-8",
            )
            policy = cloudflare_r2_sync.build_auth_policy_payload(tg_cfg)
            serialized = json.dumps(policy)
            self.assertNotIn("TOP_SECRET_BOT_TOKEN", serialized)
            self.assertNotIn("bot_token", policy)
            self.assertNotIn("secret_extra", serialized)
            self.assertEqual(policy["admin_chat_ids"], ["999"])
            self.assertEqual(policy["authorized_users"]["trader1"]["chat_id"], "111")

    def test_sync_trading_to_r2_uploads_stripped_db_policy_and_skips_unchanged(self):
        received = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_PUT(self):
                if self.headers.get("Authorization") != "Bearer test-write-tok":
                    self.send_response(401)
                    self.end_headers()
                    return
                ln = int(self.headers.get("Content-Length", "0"))
                received[self.path] = self.rfile.read(ln)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                dash = tmp / "dashboard"
                (dash / "charts").mkdir(parents=True)
                (dash / "market_analysis_db.json").write_text(
                    json.dumps({"assets": [{"symbol": "BINANCE:BTCUSDT"}], "auth_config": {"admin_chat_ids": ["999"]}}),
                    encoding="utf-8",
                )
                (dash / "history.json").write_text(json.dumps([{"id": "evt1"}]), encoding="utf-8")
                (dash / "charts" / "BTC.svg").write_text("<svg></svg>", encoding="utf-8")
                tg_cfg = tmp / "telegram_config.json"
                tg_cfg.write_text(json.dumps({"bot_token": "SECRET", "admin_chat_ids": ["999"]}), encoding="utf-8")
                cfg_file = tmp / "cloudflare_config.json"
                cfg_file.write_text(
                    json.dumps({
                        "enabled": True,
                        "pages_url": f"http://127.0.0.1:{srv.server_address[1]}",
                        "write_token": "test-write-tok",
                    }),
                    encoding="utf-8",
                )
                manifest = tmp / "manifest.json"

                res1 = cloudflare_r2_sync.sync_trading_to_r2(cfg_file, dash, tg_cfg, manifest)
                self.assertEqual(res1["errors"], 0)
                self.assertEqual(res1["uploaded"], 4)
                uploaded_db = json.loads(received["/api/ingest/market_analysis_db.json"].decode("utf-8"))
                self.assertNotIn("auth_config", uploaded_db)
                self.assertNotIn("SECRET", received["/api/ingest/_auth_policy.json"].decode("utf-8"))

                res2 = cloudflare_r2_sync.sync_trading_to_r2(cfg_file, dash, tg_cfg, manifest)
                self.assertEqual(res2["uploaded"], 0)
                self.assertEqual(res2["skipped"], 4)
        finally:
            srv.shutdown()
            srv.server_close()


class TestLocalPositionsApiHardening(unittest.TestCase):
    def _start_api(self, tmp: Path):
        pos_file = tmp / "user_positions.json"
        hist_file = tmp / "user_positions_history.json"
        pos_file.write_text(json.dumps({"positions": []}), encoding="utf-8")
        hist_file.write_text(
            json.dumps({
                "closed_positions": [
                    {"id": "h1", "symbol": "BTCUSD", "user_id": "111"},
                    {"id": "h2", "symbol": "ETHUSD", "user_id": "222"},
                    {"id": "h3", "symbol": "SOLUSD"},
                ]
            }),
            encoding="utf-8",
        )
        captured_srv = {}

        class CapturingServer(HTTPServer):
            def __init__(self, server_address, RequestHandlerClass):
                super().__init__(server_address, RequestHandlerClass)
                captured_srv["srv"] = self

            def serve_forever(self, poll_interval=0.5):
                return

        with mock.patch.object(manage_positions, "BASE_DIR", tmp), \
             mock.patch.object(manage_positions, "POSITIONS_FILE", pos_file), \
             mock.patch.object(manage_positions, "USER_HISTORY_FILE", hist_file), \
             mock.patch("http.server.HTTPServer", CapturingServer):
            manage_positions.run_api_server(port=0)

        srv = captured_srv["srv"]
        t = threading.Thread(target=HTTPServer.serve_forever, args=(srv,), daemon=True)
        t.start()
        tok = (tmp / "knowledge_base" / ".positions_api_token").read_text(encoding="utf-8").strip()
        return srv, tok, hist_file

    def test_auth_cors_host_body_limits_and_strict_history_filter(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            srv, tok, hist_file = self._start_api(tmp)
            try:
                self.assertEqual(srv.server_address[0], "127.0.0.1")
                port = srv.server_address[1]
                base = f"http://127.0.0.1:{port}/api/positions"

                # 1. 401 auf GET, POST, PUT, DELETE ohne bzw. mit falschem Token
                for method in ("GET", "POST", "PUT", "DELETE"):
                    req = urllib.request.Request(
                        base,
                        method=method,
                        data=b"{}" if method in ("POST", "PUT") else None,
                        headers={"Authorization": "Bearer wrong", "Origin": "http://localhost.evil.tld"},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(req)
                    self.assertEqual(ctx.exception.code, 401)
                    self.assertIsNone(ctx.exception.headers.get("Access-Control-Allow-Origin"))

                # 2. CORS-Bypass-Origin abgelehnt, valider Local-Origin erlaubt
                req_evil_cors = urllib.request.Request(
                    base,
                    headers={"Authorization": f"Bearer {tok}", "Origin": "http://localhost.evil.tld"},
                )
                with urllib.request.urlopen(req_evil_cors) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIsNone(resp.headers.get("Access-Control-Allow-Origin"))

                req_good = urllib.request.Request(
                    base,
                    headers={"Authorization": f"Bearer {tok}", "Origin": "http://127.0.0.1:8088"},
                )
                with urllib.request.urlopen(req_good) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "http://127.0.0.1:8088")

                # 3. Ungueltiger Host-Header (DNS-Rebinding-Schutz) -> 403
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/positions", headers={"Host": "evil.example", "Authorization": f"Bearer {tok}"})
                r_host = conn.getresponse()
                r_host.read()
                self.assertEqual(r_host.status, 403)
                conn.close()

                # 4. Negativer / fehlender / uebergrosser Content-Length -> 400 / 413
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.putrequest("POST", "/api/positions", skip_host=False, skip_accept_encoding=True)
                conn.putheader("Authorization", f"Bearer {tok}")
                conn.putheader("Content-Length", "-1")
                conn.endheaders()
                r_neg = conn.getresponse()
                r_neg.read()
                self.assertEqual(r_neg.status, 400)
                conn.close()

                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.putrequest("POST", "/api/positions", skip_host=False, skip_accept_encoding=True)
                conn.putheader("Authorization", f"Bearer {tok}")
                conn.putheader("Content-Length", "2000000")
                conn.endheaders()
                r_big = conn.getresponse()
                r_big.read()
                self.assertEqual(r_big.status, 413)
                conn.close()

                # 5. Strikte History-Filterung per user_id (kein Leaken von Legacy-Eintraegen ohne user_id)
                with mock.patch.object(manage_positions, "USER_HISTORY_FILE", hist_file):
                    req_hist = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/history?user_id=111",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                    with urllib.request.urlopen(req_hist) as resp:
                        hist_data = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual([item["id"] for item in hist_data["history"]], ["h1"])
            finally:
                srv.shutdown()
                srv.server_close()


class TestTelegramBotNumericIdAuth(unittest.TestCase):
    def test_check_auth_requires_numeric_id_and_blocks_username_spoof(self):
        fake_cfg = {
            "admin_usernames": ["AdminAlias"],
            "admin_chat_ids": ["111000111"],
            "authorized_users": {
                "TraderAlias": {"chat_id": "222000222", "role": "trader"}
            },
        }
        with mock.patch.object(telegram_bot, "load_config", return_value=fake_cfg), \
             mock.patch.object(telegram_bot, "save_config") as mock_save:
            self.assertIsNone(telegram_bot.check_auth(999999999, "AdminAlias"))
            self.assertIsNone(telegram_bot.check_auth(999999999, "TraderAlias"))
            self.assertEqual(telegram_bot.check_auth(111000111, "CompletelyDifferentName"), "admin")
            self.assertEqual(telegram_bot.check_auth(222000222, "CompletelyDifferentName"), "trader")
            mock_save.assert_not_called()


class TestPublicStaticHtmlAndHeaders(unittest.TestCase):
    def test_static_html_files_have_no_sensitive_data_or_xss_patterns(self):
        files = [
            TRADING_DIR / "dashboard" / "index.html",
            TRADING_DIR / "dashboard" / "history.html",
            TRADING_DIR / "notifications.py",
            EVCC_DIR / "index.html",
            EVCC_DIR / "exporter.py",
        ]
        forbidden_patterns = [
            r"submitFallbackLogin",
            r"fallback-username-input",
            r"raw\.githubusercontent\.com",
            r"bbbdc\.github\.io",
            r"EMBEDDED_DATABASE\s*=\s*\{",
            r"AQ\.Ab",
            r"admin_usernames\s*\|\|\s*\[\s*['\"]",
        ]
        for token in _collect_local_sensitive_tokens():
            forbidden_patterns.append(re.escape(token))

        import notifications as trading_notifications
        self.assertEqual(trading_notifications.DEFAULT_CONFIG["ntfy"]["topic"], "")

        for fpath in files:
            self.assertTrue(fpath.exists(), f"Erwartete Build-Datei fehlt: {fpath}")
            txt = fpath.read_text(encoding="utf-8")
            for pat in forbidden_patterns:
                if fpath.name == "notifications.py" and pat == r"bbbdc\.github\.io":
                    continue
                self.assertIsNone(re.search(pat, txt), f"Unerlaubtes Muster {pat} gefunden in {fpath}")

        # XSS-Schutz in beiden Dashboards + history.html pruefen
        for dash_html in (
            TRADING_DIR / "dashboard" / "index.html",
            TRADING_DIR / "dashboard" / "history.html",
            EVCC_DIR / "index.html",
        ):
            txt = dash_html.read_text(encoding="utf-8")
            self.assertIn("function escHtml(", txt, f"escHtml() fehlt in {dash_html}")
            if dash_html.name == "index.html":
                self.assertIn("${escHtml(title)}", txt, f"showAuthErrorBox ohne escHtml(title) in {dash_html}")

        # EVCC charging/vehicle Felder muessen escaped sein (E-2)
        evcc_html = (EVCC_DIR / "index.html").read_text(encoding="utf-8")
        for expected_esc in ("escHtml(v.title)", "escHtml(s.note)", "escHtml(s.transfer_error", "escHtml(s.charged_at)", "escHtml(s.vehicle_title)"):
            self.assertIn(expected_esc, evcc_html, f"Fehlende Escaping-Absicherung {expected_esc} in EVCC index.html")
        self.assertNotIn("console.log('Telegram Auth Callback", evcc_html)

        # EVCC exporter.fetch_auth_data muss fail-closed None liefern (E-1, AST-Pruefung ohne cross-venv Import)
        exporter_src = (EVCC_DIR / "exporter.py").read_text(encoding="utf-8")
        self.assertIn("def fetch_auth_data()", exporter_src)
        self.assertIn("return None", exporter_src.split("def fetch_auth_data()", 1)[1].split("async def fetch_wallbox_telemetry", 1)[0])
        self.assertNotIn("group_chat_id", exporter_src)

        # EVCC deploy-pages workflow darf niemals das Repo-Root deployen (E-1)
        wf_path = EVCC_DIR / ".github" / "workflows" / "deploy-pages.yml"
        self.assertTrue(wf_path.exists())
        wf_txt = wf_path.read_text(encoding="utf-8")
        self.assertIn("path: '_site'", wf_txt)
        self.assertNotIn("path: '.'", wf_txt)

        # _headers Dateien pruefen
        for headers_file in (TRADING_DIR / "dashboard" / "_headers", EVCC_DIR / "_headers"):
            self.assertTrue(headers_file.exists(), f"Cloudflare _headers Datei fehlt: {headers_file}")
            hdr_txt = headers_file.read_text(encoding="utf-8")
            self.assertIn("X-Frame-Options: DENY", hdr_txt)
            self.assertIn("X-Content-Type-Options: nosniff", hdr_txt)
            self.assertIn("frame-ancestors 'none'", hdr_txt)


class TestCloudflareFunctionsSecurityInvariants(unittest.TestCase):
    def test_pages_functions_enforce_strict_id_auth_and_allowlists(self):
        trading_fn = TRADING_DIR / "functions" / "api" / "[[path]].js"
        evcc_fn = EVCC_DIR / "functions" / "api" / "[[path]].js"
        for fn_path in (trading_fn, evcc_fn):
            self.assertTrue(fn_path.exists(), f"Cloudflare Function fehlt: {fn_path}")
            src = fn_path.read_text(encoding="utf-8")
            self.assertIn("TELEGRAM_AUTH_MAX_AGE_SEC = 600", src, f"Auth-Max-Age != 600 in {fn_path}")
            for banned in ("policyAdminUnames", "validUnames", "cfgAdmins.includes", "keyUname", "udataUname"):
                self.assertNotIn(banned, src, f"Unsicherer Username-Match {banned} in {fn_path}")

        t_src = trading_fn.read_text(encoding="utf-8")
        self.assertIn("TRADER_ALLOWED_DB_KEYS", t_src)
        self.assertNotIn("ADMIN_ONLY_DB_FIELDS", t_src)
        self.assertIn('"Content-Security-Policy": "sandbox"', t_src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
