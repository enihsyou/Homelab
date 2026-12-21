import base64
import json
import os
import secrets
import sqlite3
import unittest
from collections import Counter

from offline.replay import eligible, payloads, rehearse
from reconcile import millis

STAMP = "2026-01-01T02:00:00+08:00"


def sample(eid):
    key = (millis(STAMP), "req", "model", "auth", False, 17, 7)
    raw = json.dumps(
        {
            "timestamp": STAMP,
            "request_id": "req",
            "model": "model",
            "auth_index": "auth",
            "failed": False,
            "tokens": {"total_tokens": 17},
            "latency_ms": 7,
            "execution_id": eid,
        }
    )
    return key, raw


class Rehearsal(unittest.TestCase):
    def test_skip_repeated_known_and_ambiguous(self):
        k, raw = sample("a")
        self.assertEqual(list(eligible([raw], Counter({k: 1}), set())), [raw])
        self.assertFalse(list(eligible([raw], Counter({k: 1}), {"a"})))
        self.assertFalse(list(eligible([raw], Counter({k: 2}), set())))
        self.assertFalse(list(eligible([raw, sample("b")[1]], Counter({k: 1}), set())))

    @unittest.skipUnless(os.getenv("REPLAY_HELPER"), "requires Oh My CPA helper")
    def test_both_inboxes(self):
        helper = os.environ["REPLAY_HELPER"]
        self.addCleanup(os.environ.pop, "OMCPA_MASTER_KEY")
        os.environ["OMCPA_MASTER_KEY"] = secrets.token_hex(32)
        k, o = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
        self.addCleanup(k.close)
        self.addCleanup(o.close)
        k.executescript("""
        create table usage_events(execution_id);
        create table redis_usage_inboxes(source,message_hash,raw_message,status,attempt_count,last_error,
                                       usage_event_key,popped_at,created_at,updated_at);
        """)
        o.execute(
            "create table usage_inboxes(instance_id,source_mode,message_hash,raw_message,"
            "raw_message_ciphertext,raw_message_nonce,status,popped_at)"
        )
        key, raw = sample("a")
        other = json.loads(sample("b")[1])
        other["latency_ms"] = 15
        other_key = (*key[:-1], 15)
        k.execute(
            "insert into redis_usage_inboxes(raw_message,status) values(?,'processed')", (raw,)
        )
        (enc,) = payloads(helper, [{"Raw": json.dumps(other)}])
        o.execute(
            "insert into usage_inboxes(instance_id,raw_message_ciphertext,raw_message_nonce,status) "
            "values('default',?,?,'processed')",
            (base64.b64decode(enc["Ciphertext"]), base64.b64decode(enc["Nonce"])),
        )
        gaps = {"keeper": Counter([other_key]), "oh-my-cpa": Counter([key])}
        self.assertEqual(rehearse(k, o, gaps, helper), (1, 1))
        self.assertEqual(
            json.loads(
                k.execute(
                    "select raw_message from redis_usage_inboxes where status='pending'"
                ).fetchone()[0]
            ),
            other,
        )
        ct, nonce = o.execute(
            "select raw_message_ciphertext,raw_message_nonce from usage_inboxes where status='pending'"
        ).fetchone()
        (p,) = payloads(
            helper,
            [
                {
                    "Ciphertext": base64.b64encode(ct).decode(),
                    "Nonce": base64.b64encode(nonce).decode(),
                }
            ],
        )
        self.assertEqual(p["Raw"], raw)
        with self.assertRaises(ValueError):
            rehearse(k, o, gaps, helper)
