"""Per-endpoint usage statistics.

Each request.completed event lands in a one-minute bucket per (service, method, route,
kind): count, 4xx, 5xx, total and max latency, and a latency histogram with fixed
bucket edges. Finished minutes are flushed to MongoDB in one bulk write. Percentiles
for any window come from the merged histograms; averaging per-minute percentiles
would be wrong."""

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pymongo import ASCENDING, UpdateOne

EDGES_MS = [5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000]   # last bucket = above 5 s


@dataclass
class Bucket:
    count: int = 0
    e4: int = 0
    e5: int = 0
    sum_ms: float = 0.0
    max_ms: float = 0.0
    hist: list[int] = field(default_factory=lambda: [0] * (len(EDGES_MS) + 1))

    def add(self, status: int, latency_ms: float) -> None:
        self.count += 1
        if 400 <= status < 500:
            self.e4 += 1
        elif 500 <= status < 600:   # websocket close codes (1000+) are not HTTP errors
            self.e5 += 1
        self.sum_ms += latency_ms
        self.max_ms = max(self.max_ms, latency_ms)
        i = 0
        while i < len(EDGES_MS) and latency_ms > EDGES_MS[i]:
            i += 1
        self.hist[i] += 1

    def merge(self, other: "Bucket") -> None:
        self.count += other.count
        self.e4 += other.e4
        self.e5 += other.e5
        self.sum_ms += other.sum_ms
        self.max_ms = max(self.max_ms, other.max_ms)
        self.hist = [a + b for a, b in zip(self.hist, other.hist)]

    @classmethod
    def from_doc(cls, doc: dict) -> "Bucket":
        hist = [doc.get("hist", {}).get(str(i), 0) for i in range(len(EDGES_MS) + 1)]
        return cls(count=doc.get("count", 0), e4=doc.get("e4", 0), e5=doc.get("e5", 0),
                   sum_ms=doc.get("sum_ms", 0.0), max_ms=doc.get("max_ms", 0.0), hist=hist)


def percentile(b: Bucket, p: float) -> float | None:
    """Linear interpolation inside the histogram bucket that holds the p-th request."""
    if b.count == 0:
        return None
    target = p * b.count
    cumulative = 0
    for i, n in enumerate(b.hist):
        if n and cumulative + n >= target:
            lower = EDGES_MS[i - 1] if i > 0 else 0.0
            upper = EDGES_MS[i] if i < len(EDGES_MS) else max(b.max_ms, lower)
            upper = min(upper, b.max_ms) if b.max_ms >= lower else upper
            return round(lower + (upper - lower) * (target - cumulative) / n, 1)
        cumulative += n
    return round(b.max_ms, 1)


Key = tuple[int, str, str, str, str]   # minute, service, method, route, kind


