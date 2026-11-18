"""One-off: orders tested with 9012 tag 148 -> table + cumDoneQty-per-minute charts.

    python tag148_report.py --hdb HOST:PORT --rdb HOST:PORT --vprof HOST:PORT [--today YYYY-MM-DD] [--out ...]
    python tag148_report.py --demo            # fake data, to check the page

For the orders below (read off the Teams table):
  1. target.fixmsg  -> the value of tag 148 (inside 9012: ...^148=alpha,beta[,mode]^...)
  2. workorder      -> cumDoneQty per minute, as in
         select id_target, t_gen.minute, cumDoneQty:sums make from workorder where date=d, id_target=x
     but sorted by t_gen and reduced to one point per minute (the last running total in
     that minute), make cast to long.
  3. the VPROF gateway -> the symbol's volume profile, recalibrated to the order's
     t_start -> t_end (auctions per doopen / doclose) and scaled to its size: the
     EXPECTED cumulative quantity, drawn next to the actual cumDoneQty. Same code as
     liveOrdersPOC's Order Volume Profile (vprofile.py); the profile used for date D is
     the previous business day's (built at that day's close), going back up to 5 days.
  4. target_column  -> the engine's VPCT curve, as in
         select time, cname, dvalue from target_column where date=d, id_target=x, cname like "VPCT"
     one point per minute (the last value in the minute). dvalue is read as the cumulative
     fraction of the order (values above 1.5 are taken as percent) and drawn as dvalue x size.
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vprofile  # noqa: E402  (copied from liveOrdersPOC/poll/backend/profile.py)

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
  select id_target:`long$id_target, sym, fixmsg, t_start, t_end, size:`long$size, doopen, doclose
    from target where date=d, (`long$id_target) in ids}"""
Q_TARGET_RDB = """{[ids]
  select id_target:`long$id_target, sym, fixmsg, t_start, t_end, size:`long$size, doopen, doclose
    from target where (`long$id_target) in ids}"""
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

Q_VPCT_HDB = """{[d;ids]
  w:`id_target`time xasc select id_target:`long$id_target, time, dvalue:`float$dvalue
      from target_column where date=d, (`long$id_target) in ids, cname like "VPCT";
  0!select last dvalue by id_target, minute:time.minute from w}"""
Q_VPCT_RDB = """{[ids]
  w:`id_target`time xasc select id_target:`long$id_target, time, dvalue:`float$dvalue
      from target_column where (`long$id_target) in ids, cname like "VPCT";
  0!select last dvalue by id_target, minute:time.minute from w}"""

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


