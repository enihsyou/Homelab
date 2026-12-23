"""Run from a Docker client. Only --apply --accept-partial mounts OMC writable."""
import argparse
from datetime import datetime
import base64
import json
import os
import sqlite3
import subprocess
import sys
import time

IMAGE = "cpa-usage-repair:omc-0.5.1"
REVISION = "abf65032763054d171c823ca38a1d610f9951136"


def launch():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--rehearse", action="store_true", help="simulate gaps on a private copy")
    mode.add_argument("--dry-run", action="store_true")
    parser.add_argument("--accept-partial", action="store_true")
    args = parser.parse_args()
    if args.apply and not args.accept_partial:
        parser.error("Stats lacks original HTTP metadata. Review README and pass --accept-partial.")
    inspect = json.loads(subprocess.check_output(["docker", "inspect", "oh-my-cpa", "cpa-usage-reconciler"]))
    omc, monitor = inspect
    if not omc["State"]["Running"] or omc["Config"]["Labels"].get("org.opencontainers.image.revision") != REVISION:
        sys.exit("OMC stopped or unverified version")
    def env(container):
        return dict(item.split("=", 1) for item in container["Config"]["Env"])
    key = env(omc)["OMCPA_MASTER_KEY"] if args.apply or args.rehearse else ""
    since = env(monitor)["STATS_SINCE"]
    command = ["docker", "run", "--rm", "-i", "--network", "none", "--read-only",
               "--log-driver", "none", "--cap-drop", "ALL", "--user", "10001:10001",
               "--security-opt", "no-new-privileges", "-v", "cpa-usage-stats-data:/stats:ro",
               "-v", "oh-my-cpa-data:/omc:" + ("rw" if args.apply else "ro"),
               "--tmpfs", "/trial:rw,noexec,nosuid,uid=10001,gid=10001,mode=0700,size=768m",
               IMAGE, "python", "-B", "repair.py", "--worker"]
    sys.exit(subprocess.run(command, input=json.dumps([key, since, args.apply, args.rehearse]).encode()).returncode)


def breakdown(t):
    # CPA v2 allows cached input and reasoning output either inside or
    # outside the legacy totals. Require a unique non-overlapping partition.
    read, write = t["cache_read_tokens"], t["cache_creation_tokens"]
    reasoning, total = t["reasoning_tokens"], t["total_tokens"]
    inputs = {t["input_tokens"], t["input_tokens"] + read + write}
    outputs = {t["output_tokens"], t["output_tokens"] + reasoning}
    valid = [(i, o) for i in inputs for o in outputs
             if i + o == total and i >= read + write and o >= reasoning]
    if len(valid) != 1 or t["cached_tokens"] != read or min(read, write, reasoning) < 0:
        sys.exit("ambiguous token accounting")
    i, o = valid[0]
    return dict(schema_version=2, quality="complete", total_tokens=total, unclassified_tokens=0,
                input=dict(total_tokens=i, uncached_tokens=i-read-write, cache_read_tokens=read, cache_write_tokens=write),
                output=dict(total_tokens=o, non_reasoning_tokens=o-reasoning, reasoning_tokens=reasoning))


def reconstruct(row):
    from reconcile import TZ
    p = {k: row[k] for k in (
        "provider", "executor_type", "model", "response_model", "alias", "api_key",
        "access_provider", "auth_index", "auth_type", "source", "reasoning_effort",
        "service_tier", "effective_service_tier", "response_service_tier", "latency_ms", "ttft_ms"
    ) if row[k] is not None}
    p.update({k: bool(row[k]) for k in ("failed", "stream", "generate", "is_native_key")})
    p["timestamp"] = datetime.fromisoformat(row["requested_at"]).replace(tzinfo=TZ).isoformat()
    p["execution_id"] = row["request_id"]
    p["request_id"] = p["trace_id"] = row["trace_id"]
    p["tokens"] = {k: row[k] for k in row.keys() if k.endswith("_tokens") and row[k] is not None}
    p["tokens"]["cache_read_tokens_present"] = True
    p["accounting_version"] = 2
    p["token_breakdown"] = breakdown(p["tokens"])
    if p["failed"]:
        p["fail"] = {"status_code": row["status_code"], "body": row["failure_body"] or ""}
    return json.dumps(p, separators=(",", ":"))


def candidates(stats, omc, since, end):
    from reconcile import compare, iso
    gaps, metrics = compare(stats, omc, end, {}, since)
    missing = gaps["oh-my-cpa"]
    print("matched", metrics["matched"], "missing OMC", missing.total(), "missing Stats", gaps["usage-stats"].total())
    if gaps["usage-stats"] or missing.total() > 20:
        sys.exit("reverse differences or >20 missing, inspect manually")
    selected = []
    for key, count in missing.items():
        ts = key[0]
        rows = stats.execute("select * from usage_records where requested_at=?", (iso(ts),)).fetchall()
        if count != 1 or len(rows) != 1 or omc.execute(
            "select 1 from usage_events where instance_id='default' and timestamp_ms=?", (ts,)
        ).fetchone():
            sys.exit("ambiguous execution time")
        row = rows[0]
        if not row["trace_id"] or not row["request_id"] or not row["api_key"] or row["measurements"]:
            sys.exit("insufficient identity or unsupported measurements")
        if stats.execute("select count(*) from usage_records where request_id=?", (row["request_id"],)).fetchone()[0] != 1:
            sys.exit("ambiguous execution ID")
        breakdown(row)
        selected.append(row)
    return selected


