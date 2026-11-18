# Tag 148 report (one-off)

The 33 orders tested with 9012 tag 148 (Teams list, 10–18 Nov 2026): a table with the
value of tag 148 for each order, and a "See graph" button that opens its cumulative
done quantity per minute.

```
python tag148_report.py --hdb HDB_HOST:PORT --rdb RDB_HOST:PORT   # writes tag148_report.html
python tag148_report.py --demo                                     # fake data, to check the page
```

- Orders dated **today** (18 Nov) are read from the **RDB** (`--rdb`, no `date` column
  there), all others from the **HDB** (`--hdb`). The script stops and says which is
  missing rather than returning empty rows. `--today YYYY-MM-DD` overrides which
  date goes to the RDB (default: this machine's date).
- Tag 148 comes from `target.fixmsg`, inside 9012 (`...^148=alpha,beta[,mode]^...`).
- The curve is `cumDoneQty:sums make` from `workorder`, sorted by `t_gen`, one point per
  minute (the last running total in that minute), `make` cast to long. `make` is
  attributed to `t_gen` (when the child was created), as in the original query.
- The order list (`ORDERS` in the script) was read off a photo of the Teams table.

Needs `pykx`; works with PyKX in unlicensed mode (results are converted with `.pd()`).