def to_min(v) -> int | None:
    """kdb time / timespan / minute -> minutes of day; None when null."""
    if v is None:
        return None
    try:
        if v != v:            # NaN / NaT
            return None
    except Exception:
        pass
    if hasattr(v, "total_seconds"):
        return int(v.total_seconds() // 60)
    if hasattr(v, "hour"):
        return v.hour * 60 + v.minute
    return int(v)


def flag(v) -> bool:
    """kdb 0/1 flag; missing or null -> True (as liveOrdersPOC and core-vp)."""
    try:
        return True if v is None or v != v else bool(int(v))
    except Exception:
        return True


def expected_curve(vp, o: dict, day: dt.date) -> dict:
    """The order's expected cumulative quantity: the profile cut to its window and
    rescaled to 100% of the order (vprofile.order_profile), times its size."""
    if o.get("start") is None or o.get("end") is None:
        raise ValueError("no t_start / t_end on the order")
    full = vp.get(o["sym"], today=day)
    op = vprofile.order_profile(full, o["start"], o["end"], o["doopen"], o["doclose"])
    size = o["size"] or 0
    pts = [[to_hhmm(op["rows"][0]["start"]), 0]]
    pts += [[to_hhmm(r["end"]), round(r["cum"] * size)] for r in op["rows"]]
    return dict(expected=pts, profile_date=full["date"], v12=op["v12"],
                auctions=[a for a, k in (("open", "open_included"), ("close", "close_included")) if op[k]])


def vpct_curve(raw: list, size) -> dict:
    """[[HH:MM, dvalue], ...] -> the VPCT target as a quantity (dvalue x size).
    dvalue is a fraction of the order; a curve whose values go above 1.5 is in percent."""
    if not raw:
        return dict(vpct=None, vpct_error="no VPCT rows in target_column")
    if not size:
        return dict(vpct=None, vpct_error="no size on the order")
    scale = 100.0 if max(v for _, v in raw) > 1.5 else 1.0
    return dict(vpct=[[t, round(v / scale * size), v] for t, v in raw],
                vpct_unit="%" if scale == 100.0 else "fraction", vpct_error=None)


def connect(endpoint: str):
    import pykx as kx
    host, _, port = endpoint.rpartition(":")
    return kx.SyncQConnection(host=host, port=int(port), timeout=60.0)


def fetch(hdb: str | None, rdb: str | None, vprof: str | None, today: dt.date) -> list[dict]:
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
    info, curves, vpcts = {}, {}, {}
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
            info[(d, int(r["id_target"]))] = dict(
                sym=str(r.get("sym") or ""), tag148=tag148(r.get("fixmsg")),
                start=to_min(r.get("t_start")), end=to_min(r.get("t_end")),
                size=int(r["size"]) if r.get("size") == r.get("size") and r.get("size") is not None else None,
                doopen=flag(r.get("doopen")), doclose=flag(r.get("doclose")))
        for r in c.sort_values(["id_target", "minute"]).to_dict("records"):
            curves.setdefault((d, int(r["id_target"])), []).append(
                [to_hhmm(r["minute"]), int(r["cumDoneQty"])])
        try:   # on its own: a VPCT failure must not lose the rest of the day
            v = (h(Q_VPCT_RDB, ids) if live else h(Q_VPCT_HDB, day, ids)).pd()
        except Exception as e:
            print(f"  {d} ({where}): VPCT FAILED {type(e).__name__}: {e}")
            continue
        print(f"  {d} ({where}): {len(v)} VPCT minute points")
        for r in v.sort_values(["id_target", "minute"]).to_dict("records"):
            if r["dvalue"] == r["dvalue"]:      # skip nulls
                vpcts.setdefault((d, int(r["id_target"])), []).append(
                    [to_hhmm(r["minute"]), float(r["dvalue"])])
    for h in (h_hdb, h_rdb):
        if h is not None:
            h.close()

    vp = None
    if vprof:
        host, _, port = vprof.rpartition(":")
        vp = vprofile.VprofSource(host, int(port))
    rows = [build_row(d, i, info.get((d, i)), curves.get((d, i), []), vp, vpcts.get((d, i), []))
            for d, i in ORDERS]
    if vp is not None:
        vp.close()
    return rows


def build_row(d: str, i: int, o: dict | None, curve: list, vp, vpct_raw: list) -> dict:
    o = o or {}
    row = dict(date=d, id_target=i, sym=o.get("sym", ""), tag148=o.get("tag148"),
               start=to_hhmm(o["start"]) if o.get("start") is not None else None,
               end=to_hhmm(o["end"]) if o.get("end") is not None else None,
               size=o.get("size"), curve=curve, expected=None, profile_error=None)
    row.update(vpct_curve(vpct_raw, o.get("size")))
    if vp is None:
        row["profile_error"] = "no --vprof given"
    elif not o:
        row["profile_error"] = "order not found in target"
    else:
        try:
            row.update(expected_curve(vp, o, dt.date.fromisoformat(d)))
        except Exception as e:
            row["profile_error"] = f"{type(e).__name__}: {e}"
            print(f"  profile {d} {i} {o.get('sym')}: {row['profile_error']}")
    return row


def demo() -> list[dict]:
    rng = random.Random(148)
    vp = vprofile.MockVprof()
    rows = []
    for d, i in ORDERS:
        start = rng.choice([570, 600, 630, 780])
        end = min(start + rng.choice([90, 150, 240, 360]), 960)
        size = rng.choice([5000, 20000, 100000])
        cum, pts = 0, []
        for m in range(start, end, rng.choice([1, 2, 3])):
            if not 690 <= m < 780:                   # the simulated lunch
                cum = min(size, cum + rng.choice([0, 0, size // 300, size // 120]))
            pts.append([to_hhmm(m), cum])
        o = dict(sym="DEMO.KS", tag148=f"{rng.choice([0.2, 0.5, 1.0])},{rng.choice([0.5, 1, 2])}",
                 start=start, end=end, size=size, doopen=True, doclose=True)
        # a front-loaded target: fraction of the window elapsed, bent upwards
        a = rng.choice([0.6, 0.75, 0.9])
        raw = [[to_hhmm(m), round(((m - start) / (end - start)) ** a, 4)]
               for m in range(start, end + 1, 5)]
        rows.append(build_row(d, i, o, pts, vp, raw))
    return rows


def write_html(rows: list[dict], out: Path, title: str) -> Path:
    tpl = (Path(__file__).with_name("template.html")).read_text(encoding="utf-8")
    if "__GENERATED__" not in tpl or "vpct" not in tpl:
        sys.exit(f"{Path(__file__).with_name('template.html')} is an old template: git pull bazar")
    data = json.dumps(rows, separators=(",", ":"))
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    out = out.resolve()
    out.write_text(tpl.replace("__TITLE__", title).replace("__GENERATED__", stamp)
                   .replace("__DATA__", data), encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hdb", help="OMS historical server host:port")
    ap.add_argument("--rdb", help="OMS real-time server host:port, for today's orders")
    ap.add_argument("--vprof", help="VPROF gateway host:port, for the expected (profile) curve")
    ap.add_argument("--today", type=dt.date.fromisoformat, default=dt.date.today(),
                    help="the date whose orders are read from the RDB (default: today)")
    ap.add_argument("--demo", action="store_true", help="fake data, no kdb")
    ap.add_argument("--out", default=str(Path(__file__).with_name("tag148_report.html")))
    ap.add_argument("--no-open", action="store_true", help="do not open the page in the browser")
    a = ap.parse_args()
    if a.demo:
        rows, title = demo(), "Tag 148 orders (DEMO DATA)"
    elif a.hdb or a.rdb:
        rows, title = fetch(a.hdb, a.rdb, a.vprof, a.today), "Tag 148 orders"
    else:
        sys.exit("give --hdb HOST:PORT and --rdb HOST:PORT (today's orders), or --demo")
    out = write_html(rows, Path(a.out), title)
    missing = [f"{r['date']} {r['id_target']}" for r in rows if not r["curve"]]
    with_exp = sum(1 for r in rows if r["expected"])
    with_vpct = sum(1 for r in rows if r["vpct"])
    print(f"wrote {out}: {len(rows)} orders, {len(rows) - len(missing)} with a done curve, "
          f"{with_exp} with an expected (profile) curve, {with_vpct} with a VPCT curve")
    if with_exp < len(rows):
        # why the volume profile is missing, most common reason first
        reasons: dict[str, int] = {}
        for r in rows:
            if not r["expected"]:
                reasons[r["profile_error"] or "unknown"] = reasons.get(r["profile_error"] or "unknown", 0) + 1
        print(f"  NO expected curve for {len(rows) - with_exp} orders:")
        for why, n in sorted(reasons.items(), key=lambda kv: -kv[1]):
            print(f"    {n:3d} x {why}")
        if "no --vprof given" in reasons:
            print("  -> add --vprof VPROF_HOST:PORT to draw the volume profile")
    if not a.no_open:
        import webbrowser
        webbrowser.open(out.as_uri())
    if missing:
        print("  no workorder rows for:", ", ".join(missing))


if __name__ == "__main__":
    main()