def seal(batch):
    return json.loads(subprocess.check_output(["/app/payload"], input=json.dumps(batch).encode()))


def queue(omc, rows):
    if omc.execute("select 1 from usage_inboxes where instance_id='default' and status!='processed'").fetchone():
        sys.exit("resolve Inbox backlog first")
    sample = omc.execute("select raw_message_ciphertext,raw_message_nonce from usage_inboxes "
                         "where instance_id='default' and raw_message_ciphertext is not null order by id desc limit 1").fetchone()
    if not sample:
        sys.exit("cannot verify OMC key")
    seal([dict(zip(("Ciphertext", "Nonce"), (base64.b64encode(x).decode() for x in sample)))])
    batch = seal([dict(Raw=reconstruct(r), Validate=True, Total=r["total_tokens"]) for r in rows])
    ids = []
    for entry in batch:
        if omc.execute("select 1 from usage_inboxes where instance_id='default' and message_hash=?", (entry["Hash"],)).fetchone():
            sys.exit("message already queued")
        ids.append(omc.execute(
            "insert into usage_inboxes(instance_id,source_mode,message_hash,raw_message,"
            "raw_message_ciphertext,raw_message_nonce,status,popped_at) "
            "values('default','backfill:usage-stats',?,'',?,?,'pending',?)",
            (entry["Hash"], base64.b64decode(entry["Ciphertext"]), base64.b64decode(entry["Nonce"]), int(time.time()*1000)),
        ).lastrowid)
    return ids


def worker():
    from reconcile import STATS, OMC, reader, millis, iso
    key, since, apply, trial = json.load(sys.stdin)
    if apply and trial:
        sys.exit("invalid mode")
    os.environ["OMCPA_MASTER_KEY"] = key
    os.umask(0o077)
    since = millis(since)
    end = (int(time.time()) - 1200) * 1000
    stats = reader(STATS)
    stats.row_factory = sqlite3.Row
    source = reader(OMC)
    if trial:
        original = {}
        sample_sql = ("select request_id,api_group_key,input_tokens,output_tokens,reasoning_tokens,"
                      "cache_read_tokens,cache_creation_tokens,total_tokens,failed,cost_nanos "
                      "from usage_events where instance_id='default' and timestamp_ms=?")
        omc = sqlite3.connect("/trial/copy.db")
        source.backup(omc)
        omc.execute("pragma temp_store=memory")
        for row in stats.execute(
            "select max(requested_at) from usage_records where requested_at>=? and requested_at<? "
            "group by provider,failed limit 20", (iso(since), iso(end))
        ):
            ts = millis(row[0])
            original[ts] = omc.execute(sample_sql, (ts,)).fetchall()
            omc.execute("delete from usage_events where instance_id='default' and timestamp_ms=?", (ts,))
        omc.commit()
        if not omc.total_changes:
            sys.exit("no eligible trial samples")
    else:
        omc = source
    rows = candidates(stats, omc, since, end)
    if not rows or not (apply or trial):
        return
    if apply:
        backup = OMC + ".pre-stats-" + str(time.time_ns())
        with sqlite3.connect(backup) as dest:
            dest.execute("pragma temp_store=memory")
            source.backup(dest)
            if dest.execute("pragma quick_check").fetchone() != ("ok",):
                sys.exit("backup failed")
        print("backup", backup)
        source.close()
        omc = sqlite3.connect(f"file:{OMC}?mode=rw", uri=True)
    omc.execute("pragma foreign_keys=on")
    omc.execute("pragma temp_store=memory")
    with omc:
        omc.execute("begin immediate")
        current = candidates(stats, omc, since, end)
        if current != rows:
            sys.exit("gaps changed during backup")
        ids = queue(omc, current)
    if trial:
        print("private copy only")
        subprocess.run(["/app/process"], check=True)
    print("queued", len(ids))
    for _ in range(60):
        if all(omc.execute(
            "select 1 from usage_inboxes i join usage_events e on e.instance_id=i.instance_id and e.event_key=i.event_key "
            "where i.id=? and i.status='processed' and e.id<=(select last_usage_event_id from usage_aggregation_checkpoints where name='facts')",
            (i,)).fetchone() for i in ids):
            if not candidates(stats, omc, since, end):
                if trial:
                    for ts, expected in original.items():
                        if omc.execute(sample_sql, (ts,)).fetchall() != expected:
                            actual = omc.execute(sample_sql, (ts,)).fetchall()
                            if not actual or not expected:
                                sys.exit("trial sample missing")
                            fields = [d[0] for d in omc.execute(sample_sql, (ts,)).description]
                            print("different columns", [k for k,a,b in zip(fields, actual[0], expected[0]) if a != b])
                            sys.exit("trial identity, token breakdown or price mismatch")
                    print("trial identity, tokens and price match")
                print("processed, aggregated and reconciled")
                return
        time.sleep(1)
    sys.exit("committed, check OMC processing before retry")


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        worker()
    else:
        launch()
