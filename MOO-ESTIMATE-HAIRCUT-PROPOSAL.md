# Proposal — MOO Estimate Haircut (open auction)

**Status:** proposal only. Not part of the MOC haircut change. Read
[MOC-ESTIMATE-HAIRCUT.md](MOC-ESTIMATE-HAIRCUT.md) first: this is the same idea applied to the
open auction, and it reuses the same code.

Example: `9012=MOOHC=20` → the algo plans as if the open auction will be **20% smaller** than the
historical estimate.

> Line numbers are from the working copy as read on 2026-12-11.

---

## 1. Why it is almost a copy of the MOC version

The open has the same structure as the close in `ProfileSnapshot`:

| Close (MOC) | Open (MOO) | Notes |
|---|---|---|
| `evclose()` `:888` | `evopen()` `:870` | historical estimate, shares |
| `vclose()` `:856` | `vopen()` `:816` | working copy, shares |
| `evcloseOrig()` | `evopenOrig()` | raw value, kept untouched |
| `PIWEVC` (1742) / `PIWVC` (1741) | `PIWEVO` (1773) / `PIWVO` (1772) | imbalance-weighted variants |
| kdb `ESTMOC` / `OESTMOC` | kdb `ESTMOO` / `OESTMOO` (`FlexOrderStream.java:5993-5994`) | before/after already exported |

So the plan is: new tag `MOOHC`, cut applied as the last step of `evopen()` and `vopen()`.

---

## 2. The one real difference: after the open, use the real number

For the close, the estimate is used until the auction happens. For the open, the auction happens
in the morning and the algo keeps running all day. After that, the **actual** open volume is
known (`avopen()`).

The imbalance code already handles this: once `stock().opened()` is true, `ivopen()` and
`iwvopen()` return `avopen()`, the real value (`ProfileSnapshot.java:923-925`, `:968-970`).

**Proposal: apply the MOO haircut only while the stock has not opened.** After the open there
is nothing to estimate, and cutting an estimate that is still read by day-volume code
(`vall += evopen()`, `FlexOrderStream.java:2358`, `:2408`, `:14522`; `val1 += evopen()`, `:5990`)
would only distort the continuous schedule for the rest of the day.

---

## 3. Steps

### Step 1 — `Parameters.java`

Next free ID after the MOC tag (1879) is **1880**. Re-check it is free.

```java
private double _moo_estimate_haircut = -1;
private void __p_1880_MOOHC(String val) {
    _moo_estimate_haircut = Double.parseDouble(val);
}
/** % removed from the estimated open auction volume. 0 = off. */
public double moo_estimate_haircut() {
    double h = _moo_estimate_haircut;
    if (h < 0) h = Util.config().moo_estimate_haircut();
    if (h < 0) return 0;
    return Math.min(h, 100);
}
```

### Step 2 — `AlgoConfig.java`

Server default `moo_estimate_haircut = 0` (off), loaded like `prefer_imbalance_weighted_evopen`.

### Step 3 — `ProfileSnapshot.java`

Make the MOC helper generic so both auctions share it:

```java
private static double applyHaircut(double v, double pct) {
    if (pct <= 0) return v;
    return v * (1.0 - pct / 100.0);
}

private double applyMooHaircut(double v) {
    if (this._sysorder.stock().opened()) return v;          // real volume known: no cut
    return applyHaircut(v, this._sysorder.parameters().moo_estimate_haircut());
}
```

(`applyMocHaircut` from the MOC change becomes a one-line call to `applyHaircut` too.)

Then wrap the end of `evopen()` and `vopen()` exactly like the close:

```java
public double evopen() {
    double v = this._evopen;
    if (this._sysorder.parameters().prefer_imbalance_weighted_evopen() > 0) {
        if (this._moo_imbalance_weight_profile != null && this._moo_imbalance_weight_profile.hasData()) {
            v = this.iwvopen(this._evopen);
        } else {
            v = this.ivopen(1, this._evopen);
        }
    }
    return applyMooHaircut(v);
}
```

`vopen()` is the same, with `_vopen` and `prefer_imbalance_weighted_vopen()`. Leave
`evopenOrig()`, `avopen()` and the fields `_evopen` / `_vopen` alone.

**Why `vopen()` too:** same reason as `vclose()` in the MOC doc. Scheduled algos size the MOO
from `vopen()` (`OrderHolder.java:422`), and `evopen()` there is only a cap that runs when a max
participation is set (`:426`). Without cutting `vopen()`, most scheduled orders would ignore the
tag. `ConcertStrategy.java:6330` also reads `vopen()` before blending it with the live `ivopen()`.

### Step 4 — logging

Log once per order next to the `ESTMOO` / `OESTMOO` export (`FlexOrderStream.java:5992-5995`),
which already runs only before the open:

```java
log.info("moo haircut:", __sysorder.id(), haircut, p.evopenOrig(), p.evopen());
```

---

## 4. What changes for the trader

1. **Smaller MOO reserve** for scheduled algos (`OrderHolder.java:422-426`) and the OPE VWAP-tilt
   open size (`OrderHolder.java:194-198`).
2. **More traded in continuous right after the open**, since less is planned for the auction.
3. **ConcertStrategy** historical fallback (`:2145`) is cut. Live `theov` and the no-argument
   `ivopen()` are not.
4. **After the open, nothing changes**: real open volume is used as today.

---

## 5. Open questions

**A. Afternoon open (`evpmopen()`, `ESTMOOPM`)** — the second open after the lunch break (JP,
HK, China). Proposal: **not covered** by `MOOHC`. Add a separate `MOOPMHC` later if the desk
asks. Keeping them apart avoids cutting an auction nobody meant to cut.

**B. `moo_rate_type`** — type 3 is "rate relative to historical volume"
(`Parameters.java:13723`). Check that it reads `evopen()`; if it reads another source, the tag
will not reach it.

**C. Apply after imbalance weighting (`PIWEVO=1`)?** Same choice as question B in the MOC doc.
Keep the two consistent.

**D. Amend mid-morning** — sizes already fixed (`opeMooFinal()`) will not shrink by themselves.

---

## 6. Test checklist

- [ ] Startup log: `map sid to nid: MOOHC 1880`.
- [ ] No tag → `ESTMOO == OESTMOO`.
- [ ] `MOOHC=20` before open → `ESTMOO ≈ 0.8 × OESTMOO`; `<MOOFirst>` size ~20% smaller.
- [ ] Scheduled order with **no** participation level → MOO still cut (via `vopen()`).
- [ ] After the open → `evopen()` / `vopen()` return the same value as without the tag.
- [ ] Afternoon open (`ESTMOOPM`) unchanged.
- [ ] `MOOHC` and `MOCHC` on the same order → each auction cut by its own %.

---

## 7. Files touched

| File | Change |
|---|---|
| `Parameters.java` | `__p_1880_MOOHC` + `moo_estimate_haircut()` |
| `AlgoConfig.java` | default `moo_estimate_haircut` |
| `ProfileSnapshot.java` | shared `applyHaircut()`, `applyMooHaircut()`; `evopen()` and `vopen()` call it |
| `FlexOrderStream.java` | one log line |
