"""Batch planning: domain-spread interleaving so one provider (gmail.com, etc.)
never gets a whole batch back-to-back, which reduces throttling/greylisting."""
from collections import defaultdict, deque


def interleave_by_domain(rows):
    buckets = defaultdict(deque)
    order = []
    for r in rows:
        d = r["email"].rsplit("@", 1)[-1]
        if d not in buckets:
            order.append(d)
        buckets[d].append(r)
    # largest domains first so they get spread the widest
    order.sort(key=lambda d: -len(buckets[d]))
    out = []
    while any(buckets[d] for d in order):
        for d in order:
            if buckets[d]:
                out.append(buckets[d].popleft())
    return out


def plan(store, batch_size=50, spread=True, include=("pending", "ready")):
    qs = ",".join("?" * len(include))
    rows = store.q("SELECT id, email FROM recipients WHERE status IN (%s) ORDER BY rowid" % qs, include)
    if spread:
        rows = interleave_by_domain(rows)
    n_batches = 0
    updates = []
    for i, r in enumerate(rows):
        b = i // batch_size + 1
        updates.append((b, r["id"]))
        n_batches = max(n_batches, b)
    store.many("UPDATE recipients SET batch=? WHERE id=?", updates)
    return len(rows), n_batches
