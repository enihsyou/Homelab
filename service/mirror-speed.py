"""Time verified linux/amd64 downloads without touching the Docker image cache."""

import argparse
import hashlib
import json
import os
import re
import signal
from concurrent.futures import ProcessPoolExecutor
from http.client import HTTPException
from itertools import repeat
from statistics import median
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

# Pin platform manifests so every mirror must serve identical layers.
IMAGES = {
    "hub": (
        "library/alpine",
        "3.22",
        "9db2934886712d877c932e07249c75a59e6ca27adfbccc05261987a17bef2d63",
    ),
    "ghcr": (
        "astral-sh/uv",
        "0.14.0",
        "5e83ebcb04b0fe28e3107164df56ad3aac19530f4bc9cb95a60ab5ccf82a929e",
    ),
}
ACCEPT = "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json"


def fetch(url, token=None, limit=1024 * 1024):
    headers = {"User-Agent": "docker/29.4.1", "Accept": ACCEPT}
    request = Request(url, headers=headers)
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=10) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("oversized response")
    return data


def candidates(registry):
    entries = json.loads(fetch(f"https://status.anye.xyz/status/{registry}"))
    if configured := os.getenv(f"{registry.upper()}_MIRRORS"):
        yield configured.split()[0]
    for entry in entries:
        if entry["access"] != "public" or entry["official"] or not entry["selectable"]:
            continue
        if re.fullmatch(r"https://[a-z0-9.-]+", entry["url"]):
            yield entry["url"].removeprefix("https://")


def anonymous_token(challenge, repo):
    fields = dict(re.findall(r'(\w+)="([^"]+)"', challenge))
    realm = fields.get("realm", "")
    if not realm.startswith("https://"):
        raise ValueError("no HTTPS token endpoint")
    query = urlencode(
        {"service": fields.get("service", ""), "scope": f"repository:{repo}:pull"}
    )
    auth = json.loads(fetch(f"{realm}?{query}"))
    return auth.get("token") or auth["access_token"]


def verify(data, digest):
    if "sha256:" + hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("digest mismatch")


def download(mirror, image):
    repo, _, sha = image
    host, _, prefix = mirror.partition("/")
    if prefix:
        repo = f"{prefix}/{repo}"
    base = f"https://{host}/v2/{repo}"
    manifest = f"{base}/manifests/sha256:{sha}"
    token = None
    start = monotonic()
    try:
        data = fetch(manifest)
    except HTTPError as error:
        if error.code != 401:
            raise
        token = anonymous_token(error.headers.get("WWW-Authenticate", ""), repo)
        data = fetch(manifest, token)
    verify(data, f"sha256:{sha}")
    total = 0
    for layer in json.loads(data)["layers"]:
        digest = layer["digest"]
        blob = fetch(f"{base}/blobs/{digest}", token, layer["size"])
        verify(blob, digest)
        total += len(blob)
    return monotonic() - start, total


def deadline(signum, frame):
    raise TimeoutError("20 s download limit")


def measure(mirror, image):
    signal.signal(signal.SIGALRM, deadline)
    signal.alarm(20)
    try:
        elapsed, size = download(mirror, image)
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
        print(f"{mirror:<32} FAIL {error}")
        return None
    finally:
        signal.alarm(0)
    print(
        f"{mirror:<32} {elapsed:6.2f} s  {size / 2**20 / elapsed:6.2f} MiB/s  {size} B"
    )
    return elapsed


def screen(registry):
    print("Screening (parallel, excluded from results)")
    hosts = list(dict.fromkeys(candidates(registry)))
    with ProcessPoolExecutor(4) as pool:
        checks = pool.map(measure, hosts, repeat(IMAGES[registry]))
        # Keep the current Taskfile mirror as a baseline even if screening failed.
        return [
            host
            for host, result in zip(hosts, checks)
            if result is not None or host == hosts[0]
        ]


def benchmark(registry, rounds, mirrors):
    image = IMAGES[registry]
    print(f"\n{registry} {image[0]}:{image[1]} linux/amd64")
    mirrors = list(dict.fromkeys(mirrors)) or screen(registry)
    samples = {host: [] for host in mirrors}
    for index in range(rounds):
        print(f"Round {index + 1}/{rounds}")
        offset = index % len(mirrors)
        for host in mirrors[offset:] + mirrors[:offset]:
            elapsed = measure(host, image)
            if elapsed is not None:
                samples[host].append(elapsed)
    print("Success  Median    Range (successful downloads only)")
    for host in sorted(
        samples, key=lambda host: (-len(samples[host]), median(samples[host] or [0]))
    ):
        times = samples[host]
        if times:
            print(
                f"{len(times)}/{rounds}  {median(times):7.2f} s  {min(times):.2f}–{max(times):.2f} s  {host}"
            )
        else:
            print(f"0/{rounds}  {host}")
    return any(samples.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--registry", choices=IMAGES)
    parser.add_argument(
        "mirrors", nargs="*", help="explicit host[/prefix] list, skip screening"
    )
    args = parser.parse_args()
    if args.rounds < 1 or (args.mirrors and not args.registry):
        parser.error("use positive rounds and specify --registry for explicit mirrors")
    registries = [args.registry] if args.registry else IMAGES
    results = [benchmark(key, args.rounds, args.mirrors) for key in registries]
    raise SystemExit(not all(results))
