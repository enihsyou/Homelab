"""Compare the two read-only volumes, preserving repeated executions."""

import sqlite3
from collections import Counter
from datetime import datetime


def read(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.executescript("pragma query_only=on; pragma temp_store=memory; begin;")
    return db


keeper = read("/data/app.db")
omc = read("/target/oh-my-cpa.db")
fields = "request_id,model,auth_index,failed,total_tokens,latency_ms"
remaining = Counter(omc.execute(f"select timestamp_ms,{fields} from usage_events"))
print("oh-my-cpa", sum(remaining.values()))
missing = []
matched = 0
for row_id, timestamp, *rest in keeper.execute(
    f"select id,timestamp,{fields} from usage_events order by id"
):
    t = datetime.fromisoformat(timestamp)
    key = (int(t.timestamp()) * 1000 + t.microsecond // 1000, *rest)
    if remaining[key]:
        remaining[key] -= 1
        matched += 1
    else:
        missing.append(row_id)
print(
    "matched",
    matched,
    "Keeper only",
    len(missing),
    "oh-my-cpa only",
    sum(remaining.values()),
)
if missing:
    print("first 50 unmatched Keeper IDs", missing[:50])
