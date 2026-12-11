# MOC Estimate Haircut — implementation guide

**Goal:** a new `9012` sub-tag that cuts the algo's *estimated close volume* by a percentage, so
every close size computed from it shrinks too.

Example: `9012=MOCHC=20` → the algo plans as if the close will be **20% smaller** than the
historical estimate.

> Design only. Nothing here is implemented yet. Line numbers are from the working copy as read
> on 2026-12-11; re-check them before coding.

---

## 1. The idea in one paragraph

Code that needs "how big will the close be?" asks one of two getters in `ProfileSnapshot`:

| Getter | What it is | Who uses it |
|---|---|---|
| `evclose()` (`:888`) | The **historical estimate** of close volume, in shares. | Almost everyone: MOC reserve, max participation caps, EOD shares, ConcertStrategy fallback, CandidateRegulator, kdb `ESTMOC`. |
| `vclose()` (`:856`) | The **working copy** of the close volume, in shares. It starts equal to `evclose` (`:592`), then gets adjusted (TMX max fraction `:613`, tilt `:711`, MOC fraction override `:764`). | The scheduled / relative-OTD MOC sizing (`OrderHolder.java:518`), plus logs/kdb (`FlexOrderStream.java:2688`, `:3502`). |

So the haircut goes **inside these two getters, once each**. We do not touch each MOC sizing
formula, and every caller gets the cut value automatically.

The raw values stay available through `evcloseOrig()` / `vcloseOrig()`. `evcloseOrig()` is already
exported as `OESTMOC`, so in kdb you will see both: `OESTMOC` = before haircut, `ESTMOC` = after.

---

## 2. Template to copy: `PIWEVC`

**What `PIWEVC` does.** The name means *Prefer Imbalance-Weighted Estimated Volume at Close*.
Normally `evclose()` returns the historical estimate. With `9012=PIWEVC=1`, once the exchange
starts publishing close imbalance data, it returns a value based on the **live** data instead:

- If an imbalance weight profile is loaded for the stock: a **blend** of history and live
  (`iwvclose`, `ProfileSnapshot.java:1072`). Live size = indicative matched volume (`theov`) +
  buy imbalance + sell imbalance. The blend weight changes with time of day
  (`weightedAuctionVolume`; that class is not in this working copy).
- Otherwise: just the live indicative matched volume `theov` (`ivclose`, `:1045`).
- Before pre-close, or with no imbalance feed: the historical estimate, unchanged.

Its twin `PIWVC` (`__p_1741`) does the same for `vclose()`. Today the JP rules in
`ai.fixmsg.properties:486` turn both on for close orders.

The tag `PIWEVC` already changes `evclose()`, so the haircut follows exactly the same pattern:

| Piece | `PIWEVC` today | New haircut |
|---|---|---|
| Parser method | `__p_1742_PIWEVC` (`Parameters.java:8744`) | `__p_1879_MOCHC` |
| Field (default `-1` = not sent) | `_prefer_imbalance_weighted_evclose` | `_moc_estimate_haircut` |
| Fallback to server config | `Util.config().prefer_imbalance_weighted_evclose()` | `Util.config().moc_estimate_haircut()` |
| Where it is applied | `ProfileSnapshot.evclose()` | `evclose()` **and** `vclose()`, last step |

**How the tag gets wired:** nothing to register by hand. `Parameters.setupParamParser()`
(`Parameters.java:751`) finds every method named `__p_<id>_<KEY>` by reflection and maps both
`<id>` and `<KEY>` to it. So `9012=MOCHC=20` and `9012=1879=20` both work.

---

## 3. Steps

### Step 1 — `Parameters.java`: add the tag

Put it after `__p_1878_WOMD` (around line 10488), before `//end of internal parameters`.

```java
private double _moc_estimate_haircut = -1;
private void __p_1879_MOCHC(String val) {
    _moc_estimate_haircut = Double.parseDouble(val);
}
/** % removed from the estimated close volume. 0 = off. */
public double moc_estimate_haircut() {
    double h = _moc_estimate_haircut;
    if (h < 0) h = Util.config().moc_estimate_haircut();
    if (h < 0) return 0;
    return Math.min(h, 100);
}
```

Rules to keep:
- ID **1879** is the next free one (the highest used today is 1878, and the limit is 2000,
  `_MAXPARAMS`). Check that 1879 and the key `MOCHC` are still free. If either is already taken,
  the parser throws at startup, so you would find out straight away.
