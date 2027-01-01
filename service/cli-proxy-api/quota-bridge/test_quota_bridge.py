#!/usr/bin/env python3
"""Integration and mapping tests for the CLIProxyAPI quota bridge."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import quota_bridge as bridge


def start_server(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


def stop_server(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=3)


def http_request(url, token=None, accept="application/json"):
    headers = {"Accept": accept}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.headers.get("Content-Type", ""), response.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.headers.get("Content-Type", ""), error.read()


def http_json(url, token=None):
    status, _, raw = http_request(url, token)
    return status, json.loads(raw.decode("utf-8"))


def http_put_raw(url, raw, token=None):
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=raw, headers=headers, method="PUT")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        with error:
            return error.code, json.loads(error.read().decode("utf-8"))


def http_put_json(url, payload, token=None):
    return http_put_raw(url, json.dumps(payload).encode("utf-8"), token)


class FakeHub:
    def __init__(self, files, summary, minimax_quota):
        self.files = files
        self.summary = summary
        self.minimax_quota = minimax_quota
        self.download = {"metadata": {"refresh_token": "fake-gh-secret"}}
        self.copilot_status = 200
        self.requests = []
        state = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _json(self, status, payload):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self):
                return self.headers.get("Authorization") == "Bearer hub-key"

            def do_GET(self):
                state.requests.append(
                    {
                        "method": "GET",
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                    }
                )
                if self.path == "/copilot_internal/user":
                    state.copilot_headers = self.headers
                    self._json(state.copilot_status, {
                        "login": "octo",
                        "quota_reset_date": "2027-02-01",
                        "quota_snapshots": {
                            "premium_interactions": {"percent_remaining": 98.2},
                            "chat": {"unlimited": True, "percent_remaining": 100},
                            "completions": {"has_quota": False, "percent_remaining": 0},
                        },
                        "detail": self.headers.get("Authorization"),
                    })
                    return
                if not self._authorized():
                    self._json(401, {"error": "unauthorized"})
                    return
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path == "/v8/management/credentials/download":
                    self._json(200, state.download)
                    return
                if parsed.path == "/v8/management/credentials":
                    self._json(200, {"files": state.files})
                    return
                self._json(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                state.requests.append(
                    {
                        "method": "POST",
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "body": body,
                    }
                )
                if not self._authorized():
                    self._json(401, {"error": "unauthorized"})
                    return
                if self.path == "/v8/management/plugins/cpa-minimax-oauth/quota":
                    if body.get("auth_index") == "idx-mini":
                        self._json(200, state.minimax_quota)
                        return
                    self._json(
                        501, {"error": "no quota provider available for credential"}
                    )
                    return
                if self.path != "/v8/management/requests/api-call":
                    self._json(404, {"error": "not found"})
                    return
                url = body.get("url", "")
                if url == "https://chatgpt.com/backend-api/wham/usage":
                    usage = {
                        "plan_type": "plus",
                        "rate_limit": {
                            "primary_window": {
                                "limit_window_seconds": 18000,
                                "used_percent": 15,
                                "reset_at": 1800000000,
                            },
                            "secondary_window": {
                                "limit_window_seconds": 604800,
                                "used_percent": 23,
                                "reset_at": -1,
                            },
                        },
                    }
                    self._json(200, {"status_code": 200, "body": json.dumps(usage)})
                    return
                if "daily-cloudcode-pa.googleapis.com" in url:
                    self._json(200, {"status_code": 500, "body": "daily unavailable"})
                    return
                data = json.loads(body.get("data", "{}"))
                if (
                    body.get("auth_index") in ("idx-ag", "idx-ag-p1")
                    and url.endswith(":retrieveUserQuotaSummary")
                    and data.get("project") == "proj-123"
                ):
                    self._json(200, {"status_code": 200, "body": json.dumps(state.summary)})
                    return
                self._json(200, {"status_code": 400, "body": "bad request"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = start_server(self.server)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def close(self):
        stop_server(self.server, self.thread)


class BridgeTestCase(unittest.TestCase):
    def setUp(self):
        now = datetime.now(timezone.utc)
        self.summary = {
            "groups": [
                {
                    "displayName": "Gemini Models",
                    "buckets": [
                        {
                            "bucketId": "gemini-5h",
                            "window": "5h",
                            "remainingFraction": 0.8,
                            "description": "You have used some of your 5-hour limit.",
                            "resetTime": (now + timedelta(hours=3)).strftime(
                                "%Y-%m-%dT%H:%M:%SZ"
                            ),
                        },
                        {
                            "bucketId": "gemini-weekly",
                            "window": "weekly",
                            "remainingFraction": 1,
                            "resetTime": (now + timedelta(days=7)).strftime(
                                "%Y-%m-%dT%H:%M:%SZ"
                            ),
                        },
                        {
                            "bucketId": "gemini-disabled",
                            "window": "5h",
                            "remainingFraction": 0.1,
                            "disabled": True,
                        },
                    ],
                },
                {
                    "displayName": "Claude and GPT models",
                    "buckets": [
                        {
                            "bucketId": "3p-5h",
                            "window": "5h",
                            "remainingFraction": 0.25,
                            "description": "Claude and GPT bucket.",
                            "resetTime": (now + timedelta(hours=2)).strftime(
                                "%Y-%m-%dT%H:%M:%SZ"
                            ),
                        },
                        {
                            "bucketId": "3p-weekly",
                            "window": "weekly",
                            "remaining_fraction": 0.5,
                            "reset_time": "1970-01-01T00:00:00Z",
                        },
                    ],
                },
            ]
        }
        self.minimax_quota = {
            "subscription": {"plan": "M Plan Build", "tierName": "Build"},
            "summary": [{"key": "credits_expiring_7d", "label": "7 天内过期", "value": 1200}],
            "groups": [
                {
                    "displayName": "M Plan Build",
                    "buckets": [
                        {
                            "window": "5h",
                            "remainingFraction": 0.99,
                            "resetTime": (now + timedelta(hours=4)).strftime(
                                "%Y-%m-%dT%H:%M:%SZ"
                            ),
                            "description": "剩余 99%",
                        },
                        {
                            "window": "weekly",
                            "remainingFraction": 0.78,
                            "resetTime": (now + timedelta(days=3)).strftime(
                                "%Y-%m-%dT%H:%M:%SZ"
                            ),
                            "description": "剩余 78%",
                        },
                    ],
                },
                {
                    "displayName": "积分",
                    "buckets": [
                        {
                            "window": "余额",
                            "remainingFraction": 0.9333333333333333,
                            "description": "14000 积分",
                        }
                    ],
                },
            ],
        }
        self.files = [
            {"id": "codex.json", "auth_index": "idx-codex", "provider": "codex"},
            {
                "id": "ag.json",
                "name": "ag.json",
                "auth_index": "idx-ag",
                "provider": "antigravity",
                "project_id": "proj-123",
                "email": "ag@example.com",
            },
            {
                "id": "ag-p1.json",
                "name": "ag-p1.json",
                "auth_index": "idx-ag-p1",
                "provider": "antigravity",
                "project_id": "proj-123",
                "email": "zz-high@example.com",
                "priority": 5,
            },
            {
                "id": "ag-off.json",
                "auth_index": "idx-off",
                "provider": "antigravity",
                "project_id": "proj-off",
                "disabled": True,
            },
            {
                "id": "ag-noproj.json",
                "auth_index": "idx-noproj",
                "provider": "antigravity",
            },
            {
                "id": "MiniMax-M-Plan-CN.json",
                "name": "MiniMax-M-Plan-CN.json",
                "auth_index": "idx-mini",
                "provider": "minimax",
                "supports_quota": True,
                "quota_plugin_id": "cpa-minimax-oauth",
                "quota_provider": "minimax",
                "priority": 3,
                "email": "mini@example.com",
            },
            {
                "id": "copilot-1.json",
                "name": "copilot-1.json",
                "auth_index": "idx-cop",
                "provider": "copilot",
            },
            {"id": "mystery.json", "auth_index": "idx-mystery", "provider": "mystery"},
        ]
        self.hub = FakeHub(self.files, self.summary, self.minimax_quota)
        self.client = bridge.CliproxyApi(
            f"{self.hub.url}/management.html",
            "hub-key",
            timeout=3,
            copilot_api_url=self.hub.url + "/copilot_internal/user",
        )
        self.config_dir = tempfile.TemporaryDirectory()
        self.config_path = os.path.join(self.config_dir.name, "config.json")
        self.service = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            bridge.make_handler(self.client, "t3-secret", config_path=self.config_path),
        )
        self.service_thread = start_server(self.service)
        self.service_port = self.service.server_address[1]
        self.service_url = f"http://127.0.0.1:{self.service_port}"

    def tearDown(self):
        stop_server(self.service, self.service_thread)
        self.hub.close()
        self.config_dir.cleanup()

    def test_quota_endpoint_returns_t3_payload_for_all_supported_providers(self):
        status, payload = http_json(f"{self.service_url}/quota", token="t3-secret")
        self.assertEqual(status, 200)
        self.assertEqual(payload["version"], 1)
        accounts = payload["accounts"]
        self.assertEqual(
            [a["id"] for a in accounts],
            ["ag-p1.json", "MiniMax-M-Plan-CN.json"],
        )
        self.assertEqual(
            [a["providerInstanceId"] for a in accounts],
            ["antigravity", "minimax"],
        )
        ids = [a["id"] for a in accounts]
        self.assertNotIn("codex.json", ids)
        self.assertNotIn("ag.json", ids)
        self.assertNotIn("ag-off.json", ids)
        self.assertNotIn("ag-noproj.json", ids)
        self.assertNotIn("mystery.json", ids)

        antigravity, minimax = accounts
        self.assertEqual(antigravity["label"], "zz-high@example.com")
        self.assertEqual(
            [w["id"] for w in antigravity["windows"]],
            ["gemini-5h", "gemini-weekly"],
        )
        ag_windows = {w["id"]: w for w in antigravity["windows"]}
        self.assertEqual(ag_windows["gemini-5h"]["label"], "Gemini · 5-hour")
        self.assertEqual(ag_windows["gemini-5h"]["usedPercent"], 20.0)
        self.assertEqual(ag_windows["gemini-5h"]["kind"], "session")
        self.assertIn("resetsAt", ag_windows["gemini-5h"])
        self.assertNotIn("resetsAt", ag_windows["gemini-weekly"])

        self.assertEqual(minimax["label"], "mini@example.com")
        self.assertEqual(
            [w["id"] for w in minimax["windows"]],
            ["minimax-5h", "minimax-weekly", "minimax-credits"],
        )
        mini_windows = {w["id"]: w for w in minimax["windows"]}
        self.assertEqual(mini_windows["minimax-5h"]["kind"], "session")
        self.assertEqual(mini_windows["minimax-5h"]["label"], "MiniMax · 5-hour")
        self.assertEqual(mini_windows["minimax-5h"]["usedPercent"], 1.0)
        self.assertIn("resetsAt", mini_windows["minimax-5h"])
        self.assertEqual(mini_windows["minimax-weekly"]["kind"], "weekly")
        self.assertEqual(mini_windows["minimax-weekly"]["usedPercent"], 22.0)
        self.assertEqual(mini_windows["minimax-credits"]["kind"], "other")
        self.assertEqual(mini_windows["minimax-credits"]["label"], "MiniMax · Credits")
        self.assertEqual(mini_windows["minimax-credits"]["usedPercent"], 6.6667)
        self.assertNotIn("resetsAt", mini_windows["minimax-credits"])

        for account in accounts:
            self.assertTrue(account["id"].strip())
            self.assertTrue(account["label"].strip())
            for window in account["windows"]:
                self.assertIn(window["kind"], ("session", "weekly", "monthly", "other"))
                self.assertGreaterEqual(window["usedPercent"], 0)
                self.assertLessEqual(window["usedPercent"], 100)
                self.assertTrue(window["label"].strip())
                self.assertTrue(window["id"].strip())
                if "resetsAt" in window:
                    datetime.fromisoformat(window["resetsAt"].replace("Z", "+00:00"))

    def test_instance_id_override_keeps_order(self):
        with mock.patch.dict(
            os.environ, {"QUOTA_INSTANCE_ID_MAP": "minimax=acpRegistry_minimax_code"}
        ):
            status, payload = http_json(f"{self.service_url}/quota", token="t3-secret")
        self.assertEqual(status, 200)
        accounts = payload["accounts"]
        self.assertEqual(
            [a["id"] for a in accounts],
            ["ag-p1.json", "MiniMax-M-Plan-CN.json"],
        )
        self.assertEqual(
            [a["providerInstanceId"] for a in accounts],
            ["antigravity", "acpRegistry_minimax_code"],
        )

    def test_quota_and_dashboard_only_query_antigravity_and_minimax(self):
        self.files.append({
            "id": "other.json",
            "provider": "other",
            "auth_index": "idx-other",
            "quota_plugin_id": "other-plugin",
        })
        for path in ("/quota", "/api/state"):
            with self.subTest(path=path):
                status, payload = http_json(f"{self.service_url}{path}", token="t3-secret")
                self.assertEqual(status, 200)
                self.assertNotIn("copilot-1.json", [a["id"] for a in payload["accounts"]])
                self.assertEqual(
                    {r["path"] for r in self.hub.requests},
                    {
                        "/v8/management/credentials",
                        "/v8/management/requests/api-call",
                        "/v8/management/plugins/cpa-minimax-oauth/quota",
                    },
                )

                self.assertFalse(
                    any(
                        r.get("body", {}).get("auth_index") in {"idx-codex", "idx-cop"}
                        for r in self.hub.requests
                    )
                )

    def test_all_shares_cache_but_ignores_dashboard_filters(self):
        url = self.service_url + "/api/all"
        self.assertEqual(http_json(url)[0], 401)
        self.assertEqual(http_json(url, "wrong")[0], 401)
        self.assertFalse(self.hub.requests)
        self.files[0].update(
            id_token={"chatgpt_account_id": "team"}, account_id="fallback"
        )
        self.files.extend(
            [
                {"id": "idle", "provider": "codex", "status": "inactive"},
                {"id": "off", "provider": "copilot", "disabled": True},
            ]
        )
        bridge.ConfigStore(self.config_path).save(
            {
                "accounts": [{"id": "ag.json", "enabled": True}],
                "hiddenWindows": ["gemini-weekly"],
            }
        )
        quota = http_json(self.service_url + "/quota", "t3-secret")[1]
        self.assertEqual(len(quota["accounts"]), 1)
        self.assertEqual(len(quota["accounts"][0]["windows"]), 1)
        self.assertNotIn("model", quota["accounts"][0]["windows"][0])
        status, payload = http_json(url, "t3-secret")
        self.assertEqual(status, 200)
        self.assertEqual(payload["cacheTtlSeconds"], 300)
        self.assertEqual(payload["version"], 1)
        self.assertEqual([e["id"] for e in payload["errors"]], ["ag-noproj.json"])
        accounts = {a["id"]: a for a in payload["accounts"]}
        self.assertEqual(
            set(accounts),
            {
                "ag.json",
                "ag-p1.json",
                "codex.json",
                "copilot-1.json",
                "MiniMax-M-Plan-CN.json",
            },
        )
        ag = accounts["ag.json"]
        self.assertEqual(ag["account"], "ag@example.com")
        self.assertEqual([w["interval"] for w in ag["windows"]], ["5h", "1w"])
        self.assertEqual(ag["windows"][0]["model"], "Gemini Models")
        mini = accounts["MiniMax-M-Plan-CN.json"]["windows"]
        self.assertEqual(
            [w["model"] for w in mini], ["M Plan Build", "M Plan Build", "积分"]
        )
        codex = accounts["codex.json"]
        self.assertEqual(codex["account"], "codex")
        primary, secondary = codex["windows"]
        self.assertEqual(primary["model"], "plus")
        self.assertEqual(primary["remainingRatio"], 0.85)
        self.assertEqual(primary["resetsAt"], "2027-01-15T08:00:00.000Z")
        self.assertEqual(secondary["interval"], "1w")
        self.assertNotIn("resetsAt", secondary)
        copilot = accounts["copilot-1.json"]
        self.assertEqual(copilot["account"], "octo")
        (window,) = copilot["windows"]
        self.assertEqual(window["model"], "Premium requests")
        self.assertEqual(window["interval"], "30d")
        self.assertEqual(window["usedPercent"], 1.8)
        self.assertEqual(window["resetsAt"], "2027-02-01T00:00:00.000Z")
        count = len(self.hub.requests)
        self.assertEqual(http_json(self.service_url + "/quota", "t3-secret")[1], quota)
        state = http_json(self.service_url + "/api/state", "t3-secret")[1]
        self.assertEqual(
            {a["provider"] for a in state["accounts"]}, {"antigravity", "minimax"}
        )
        self.assertEqual(len(self.hub.requests), count)
        paths = [r["path"] for r in self.hub.requests]
        self.assertEqual(paths.count("/v8/management/credentials"), 1)
        self.assertEqual(
            paths.count("/v8/management/credentials/download?name=copilot-1.json"), 1
        )
        bodies = [r["body"] for r in self.hub.requests if "body" in r]
        self.assertEqual(
            sum(b["auth_index"] == "idx-ag" for b in bodies), 2
        )  # daily + prod
        (call,) = [b for b in bodies if b["auth_index"] == "idx-codex"]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(
            call["header"],
            {
                "Authorization": "Bearer $TOKEN$",
                "Accept": "application/json",
                "User-Agent": "codex_cli_rs/0.76.0",
                "Chatgpt-Account-Id": "team",
            },
        )
        headers = self.hub.copilot_headers
        self.assertEqual(headers["Authorization"], "token fake-gh-secret")
        self.assertEqual(headers["Accept"], "application/json")
        self.assertEqual(
            headers["User-Agent"], "copilot/1.0.117 (win32 v24.22.3) term/unknown"
        )
        self.assertEqual(headers["Editor-Version"], "copilot-cli/1.0.117")

    def test_all_first_keeps_legacy_schema_and_reuses_cache(self):
        http_json(self.service_url + "/api/all", "t3-secret")
        count = len(self.hub.requests)
        for path in ("/quota", "/api/state"):
            status, payload = http_json(self.service_url + path, "t3-secret")
            self.assertEqual(status, 200)
            for account in payload["accounts"]:
                for window in account["windows"]:
                    self.assertFalse(
                        {"model", "interval", "remainingRatio"} & window.keys()
                    )
        self.assertEqual(len(self.hub.requests), count)

    def test_all_caches_sanitized_partial_failure(self):
        self.hub.download = {"refresh_token": "fake-gh-secret"}
        self.hub.copilot_status = 403
        with contextlib.redirect_stderr(io.StringIO()) as logs:
            for _ in range(2):
                status, payload = http_json(self.service_url + "/api/all", "t3-secret")
                self.assertEqual(status, 200)
                self.assertTrue(payload["accounts"])
                (error,) = [e for e in payload["errors"] if e["provider"] == "copilot"]
                self.assertIn("HTTP 403", error["error"])
                self.assertNotIn("fake-gh-secret", json.dumps(payload))
        self.assertNotIn("fake-gh-secret", logs.getvalue())
        self.assertEqual(
            sum(r["path"] == "/copilot_internal/user" for r in self.hub.requests), 1
        )

    def test_hub_requests(self):
        status, _ = http_json(f"{self.service_url}/quota", token="t3-secret")
        self.assertEqual(status, 200)
        management_calls = [
            r for r in self.hub.requests if r["path"].startswith("/v8/management/")
        ]
        self.assertEqual(len(management_calls), len(self.hub.requests))
        self.assertTrue(management_calls)
        for call in management_calls:
            self.assertEqual(call["auth"], "Bearer hub-key")

        api_calls = [r for r in self.hub.requests if r["path"] == "/v8/management/requests/api-call"]
        self.assertEqual(len(api_calls), 2)
        self.assertIn("daily-cloudcode-pa.googleapis.com", api_calls[0]["body"]["url"])
        self.assertIn("cloudcode-pa.googleapis.com", api_calls[1]["body"]["url"])
        for call in api_calls:
            body = call["body"]
            self.assertEqual(body["auth_index"], "idx-ag-p1")
            self.assertEqual(body["method"], "POST")
            self.assertEqual(body["data"], '{"project":"proj-123"}')
            self.assertEqual(body["header"]["Authorization"], "Bearer $TOKEN$")
            self.assertEqual(body["header"]["Content-Type"], "application/json")
            self.assertTrue(body["header"]["User-Agent"].startswith("antigravity/hub/2.24.0 "))

        fetch_calls = [r for r in self.hub.requests if r["path"] == "/v8/management/plugins/cpa-minimax-oauth/quota"]
        self.assertEqual(len(fetch_calls), 1)
        self.assertEqual(fetch_calls[0]["body"], {"auth_index": "idx-mini"})

    def test_bearer_token_health_dashboard_and_404(self):
        status, payload = http_json(f"{self.service_url}/quota")
        self.assertEqual(status, 401)
        self.assertEqual(payload, {"error": "unauthorized"})
        status, payload = http_json(f"{self.service_url}/quota", token="wrong")
        self.assertEqual(status, 401)
        status, payload = http_json(f"{self.service_url}/api/state")
        self.assertEqual(status, 401)
        status, payload = http_json(f"{self.service_url}/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"ok": True})

        status, content_type, raw = http_request(f"{self.service_url}/", accept="text/html")
        self.assertEqual(status, 200)
        self.assertIn("text/html", content_type)
        page = raw.decode("utf-8")
        self.assertIn("CLIProxyAPI 配额", page)
        self.assertNotIn("ag@example.com", page)

        status, _, _ = http_request(f"{self.service_url}/nope")
        self.assertEqual(status, 404)

    def test_state_defaults_list_all_bridgeable_accounts(self):
        with mock.patch.dict(os.environ, {"QUOTA_INSTANCE_ID_MAP": ""}):
            status, payload = http_json(f"{self.service_url}/api/state", token="t3-secret")
        self.assertEqual(status, 200)
        accounts = payload["accounts"]
        self.assertEqual(
            [a["id"] for a in accounts],
            [
                "ag-p1.json",
                "MiniMax-M-Plan-CN.json",
                "ag.json",
            ],
        )
        self.assertEqual(
            [a["enabled"] for a in accounts], [True, True, False]
        )
        by_id = {a["id"]: a for a in accounts}
        self.assertEqual(by_id["ag.json"]["provider"], "antigravity")
        self.assertEqual(by_id["ag.json"]["instanceId"], "antigravity")
        self.assertEqual(by_id["ag.json"]["label"], "ag@example.com")
        self.assertEqual(
            [w["id"] for w in by_id["MiniMax-M-Plan-CN.json"]["windows"]],
            ["minimax-5h", "minimax-weekly", "minimax-credits"],
        )
        self.assertTrue(
            all(w["hidden"] is False for w in by_id["MiniMax-M-Plan-CN.json"]["windows"])
        )
        self.assertEqual(payload["config"]["instanceIdMap"], {})
        self.assertEqual(payload["config"]["hiddenWindows"], [])
        providers = {p["id"]: p for p in payload["providers"]}
        self.assertEqual(
            [p["id"] for p in payload["providers"]],
            ["antigravity", "minimax"],
        )
        self.assertEqual(
            [w["id"] for w in providers["minimax"]["windows"]],
            ["minimax-5h", "minimax-weekly", "minimax-credits"],
        )
        self.assertEqual(providers["minimax"]["instanceId"], "minimax")

    def test_saved_config_drives_selection_order_mapping_and_windows(self):
        payload = {
            "version": 1,
            "instanceIdMap": {
                "minimax": "acpRegistry_minimax_code",
            },
            "accounts": [
                {"id": "copilot-1.json", "enabled": True},
                {"id": "ag.json", "enabled": True},
                {"id": "ag-p1.json", "enabled": True},
                {"id": "MiniMax-M-Plan-CN.json", "enabled": True},
            ],
            "hiddenWindows": ["minimax-weekly"],
        }
        status, body = http_put_json(
            f"{self.service_url}/api/config", payload, token="t3-secret"
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(os.path.exists(self.config_path))

        status, quota = http_json(f"{self.service_url}/quota", token="t3-secret")
        self.assertEqual(status, 200)
        accounts = quota["accounts"]
        self.assertEqual(
            [a["id"] for a in accounts],
            [
                "ag.json",
                "ag-p1.json",
                "MiniMax-M-Plan-CN.json",
            ],
        )
        self.assertEqual(
            [a["providerInstanceId"] for a in accounts],
            ["antigravity", "antigravity", "acpRegistry_minimax_code"],
        )
        self.assertEqual(
            [w["id"] for w in accounts[2]["windows"]],
            ["minimax-5h", "minimax-credits"],
        )

        status, state = http_json(f"{self.service_url}/api/state", token="t3-secret")
        self.assertEqual(status, 200)
        self.assertEqual(
            [a["id"] for a in state["accounts"]],
            [
                "ag.json",
                "ag-p1.json",
                "MiniMax-M-Plan-CN.json",
            ],
        )
        self.assertTrue(all(a["enabled"] for a in state["accounts"]))
        minimax_windows = {
            w["id"]: w["hidden"]
            for w in state["accounts"][2]["windows"]
        }
        self.assertEqual(
            minimax_windows,
            {"minimax-5h": False, "minimax-weekly": True, "minimax-credits": False},
        )
        self.assertEqual(
            state["config"]["instanceIdMap"],
            {"minimax": "acpRegistry_minimax_code"},
        )
        self.assertEqual(state["config"]["hiddenWindows"], ["minimax-weekly"])

        fresh_service = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            bridge.make_handler(self.client, "t3-secret", config_path=self.config_path),
        )
        fresh_thread = start_server(fresh_service)
        try:
            fresh_url = f"http://127.0.0.1:{fresh_service.server_address[1]}"
            status, restarted = http_json(f"{fresh_url}/quota", token="t3-secret")
            self.assertEqual(status, 200)
            self.assertEqual(
                [a["id"] for a in restarted["accounts"]],
                [a["id"] for a in accounts],
            )
            self.assertEqual(
                [a["providerInstanceId"] for a in restarted["accounts"]],
                [a["providerInstanceId"] for a in accounts],
            )
            self.assertEqual(
                [w["id"] for w in restarted["accounts"][2]["windows"]],
                ["minimax-5h", "minimax-credits"],
            )
        finally:
            stop_server(fresh_service, fresh_thread)

    def test_disabled_accounts_are_not_fetched(self):
        payload = {
            "accounts": [
                {"id": "ag.json", "enabled": False},
                {"id": "ag-p1.json", "enabled": False},
                {"id": "MiniMax-M-Plan-CN.json", "enabled": True},
            ],
            "instanceIdMap": {},
            "hiddenWindows": [],
        }
        status, _ = http_put_json(
            f"{self.service_url}/api/config", payload, token="t3-secret"
        )
        self.assertEqual(status, 200)
        hub_before = len(self.hub.requests)
        status, quota = http_json(f"{self.service_url}/quota", token="t3-secret")
        self.assertEqual(status, 200)
        self.assertEqual([a["id"] for a in quota["accounts"]], ["MiniMax-M-Plan-CN.json"])
        new_requests = self.hub.requests[hub_before:]
        self.assertEqual(
            [r["path"] for r in new_requests if r["path"] == "/v8/management/requests/api-call"],
            [],
        )
        self.assertEqual(
            [r["body"] for r in new_requests if r["path"] == "/v8/management/plugins/cpa-minimax-oauth/quota"],
            [{"auth_index": "idx-mini"}],
        )

    def test_hiding_all_windows_drops_account_from_quota(self):
        payload = {
            "accounts": [
                {"id": "MiniMax-M-Plan-CN.json", "enabled": True},
                {"id": "ag-p1.json", "enabled": False},
            ],
            "instanceIdMap": {},
            "hiddenWindows": ["minimax-5h", "minimax-weekly", "minimax-credits"],
        }
        status, _ = http_put_json(
            f"{self.service_url}/api/config", payload, token="t3-secret"
        )
        self.assertEqual(status, 200)
        status, quota = http_json(f"{self.service_url}/quota", token="t3-secret")
        self.assertEqual(status, 200)
        self.assertEqual(quota, {"version": 1, "accounts": []})

    def test_saved_config_replaces_env_initial_mapping(self):
        payload = {
            "accounts": [{"id": "MiniMax-M-Plan-CN.json", "enabled": True}],
            "instanceIdMap": {},
            "hiddenWindows": [],
        }
        status, _ = http_put_json(
            f"{self.service_url}/api/config", payload, token="t3-secret"
        )
        self.assertEqual(status, 200)
        with mock.patch.dict(
            os.environ, {"QUOTA_INSTANCE_ID_MAP": "minimax=env-should-not-win"}
        ):
            status, quota = http_json(f"{self.service_url}/quota", token="t3-secret")
        self.assertEqual(status, 200)
        self.assertEqual(
            [a["providerInstanceId"] for a in quota["accounts"]], ["minimax"]
        )

    def test_config_validation_and_auth(self):
        url = f"{self.service_url}/api/config"
        valid = {"accounts": [], "instanceIdMap": {}, "hiddenWindows": []}
        status, _ = http_put_json(url, valid)
        self.assertEqual(status, 401)
        status, _ = http_put_json(url, valid, token="wrong")
        self.assertEqual(status, 401)
        status, payload = http_put_json(url, [1, 2], token="t3-secret")
        self.assertEqual(status, 400)
        self.assertEqual(payload, {"error": "config must be a JSON object"})
        status, payload = http_put_raw(url, b"{not json", token="t3-secret")
        self.assertEqual(status, 400)
        self.assertEqual(payload, {"error": "invalid JSON"})
        self.assertFalse(os.path.exists(self.config_path))

    def test_quota_query_string_is_accepted(self):
        status, payload = http_json(f"{self.service_url}/quota?fresh=1", token="t3-secret")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["accounts"]), 2)

    def test_hub_auth_failure_is_reported_as_502(self):
        bad_client = bridge.CliproxyApi(
            self.hub.url,
            "wrong-key",
            timeout=3,
        )
        service = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            bridge.make_handler(bad_client, config_path=self.config_path),
        )
        thread = start_server(service)
        try:
            status, payload = http_json(f"http://127.0.0.1:{service.server_address[1]}/quota")
            self.assertEqual(status, 502)
            self.assertIn("HTTP 401", payload["error"])
        finally:
            stop_server(service, thread)


class MappingTestCase(unittest.TestCase):
    def test_window_fallbacks(self):
        windows = bridge.antigravity_windows(
            {
                "buckets": [
                    {"bucketId": "gemini-sample-daily", "remainingFraction": 0.4},
                ]
            },
            datetime.now(timezone.utc),
        )
        self.assertEqual(windows[0]["model"], "gemini-sample")
        self.assertEqual(windows[0]["interval"], "1d")
        (window,) = bridge.copilot_windows(
            {
                "quota_snapshots": {
                    "extra_requests": {"remaining": 15, "entitlement": 10},
                }
            }
        )
        self.assertEqual(window["model"], "Extra Requests")
        self.assertEqual(window["remainingRatio"], 1)
        self.assertEqual(window["interval"], "other")
        self.assertNotIn("resetsAt", window)

    def test_normalize_base_url(self):
        self.assertEqual(
            bridge.normalize_base_url("https://hub.example.ts.net:8318/management.html"),
            "https://hub.example.ts.net:8318",
        )
        self.assertEqual(
            bridge.normalize_base_url("https://hub.example/base/management.html"),
            "https://hub.example/base",
        )
        self.assertEqual(
            bridge.normalize_base_url("https://hub.example/"),
            "https://hub.example",
        )
        with self.assertRaises(bridge.BridgeError):
            bridge.normalize_base_url("ftp://hub.example")

    def test_instance_id_overrides_parsing(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(bridge.instance_id_overrides(), {})
        with mock.patch.dict(
            os.environ,
            {
                "QUOTA_INSTANCE_ID_MAP": " MiniMax = acpRegistry_minimax_code , , bad , antigravity=acp_x "
            },
        ):
            self.assertEqual(
                bridge.instance_id_overrides(),
                {"minimax": "acpRegistry_minimax_code", "antigravity": "acp_x"},
            )

    def test_normalize_config_filters_invalid_entries(self):
        config = bridge.normalize_config(
            {
                "version": 1,
                "instanceIdMap": {
                    " MiniMax ": " acp_1 ",
                    "antigravity": "antigravity",
                    "x": 3,
                    "": "y",
                },
                "accounts": [
                    {"id": "a.json", "enabled": True},
                    {"id": "a.json", "enabled": False},
                    {"id": "b.json", "enabled": "yes"},
                    {"id": "  ", "enabled": True},
                    "bad",
                ],
                "hiddenWindows": [
                    " minimax-weekly ",
                    "minimax-weekly",
                    5,
                    "",
                ],
            }
        )
        self.assertEqual(config["instanceIdMap"], {"minimax": "acp_1"})
        self.assertEqual(
            config["accounts"],
            [
                {"id": "a.json", "enabled": True},
                {"id": "b.json", "enabled": False},
            ],
        )
        self.assertEqual(config["hiddenWindows"], ["minimax-weekly"])
        self.assertEqual(bridge.normalize_config(None)["accounts"], [])

    def test_account_priority_parsing(self):
        self.assertEqual(bridge.account_priority({}), 0)
        self.assertEqual(bridge.account_priority({"priority": None}), 0)
        self.assertEqual(bridge.account_priority({"priority": 3}), 3)
        self.assertEqual(bridge.account_priority({"priority": -2}), -2)
        self.assertEqual(bridge.account_priority({"priority": " 7 "}), 7)
        self.assertEqual(bridge.account_priority({"priority": True}), 0)
        self.assertEqual(bridge.account_priority({"priority": "high"}), 0)

    def test_antigravity_windows_skip_third_party_group(self):
        requested_at = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        summary = {
            "groups": [
                {
                    "displayName": "Claude and GPT models",
                    "buckets": [
                        {"bucketId": "3p-5h", "window": "5h", "remainingFraction": 1.0},
                        {"bucketId": "3p-weekly", "window": "weekly", "remainingFraction": 0.5},
                    ],
                }
            ]
        }
        self.assertEqual(bridge.antigravity_windows(summary, requested_at), [])

    def test_antigravity_snake_case_top_level_buckets_and_reset_rules(self):
        requested_at = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        summary = {
            "buckets": [
                {
                    "bucket_id": "gemini-5h",
                    "window": "5h",
                    "remaining_fraction": 1.0,
                    "reset_time": "2026-12-21T17:00:00Z",
                },
                {
                    "bucket_id": "gemini-weekly",
                    "window": "weekly",
                    "remaining_fraction": 1.0,
                    "description": "",
                    "reset_time": "2026-12-28T12:00:00Z",
                },
                {
                    "bucket_id": "custom",
                    "remaining_fraction": 1.0,
                    "display_name": "Other quota",
                },
            ]
        }
        windows = {w["id"]: w for w in bridge.antigravity_windows(summary, requested_at)}
        self.assertNotIn("resetsAt", windows["gemini-5h"])
        self.assertEqual(windows["gemini-weekly"]["resetsAt"], "2026-12-28T12:00:00.000Z")
        self.assertEqual(windows["custom"]["kind"], "other")
        self.assertEqual(windows["custom"]["label"], "custom · Other quota")

    def test_antigravity_windows_prioritize_gemini_and_5h_before_weekly(self):
        requested_at = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        summary = {
            "groups": [
                {
                    "displayName": "Claude and GPT models",
                    "buckets": [
                        {"bucketId": "3p-weekly", "window": "weekly", "remainingFraction": 0.9},
                        {"bucketId": "3p-5h", "window": "5h", "remainingFraction": 1.0},
                    ],
                },
                {
                    "displayName": "Gemini Argon",
                    "buckets": [
                        {
                            "bucketId": "gemini-argon-weekly",
                            "window": "weekly",
                            "remainingFraction": 0.7,
                        },
                        {
                            "bucketId": "gemini-argon-5h",
                            "window": "5h",
                            "remainingFraction": 0.8,
                        },
                    ],
                },
                {
                    "displayName": "Other Models",
                    "buckets": [
                        {"bucketId": "custom", "remainingFraction": 0.6},
                    ],
                },
                {
                    "displayName": "Gemini Models",
                    "buckets": [
                        {"bucketId": "gemini-weekly", "window": "weekly", "remainingFraction": 0.5},
                        {"bucketId": "gemini-5h", "window": "5h", "remainingFraction": 0.4},
                    ],
                },
            ]
        }
        windows = bridge.antigravity_windows(summary, requested_at)
        self.assertEqual(
            [w["id"] for w in windows],
            [
                "gemini-5h",
                "gemini-weekly",
                "gemini-argon-5h",
                "gemini-argon-weekly",
                "custom",
            ],
        )

    def test_plugin_quota_windows_generic_provider_and_collisions(self):
        requested_at = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        quota = {
            "groups": [
                {
                    "displayName": "Plan",
                    "buckets": [
                        {
                            "window": "5h",
                            "remainingFraction": 0.5,
                            "resetTime": "2026-12-21T15:00:00Z",
                        },
                        {
                            "window": "weekly",
                            "remainingFraction": 1.0,
                            "resetTime": "2026-12-28T12:00:00Z",
                            "description": "剩余 100%",
                        },
                    ],
                },
                {
                    "displayName": "Extra",
                    "buckets": [
                        {"window": "5h", "remainingFraction": 0.9},
                        {"window": "custom", "remainingFraction": 0.25, "disabled": False},
                    ],
                },
            ]
        }
        windows = {w["id"]: w for w in bridge.hub_quota_windows(quota, "kiro", requested_at)}
        self.assertEqual(windows["kiro-5h"]["label"], "Kiro · 5-hour")
        self.assertEqual(windows["kiro-5h"]["usedPercent"], 50.0)
        self.assertIn("resetsAt", windows["kiro-5h"])
        self.assertEqual(windows["kiro-5h-2"]["usedPercent"], 10.0)
        self.assertEqual(windows["kiro-weekly"]["resetsAt"], "2026-12-28T12:00:00.000Z")
        self.assertEqual(windows["kiro-custom"]["kind"], "other")
        self.assertEqual(windows["kiro-custom"]["label"], "Kiro · custom")

    def test_quota_cache_throttles_upstream_requests_for_ttl(self):
        class _StubClient:
            def __init__(self):
                self.auth_calls = 0
                self.api_calls = 0

            def auth_files(self):
                self.auth_calls += 1
                return [
                    {
                        "id": "ag.json",
                        "name": "ag.json",
                        "provider": "antigravity",
                        "auth_index": "idx-ag",
                        "project_id": "proj-1",
                        "email": "user@example.com",
                        "status": "active",
                    }
                ]

            def api_call(self, account, url, body):
                self.api_calls += 1
                return {
                    "groups": [
                        {
                            "displayName": "Gemini",
                            "buckets": [
                                {
                                    "bucketId": "gemini-weekly",
                                    "window": "weekly",
                                    "remainingFraction": 0.8,
                                }
                            ],
                        }
                    ]
                }

        now = [1000.0]
        cache = bridge.QuotaCache(ttl_seconds=300.0, clock=lambda: now[0])
        client = _StubClient()
        with tempfile.TemporaryDirectory() as tmp:
            store = bridge.ConfigStore(os.path.join(tmp, "config.json"))
            first = bridge.collect_accounts(client, store, cache)
            self.assertEqual(len(first["accounts"]), 1)
            self.assertEqual(client.auth_calls, 1)
            self.assertEqual(client.api_calls, 1)

            # Within 5 minutes: no additional upstream calls
            now[0] += 120.0
            second = bridge.collect_accounts(client, store, cache)
            self.assertEqual(second, first)
            self.assertEqual(client.auth_calls, 1)
            self.assertEqual(client.api_calls, 1)

            # After 5 minutes: refreshes upstream once
            now[0] += 200.0
            bridge.collect_accounts(client, store, cache)
            self.assertEqual(client.auth_calls, 2)
            self.assertEqual(client.api_calls, 2)


if __name__ == "__main__":
    unittest.main()
