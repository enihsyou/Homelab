#!/usr/bin/env python3
"""Serve CLIProxyAPI quotas that T3 Code's built-in hub reader skips.

  * Antigravity: /v8/management/requests/api-call -> retrieveUserQuotaSummary
  * MiniMax: /v8/management/plugins/<id>/quota

GET /api/all adds Codex and GitHub Copilot, independent of dashboard settings.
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
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

DEFAULT_CPA_URL = "https://cli-proxy-api.home.kokomi.site"
QUOTA_HOSTS = (
    "https://daily-cloudcode-pa.googleapis.com",
    "https://cloudcode-pa.googleapis.com",
)
QUOTA_PATH = "/v1internal:retrieveUserQuotaSummary"
DEFAULT_COPILOT_API_URL = "https://api.github.com/copilot_internal/user"
DEFAULT_CONFIG_PATH = "/data/config.json"
DEFAULT_CACHE_TTL_SECONDS = 300.0
MAX_CONFIG_BODY = 256 * 1024

PROVIDER_LABELS = {
    "antigravity": "Antigravity",
    "minimax": "MiniMax",
}
PROVIDER_ORDER = {"antigravity": 0, "minimax": 1}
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
        error.close()
        raise BridgeError(f"upstream returned HTTP {error.code}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise BridgeError("upstream request failed") from error
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BridgeError("upstream returned invalid JSON") from error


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
        url = f"{self.base_url}/v8/management/{path}"
        headers = {"Authorization": f"Bearer {self.management_key}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        return read_json(url, headers=headers, data=body, timeout=self.timeout)

    def auth_files(self) -> list[Any]:
        payload = self._management("credentials")
        files = payload.get("files") if isinstance(payload, dict) else None
        if not isinstance(files, list):
            raise BridgeError("hub credentials response has no files list")
        return files

    def quota_fetch(self, plugin_id: str, auth_index: str) -> Any:
        plugin = urllib.parse.quote(plugin_id, safe="")
        return self._management(f"plugins/{plugin}/quota", {"auth_index": auth_index})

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
        return self._api_call(payload)

    def codex_usage(self, account: dict[str, Any]) -> Any:
        headers = {
            "Authorization": "Bearer $TOKEN$",
            "Accept": "application/json",
            "User-Agent": "codex_cli_rs/0.76.0",
        }
        claims = account.get("id_token")
        account_id = (
            claims.get("chatgpt_account_id") if isinstance(claims, dict) else None
        )
        account_id = account_id or account.get("account_id")
        if account_id:
            headers["Chatgpt-Account-Id"] = account_id
        return self._api_call(
            {
                "auth_index": account["auth_index"],
                "method": "GET",
                "url": "https://chatgpt.com/backend-api/wham/usage",
                "header": headers,
            }
        )

    def copilot_user(self, filename: str) -> Any:
        query = urllib.parse.urlencode({"name": filename})
        auth = self._management(f"credentials/download?{query}")
        metadata = auth.get("metadata") or {}
        token = auth.get("refresh_token") or metadata.get("refresh_token")
        if not isinstance(token, str) or not token.strip():
            raise BridgeError("missing Copilot refresh token")
        return read_json(
            self.copilot_api_url,
            timeout=self.timeout,
            headers={
                "Authorization": f"token {token.strip()}",
                "Accept": "application/json",
                "User-Agent": "copilot/1.0.117 (win32 v24.22.3) term/unknown",
                "Editor-Version": "copilot-cli/1.0.117",
            },
        )

    def _api_call(self, payload: dict[str, Any]) -> Any:
        result = self._management("requests/api-call", payload)
        if not isinstance(result, dict):
            raise BridgeError("hub api-call response is not an object")
        status = result.get("status_code")
        if not isinstance(status, int):
            raise BridgeError("invalid upstream status")
        if not 200 <= status < 300:
            raise BridgeError(f"upstream quota request returned HTTP {status}")
        raw_body = result.get("body")
        if not isinstance(raw_body, str):
            raise BridgeError("hub api-call response has no body")
        try:
            return json.loads(raw_body)
        except json.JSONDecodeError as error:
            raise BridgeError("upstream quota response is not valid JSON") from error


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


INTERVALS = {18000: "5h", 86400: "1d", 604800: "1w", 2592000: "30d"}
INTERVAL_KINDS = {"5h": "session", "1w": "weekly", "30d": "monthly"}
WINDOW_SUFFIX = re.compile(r"-(5h|weekly|monthly|daily|1w|30d|1d|[0-9]+s)$", re.IGNORECASE)


def interval_name(name: str) -> str:
    name = name.lower()
    if re.fullmatch(r"[0-9]+s?", name):
        seconds = int(name.removesuffix("s"))
        return INTERVALS.get(seconds, f"{seconds}s")
    return {"weekly": "1w", "daily": "1d", "monthly": "30d"}.get(name, name or "other")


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

            suffix = WINDOW_SUFFIX.search(bucket_id)
            interval = window_name or (suffix[1] if suffix else "other")
            window: dict[str, Any] = {
                "id": bucket_id,
                "model": group_name or WINDOW_SUFFIX.sub("", bucket_id),
                "interval": interval_name(interval),
                "remainingRatio": fraction,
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
                "model": group_name or provider_label,
                "interval": interval_name(key),
                "remainingRatio": fraction,
                "kind": kind,
                "label": label,
                "usedPercent": used_percent(fraction),
            }
            if reset is not None:
                window["resetsAt"] = format_iso(reset)
            windows[window_id] = window

    return sorted(windows.values(), key=lambda item: (KIND_ORDER.get(item["kind"], 9), item["id"]))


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


def normalize_config(payload: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "version": 1,
        "instanceIdMap": {},
        "accounts": [],
        "hiddenWindows": [],
    }
    if not isinstance(payload, dict):
        return config
    raw_map = payload.get("instanceIdMap")
    if isinstance(raw_map, dict):
        for key, value in raw_map.items():
            provider = str(key).strip().lower()
            instance_id = value.strip() if isinstance(value, str) else ""
            if provider and instance_id and instance_id != provider:
                config["instanceIdMap"][provider] = instance_id[:200]
    raw_accounts = payload.get("accounts")
    if isinstance(raw_accounts, list):
        seen: set[str] = set()
        for item in raw_accounts:
            if not isinstance(item, dict):
                continue
            account_id = str(item.get("id") or "").strip()
            if not account_id or account_id in seen:
                continue
            seen.add(account_id)
            config["accounts"].append(
                {"id": account_id, "enabled": item.get("enabled") is True}
            )
    raw_hidden = payload.get("hiddenWindows")
    if isinstance(raw_hidden, list):
        seen_windows: set[str] = set()
        for item in raw_hidden:
            if not isinstance(item, str):
                continue
            window_id = item.strip()
            if window_id and window_id not in seen_windows:
                seen_windows.add(window_id)
                config["hiddenWindows"].append(window_id)
    return config


class ConfigStore:
    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        resolved = (
            path
            if path is not None
            else os.environ.get("QUOTA_CONFIG_PATH", DEFAULT_CONFIG_PATH)
        )
        self.path = Path(resolved)
        self._lock = threading.Lock()

    def load(self) -> dict[str, Any] | None:
        with self._lock:
            try:
                raw = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return None
            except OSError as error:
                log(f"config read failed: {error}")
                return None
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            log(f"config ignored: invalid JSON in {self.path}")
            return None
        return normalize_config(payload)

    def save(self, config: dict[str, Any]) -> None:
        body = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_name(self.path.name + ".tmp")
            temp.write_text(body, encoding="utf-8")
            os.replace(temp, self.path)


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
    if not account.get("quota_plugin_id"):
        raise BridgeError("missing quota plugin id")
    quota = client.quota_fetch(account["quota_plugin_id"], auth_index)
    windows = hub_quota_windows(quota, provider, requested_at)
    if not windows:
        raise BridgeError(f"{account_id}: hub quota fetch returned no windows")
    return {
        "id": account_id,
        "label": account_label(account, account.get("email"), account.get("label")),
        "providerInstanceId": provider,
        "windows": windows,
    }


def parse_reset(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return parse_iso(value)
    try:
        return datetime.fromtimestamp(value, timezone.utc) if value > 0 else None
    except (ValueError, OverflowError, OSError):
        return None


def quota_window(
    window_id: str,
    label: str,
    model: str,
    interval: str,
    remaining: float,
    reset: datetime | None,
) -> dict[str, Any]:
    ratio = max(0.0, min(1.0, remaining))
    window = {
        "id": window_id,
        "kind": INTERVAL_KINDS.get(interval, "other"),
        "label": label,
        "model": model,
        "interval": interval,
        "remainingRatio": ratio,
        "usedPercent": used_percent(ratio),
    }
    if reset:
        window["resetsAt"] = format_iso(reset)
    return window


def read_codex_account(client: CliproxyApi, account: dict[str, Any]) -> dict[str, Any]:
    usage = client.codex_usage(account)
    limits = usage.get("rate_limit") or {}
    plan = str(usage.get("plan_type") or "codex")
    windows = []
    for key in ("primary_window", "secondary_window"):
        limit = limits.get(key)
        if not isinstance(limit, dict):
            continue
        used = limit.get("used_percent")
        seconds = limit.get("limit_window_seconds")
        if type(used) not in (int, float) or type(seconds) is not int:
            continue
        interval = INTERVALS.get(seconds, f"{seconds}s")
        windows.append(
            quota_window(
                f"codex-{key.removesuffix('_window')}",
                f"{plan} · {interval}",
                plan,
                interval,
                (100 - used) / 100,
                parse_reset(limit.get("reset_at")),
            )
        )
    if not windows:
        raise BridgeError("no Codex quota windows")
    return {"windows": windows}


COPILOT_LABELS = {
    "premium_interactions": "Premium requests",
    "chat": "Chat",
    "completions": "Completions",
}


def copilot_windows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    reset = parse_reset(payload.get("quota_reset_date")) or parse_reset(
        payload.get("quota_reset_at")
    )
    snapshots = payload.get("quota_snapshots") or {}
    windows = []
    for name in dict.fromkeys([*COPILOT_LABELS, *snapshots]):
        snapshot = snapshots.get(name)
        if not isinstance(snapshot, dict) or snapshot.get("unlimited") is True:
            continue
        if snapshot.get("has_quota") is False:
            continue
        percent = snapshot.get("percent_remaining")
        if type(percent) in (int, float):
            remaining = percent / 100
        else:
            left, total = snapshot.get("remaining"), snapshot.get("entitlement")
            if (
                type(left) not in (int, float)
                or type(total) not in (int, float)
                or total <= 0
            ):
                continue
            remaining = left / total
        model = COPILOT_LABELS.get(name, name.replace("_", " ").title())
        windows.append(
            quota_window(
                f"copilot-{window_slug(name, len(windows) + 1)}",
                f"Copilot · {model}",
                model,
                "30d" if reset else "other",
                remaining,
                reset,
            )
        )
    return windows


def read_copilot_account(
    client: CliproxyApi, account: dict[str, Any]
) -> dict[str, Any]:
    payload = client.copilot_user(account.get("name") or account_identity(account))
    windows = copilot_windows(payload)
    if not windows:
        raise BridgeError("no finite Copilot quota")
    return {
        "windows": windows,
        "login": payload.get("username") or payload.get("login"),
    }


Adapter = Callable[[CliproxyApi, dict[str, Any]], dict[str, Any]]


def adapter_for(account: dict[str, Any]) -> Adapter | None:
    provider = str(account.get("provider") or "").strip().lower()
    if provider == "antigravity":
        return read_antigravity_account
    if provider == "minimax" and account.get("quota_plugin_id"):
        return read_plugin_quota_account
    return None


def account_identity(account: dict[str, Any]) -> str:
    return str(account.get("id") or account.get("name") or "").strip()


def legacy_account_sort_key(account: dict[str, Any]) -> tuple[int, str, str]:
    return (
        -account_priority(account),
        str(account.get("name") or account.get("id") or "").casefold(),
        str(account.get("id") or ""),
    )


def legacy_result_sort_key(
    entry: tuple[dict[str, Any], dict[str, Any]]
) -> tuple[int, int, str, str]:
    account, result = entry
    return (
        -account_priority(account),
        PROVIDER_ORDER.get(str(result.get("providerInstanceId") or ""), 9),
        str(result.get("label") or "").casefold(),
        str(result.get("id") or ""),
    )


def provider_label(provider: str) -> str:
    return PROVIDER_LABELS.get(
        provider, provider.replace("_", " ").title() or "Quota"
    )


def discover_bridgeable(
    files: list[Any], *, all_providers: bool = False
) -> list[tuple[dict[str, Any], Adapter]]:
    extra = {
        "minimax": read_plugin_quota_account,
        "codex": read_codex_account,
        "copilot": read_copilot_account,
    }
    jobs: list[tuple[dict[str, Any], Adapter]] = []
    for account in files:
        if not isinstance(account, dict) or account.get("disabled") is True:
            continue
        if not account_identity(account):
            continue
        adapter = adapter_for(account)
        if all_providers:
            if account.get("status", "active") != "active":
                continue
            provider = str(account.get("provider") or "").strip().lower()
            adapter = adapter or extra.get(provider)
        if adapter is None:
            continue
        jobs.append((account, adapter))
    jobs.sort(key=lambda item: legacy_account_sort_key(item[0]))
    return jobs


def top_priority_per_provider(
    jobs: list[tuple[dict[str, Any], Adapter]]
) -> set[str]:
    chosen: set[str] = set()
    providers: set[str] = set()
    for account, _ in jobs:
        provider = str(account.get("provider") or "").strip().lower()
        if provider in providers:
            continue
        providers.add(provider)
        chosen.add(account_identity(account))
    return chosen


def read_candidates(
    client: CliproxyApi, jobs: list[tuple[dict[str, Any], Adapter]]
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    if not jobs:
        return []
    entries: list[tuple[dict[str, Any], dict[str, Any]]] = []
    with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as pool:
        futures = [
            (account, pool.submit(adapter, client, account)) for account, adapter in jobs
        ]
        for account, future in futures:
            try:
                entries.append((account, future.result()))
            except BridgeError as error:
                entries.append((account, {"error": str(error)}))
            except Exception:  # noqa: BLE001
                # Transport exceptions can include the raw Authorization header.
                entries.append((account, {"error": "quota request failed"}))
    return entries


def successful_entries(entries):
    successful = []
    for account, result in entries:
        if "error" in result:
            log(f"skipping {account_identity(account)}: {result['error']}")
            continue
        successful.append((account, result))
    return successful


def config_overrides(saved: dict[str, Any] | None) -> dict[str, str]:
    if saved is not None:
        return dict(saved["instanceIdMap"])
    return instance_id_overrides()


class QuotaCache:
    """In-memory TTL cache capping upstream quota queries per account."""

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._files: list[Any] | None = None
        self._files_error = ""
        self._files_at = 0.0
        self._entries: dict[tuple[str, Adapter], tuple[dict[str, Any], float]] = {}

    def discover(self, client: CliproxyApi, *, all_providers: bool = False):
        with self._lock:
            if self._files is None or self._clock() - self._files_at >= self.ttl_seconds:
                try:
                    self._files = client.auth_files()
                    self._files_error = ""
                except BridgeError as error:
                    self._files = []
                    self._files_error = str(error)
                self._files_at = self._clock()
            if self._files_error:
                raise BridgeError(self._files_error)
            return discover_bridgeable(self._files, all_providers=all_providers)

    def read(
        self,
        client: CliproxyApi,
        jobs: list[tuple[dict[str, Any], Adapter]],
    ) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        if self.ttl_seconds <= 0:
            return read_candidates(client, jobs)
        with self._lock:
            now = self._clock()
            missing = {}
            for account, adapter in jobs:
                key = (account_identity(account), adapter)
                cached = self._entries.get(key)
                if cached is None or now - cached[1] >= self.ttl_seconds:
                    missing[key] = (account, adapter)
            if missing:
                fresh = read_candidates(client, list(missing.values()))
                fetched_at = self._clock()
                for key, (_, result) in zip(missing, fresh, strict=True):
                    self._entries[key] = (result, fetched_at)
            return [
                (account, self._entries[account_identity(account), adapter][0])
                for account, adapter in jobs
            ]


def collect_all(client: CliproxyApi, cache: QuotaCache) -> dict[str, Any]:
    jobs = cache.discover(client, all_providers=True)
    accounts, errors = [], []
    for account, result in cache.read(client, jobs):
        provider = account["provider"].strip().lower()
        identity = {"id": account_identity(account), "provider": provider}
        if "error" in result:
            errors.append({**identity, "error": result["error"]})
            continue
        login = None
        if provider == "copilot":
            login = (
                account.get("username") or account.get("login") or result.get("login")
            )
        name = account_label(
            account,
            account.get("email"),
            account.get("label"),
            login,
            str(account.get("name") or "").removesuffix(".json"),
        )
        windows = [
            {**window, "kind": INTERVAL_KINDS.get(window["interval"], window["kind"])}
            for window in result["windows"]
        ]
        accounts.append(
            {**identity, "account": name, "label": name, "windows": windows}
        )
    return {
        "version": 1,
        "cacheTtlSeconds": cache.ttl_seconds,
        "accounts": accounts,
        "errors": errors,
    }


def collect_accounts(
    client: CliproxyApi,
    store: ConfigStore | None = None,
    cache: QuotaCache | None = None,
) -> dict[str, Any]:
    store = store or ConfigStore()
    saved = store.load()
    overrides = config_overrides(saved)
    hidden_windows = set(saved["hiddenWindows"]) if saved is not None else set()

    jobs = cache.discover(client) if cache is not None else discover_bridgeable(client.auth_files())
    if not jobs:
        log("hub listed no bridgeable accounts")
        return {"version": 1, "accounts": []}

    order_index: dict[str, int] = {}
    if saved is not None:
        order_index = {
            entry["id"]: index for index, entry in enumerate(saved["accounts"])
        }
        allowed = {entry["id"] for entry in saved["accounts"] if entry["enabled"]}
        jobs = [
            (account, adapter)
            for account, adapter in jobs
            if account_identity(account) in allowed
        ]
    else:
        chosen = top_priority_per_provider(jobs)
        jobs = [
            (account, adapter)
            for account, adapter in jobs
            if account_identity(account) in chosen
        ]

    if not jobs:
        log("no enabled bridgeable accounts")
        return {"version": 1, "accounts": []}

    entries = cache.read(client, jobs) if cache is not None else read_candidates(client, jobs)
    entries = successful_entries(entries)
    entries.sort(
        key=lambda entry: (
            order_index.get(str(entry[1].get("id") or ""), len(order_index)),
            legacy_result_sort_key(entry),
        )
    )

    accounts: list[dict[str, Any]] = []
    for _, result in entries:
        raw_provider = str(result.get("providerInstanceId") or "")
        windows = [
            {
                key: window[key]
                for key in ("id", "kind", "label", "usedPercent", "resetsAt")
                if key in window
            }
            for window in result.get("windows", [])
            if window.get("id") not in hidden_windows
        ]
        if not windows:
            continue
        accounts.append(
            {
                "id": result["id"],
                "label": result["label"],
                "providerInstanceId": overrides.get(raw_provider, raw_provider),
                "windows": windows,
            }
        )
    return {"version": 1, "accounts": accounts}


def build_state(
    client: CliproxyApi,
    store: ConfigStore | None = None,
    cache: QuotaCache | None = None,
) -> dict[str, Any]:
    store = store or ConfigStore()
    saved = store.load()
    overrides = config_overrides(saved)
    hidden_windows = set(saved["hiddenWindows"]) if saved is not None else set()

    jobs = cache.discover(client) if cache is not None else discover_bridgeable(client.auth_files())
    default_ids = top_priority_per_provider(jobs) if saved is None else set()
    entries = cache.read(client, jobs) if cache is not None else read_candidates(client, jobs)

    saved_order: dict[str, int] = {}
    saved_enabled: dict[str, bool] = {}
    if saved is not None:
        for index, entry in enumerate(saved["accounts"]):
            saved_order[entry["id"]] = index
            saved_enabled[entry["id"]] = entry["enabled"]

    entries = successful_entries(entries)
    entries.sort(
        key=lambda entry: (
            saved_order.get(str(entry[1].get("id") or ""), len(saved_order)),
            legacy_result_sort_key(entry),
        )
    )

    accounts: list[dict[str, Any]] = []
    provider_windows: dict[str, dict[str, dict[str, Any]]] = {}
    for _, result in entries:
        raw_provider = str(result.get("providerInstanceId") or "")
        account_id = str(result.get("id") or "")
        windows = result.get("windows", [])
        provider_windows.setdefault(raw_provider, {})
        for window in windows:
            window_id = str(window.get("id") or "")
            if window_id and window_id not in provider_windows[raw_provider]:
                provider_windows[raw_provider][window_id] = {
                    "id": window_id,
                    "label": str(window.get("label") or window_id),
                }
        if saved is None:
            enabled = account_id in default_ids
        else:
            enabled = saved_enabled.get(account_id, False)
        state_windows: list[dict[str, Any]] = []
        for window in windows:
            item = {
                "id": window["id"],
                "kind": window["kind"],
                "label": window["label"],
                "usedPercent": window["usedPercent"],
                "hidden": window["id"] in hidden_windows,
            }
            if "resetsAt" in window:
                item["resetsAt"] = window["resetsAt"]
            state_windows.append(item)
        accounts.append(
            {
                "id": account_id,
                "label": result.get("label") or account_id,
                "provider": raw_provider,
                "providerLabel": provider_label(raw_provider),
                "instanceId": overrides.get(raw_provider, raw_provider),
                "enabled": enabled,
                "windows": state_windows,
            }
        )

    providers = [
        {
            "id": raw_provider,
            "label": provider_label(raw_provider),
            "instanceId": overrides.get(raw_provider, raw_provider),
            "windows": list(windows.values()),
        }
        for raw_provider, windows in sorted(
            provider_windows.items(),
            key=lambda item: (PROVIDER_ORDER.get(item[0], 9), item[0]),
        )
    ]
    return {
        "config": {
            "version": 1,
            "instanceIdMap": overrides,
            "hiddenWindows": sorted(hidden_windows),
        },
        "providers": providers,
        "accounts": accounts,
    }


def load_dashboard() -> bytes:
    path = Path(__file__).with_name("dashboard.html")
    try:
        return path.read_bytes()
    except OSError as error:
        raise RuntimeError(f"dashboard template missing: {path}") from error


def make_handler(
    client: CliproxyApi,
    bearer_token: str = "",
    dashboard_html: bytes | None = None,
    config_path: str | os.PathLike[str] | None = None,
    cache_ttl: float = DEFAULT_CACHE_TTL_SECONDS,
):
    dashboard = load_dashboard() if dashboard_html is None else dashboard_html
    store = ConfigStore(config_path)
    cache = QuotaCache(cache_ttl)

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

        def _authorized(self) -> bool:
            if not bearer_token:
                return True
            supplied = self.headers.get("Authorization", "")
            return hmac.compare_digest(supplied, f"Bearer {bearer_token}")

        def _read_json_body(self) -> Any:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length <= 0 or length > MAX_CONFIG_BODY:
                raise ValueError("invalid request body size")
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise ValueError("invalid JSON") from error

        def do_GET(self) -> None:
            path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
            if path == "/healthz":
                self._send_json(200, {"ok": True})
                return
            if path in ("/", "/dashboard"):
                self._send(200, dashboard, "text/html; charset=utf-8")
                return
            if path in ("/api/state", "/api/all"):
                if not self._authorized():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                try:
                    if path == "/api/all":
                        payload = collect_all(client, cache)
                    else:
                        payload = build_state(client, store, cache)
                except BridgeError as error:
                    log(f"state read failed: {error}")
                    self._send_json(502, {"error": str(error)})
                    return
                except Exception:  # noqa: BLE001
                    log("state read failed unexpectedly")
                    self._send_json(500, {"error": "internal error"})
                    return
                log(f"{path} ok: {len(payload['accounts'])} account(s)")
                self._send_json(200, payload)
                return
            if path != "/quota":
                self._send_json(404, {"error": "not found"})
                return
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            try:
                payload = collect_accounts(client, store, cache)
            except BridgeError as error:
                log(f"quota read failed: {error}")
                self._send_json(502, {"error": str(error)})
                return
            except Exception:  # noqa: BLE001
                log("quota read failed unexpectedly")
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

        def do_PUT(self) -> None:
            path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
            if path != "/api/config":
                self._send_json(404, {"error": "not found"})
                return
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            try:
                payload = self._read_json_body()
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
                return
            if not isinstance(payload, dict):
                self._send_json(400, {"error": "config must be a JSON object"})
                return
            config = normalize_config(payload)
            try:
                store.save(config)
            except OSError as error:
                log(f"config save failed: {error}")
                self._send_json(500, {"error": "failed to save config"})
                return
            enabled = sum(1 for entry in config["accounts"] if entry["enabled"])
            log(
                f"config saved: {enabled}/{len(config['accounts'])} account(s) enabled"
            )
            self._send_json(200, {"ok": True, "config": config})

        def log_message(self, fmt: str, *args: Any) -> None:
            pass  # Request targets may contain secrets.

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
        "--cache-ttl",
        type=float,
        default=float(
            os.environ.get("QUOTA_CACHE_TTL_SECONDS", str(DEFAULT_CACHE_TTL_SECONDS))
        ),
        help=f"Minimum seconds between upstream quota refreshes (default: {int(DEFAULT_CACHE_TTL_SECONDS)})",
    )
    parser.add_argument(
        "--copilot-api-url",
        default=os.environ.get("COPILOT_API_URL", DEFAULT_COPILOT_API_URL),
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

    server = ThreadingHTTPServer(
        (args.host, args.port),
        make_handler(client, args.token.strip(), cache_ttl=args.cache_ttl),
    )
    print(f"Listening on http://{args.host}:{args.port}/quota", flush=True)
    print(f"Upstream cache TTL: {args.cache_ttl:g}s", flush=True)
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