def minute_of(ts: float) -> int:
    return int(ts // 60)


class EndpointAggregator:
    def __init__(self, db=None):
        self.db = db
        self.buckets: dict[Key, Bucket] = {}
        self.pods: dict[str, dict[str, float]] = {}     # service -> pod -> last seen
        self.ws_open = 0

    async def ensure_indexes(self) -> None:
        if self.db is not None:
            await self.db.endpoint_minute.create_index([("service", ASCENDING), ("route", ASCENDING), ("minute", ASCENDING)])
            await self.db.endpoint_minute.create_index([("minute_at", ASCENDING)], expireAfterSeconds=7 * 86400)

    def add(self, p: dict, ts: float | None = None) -> None:
        ts = ts or time.time()
        key = (minute_of(ts), p["service"], p["method"], p["route"], p.get("kind", "http"))
        self.buckets.setdefault(key, Bucket()).add(int(p["status"]), float(p["latency_ms"]))
        self.pods.setdefault(p["service"], {})[p.get("pod", "?")] = ts
        if p.get("kind") == "ws":
            self.ws_open += 1 if p["method"] == "WS" else -1
            self.ws_open = max(self.ws_open, 0)

    async def flush(self, now: float | None = None) -> int:
        """Write finished minutes to MongoDB (one bulk write) and drop them from memory."""
        current = minute_of(now or time.time())
        done = [k for k in self.buckets if k[0] < current]
        if not done or self.db is None:
            return 0
        ops = []
        for key in done:
            minute, service, method, route, kind = key
            b = self.buckets[key]
            inc = {"count": b.count, "e4": b.e4, "e5": b.e5, "sum_ms": b.sum_ms}
            inc.update({f"hist.{i}": n for i, n in enumerate(b.hist) if n})
            ops.append(UpdateOne(
                {"_id": f"{minute}|{service}|{method}|{route}|{kind}"},
                {"$inc": inc, "$max": {"max_ms": b.max_ms},
                 "$setOnInsert": {"minute": minute, "service": service, "method": method, "route": route,
                                  "kind": kind, "minute_at": datetime.fromtimestamp(minute * 60, timezone.utc)}},
                upsert=True))
        await self.db.endpoint_minute.bulk_write(ops, ordered=False)
        for key in done:
            del self.buckets[key]
        return len(ops)

    async def _rows(self, since_minute: int, service: str | None, route: str | None) -> list[tuple[Key, Bucket]]:
        rows: list[tuple[Key, Bucket]] = []
        if self.db is not None:
            query: dict = {"minute": {"$gte": since_minute}}
            if service:
                query["service"] = service
            if route:
                query["route"] = route
            async for doc in self.db.endpoint_minute.find(query):
                rows.append(((doc["minute"], doc["service"], doc["method"], doc["route"], doc.get("kind", "http")),
                             Bucket.from_doc(doc)))
        for key, b in self.buckets.items():
            if key[0] >= since_minute and (not service or key[1] == service) and (not route or key[3] == route):
                rows.append((key, b))
        return rows

    async def endpoints(self, window_s: int, service: str | None = None) -> list[dict]:
        since = minute_of(time.time() - window_s)
        merged: dict[tuple, Bucket] = {}
        for (minute, svc, method, route, kind), b in await self._rows(since, service, None):
            merged.setdefault((svc, method, route, kind), Bucket()).merge(b)
        out = []
        for (svc, method, route, kind), b in merged.items():
            out.append({
                "service": svc, "method": method, "route": route, "kind": kind,
                "count": b.count, "req_per_s": round(b.count / window_s, 3),
                "errors_4xx": b.e4, "errors_5xx": b.e5,
                "error_rate": round((b.e4 + b.e5) / b.count, 4) if b.count else 0,
                "avg_ms": round(b.sum_ms / b.count, 1) if b.count else None,
                "p50_ms": percentile(b, 0.50), "p95_ms": percentile(b, 0.95), "p99_ms": percentile(b, 0.99),
                "max_ms": round(b.max_ms, 1),
            })
        out.sort(key=lambda r: -r["count"])
        return out

    async def timeseries(self, window_s: int, service: str | None, route: str | None) -> list[dict]:
        since = minute_of(time.time() - window_s)
        per_minute: dict[int, Bucket] = {}
        for (minute, *_), b in await self._rows(since, service, route):
            per_minute.setdefault(minute, Bucket()).merge(b)
        return [{"minute": datetime.fromtimestamp(m * 60, timezone.utc).isoformat(), "count": b.count,
                 "req_per_s": round(b.count / 60, 3), "errors": b.e4 + b.e5,
                 "p50_ms": percentile(b, 0.5), "p95_ms": percentile(b, 0.95)}
                for m, b in sorted(per_minute.items())]

    def pods_seen(self, within_s: int = 120) -> dict[str, list[str]]:
        cutoff = time.time() - within_s
        return {svc: sorted(p for p, ts in pods.items() if ts >= cutoff) for svc, pods in self.pods.items()}
