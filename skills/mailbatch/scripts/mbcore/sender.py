"""Parallel, resumable, idempotent sender.

Safety properties
  * rows are CLAIMED atomically (ready -> sending); a recipient can never be sent twice
  * crash recovery: leftover 'sending' rows become 'unknown' and are NOT resent unless asked
  * suppression list re-checked at send time
  * hard bounces auto-suppress; auth failure or N consecutive failures aborts the run
  * rate limit (shared across workers), jitter, daily cap, exponential backoff on transient errors
"""
import queue
import random
import threading
import time

from . import transports as T
from .message import build_message
from .util import emit


class RateLimiter:
    def __init__(self, per_min, jitter=0.0):
        self.interval = 60.0 / per_min if per_min and per_min > 0 else 0.0
        self.jitter = jitter
        self.next = 0.0
        self.lock = threading.Lock()

    def wait(self):
        if not self.interval:
            return
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next)
            self.next = t + self.interval * (1 + random.uniform(0, self.jitter))
            delay = t - now
        if delay > 0:
            time.sleep(delay)


def preflight(campaign, transport_name, confirmed):
    problems = []
    if not confirmed:
        problems.append("not confirmed: re-run with --yes after the user approves the send")
    comp = campaign.get("compliance", {})
    if comp.get("require_unsubscribe", True) and not (comp.get("unsubscribe_mailto") or comp.get("unsubscribe_url")):
        problems.append(
            "compliance: bulk email needs an unsubscribe route. set compliance.unsubscribe_mailto/url in "
            "campaign.json, or set compliance.require_unsubscribe=false for 1:1 personal mail"
        )
    if comp.get("require_unsubscribe", True) and comp.get("type", "outreach") != "personal" and not comp.get("postal_address"):
        if transport_name not in ("dryrun", "eml"):
            problems.append("compliance: add compliance.postal_address (CAN-SPAM) or set type to 'personal'")
    if campaign.get("attachments") and transport_name in T.NO_ATTACHMENTS:
        problems.append("attachments are not supported by the %s transport; use smtp or eml" % transport_name)
    if not (campaign.get("from") or __import__("os").environ.get("MB_FROM")):
        problems.append("no sender: set campaign.json 'from' or env MB_FROM")
    return problems


def run_send(store, campaign, transport_name, batches=None, workers=4, rate_per_min=0, jitter=0.5,
             daily_cap=0, limit=0, max_attempts=3, max_consecutive_failures=5, resend_unknown=False,
             quiet=False):
    # crash recovery
    store.x("UPDATE recipients SET status='unknown' WHERE status='sending'")
    if resend_unknown:
        store.x("UPDATE recipients SET status='ready' WHERE status='unknown'")

    where, args = "status='ready'", []
    if batches:
        where += " AND batch IN (%s)" % ",".join("?" * len(batches))
        args += list(batches)
    ids = [r["id"] for r in store.q("SELECT id FROM recipients WHERE %s ORDER BY batch, rowid" % where, args)]
    if daily_cap and daily_cap > 0:
        remaining = max(daily_cap - store.sent_today(), 0)
        if remaining < len(ids):
            ids = ids[:remaining]
            if not quiet:
                emit("daily cap %d: sending %d now, rest stays 'ready' for the next run" % (daily_cap, remaining))
    if limit and limit > 0:
        ids = ids[:limit]
    if not ids:
        return {"sent": 0, "failed": 0, "bounced": 0, "skipped": 0, "aborted": "", "elapsed": 0.0}

    # fail fast on bad credentials before spawning workers
    probe = T.make(transport_name)
    probe.close()

    q = queue.Queue()
    for i in ids:
        q.put(i)
    stats = {"sent": 0, "failed": 0, "bounced": 0, "skipped": 0, "aborted": ""}
    slock = threading.Lock()
    abort = threading.Event()
    consecutive = [0]
    limiter = RateLimiter(rate_per_min, jitter)
    t0 = time.time()

    def bump(k):
        with slock:
            stats[k] += 1

    def worker():
        tr = T.make(transport_name)
        try:
            while not abort.is_set():
                try:
                    rid = q.get_nowait()
                except queue.Empty:
                    return
                n = store.x("UPDATE recipients SET status='sending', attempts=attempts+1 WHERE id=? AND status='ready'", (rid,))
                if n != 1:
                    continue  # someone else owns it
                row = store.one("SELECT * FROM recipients WHERE id=?", (rid,))
                if store.is_suppressed(row["email"]):
                    store.x("UPDATE recipients SET status='suppressed' WHERE id=?", (rid,))
                    bump("skipped")
                    continue
                try:
                    msg = build_message(row, campaign)
                except Exception as e:  # bad template data: do not send
                    store.x("UPDATE recipients SET status='failed', last_error=? WHERE id=?", ("build: %s" % e, rid))
                    bump("failed")
                    continue
                err, kind = None, None
                for attempt in range(1, max_attempts + 1):
                    limiter.wait()
                    try:
                        mid = tr.send(msg)
                        store.x(
                            "UPDATE recipients SET status='sent', message_id=?, sent_at=datetime('now'), last_error=NULL WHERE id=?",
                            (mid, rid),
                        )
                        store.event(rid, row["step"], "sent", mid)
                        bump("sent")
                        with slock:
                            consecutive[0] = 0
                        err = None
                        break
                    except T.AuthError as e:
                        store.x("UPDATE recipients SET status='ready', attempts=attempts-1 WHERE id=?", (rid,))
                        with slock:
                            stats["aborted"] = "auth: %s" % e
                        abort.set()
                        return
                    except T.PermanentError as e:
                        err, kind = str(e), "perm"
                        break
                    except T.TransientError as e:
                        err, kind = str(e), "trans"
                        if attempt < max_attempts:
                            time.sleep(min(2 ** attempt + random.random(), 30))
                if err is not None:
                    if kind == "perm":
                        store.x("UPDATE recipients SET status='bounced', last_error=? WHERE id=?", (err[:300], rid))
                        store.suppress(row["email"], "hard-bounce")
                        store.event(rid, row["step"], "bounced", err)
                        bump("bounced")
                    else:
                        store.x("UPDATE recipients SET status='failed', last_error=? WHERE id=?", (err[:300], rid))
                        store.event(rid, row["step"], "failed", err)
                        bump("failed")
                    with slock:
                        consecutive[0] += 1
                        if max_consecutive_failures and consecutive[0] >= max_consecutive_failures:
                            stats["aborted"] = "%d consecutive failures (last: %s)" % (consecutive[0], err[:100])
                            abort.set()
        finally:
            tr.close()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, workers))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # anything still 'sending' after an abort mid-flight is owned by a finished thread; normalise
    stats["elapsed"] = round(time.time() - t0, 1)
    return stats
