import sqlite3
import unittest
from collections import Counter

from reconcile import compare, iso, millis, render


class Audit(unittest.TestCase):
    def setUp(self):
        self.k = sqlite3.connect(":memory:")
        self.o = sqlite3.connect(":memory:")
        for db in (self.k, self.o):
            self.addCleanup(db.close)
        fields = "request_id,model,auth_index,failed,total_tokens,latency_ms"
        self.k.executescript(f"""
            create table usage_records(id integer primary key,requested_at,{fields});
        """)
        self.o.executescript(f"""
            create table usage_events(id integer primary key,instance_id,timestamp_ms,created_at_ms,{fields});
            create table usage_inboxes(instance_id,status,popped_at);
            create table usage_aggregation_checkpoints(name,last_usage_event_id);
        """)
        self.end = millis("2026-01-05T12:00:00+08:00")

    def stats(self, delta, tokens=42):
        t = iso(self.end + delta * 1000)
        self.k.execute(
            "insert into usage_records values(null,?,'private-id','m','private-auth',0,?,9)",
            (t, tokens),
        )

    def omc(self, delta, tokens=42, instance="default"):
        t = self.end + delta * 1000
        self.o.execute(
            "insert into usage_events values(null,?,?,?,'private-id','m','private-auth',0,?,9)",
            (instance, t, t, tokens),
        )

    def scan(self, previous=None):
        return compare(self.k, self.o, self.end, previous or {}, since=self.end-172800000)

    def test_repeated_executions_and_both_directions(self):
        self.stats(-10)
        self.stats(-10)
        self.omc(-10)
        self.omc(-20)
        first, metrics = self.scan()
        self.assertEqual(metrics['confirmed_missing{missing_from="usage-stats"}'], 0)
        _, metrics = self.scan(first)
        self.assertEqual(metrics["matched"], 1)
        for name in ("usage-stats", "oh-my-cpa"):
            self.assertEqual(metrics[f'confirmed_missing{{missing_from="{name}"}}'], 1)
            self.assertEqual(metrics[f'confirmed_tokens{{missing_from="{name}"}}'], 42)
        self.assertNotIn(b"private", render(metrics))

    def test_different_gap_same_count_is_not_confirmed(self):
        self.stats(-60)
        first, _ = self.scan()
        self.omc(-60)
        self.stats(-40)
        second, metrics = self.scan(first)
        self.assertEqual(metrics['confirmed_missing{missing_from="oh-my-cpa"}'], 0)
        self.omc(-40)
        self.assertEqual(self.scan(second)[0]["oh-my-cpa"], Counter())

    def test_cutoffs_and_milliseconds(self):
        for delta in (-172800, -86400, -1, 0, 1, -172801):
            self.stats(delta)
            self.omc(delta)
        self.omc(-10, instance="other")
        t = "2026-01-05T11:59:59.999999999+08:00"
        self.k.execute("insert into usage_records values(null,?,'a','m','b',0,9,1)", (iso(millis(t)),))
        self.o.execute(
            "insert into usage_events values(null,'default',?,?,'a','m','b',0,9,1)",
            (self.end - 1, self.end - 1),
        )
        gaps, metrics = self.scan()
        self.assertEqual(metrics["matched"], 4)
        self.assertFalse(any(gaps.values()))

    def test_old_failed_inbox_and_stalled_aggregation(self):
        self.stats(-10)
        for status, delta in (("failed", -10), ("pending", 1), ("processed", -10)):
            self.o.execute("insert into usage_inboxes values('default',?,?)", (status, self.end + delta))
        _, metrics = self.scan()
        self.assertEqual(metrics['inbox_unprocessed{service="oh-my-cpa"}'], 1)
        self.omc(-10)
        self.assertEqual(self.scan()[1]['unaggregated{service="oh-my-cpa"}'], 1)
        self.o.execute("insert into usage_aggregation_checkpoints values('facts',1)")
        self.assertEqual(self.scan()[1]['unaggregated{service="oh-my-cpa"}'], 0)


class Accounting(unittest.TestCase):
    def check_partition(self, raw_input, raw_output, total, expected):
        from repair import breakdown
        t = dict(input_tokens=raw_input, output_tokens=raw_output, total_tokens=total,
                 cached_tokens=20, cache_read_tokens=20, cache_creation_tokens=10, reasoning_tokens=5)
        result = breakdown(t)
        self.assertEqual((result["input"]["total_tokens"], result["output"]["total_tokens"]), expected)

    def test_input_and_output_conventions(self):
        self.check_partition(100, 40, 140, (100, 40))
        self.check_partition(70, 40, 140, (100, 40))
        self.check_partition(100, 35, 140, (100, 40))

    def test_ambiguous_breakdown_fails_closed(self):
        from repair import breakdown
        with self.assertRaises(SystemExit):
            breakdown(dict(input_tokens=100, output_tokens=40, total_tokens=145,
                           cached_tokens=5, cache_read_tokens=5, cache_creation_tokens=0, reasoning_tokens=5))
        with self.assertRaises(SystemExit):
            self.check_partition(70, 40, 150, None)
