"""Offline rehearsal only. Queue unique raw messages on private SQLite copies."""

import base64
import hashlib
import json
import subprocess
from collections import defaultdict
from datetime import datetime

from reconcile import TZ, millis


def payloads(binary, batch):
    return json.loads(subprocess.check_output([binary], input=json.dumps(batch).encode()))


def eligible(messages, gaps, seen):
    by_key = defaultdict(list)
    for raw in messages:
        p = json.loads(raw)
        key = (
            millis(p["timestamp"]),
            p["request_id"],
            p["model"],
            p["auth_index"],
            p["failed"],
            p["tokens"]["total_tokens"],
            p["latency_ms"],
        )
        if key in gaps and p.get("execution_id"):
            by_key[key].append((p["execution_id"], raw))
    for key, matches in by_key.items():
        if len(matches) == gaps[key] == 1:
            eid, raw = matches[0]
            if eid not in seen:
                seen.add(eid)
                yield raw


def rehearse(keeper, omc, gaps, binary):
    # The only writable handles are anonymous databases, discarded after rehearsal.
    for db in (keeper, omc):
        if db.execute("pragma database_list").fetchall() != [(0, "main", "")]:
            raise ValueError("expected private in-memory copies")
    pending = keeper.execute("select 1 from redis_usage_inboxes where status!='processed' limit 1")
    if (
        pending.fetchone()
        or omc.execute("select 1 from usage_inboxes where status!='processed' limit 1").fetchone()
    ):
        raise ValueError("resolve pending or failed messages first")
    if sum(c.total() for c in gaps.values()) > 100:
        raise ValueError("review large gap manually")

    keeper_messages = [r[0] for r in keeper.execute("select raw_message from redis_usage_inboxes")]
    encoded = [
        {"Ciphertext": base64.b64encode(ct).decode(), "Nonce": base64.b64encode(nonce).decode()}
        for ct, nonce in omc.execute(
            "select raw_message_ciphertext,raw_message_nonce "
            "from usage_inboxes where instance_id='default'"
        )
    ]
    omc_messages = [r["Raw"] for r in payloads(binary, encoded)]
    keeper_ids = {r[0] for r in keeper.execute("select execution_id from usage_events")}
    keeper_ids.update(json.loads(m).get("execution_id") for m in keeper_messages)
    omc_ids = {json.loads(m).get("execution_id") for m in omc_messages}
    to_keeper = list(eligible(omc_messages, gaps["keeper"], keeper_ids))
    to_omc = list(eligible(keeper_messages, gaps["oh-my-cpa"], omc_ids))
    now = datetime.now(TZ).isoformat()
    with keeper, omc:
        keeper.executemany(
            "insert into redis_usage_inboxes(source,message_hash,raw_message,status,attempt_count,"
            "last_error,usage_event_key,popped_at,created_at,updated_at) "
            "values('backfill:oh-my-cpa',?,?,'pending',0,'','',?,?,?)",
            [(hashlib.sha256(m.encode()).hexdigest(), m, now, now, now) for m in to_keeper],
        )
        sealed = payloads(binary, [{"Raw": m} for m in to_omc])
        omc.executemany(
            "insert into usage_inboxes(instance_id,source_mode,message_hash,raw_message,"
            "raw_message_ciphertext,raw_message_nonce,status,popped_at) "
            "values('default','backfill:keeper',?,'',?,?,'pending',?)",
            [
                (
                    p["Hash"],
                    base64.b64decode(p["Ciphertext"]),
                    base64.b64decode(p["Nonce"]),
                    millis(now),
                )
                for p in sealed
            ],
        )
    return len(to_keeper), len(to_omc)
