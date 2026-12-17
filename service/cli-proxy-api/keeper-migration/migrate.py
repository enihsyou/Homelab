"""Run from Windows or macOS with uv run migrate.py <oh-my-cpa checkout>."""

import argparse
import io
import json
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REVISION = "f5b21f1b41d0fb9ced76399bc7f261066230ce92"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("source", nargs="?", type=Path, help="oh-my-cpa v0.4.31 source")
parser.add_argument("--context", default="kokomi")
mode = parser.add_mutually_exclusive_group()
mode.add_argument(
    "--compare", action="store_true", help="read-only comparison of both databases"
)
mode.add_argument("--publish", action="store_true", help="create a new DB only")
mode.add_argument(
    "--gap",
    nargs=2,
    type=int,
    metavar=("FIRST", "LAST"),
    help="append an inclusive range of missing Keeper IDs",
)
args = parser.parse_args()
if args.gap and not 0 < args.gap[0] <= args.gap[1]:
    parser.error("expected 0 < FIRST <= LAST")
docker = ["docker", "--context", args.context]
keeper = "cpa-usage-keeper-data"
target = "oh-my-cpa-data"
env = os.environ.copy()
flags = []
for volume in [keeper] + ([target] if args.publish or args.gap or args.compare else []):
    subprocess.run(
        [*docker, "volume", "inspect", volume], stdout=subprocess.DEVNULL, check=True
    )
if args.compare:
    subprocess.run(
        [
            *docker,
            "run",
            "-i",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--mount",
            f"type=volume,src={keeper},dst=/data,readonly",
            "--mount",
            f"type=volume,src={target},dst=/target,readonly",
            "python:3.12-slim-bookworm",
            "python",
            "-B",
            "-",
        ],
        input=(HERE / "compare.py").read_bytes(),
        check=True,
    )
    raise SystemExit
if not args.source:
    parser.error("provide oh-my-cpa v0.4.31 source or --compare")
source = args.source.resolve()
if (
    subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    != REVISION
):
    parser.error("requires oh-my-cpa v0.4.31")
if args.publish or args.gap:
    # Compose resolves the same master key used by the service. Never print the rendered config.
    config = json.loads(
        subprocess.check_output(
            [
                *docker,
                "compose",
                "-f",
                str(HERE.parent / "docker-compose.yml"),
                "config",
                "--format",
                "json",
            ]
        )
    )
    master = config["services"]["oh-my-cpa"]["environment"]["OMCPA_MASTER_KEY"]
    if not master or not master.strip():
        parser.error("missing OMCPA_MASTER_KEY")
    env["OMCPA_MASTER_KEY"] = master
    flags = [
        "-e",
        "OMCPA_MASTER_KEY",
        "--mount",
        f"type=volume,src={target},dst=/target",
    ]
    if args.publish:
        flags += ["-e", "PUBLISH=1"]
    else:
        flags += ["-e", f"GAP={args.gap[0]}:{args.gap[1]}"]

# The overlay makes the upstream internal package available without editing the checkout.
with tempfile.TemporaryDirectory() as tmp:
    build = Path(tmp)
    overlay = build / "overlay.json"
    overlay.write_text(
        json.dumps(
            {
                "Replace": {
                    str(source / "internal/repository/keeper_verify.go"): str(
                        HERE / "keeper.go"
                    ),
                    str(source / "cmd/keeperverify/main.go"): str(HERE / "main.go"),
                }
            }
        ),
        encoding="utf-8",
    )
    subprocess.run(
        [
            "go",
            "build",
            "-overlay",
            str(overlay),
            "-o",
            str(build / "verify"),
            "./cmd/keeperverify",
        ],
        cwd=source,
        env={**os.environ, "GOOS": "linux", "GOARCH": "amd64", "CGO_ENABLED": "0"},
        check=True,
    )
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        tar.add(build / "verify", arcname="verify")
        tar.add(HERE / "convert.py", arcname="convert.py")
    subprocess.run(
        [
            *docker,
            "run",
            "-i",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--log-driver",
            "none",
            "--tmpfs",
            "/work:rw,exec,nosuid,size=768m",
            "-w",
            "/work",
            "--mount",
            f"type=volume,src={keeper},dst=/data,readonly",
            *flags,
            "python:3.12-slim-bookworm",
            "sh",
            "-ec",
            "tar xf -; chmod +x verify; python -B convert.py",
        ],
        input=stream.getvalue(),
        env=env,
        check=True,
    )
