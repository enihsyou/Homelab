#!/usr/bin/env python3
"""Serve CLIProxyAPI quotas that T3 Code's built-in hub reader skips.

T3 Code reads Codex, Claude and Grok accounts from CLIProxyAPI hubs natively. This bridge
covers the remaining providers:
  * Antigravity: /v0/management/api-call -> retrieveUserQuotaSummary
  * plugin-backed quotas such as MiniMax: /v0/management/quota/fetch
  * Copilot: /v0/management/auth-files/download -> api.github.com/copilot_internal/user

GET /quota returns T3 Code's HTTP quota source payload ({version: 1, accounts: [...]}).
GET / serves a browser dashboard, and GET /healthz reports liveness.
Standard library only. Provide the hub management key through CPA_MANAGEMENT_KEY.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import platform
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

DEFAULT_CPA_URL = "https://cli-proxy-api.home.kokomi.site"
DEFAULT_COPILOT_API_URL = "https://api.github.com/copilot_internal/user"
QUOTA_HOSTS = (
    "https://daily-cloudcode-pa.googleapis.com",
    "https://cloudcode-pa.googleapis.com",
)
QUOTA_PATH = "/v1internal:retrieveUserQuotaSummary"
COPILOT_USER_AGENT = "copilot/1.0.117 (win32 v24.22.3) term/unknown"
COPILOT_EDITOR_VERSION = "copilot-cli/1.0.117"

# T3 Code's own CLIProxyAPI reader already turns these into native provider pools.
NATIVE_HUB_PROVIDERS = frozenset({"codex", "claude", "xai"})
PROVIDER_LABELS = {
    "antigravity": "Antigravity",
    "minimax": "MiniMax",
    "copilot": "Copilot",
}
PROVIDER_ORDER = {"antigravity": 0, "minimax": 1, "copilot": 2}
WINDOWS = {
    "5h": ("session", "5-hour", 300),
    "weekly": ("weekly", "Weekly", 10080),
    "monthly": ("monthly", "Monthly", 43200),
}
OTHER_WINDOW_NAMES = {
    "余额": ("credits", "Credits"),
    "balance": ("credits", "Credits"),
    "credits": ("credits", "Credits"),
}
COPILOT_SNAPSHOT_LABELS = {
    "premium_interactions": "Premium requests",
    "chat": "Chat",
    "completions": "Completions",
}
COPILOT_SNAPSHOT_ORDER = {"premium_interactions": 0, "chat": 1, "completions": 2}
KIND_ORDER = {"session": 0, "weekly": 1, "monthly": 2, "other": 3}


class BridgeError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url, code, f"redirect to {newurl} refused", headers, fp
        )


_OPENER = urllib.request.build_opener(_NoRedirect)


def log(message: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {message}", file=sys.stderr, flush=True)


def antigravity_user_agent() -> str:
    os_type = {"win32": "win32", "cygwin": "win32", "darwin": "darwin"}.get(
        sys.platform, "linux"
    )
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        arch = "x64"
    elif machine in ("aarch64", "arm64"):
        arch = "arm64"
    else:
        arch = machine or "x64"
    return f"antigravity/hub/2.24.0 (aidev_client; os_type={os_type}; arch={arch}; cl=963137146)"


def normalize_base_url(value: str) -> str:
    parsed = urllib.parse.urlsplit(value.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise BridgeError("CPA_URL must be an http(s) URL")
    path = re.sub(r"(?:/management\.html)?/*$", "/", parsed.path or "/", flags=re.IGNORECASE)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", "")).rstrip("/")


def read_json(
    url: str,
    *,
    headers: dict[str, str],
    data: Any = None,
    timeout: float,
) -> Any:
    body = None if data is None else json.dumps(data, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, headers=headers, method="POST" if data is not None else "GET"
    )
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        detail = error.read(300).decode("utf-8", "replace").strip()
        suffix = f": {detail}" if detail else ""
        raise BridgeError(f"{url} returned HTTP {error.code}{suffix}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise BridgeError(f"{url} request failed: {reason}") from error
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BridgeError(f"{url} returned invalid JSON") from error


class CliproxyApi:
    def __init__(
        self,
        base_url: str,
        management_key: str,
        timeout: float = 4.0,
        copilot_api_url: str = DEFAULT_COPILOT_API_URL,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self.management_key = management_key
        self.timeout = timeout
        self.copilot_api_url = copilot_api_url

    def _management(self, path: str, body: Any = None) -> Any:
        url = f"{self.base_url}/v0/management/{path}"
        headers = {"Authorization": f"Bearer {self.management_key}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        return read_json(url, headers=headers, data=body, timeout=self.timeout)

    def auth_files(self) -> list[Any]:
        payload = self._management("auth-files")
        files = payload.get("files") if isinstance(payload, dict) else None
        if not isinstance(files, list):
            raise BridgeError("hub auth-files response has no files list")
        return files

    def download_auth_file(self, name: str) -> dict[str, Any]:
        query = urllib.parse.urlencode({"name": name})
        payload = self._management(f"auth-files/download?{query}")
        if not isinstance(payload, dict):
            raise BridgeError(f"hub auth file download for {name} is not an object")
        return payload

    def quota_providers(self) -> set[str]:
        payload = self._management("quota/providers")
        entries = payload.get("providers") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            return set()
        providers: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            for name in (entry.get("provider"), *(entry.get("supported_providers") or [])):
                if isinstance(name, str) and name.strip():
                    providers.add(name.strip().lower())
        return providers

    def quota_fetch(self, auth_index: str) -> Any:
        return self._management("quota/fetch", {"auth_index": auth_index})

    def api_call(self, account: dict[str, Any], url: str, body: Any) -> Any:
        payload = {
            "auth_index": account["auth_index"],
            "method": "POST",
            "url": url,
            "header": {
                "Authorization": "Bearer $TOKEN$",
                "Content-Type": "application/json",
                "User-Agent": antigravity_user_agent(),
            },
            "data": json.dumps(body, separators=(",", ":")),
        }
        result = self._management("api-call", payload)
        if not isinstance(result, dict):
            raise BridgeError("hub api-call response is not an object")
        status = result.get("status_code")
        if not isinstance(status, int) or not 200 <= status < 300:
            raise BridgeError(f"upstream quota request returned HTTP {status}")
        raw_body = result.get("body")
        if not isinstance(raw_body, str):
            raise BridgeError("hub api-call response has no body")
        try:
            return json.loads(raw_body)
        except json.JSONDecodeError as error:
            raise BridgeError("upstream quota response is not valid JSON") from error

    def copilot_user(self, github_token: str) -> Any:
        headers = {
            "Authorization": f"Bearer {github_token}",
            "Accept": "application/json",
            "User-Agent": COPILOT_USER_AGENT,
            "Editor-Version": COPILOT_EDITOR_VERSION,
        }
        return read_json(self.copilot_api_url, headers=headers, timeout=self.timeout)


def first_present(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None:
            return value
    return None


def parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc)
    if parsed.year <= 1970:
        return None
    return parsed


def parse_reset_date(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value.strip()) < 10:
        return None
    try:
        return datetime.strptime(value.strip()[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def format_iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def used_percent(fraction: Any) -> float | None:
    if isinstance(fraction, bool) or not isinstance(fraction, (int, float)):
        return None
    clamped = max(0.0, min(1.0, float(fraction)))
    return round(max(0.0, min(100.0, (1.0 - clamped) * 100.0)), 4)


def untouched_reset(
    reset: datetime | None,
    fraction: float,
    bucket: dict[str, Any],
    requested_at: datetime,
    duration_mins: int | None,
) -> datetime | None:
    if (
        reset is not None
        and fraction == 1.0
        and bucket.get("description") is None
        and duration_mins is not None
        and abs((reset - requested_at).total_seconds() - duration_mins * 60) <= 60
    ):
        return None
    return reset


def iter_summary_groups(summary: Any) -> list[tuple[str, list[Any]]]:
    if not isinstance(summary, dict):
        return []
    groups = summary.get("groups")
    grouped = isinstance(groups, list) and any(
        isinstance(group, dict)
        and isinstance(group.get("buckets"), list)
        and group["buckets"]
        for group in groups
    )
    if not grouped:
        buckets = summary.get("buckets")
        groups = [{"buckets": buckets if isinstance(buckets, list) else []}]
    result: list[tuple[str, list[Any]]] = []
    for group in groups if isinstance(groups, list) else []:
        if not isinstance(group, dict):
            continue
        name = str(first_present(group, "displayName", "display_name") or "").strip()
        buckets = group.get("buckets")
        if isinstance(buckets, list):
            result.append((name, buckets))
    return result


def antigravity_window_sort_key(window: dict[str, Any]) -> tuple[int, str, int, str]:
    bucket_id = str(window.get("id") or "").lower()
    prefix, sep, _ = bucket_id.rpartition("-")
    group_key = prefix if sep else bucket_id
    label = str(window.get("label") or "").lower()
    if bucket_id.startswith("gemini-") or label.startswith("gemini"):
        rank = 0
        key = group_key if bucket_id.startswith("gemini-") else "gemini"
    elif bucket_id.startswith("3p-") or "claude" in label or "gpt" in label:
        rank = 1
        key = group_key if bucket_id.startswith("3p-") else "3p"
    else:
        rank = 2
        key = group_key
    return (rank, key, KIND_ORDER.get(window["kind"], 9), bucket_id)


def antigravity_windows(summary: Any, requested_at: datetime) -> list[dict[str, Any]]:
    windows: dict[str, dict[str, Any]] = {}
    for group_name, buckets in iter_summary_groups(summary):
        for bucket in buckets:
            if not isinstance(bucket, dict) or bucket.get("disabled") is True:
                continue
            bucket_id = str(first_present(bucket, "bucketId", "bucket_id") or "").strip()
            if not bucket_id:
                continue
            if bucket_id.startswith("3p-"):  # Claude & GPT (shared) 组不展示
                continue
            fraction = first_present(bucket, "remainingFraction", "remaining_fraction")
            if isinstance(fraction, bool) or not isinstance(fraction, (int, float)):
                continue
            fraction = max(0.0, min(1.0, float(fraction)))
            window_name = str(bucket.get("window") or "").strip()
            kind, window_label, duration_mins = WINDOWS.get(
                window_name.lower(), ("other", "", None)
            )

            if bucket_id.startswith("gemini-argon-"):
                family = group_name or "Gemini Argon"
            elif bucket_id.startswith("gemini-carbon-"):
                family = group_name or "Gemini Carbon"
            elif bucket_id.startswith("gemini-"):
                family = "Gemini"
            elif bucket_id.startswith("3p-"):
                family = "Claude & GPT (shared)"
            else:
                family = group_name or bucket_id

            bucket_label = str(first_present(bucket, "displayName", "display_name") or "").strip()
            label = f"{family} · {window_label or bucket_label or 'Quota'}"

            reset = parse_iso(first_present(bucket, "resetTime", "reset_time"))
            reset = untouched_reset(reset, fraction, bucket, requested_at, duration_mins)

            window: dict[str, Any] = {
                "id": bucket_id,
                "kind": kind,
                "label": label,
                "usedPercent": used_percent(fraction),
            }
            if reset is not None:
                window["resetsAt"] = format_iso(reset)
            windows[bucket_id] = window

    return sorted(windows.values(), key=antigravity_window_sort_key)


def window_slug(text: str, fallback_index: int) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or f"window-{fallback_index}"


def hub_quota_windows(
    quota: Any, provider: str, requested_at: datetime
) -> list[dict[str, Any]]:
    provider = provider.lower()
    provider_label = PROVIDER_LABELS.get(provider, provider.replace("_", " ").title() or "Quota")
    windows: dict[str, dict[str, Any]] = {}
    index = 0
    for group_name, buckets in iter_summary_groups(quota):
        for bucket in buckets:
            index += 1
            if not isinstance(bucket, dict) or bucket.get("disabled") is True:
                continue
            fraction_value = first_present(bucket, "remainingFraction", "remaining_fraction")
            if isinstance(fraction_value, bool) or not isinstance(
                fraction_value, (int, float)
            ):
                continue
            fraction = max(0.0, min(1.0, float(fraction_value)))
            window_name = str(first_present(bucket, "window", "windowName") or "").strip()
            kind, window_label, duration_mins = WINDOWS.get(
                window_name.lower(), ("other", "", None)
            )
            if not window_label:
                mapped = OTHER_WINDOW_NAMES.get(window_name.lower())
                if mapped:
                    key, window_label = mapped
                else:
                    key = window_slug(window_name or group_name, index)
                    window_label = window_name or group_name or "Quota"
            else:
                key = window_slug(window_name, index)

            base_id = f"{provider}-{key}"
            window_id = base_id
            suffix = 2
            while window_id in windows:
                window_id = f"{base_id}-{suffix}"
                suffix += 1

            label = f"{provider_label} · {window_label}"
            reset = parse_iso(first_present(bucket, "resetTime", "reset_time"))
            reset = untouched_reset(reset, fraction, bucket, requested_at, duration_mins)

            window: dict[str, Any] = {
                "id": window_id,
                "kind": kind,
                "label": label,
                "usedPercent": used_percent(fraction),
            }
            if reset is not None:
                window["resetsAt"] = format_iso(reset)
            windows[window_id] = window

    return sorted(windows.values(), key=lambda item: (KIND_ORDER.get(item["kind"], 9), item["id"]))


def copilot_windows(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    snapshots = payload.get("quota_snapshots")
    if not isinstance(snapshots, dict):
        return []
    reset = parse_reset_date(payload.get("quota_reset_date"))
    if reset is None:
        raw_reset_at = payload.get("quota_reset_at")
        if isinstance(raw_reset_at, (int, float)) and not isinstance(raw_reset_at, bool):
            if raw_reset_at > 0:
                reset = datetime.fromtimestamp(raw_reset_at, tz=timezone.utc)

    entries = sorted(
        snapshots.items(),
        key=lambda item: (COPILOT_SNAPSHOT_ORDER.get(item[0], 9), item[0]),
    )
    windows: list[dict[str, Any]] = []
    for name, snapshot in entries:
        if not isinstance(snapshot, dict) or snapshot.get("unlimited") is True:
            continue
        if snapshot.get("has_quota") is False:
            continue
        percent_remaining = snapshot.get("percent_remaining")
        if isinstance(percent_remaining, bool) or not isinstance(
            percent_remaining, (int, float)
        ):
            continue
        remaining = max(0.0, min(100.0, float(percent_remaining)))
        label_name = COPILOT_SNAPSHOT_LABELS.get(
            name, name.replace("_", " ").strip().capitalize() or "Quota"
        )
        window: dict[str, Any] = {
            "id": f"copilot-{window_slug(name, len(windows) + 1)}",
            "kind": "monthly" if reset is not None else "other",
            "label": f"Copilot · {label_name}",
            "usedPercent": round(100.0 - remaining, 4),
        }
        if reset is not None:
            window["resetsAt"] = format_iso(reset)
        windows.append(window)
    return windows


def account_priority(account: dict[str, Any]) -> int:
    value = account.get("priority")
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return 0
    return 0


def instance_id_overrides() -> dict[str, str]:
    overrides: dict[str, str] = {}
    for item in os.environ.get("QUOTA_INSTANCE_ID_MAP", "").split(","):
        provider, sep, instance_id = item.partition("=")
        provider = provider.strip().lower()
        instance_id = instance_id.strip()
        if sep and provider and instance_id:
            overrides[provider] = instance_id
    return overrides


def account_label(account: dict[str, Any], *candidates: Any) -> str:
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    identifier = str(account.get("id") or account.get("name") or "").strip()
    if not identifier:
        raise BridgeError("auth file has no id")
    return re.sub(r"\.json$", "", identifier, flags=re.IGNORECASE)


def read_antigravity_account(
    client: CliproxyApi, account: dict[str, Any]
) -> dict[str, Any]:
    account_id = str(account.get("id") or account.get("name") or "").strip()
    if not account_id:
        raise BridgeError("auth file has no id")
    auth_index = str(account.get("auth_index") or "").strip()
    if not auth_index:
        raise BridgeError(f"{account_id}: auth file has no auth_index")
    project = str(account.get("project_id") or "").strip()
    if not project:
        raise BridgeError(f"{account_id}: auth file has no project_id")

    requested_at = datetime.now(timezone.utc)
    failures: list[str] = []
    for host in QUOTA_HOSTS:
        try:
            summary = client.api_call(account, host + QUOTA_PATH, {"project": project})
        except BridgeError as error:
            failures.append(str(error))
            continue
        windows = antigravity_windows(summary, requested_at)
        if windows:
            return {
                "id": account_id,
                "label": account_label(account, account.get("email")),
                "providerInstanceId": "antigravity",
                "windows": windows,
            }
        failures.append(f"{host}: no quota buckets in response")
    raise BridgeError("; ".join(failures) or f"{account_id}: no quota reported")


def read_plugin_quota_account(
    client: CliproxyApi, account: dict[str, Any]
) -> dict[str, Any]:
    account_id = str(account.get("id") or account.get("name") or "").strip()
    if not account_id:
        raise BridgeError("auth file has no id")
    auth_index = str(account.get("auth_index") or "").strip()
    if not auth_index:
        raise BridgeError(f"{account_id}: auth file has no auth_index")
    provider = str(account.get("provider") or "").strip().lower()
    requested_at = datetime.now(timezone.utc)
    quota = client.quota_fetch(auth_index)
    windows = hub_quota_windows(quota, provider, requested_at)
    if not windows:
        raise BridgeError(f"{account_id}: hub quota fetch returned no windows")
    return {
        "id": account_id,
        "label": account_label(account, account.get("email"), account.get("label")),
        "providerInstanceId": provider,
        "windows": windows,
    }


def read_copilot_account(client: CliproxyApi, account: dict[str, Any]) -> dict[str, Any]:
    account_id = str(account.get("id") or account.get("name") or "").strip()
    if not account_id:
        raise BridgeError("auth file has no id")
    file_name = str(account.get("name") or account_id).strip()
    auth = client.download_auth_file(file_name)
    metadata = auth.get("metadata") if isinstance(auth.get("metadata"), dict) else {}
    token = auth.get("refresh_token") or metadata.get("refresh_token")
    if not isinstance(token, str) or not token.strip():
        raise BridgeError(f"{account_id}: auth file has no refresh_token")

    payload = client.copilot_user(token.strip())
    windows = copilot_windows(payload)
    if not windows:
        raise BridgeError(f"{account_id}: GitHub reported no finite Copilot quota")
    login = payload.get("login") if isinstance(payload, dict) else None
    return {
        "id": account_id,
        "label": account_label(account, auth.get("username"), login),
        "providerInstanceId": "copilot",
        "windows": windows,
    }


Adapter = Callable[[CliproxyApi, dict[str, Any]], dict[str, Any]]


def adapter_for(
    account: dict[str, Any], plugin_providers: set[str]
) -> Adapter | None:
    provider = str(account.get("provider") or "").strip().lower()
    if not provider or provider in NATIVE_HUB_PROVIDERS:
        return None
    if provider == "antigravity":
        return read_antigravity_account
    if provider == "copilot":
        return read_copilot_account
    if (
        account.get("supports_quota") is True
        or provider in plugin_providers
        or str(account.get("quota_provider") or "").strip().lower() in plugin_providers
    ):
        return read_plugin_quota_account
    return None


def collect_accounts(client: CliproxyApi) -> dict[str, Any]:
    files = client.auth_files()
    plugin_providers: set[str] = set()
    try:
        plugin_providers = client.quota_providers()
    except BridgeError as error:
        log(f"quota providers unavailable: {error}")

    accounts = [
        account
        for account in files
        if isinstance(account, dict) and account.get("disabled") is not True
    ]
    jobs: list[tuple[dict[str, Any], Adapter]] = []
    for account in accounts:
        adapter = adapter_for(account, plugin_providers)
        if adapter is None:
            continue
        jobs.append((account, adapter))

    if not jobs:
        log("hub listed no bridgeable accounts")
        return {"version": 1, "accounts": []}

    by_provider: dict[str, list[tuple[dict[str, Any], Adapter]]] = {}
    for account, adapter in jobs:
        provider = str(account.get("provider") or "").strip().lower()
        by_provider.setdefault(provider, []).append((account, adapter))
    jobs = [
        min(
            candidates,
            key=lambda item: (
                -account_priority(item[0]),
                str(item[0].get("name") or item[0].get("id") or "").casefold(),
                str(item[0].get("id") or ""),
            ),
        )
        for candidates in by_provider.values()
    ]

    entries: list[tuple[int, dict[str, Any]]] = []
    with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as pool:
        futures = [
            (account, pool.submit(adapter, client, account)) for account, adapter in jobs
        ]
        for account, future in futures:
            try:
                entries.append((account_priority(account), future.result()))
            except BridgeError as error:
                name = account.get("name") or account.get("id") or "account"
                log(f"skipping {name}: {error}")
    entries.sort(
        key=lambda item: (
            -item[0],
            PROVIDER_ORDER.get(str(item[1].get("providerInstanceId")), 9),
            str(item[1].get("label") or "").casefold(),
            str(item[1].get("id") or ""),
        )
    )
    results = [result for _, result in entries]
    overrides = instance_id_overrides()
    for result in results:
        override = overrides.get(str(result.get("providerInstanceId") or ""))
        if override:
            result["providerInstanceId"] = override
    return {"version": 1, "accounts": results}


def load_dashboard() -> bytes:
    path = Path(__file__).with_name("dashboard.html")
    try:
        return path.read_bytes()
    except OSError as error:
        raise RuntimeError(f"dashboard template missing: {path}") from error


def make_handler(
    client: CliproxyApi, bearer_token: str = "", dashboard_html: bytes | None = None
):
    dashboard = load_dashboard() if dashboard_html is None else dashboard_html

    class Handler(BaseHTTPRequestHandler):
        server_version = "CpaQuotaBridge/2.0"

        def _send(self, status: int, payload: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8")

        def do_GET(self) -> None:
            path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
            if path == "/healthz":
                self._send_json(200, {"ok": True})
                return
            if path in ("/", "/dashboard"):
                self._send(200, dashboard, "text/html; charset=utf-8")
                return
            if path != "/quota":
                self._send_json(404, {"error": "not found"})
                return
            if bearer_token:
                supplied = self.headers.get("Authorization", "")
                if not hmac.compare_digest(supplied, f"Bearer {bearer_token}"):
                    self._send_json(401, {"error": "unauthorized"})
                    return
            try:
                payload = collect_accounts(client)
            except BridgeError as error:
                log(f"quota read failed: {error}")
                self._send_json(502, {"error": str(error)})
                return
            except Exception as error:  # noqa: BLE001
                log(f"quota read failed unexpectedly: {error!r}")
                self._send_json(500, {"error": "internal error"})
                return
            providers = sorted(
                {
                    str(account.get("providerInstanceId") or "?")
                    for account in payload["accounts"]
                }
            )
            log(
                f"quota ok: {len(payload['accounts'])} account(s)"
                + (f" [{', '.join(providers)}]" if providers else "")
            )
            self._send_json(200, payload)

        def log_message(self, fmt: str, *args: Any) -> None:
            log(f"{self.address_string()} {fmt % args}")

    return Handler


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Serve CLIProxyAPI quotas as a T3 Code HTTP quota source."
    )
    parser.add_argument(
        "--cpa-url",
        default=os.environ.get("CPA_URL", DEFAULT_CPA_URL),
        help=f"CLIProxyAPI hub URL (default: {DEFAULT_CPA_URL})",
    )
    parser.add_argument(
        "--management-key",
        default=os.environ.get("CPA_MANAGEMENT_KEY", ""),
        help="CLIProxyAPI management key (default: CPA_MANAGEMENT_KEY)",
    )
    parser.add_argument("--host", default=os.environ.get("QUOTA_HOST", "127.0.0.1"))
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("QUOTA_PORT", "8787"))
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("QUOTA_HTTP_TOKEN", ""),
        help="Optional bearer token clients must send (default: QUOTA_HTTP_TOKEN)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(os.environ.get("CPA_TIMEOUT", "4")),
        help="Upstream request timeout in seconds (default: 4)",
    )
    parser.add_argument(
        "--copilot-api-url",
        default=os.environ.get("COPILOT_API_URL", DEFAULT_COPILOT_API_URL),
        help=argparse.SUPPRESS,
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.management_key.strip():
        print("CPA_MANAGEMENT_KEY (or --management-key) is required.", file=sys.stderr)
        return 2
    try:
        client = CliproxyApi(
            args.cpa_url,
            args.management_key.strip(),
            timeout=args.timeout,
            copilot_api_url=args.copilot_api_url,
        )
    except BridgeError as error:
        print(f"Invalid hub URL: {error}", file=sys.stderr)
        return 2

    server = ThreadingHTTPServer((args.host, args.port), make_handler(client, args.token.strip()))
    print(f"Listening on http://{args.host}:{args.port}/quota", flush=True)
    print(f"CLIProxyAPI hub: {client.base_url}", flush=True)
    print(f"Bearer token required: {'yes' if args.token.strip() else 'no'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
