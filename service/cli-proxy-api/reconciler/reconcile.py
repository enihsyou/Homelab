"""Read-only comparison of CPA executions. Prometheus scrapes cached results."""

import os
import sqlite3
import threading
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TZ = timezone(timedelta(hours=8))
INTERVAL = 600
GRACE = 120
FIELDS = "model,auth_index,failed,total_tokens,latency_ms"
STATS = "/stats/usage.db"
OMC = "/omc/oh-my-cpa.db"


def millis(value):
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        t = t.replace(tzinfo=TZ)
    return int(t.timestamp()) * 1000 + t.microsecond // 1000


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, TZ).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def reader(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.executescript("pragma query_only=on; pragma temp_store=memory; begin;")
    return db


def batches(stats, omc, end, since):
    # Stats stores Shanghai wall time. Leave one day inside its 30-day retention.
    day = 86_400_000
    start = max(since, end - 29 * day)
    while start < end:
        stop = min(start + day, end)
        rows = stats.execute(
            f"select requested_at,{FIELDS} from usage_records where requested_at>=? and requested_at<?",
            (iso(start), iso(stop)),
        )
        left = Counter((millis(ts), *rest) for ts, *rest in rows)
        right = Counter(omc.execute(
            f"select timestamp_ms,{FIELDS} from usage_events "
            "where instance_id='default' and timestamp_ms>=? and timestamp_ms<?",
            (start, stop),
        ))
        yield left, right
        start = stop


def pipeline(omc, end):
    backlog = omc.execute(
        "select count(*) from usage_inboxes where instance_id='default' and status!='processed' and popped_at<?",
        (end,),
    ).fetchone()[0]
    lag = omc.execute(
        "select count(*) from usage_events where instance_id='default' and created_at_ms<? "
        "and id>coalesce((select last_usage_event_id from usage_aggregation_checkpoints where name='facts'),0)",
        (end,),
    ).fetchone()[0]
    return {'inbox_unprocessed{service="oh-my-cpa"}': backlog, 'unaggregated{service="oh-my-cpa"}': lag}


def compare(stats, omc, end, previous, since):
    gaps = {"usage-stats": Counter(), "oh-my-cpa": Counter()}
    metrics = pipeline(omc, end)
    matched = 0
    for left, right in batches(stats, omc, end, since):
        gaps["usage-stats"].update(right - left)
        gaps["oh-my-cpa"].update(left - right)
        matched += (left & right).total()
    metrics["matched"] = matched
    for target, missing in gaps.items():
        confirmed = missing & previous.get(target, Counter())
        label = f'{{missing_from="{target}"}}'
        metrics["missing" + label] = missing.total()
        metrics["confirmed_missing" + label] = confirmed.total()
        metrics["confirmed_tokens" + label] = sum(k[4] * n for k, n in confirmed.items())
        metrics["oldest_missing_timestamp_seconds" + label] = min(
            (k[0] // 1000 for k in missing), default=0
        )
    return gaps, metrics


def render(metrics):
    return "".join(
        f"cpa_usage_reconcile_{key} {value}\n" for key, value in metrics.items()
    ).encode()


class Handler(BaseHTTPRequestHandler):
    payload = render({"last_success_timestamp_seconds": 0, "success": 0})

    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        body = self.payload
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def monitor():
    previous = {}
    metrics = {"last_success_timestamp_seconds": 0}
    while True:
        started = time.monotonic()
        try:
            end = (int(time.time()) - GRACE) * 1000
            with closing(reader(STATS)) as stats, closing(reader(OMC)) as omc:
                previous, metrics = compare(stats, omc, end, previous, millis(os.environ["STATS_SINCE"]))
            metrics.update(success=1, last_success_timestamp_seconds=int(time.time()))
            print(
                "matched",
                metrics["matched"],
                "missing",
                {k: v.total() for k, v in previous.items()},
            )
        except (sqlite3.Error, ValueError, TypeError, OSError) as exc:
            metrics["success"] = 0
            print("comparison failed", type(exc).__name__, getattr(exc, "sqlite_errorname", ""))
        elapsed = time.monotonic() - started
        metrics["duration_seconds"] = round(elapsed, 3)
        Handler.payload = render(metrics)
        time.sleep(max(0, INTERVAL - elapsed))


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 9101), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monitor()
