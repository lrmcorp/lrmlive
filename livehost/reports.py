"""Laporan (brief komponen 6): GMV per jam, konversi, durasi tonton, komentar terjawab,
dibandingkan dengan live manusia di toko yang sama.

Atribusi GMV: pesanan yang DIBUAT selama jam live dihitung untuk jam itu. Ini
pendekatan kasar (pesanan dari luar live ikut terhitung). Untuk perbandingan
yang adil, bandingkan dengan jam yang sama pada hari live manusia, atau gunakan
`get_session_item_metric` bila Shopee menyediakan atribusi per sesi.
"""

from __future__ import annotations

import csv
import io
import statistics
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from .db import Comment, LiveSession, Order, SessionMetric, Utterance, as_utc


async def sync_orders(sm, client, start: datetime, end: datetime) -> int:
    """Tarik pesanan dari Shopee untuk rentang waktu (maks 15 hari per panggilan Shopee)."""
    from .shopee.orders import upsert_orders

    n = 0
    cursor = ""
    while True:
        resp = await client.get_order_list(int(start.timestamp()), int(end.timestamp()), cursor)
        sns = [o["order_sn"] for o in resp.get("order_list", [])]
        for i in range(0, len(sns), 50):
            det = await client.get_order_detail(sns[i : i + 50])
            n += len(upsert_orders(sm, det.get("order_list", []), client.shop_id))
        nxt = resp.get("next_cursor") or ""
        if not resp.get("more") or not nxt or nxt == cursor:
            break
        cursor = nxt
    return n


def _pct(values: list[int], q: float) -> int | None:
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))]


def _mean(values: list) -> float | None:
    vals = [v for v in values if v is not None]
    return round(statistics.mean(vals), 4) if vals else None


def session_report(sm, session_id: int) -> dict:
    with sm() as s:
        sess = s.get(LiveSession, session_id)
        if not sess:
            raise KeyError(session_id)
        start = as_utc(sess.started_at)
        end = as_utc(sess.ended_at) or datetime.now(timezone.utc)
        comments = list(s.scalars(select(Comment).where(Comment.session_id == session_id)))
        # Hanya pesanan toko live sesi ini: toko Shopee lain dan TikTok tidak ikut dihitung.
        orders = list(s.scalars(select(Order).where(
            Order.create_time >= start, Order.create_time <= end,
            (Order.platform == "shopee") | Order.platform.is_(None),
            (Order.shop_id == str(sess.shop_id)) | Order.shop_id.is_(None))))
        metrics = list(s.scalars(select(SessionMetric).where(SessionMetric.session_id == session_id)))
        n_utt = len(list(s.scalars(select(Utterance.id).where(Utterance.session_id == session_id))))

    hours = []
    h = start.replace(minute=0, second=0, microsecond=0)
    while h < end:
        h2 = h + timedelta(hours=1)
        in_h = lambda t: h <= as_utc(t) < h2  # noqa: E731
        oc = [o for o in orders if in_h(o.create_time)]
        cc = [c for c in comments if in_h(c.received_at)]
        qs = [c for c in cc if c.category == "question"]
        lat = [c.latency_ms for c in qs if c.latency_ms is not None and c.status == "answered"]
        rdy = [c.ready_ms for c in qs if c.ready_ms is not None]
        mm = [m.data for m in metrics if in_h(m.captured_at)]
        viewers = mm[-1].get("viewers") if mm else None
        hours.append({
            "hour": h.isoformat(),
            "gmv": round(sum(o.total_amount for o in oc), 2),
            "orders": len(oc),
            "viewers": viewers,
            "avg_watch_sec": mm[-1].get("avg_watch_time") if mm else None,
            "conversion": round(len(oc) / viewers, 4) if viewers else None,
            "comments": len(cc),
            "questions": len(qs),
            "answered": sum(c.status == "answered" for c in qs),
            "escalated": sum(c.status == "escalated" for c in qs),
            "manual": sum(c.status == "manual" for c in qs),
            "missed": sum(c.status in ("skipped", "queued") for c in qs),
            "latency_p50_ms": _pct(lat, 0.5),
            "latency_p90_ms": _pct(lat, 0.9),
            "ready_p90_ms": _pct(rdy, 0.9),
        })
        h = h2

    dur_h = max((end - start).total_seconds() / 3600, 1e-9)
    qs = [c for c in comments if c.category == "question"]
    lat = [c.latency_ms for c in qs if c.latency_ms is not None and c.status == "answered"]
    rdy = [c.ready_ms for c in qs if c.ready_ms is not None]
    manual = sess.manual_metrics or {}
    # Angka manual (live manusia) menggantikan hitungan, termasuk turunannya; kalau tidak, perbandingan jadi salah.
    gmv = float(manual.get("gmv", sum(x["gmv"] for x in hours)))
    n_orders = int(manual.get("orders", sum(x["orders"] for x in hours)))
    if manual.get("viewers"):
        conversion = round(n_orders / float(manual["viewers"]), 4)
    else:
        conversion = _mean([x["conversion"] for x in hours])
    return {
        "session_id": session_id,
        "host_type": sess.host_type,
        "is_test": sess.is_test,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "hours": hours,
        "summary": {
            "duration_h": round(dur_h, 2),
            "gmv": round(gmv, 2),
            "gmv_per_hour": round(gmv / dur_h, 2),
            "orders": n_orders,
            "conversion": conversion,
            "avg_watch_sec": _mean([x["avg_watch_sec"] for x in hours]),
            "comments": len(comments),
            "questions": len(qs),
            "answered": sum(c.status == "answered" for c in qs),
            "escalated": sum(c.status == "escalated" for c in qs),
            "missed": sum(c.status in ("skipped", "queued") for c in qs),
            "answer_rate": round(sum(c.status in ("answered", "manual") for c in qs) / len(qs), 3) if qs else None,
            "latency_p50_ms": _pct(lat, 0.5),
            "latency_p90_ms": _pct(lat, 0.9),
            "ready_p50_ms": _pct(rdy, 0.5),
            "ready_p90_ms": _pct(rdy, 0.9),
            "utterances": n_utt,
            **manual,
        },
    }


def compare(sm) -> dict:
    """Rata-rata per jenis host (ai vs human) atas semua sesi non-uji."""
    with sm() as s:
        sessions = list(s.scalars(select(LiveSession)))
    out: dict[str, dict] = {}
    for host in ("ai", "human"):
        reps = [session_report(sm, x.id)["summary"] for x in sessions if x.host_type == host and not x.is_test]
        if not reps:
            out[host] = {"sessions": 0}
            continue

        def avg(key):
            vals = [r[key] for r in reps if r.get(key) is not None]
            return round(statistics.mean(vals), 3) if vals else None

        out[host] = {"sessions": len(reps), "gmv_per_hour": avg("gmv_per_hour"), "answer_rate": avg("answer_rate"),
                     "latency_p90_ms": avg("latency_p90_ms"), "avg_watch_sec": avg("avg_watch_sec"),
                     "conversion": avg("conversion")}
    return out


def add_human_session(sm, shop_id: int, start: datetime, end: datetime, title: str = "Live manusia",
                      metrics: dict | None = None) -> int:
    with sm() as s:
        rec = LiveSession(shop_id=shop_id, host_type="human", is_test=False, title=title, started_at=start,
                          ended_at=end, manual_metrics=metrics or {})
        s.add(rec)
        s.commit()
        return rec.id


def hours_csv(report: dict) -> str:
    buf = io.StringIO()
    rows = report["hours"]
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return buf.getvalue()
