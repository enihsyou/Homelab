#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
src="${OMC_SRC:?Set OMC_SRC to a clean temporary Oh My CPA v0.5.1 checkout}"
test "$(git -C "$src" rev-parse HEAD)" = abf65032763054d171c823ca38a1d610f9951136
git -C "$src" diff --quiet HEAD
dir="$(mktemp -d)"
mkdir -p "$src/cmd/rehearse"
cp offline/payload.go offline/process.go "$src/cmd/rehearse/"
(cd "$src" && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o "$dir/payload" ./cmd/rehearse/payload.go)
(cd "$src" && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o "$dir/process" ./cmd/rehearse/process.go)
cp Dockerfile.repair repair.py reconcile.py "$dir/"
docker build -t cpa-usage-repair:omc-0.5.1 -f "$dir/Dockerfile.repair" "$dir"
