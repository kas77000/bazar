"""One-off: orders tested with 9012 tag 148 -> table + cumDoneQty-per-minute charts.

    python tag148_report.py --hdb HOST:PORT --rdb HOST:PORT [--today YYYY-MM-DD] [--out ...]
    python tag148_report.py --demo            # fake data, to check the page

For the orders below (read off the Teams table):
  1. target.fixmsg  -> the value of tag 148 (inside 9012: ...^148=alpha,beta[,mode]^...)
  2. workorder      -> cumDoneQty per minute, as in
         select id_target, t_gen.minute, cumDoneQty:sums make from workorder where date=d, id_target=x
     but sorted by t_gen and reduced to one point per minute (the last running total in
     that minute), make cast to long.
Writes one self-contained HTML: the table, a "See graph" button per row, the chart in a modal.

Orders dated today are read from the RDB (it has no date column), all others from the
HDB. Both are required while the list holds both kinds of date; the script stops and says
which one is missing. --today overrides what counts as today (default: this machine's
date), e.g. to keep reading yesterday from the RDB before the HDB has it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import re
import sys
from pathlib import Path

ORDERS = [  # (date, id_target)
    ("2026-11-10", 532240191), ("2026-11-10", 1210097505), ("2026-11-10", 1210097566),
    ("2026-11-10", 1210165583),
    ("2026-11-11", 1220247674), ("2026-11-11", 1220249521), ("2026-11-11", 1220251775),
    ("2026-11-11", 1220253363), ("2026-11-11", 1220255245), ("2026-11-11", 1220258325),
    ("2026-11-11", 1220259663), ("2026-11-11", 1220260833), ("2026-11-11", 1220262027),
    ("2026-11-11", 1220263945), ("2026-11-11", 1220274883), ("2026-11-11", 1220276693),
    ("2026-11-11", 1220278302), ("2026-11-11", 1220281421), ("2026-11-11", 1220283316),
    ("2026-11-11", 1220284526),
    ("2026-11-13", 410206683), ("2026-11-13", 410206979), ("2026-11-13", 330422625),
    ("2026-11-13", 330424818),
    ("2026-11-16", 260319270), ("2026-11-16", 1250980582),
    ("2026-11-17", 1261741981), ("2026-11-17", 1261744462), ("2026-11-17", 1261746203),
    ("2026-11-18", 1271316736), ("2026-11-18", 1271318877), ("2026-11-18", 1271320532),
    ("2026-11-18", 1271323172),
]

# id_target is cast to long on the kdb side so the Python ints match whatever its type is.
Q_TARGET_HDB = """{[d;ids]
  select id_target:`long$id_target, sym, fixmsg from target where date=d, (`long$id_target) in ids}"""
Q_TARGET_RDB = """{[ids]
  select id_target:`long$id_target, sym, fixmsg from target where (`long$id_target) in ids}"""
Q_CURVE_HDB = """{[d;ids]
  w:`id_target`t_gen xasc select id_target:`long$id_target, t_gen, make:`long$make
      from workorder where date=d, (`long$id_target) in ids;
  w:update cumDoneQty:sums make by id_target from w;
  0!select last cumDoneQty by id_target, minute:t_gen.minute from w}"""
Q_CURVE_RDB = """{[ids]
  w:`id_target`t_gen xasc select id_target:`long$id_target, t_gen, make:`long$make
      from workorder where (`long$id_target) in ids;
  w:update cumDoneQty:sums make by id_target from w;
  0!select last cumDoneQty by id_target, minute:t_gen.minute from w}"""

# 148 as a 9012 sub-tag: after ^ (or right after "9012="), or as a tag of its own
TAG148 = re.compile(r"(?:^|[\^;|\x01]|9012=)148=([^\^;|\x01]*)")


def tag148(fixmsg) -> str | None:
    if fixmsg is None:
        return None
    if isinstance(fixmsg, bytes):
        fixmsg = fixmsg.decode("utf-8", "replace")
    m = TAG148.search(str(fixmsg))
    return m.group(1) if m else None


def to_hhmm(v) -> str:
    """kdb minute (pandas Timedelta / timedelta / int minutes) -> 'HH:MM'."""
    if hasattr(v, "total_seconds"):
        m = int(v.total_seconds() // 60)
    else:
        m = int(v)
    return f"{m // 60:02d}:{m % 60:02d}"


def connect(endpoint: str):
    import pykx as kx
    host, _, port = endpoint.rpartition(":")
    return kx.SyncQConnection(host=host, port=int(port), timeout=60.0)


def fetch(hdb: str | None, rdb: str | None, today: dt.date) -> list[dict]:
    """Orders dated `today` are read from the RDB (no date column there); every
    other day from the HDB. Refuses to start without the server a date needs, rather
    than coming back with empty rows for it."""
    by_date: dict[str, list[int]] = {}
    for d, i in ORDERS:
        by_date.setdefault(d, []).append(i)
    live_days = [d for d in by_date if dt.date.fromisoformat(d) == today]
    past_days = [d for d in by_date if d not in live_days]
    if live_days and not rdb:
        sys.exit(f"orders dated today ({', '.join(live_days)}) are only in the RDB: "
                 "add --rdb HOST:PORT")
    if past_days and not hdb:
        sys.exit(f"orders from earlier days ({', '.join(past_days)}) are in the HDB: "
                 "add --hdb HOST:PORT")

    h_hdb = connect(hdb) if past_days else None
    h_rdb = connect(rdb) if live_days else None
    info, curves = {}, {}
    for d, ids in by_date.items():
        day = dt.date.fromisoformat(d)
        live = d in live_days
        h = h_rdb if live else h_hdb
        where = "RDB" if live else "HDB"
        try:
            t = (h(Q_TARGET_RDB, ids) if live else h(Q_TARGET_HDB, day, ids)).pd()
            c = (h(Q_CURVE_RDB, ids) if live else h(Q_CURVE_HDB, day, ids)).pd()
        except Exception as e:
            print(f"  {d} ({where}): FAILED {type(e).__name__}: {e}")
            continue
        print(f"  {d} ({where}): {len(t)} target rows, {len(c)} minute points")
        if len(t) == 0:
            print(f"    nothing for {d} on the {where}: "
                  + ("is it today's RDB (not rolled to a new day)?" if live
                     else "is that day in this HDB yet? (use --today to send it to the RDB)"))
        for r in t.to_dict("records"):
            info[(d, int(r["id_target"]))] = (str(r.get("sym") or ""), tag148(r.get("fixmsg")))
        for r in c.sort_values(["id_target", "minute"]).to_dict("records"):
            curves.setdefault((d, int(r["id_target"])), []).append(
                [to_hhmm(r["minute"]), int(r["cumDoneQty"])])
    for h in (h_hdb, h_rdb):
        if h is not None:
            h.close()

    return [dict(date=d, id_target=i, sym=info.get((d, i), ("", None))[0],
                 tag148=info.get((d, i), ("", None))[1], curve=curves.get((d, i), []))
            for d, i in ORDERS]


def demo() -> list[dict]:
    rng = random.Random(148)
    rows = []
    for d, i in ORDERS:
        start = rng.choice([480, 540, 570, 600])
        n, cum, pts = rng.randint(60, 300), 0, []
        for m in range(start, start + n, rng.choice([1, 1, 2, 3])):
            cum += rng.choice([0, 0, 100, 200, 500])
            pts.append([f"{m // 60:02d}:{m % 60:02d}", cum])
        rows.append(dict(date=d, id_target=i, sym="DEMO.KS",
                         tag148=f"{rng.choice([0.2, 0.5, 1.0])},{rng.choice([0.5, 1, 2])}", curve=pts))
    return rows


def write_html(rows: list[dict], out: Path, title: str) -> None:
    tpl = (Path(__file__).with_name("template.html")).read_text(encoding="utf-8")
    data = json.dumps(rows, separators=(",", ":"))
    out.write_text(tpl.replace("__TITLE__", title).replace("__DATA__", data), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hdb", help="OMS historical server host:port")
    ap.add_argument("--rdb", help="OMS real-time server host:port, for today's orders")
    ap.add_argument("--today", type=dt.date.fromisoformat, default=dt.date.today(),
                    help="the date whose orders are read from the RDB (default: today)")
    ap.add_argument("--demo", action="store_true", help="fake data, no kdb")
    ap.add_argument("--out", default=str(Path(__file__).with_name("tag148_report.html")))
    a = ap.parse_args()
    if a.demo:
        rows, title = demo(), "Tag 148 orders (DEMO DATA)"
    elif a.hdb or a.rdb:
        rows, title = fetch(a.hdb, a.rdb, a.today), "Tag 148 orders"
    else:
        sys.exit("give --hdb HOST:PORT and --rdb HOST:PORT (today's orders), or --demo")
    write_html(rows, Path(a.out), title)
    missing = [f"{r['date']} {r['id_target']}" for r in rows if not r["curve"]]
    print(f"wrote {a.out}: {len(rows)} orders, {len(rows) - len(missing)} with a curve")
    if missing:
        print("  no workorder rows for:", ", ".join(missing))


if __name__ == "__main__":
    main()