- `double`, not `int`, so `12.5` works.
- Clamp to `[0, 100]`. A value of 100 means "assume no close"; anything above would go negative.

### Step 2 — `AlgoConfig.java`: server-wide default

Add a field and getter next to `_prefer_imbalance_weighted_evclose` (`AlgoConfig.java:1465`):

```java
private double _moc_estimate_haircut = 0;   // 0 = off
public double moc_estimate_haircut() { return _moc_estimate_haircut; }
```

and load it the same way the neighbouring `prefer_imbalance_weighted_*` fields are loaded.

> ⚠️ This working copy of `AlgoConfig.java` has the fields but not their getters/loading code
> (there is an `AlgoConfig.java.partial.bak`). Copy whatever `prefer_imbalance_weighted_evclose`
> does in the full file.

Optional: add `moc_estimate_haircut=0` to `config/ai.server.properties` so the default is visible.

### Step 3 — `ProfileSnapshot.java`: apply the cut to `evclose()`

Replace `evclose()` (`ProfileSnapshot.java:888-896`):

```java
public double evclose() {
    double v = this._evclose;
    if (this._sysorder.parameters().prefer_imbalance_weighted_evclose() > 0) {
        if (this._moc_imbalance_weight_profile != null && this._moc_imbalance_weight_profile.hasData()) {
            v = this.iwvclose(this._evclose);
        } else {
            v = this.ivclose(this._evclose);
        }
    }
    return applyMocHaircut(v);
}

private double applyMocHaircut(double v) {
    double h = this._sysorder.parameters().moc_estimate_haircut();
    if (h <= 0) return v;
    return v * (1.0 - h / 100.0);
}
```

The haircut is applied **last**, after any imbalance weighting. Leave `evcloseOrig()` alone.

### Step 4 — apply the same cut to `vclose()`

Replace `vclose()` (`ProfileSnapshot.java:856-864`) the same way:

```java
public double vclose() {
    double v = this._vclose;
    if (this._sysorder.parameters().prefer_imbalance_weighted_vclose() > 0) {
        if (this._moc_imbalance_weight_profile != null && this._moc_imbalance_weight_profile.hasData()) {
            v = this.iwvclose(this._vclose);
        } else {
            v = this.ivclose(this._vclose);
        }
    }
    return applyMocHaircut(v);
}
```

Leave `vcloseOrig()` and the private field `_vclose` alone.

**Why we also cut `vclose()`.** Scheduled algos and relative-OTD child algos (for example VWAP)
size their MOC in `OrderHolder.java:512-533` from `vclose()`, not from `evclose()`:

```java
double moc = (double)wsize * p.vclose() / v12;      // the MOC size
pr = __order.adjustedMaxPartLevel();
if (pr > 0.0) moc = Math.min(moc, p.evclose() * pr * 0.01);   // only a cap
```

If only `evclose()` were cut:

1. **Orders with no participation level would ignore the tag.** The `evclose()` line is only a
   cap, and it only runs when a max or target participation is set. Without one, the MOC size
   comes entirely from `vclose()`, so `MOCHC=20` would do nothing. The trader would send the tag
   and see no change.
2. **Orders with a participation level would get it only sometimes.** The cut would only show
   when the cap is the smaller of the two numbers, so the result would depend on the order's
   size. It would be hard to explain to the desk.
3. **kdb would disagree with itself.** `ESTMOC` would show the cut while `vclose` / `pvclose`
   (`FlexOrderStream.java:2688`, `:3502`) would not.

Cutting both getters makes the rule simple: *every* MOC size in every algo uses an estimate that
is X% smaller.

**Why in the getter and not in the field `_vclose`.** The field is also used inside
`setVolumeFrac()` to split the day into continuous vs close (`v12 -= this._vclose`,
`ProfileSnapshot.java:761`), and it is reset from `_evclose` each time the profile is rebuilt
(`:592`). Changing the field would change the whole day's volume curve, and could apply the cut
twice. Changing only the getter cuts the number the MOC sizing reads and nothing else.

### Step 5 — logging

When the haircut is active, log it once per order (not on every `evclose()` call, because it is
called a lot). A good place is where `ESTMOC`/`OESTMOC` are exported
(`FlexOrderStream.java:5999-6000`):

```java
log.info("moc haircut:", sysorder.id(), p.parameters().moc_estimate_haircut(), p.evcloseOrig(), p.evclose());
```

Optionally export the percentage itself: `sendParamPortSym(__sysorder, "MOCHC", haircut);`.

### Step 6 — enable by rule (optional)

