import json
import os
import sqlite3
import subprocess
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

zone = timezone(timedelta(hours=8))
db = sqlite3.connect("file:/data/app.db?mode=ro", uri=True)
db.row_factory = sqlite3.Row
db.executescript("pragma query_only=on; pragma temp_store=memory; begin;")
assert db.execute("select count(*) from usage_events_archive").fetchone()[0] == 0
fields = [
    "total_tokens",
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
]
metrics = ["Requests", "Failures", "TotalTokens", "CostNanos", "PricedRequests"]
groups = defaultdict(lambda: [0] * 5)
expected = {}
cost = Decimal(0)
ids = set()
requests = set()
gap = os.getenv("GAP")
first, last = map(int, gap.split(":")) if gap else (1, 2**63 - 1)
rows = db.execute(
    "select * from usage_events where id between ? and ? order by id", (first, last)
)
if (gap or os.getenv("PUBLISH")) and not os.getenv("OMCPA_MASTER_KEY", "").strip():
    raise ValueError("missing master key")
with subprocess.Popen(["./verify"], stdin=subprocess.PIPE, text=True) as child:
    with child.stdin as pipe:
        for i, row in enumerate(rows, 1):
            r = dict(row)
            row_id = r["id"]
            ids.add(r["execution_id"])
            requests.add(r["request_id"])
            t = datetime.fromisoformat(r["timestamp"])
            ms = int(t.timestamp()) * 1000 + t.microsecond // 1000
            amount = Decimal(str(r["cost_usd"])) if r["cost_available"] else None
            nanos = (
                int((amount * 10**9).to_integral_value(rounding=ROUND_HALF_UP))
                if amount is not None
                else None
            )
            cost += amount or 0
            g = groups[t.astimezone(zone).date().isoformat(), r["model"]]
            for j, v in enumerate(
                [1, r["failed"], r["total_tokens"], nanos or 0, int(nanos is not None)]
            ):
                g[j] += v
            expected[i] = [
                ms,
                r["request_id"],
                r["model"],
                bool(r["failed"]),
                r["total_tokens"],
                nanos,
                r["latency_ms"],
                *[r[k] for k in fields[1:]],
            ]
            r["api_key"] = r.pop("api_group_key")
            r["alias"] = r.pop("model_alias")
            r["tokens"] = {k: r.pop(k) for k in fields}
            r["fail"] = {"status_code": r.pop("status_code")}
            r["nanos"] = nanos
            for k in ("failed", "generate", "stream", "is_native_key"):
                if r[k] is not None:
                    r[k] = bool(r[k])
            for k in (
                "trace_id",
                "session_id",
                "parent_session_id",
                "execution_id",
                "event_key",
                "node_kind",
                "is_compaction",
                "is_fork",
                "id",
            ):
                r.pop(k)
            pipe.write(json.dumps(r) + "\n")
    db.close()
    if child.wait():
        raise RuntimeError("conversion failed")
print("source", i, "execution IDs", len(ids), "request IDs", len(requests), "USD", cost)
print("dates", min(groups)[0], max(groups)[0], "last ID timestamp", t.isoformat())
with open("details.jsonl") as f:
    for line in f:
        idx, *values = json.loads(line)
        wanted = expected.pop(idx)
        if wanted != values:
            raise ValueError(
                "detail mismatch",
                idx,
                [j for j, x in enumerate(values) if x != wanted[j]],
            )
assert not expected
print("matched details", i)
with open("facts.json") as f:
    facts = json.load(f)
for row in facts:
    day = datetime.fromtimestamp(row["StartMS"] / 1000, zone).date().isoformat()
    key = day, row["Keys"][0]
    assert groups.pop(key) == [row[k] for k in metrics], day
assert not groups
print(
    "matched daily model groups",
    len(facts),
    {k: sum(row[k] for row in facts) for k in metrics},
)
target = sqlite3.connect("file:test.db?mode=ro", uri=True)
print(
    "key groups, fingerprints",
    target.execute(
        "select count(distinct api_group_key),sum(api_group_key like 'hmac:%') from usage_events"
    ).fetchone(),
)
assert target.execute("pragma integrity_check").fetchone()[0] == "ok"
assert not target.execute("pragma foreign_key_check").fetchall()
print("integrity and foreign keys OK")

if os.getenv("PUBLISH") == "1":
    assert os.environ["OMCPA_MASTER_KEY"]
    path = "/target/oh-my-cpa.db"
    with open(path, "xb"):
        pass
    with sqlite3.connect(path) as dest:
        target.backup(dest)
        assert dest.execute("select count(*) from usage_events").fetchone()[0] == i
    dest.close()
    os.chown(path, 10001, 10001)
    os.chmod(path, 0o600)
    os.chown("/target", 10001, 10001)
    os.chmod("/target", 0o700)
    print("published", i, "last Keeper ID", row_id)

if gap:
    assert i == last - first + 1, "incomplete Keeper ID range"
    live = sqlite3.connect("file:/target/oh-my-cpa.db?mode=rw", uri=True)
    live.execute("pragma foreign_keys=on")
    live.execute("attach 'file:/work/test.db?mode=ro' as stage")
    cols = ",".join(
        r[1]
        for r in live.execute("pragma main.table_info(usage_events)")
        if r[1] != "id"
    )
    with live:
        live.execute("begin immediate")
        assert not live.execute("""select 1 from stage.usage_events s join main.usage_events u
            on s.request_id=u.request_id and s.timestamp_ms=u.timestamp_ms and s.auth_index=u.auth_index
            and s.model=u.model and s.total_tokens=u.total_tokens limit 1""").fetchone()
        assert (
            live.execute(
                "select count(*) from stage.usage_events where api_group_key in (select api_group_key from main.usage_events)"
            ).fetchone()[0]
            == i
        )
        print(
            "inserted",
            live.execute(
                f"insert into main.usage_events ({cols}) select {cols} from stage.usage_events order by id"
            ).rowcount,
        )
    live.close()