Like any `9012` tag, it can be pushed by `config/ai.fixmsg.properties`, e.g.:

```
9012=MOCHC=20 :: compositeExchangeCode=JP, doClose>0
```

---

## 4. What changes for the trader (side effects)

Cutting the estimated close makes the algo think the close is smaller. In practice:

1. **Smaller MOC reserve.** All `% of estimated close` sizing shrinks (`moc_rate_type` 0/5,
   `OrderHolder.java:376`, `:538-540`, `:216`).
2. **More traded in continuous.** Code that does "total volume − close" sees a bigger continuous
   part (`FlexOrderStream.java:2370`, `:2437`). So the shares no longer reserved for the close go
   to continuous trading. That is usually the point, but say so to the desk.
3. **Scheduled / relative-OTD algos (VWAP and similar) reserve less for the close**, with or
   without a participation level, because `vclose()` is cut too (`OrderHolder.java:518`).
4. **Participation caps get tighter.** Anything like `evclose * maxpart` caps the close order
   lower (`OrderHolder.java:216`, `:522-526`, `ABSStrategy.java:604`).
5. **Not affected:** the live auction imbalance. In `ConcertStrategy` the real indicative volume
   (`theov`) is used when available; the haircut only hits the historical fallback
   (`ConcertStrategy.java:2147`, `:2898`, `:2937-2947`). The no-argument `ivclose()` also still
   returns the raw live value.
6. **Not affected:** the continuous volume curve itself, because the private field `_vclose` is
   not changed (see Step 4).
7. **Not affected:** `DualCloseWorker` (uses its own north/south estimates,
   `DualCloseWorker.java:162`).
8. **Orders where `size <= mocEst()`** are treated as close-only (`FlexOrderStream.java:6331`). A
   smaller estimate can move an order out of that case. Worth one test.

---

## 5. Open questions (decide before coding)

**A. Cut `vclose()` too?** **Decided: yes** (Step 4).

**B. Should the cut also apply when the estimate comes from the live imbalance
(`PIWEVC=1`)?** The proposal above says yes (cut is applied last). If the desk trusts the live
imbalance more than history, apply the cut only to the raw `_evclose` instead:
`applyMocHaircut(this._evclose)` before weighting, or skip it when weighting is on.

**C. Can it change mid-order?** With the design above, an amend that resends `9012=MOCHC=…`
changes the estimate immediately, but sizes already fixed (e.g. `opeMocFinal()`, already-sent MOC
child) will not shrink by themselves. Decide whether that is acceptable or whether a re-size
should be triggered.

**D. Same feature for the open auction?** Not in this change. Proposal written separately in
[MOO-ESTIMATE-HAIRCUT-PROPOSAL.md](MOO-ESTIMATE-HAIRCUT-PROPOSAL.md).

---

## 6. Test checklist

- [ ] Startup log shows `map sid to nid: MOCHC 1879` (no "already exist" exception).
- [ ] No tag → `ESTMOC == OESTMOC` (behaviour unchanged).
- [ ] `MOCHC=20` → `ESTMOC ≈ 0.8 × OESTMOC` in kdb.
- [ ] `MOCHC=0`, `MOCHC=100`, `MOCHC=150` (clamped to 100), `MOCHC=-5` (treated as off).
- [ ] `moc_rate_type=0` order: MOC child size drops by ~20%.
- [ ] `PIWEVC=1` + `MOCHC=20`: cut applied after weighting (or as decided in B).
- [ ] `PIWVC=1` + `MOCHC=20`: `vclose()` cut applied after weighting.
- [ ] Scheduled / relative-OTD order **with no participation level**: `<MOCFirst>` log shows a
      MOC ~20% smaller, and `pvclose` in kdb is cut too.
- [ ] Same order: the continuous schedule (`v12`) is unchanged apart from the shares moved out of
      the close.
- [ ] Order with live imbalance in ConcertStrategy: live `theov` is not cut.

---

## 7. Files touched (summary)

| File | Change |
|---|---|
| `Parameters.java` | new field + `__p_1879_MOCHC` + `moc_estimate_haircut()` |
| `AlgoConfig.java` | new config default `moc_estimate_haircut` |
| `ProfileSnapshot.java` | `evclose()` and `vclose()` call new `applyMocHaircut()` |
| `FlexOrderStream.java` | one log line (+ optional `MOCHC` export) |
| `config/ai.server.properties` | optional default `moc_estimate_haircut=0` |
| `config/ai.fixmsg.properties` | optional rules that set `9012=MOCHC=…` |
