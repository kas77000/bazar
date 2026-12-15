# Proposal: NINJA sweep to limit for JFAM baskets

**Goal:** for NINJA orders in any basket whose name contains `JFAM`, take **100% of the liquidity available up to the client limit, in one aggressive sweep**, with **no code change**: only order tags plus `fixmsg.properties` rules.

**Status:** proposal, checked against the code (section 6). Not yet in `config/ai.fixmsg.properties`. Test on one order first (section 5).

---

## 1. What the trader sends

| What | Value | Example |
|---|---|---|
| Algo | `NINJA` | `NINJA` |
| Limit price | the client limit | `25.40` |
| Tag **156** (GRAB) | `<limit>,SW,0,1` | `156=25.40,SW,0,1` |

The rules in section 4 add everything else automatically for JFAM + NINJA.

> **Do not use `100P` with `SW`.** With `SW`, the third field is read as a **number of shares**, not a percentage. `100P` is stored as `1.0` and becomes **1 share** (`Parameters.java:11864-11874`, `CandidateProcessor.java:3492-3494`). Use `0`, which means "all remaining shares".

---

## 2. What each tag does

### Tag 156 (sent by the trader): `<limit>,SW,0,1`

| Field | Value | Meaning |
|---|---|---|
| 1. Trigger price | `<limit>` | The grab fires once the market is at or inside this price. Use the client limit. |
| 2. Quote size / mode | `SW` | Send to the **sweep** venue: the router picks the venues and gets the full size. Sets `grab_mode = 4`. |
| 3. Shares | `0` | `0` = **all remaining shares** (`CandidateProcessor.java:3494`). |
| 4. Aggression | `1` | Grab price = trigger price. The default `0` would price the grab at the **best ask only** (`CandidateProcessor.java:3591`). |

### Tags added by the rules

| Tag | Value | Meaning |
|---|---|---|
| **1784** | `1` | **Take at client limit.** The take order is priced at the client limit (`ConcertStrategy.java:3534`). Applies to the sweep because SWEEP counts as a take level (`AggressionLevel.java:92`). |
| **1785** | order size | **Max child order size.** Set to the order's own size, so the sweep is never cut into smaller pieces (`ConcertStrategy.java:3490-3499`). |
| **248** | `1` | **Take duration (seconds).** The sweep is an IOC-type order (`AggressionLevel.java:98`), so its lifetime is set to 248 (`ConcertStrategy.java:3507-3510`): anything unfilled is cancelled after ~1 second. |

1784 and field 4 of 156 both put the price at the limit. Keeping both means the sweep still goes to the limit if one of them is missing.

---

## 3. Example behaviour

**Order:** JFAM basket, NINJA, **buy 50,000 @ limit 25.40**, `156=25.40,SW,0,1`

**Ask side of the book (all venues):**

| Price | Shares |
|---|---|
| 25.36 | 8,000 |
| 25.37 | 12,000 |
| 25.39 | 10,000 |
| 25.40 | 5,000 |
| 25.41 | 20,000 |

**What happens:**

1. The rules add `1785=50000^1784=1^248=1`.
2. Best ask (25.36) is at or inside 25.40, so **the grab triggers**.
3. Grab size = all remaining = 50,000. Grab price = 25.40.
4. One take order is sent: **50,000 @ 25.40** to the sweep venue.
5. The router takes every level up to 25.40: 8,000 + 12,000 + 10,000 + 5,000 = **35,000 filled**.
6. **25.41 is never touched**: it is above the limit.
7. The unfilled 15,000 on that take is **cancelled after ~1 second** (tag 248).
8. The remaining 15,000 stays on the NINJA order. *How NINJA works the leftover after the grab still needs to be checked in the test.*

"100%" means the sweep **asks** for all remaining shares. The fill is whatever is actually available up to the limit at that moment.

---

## 4. `fixmsg.properties` rules

> **The rules only apply when the order carries tag 156 with `SW` as its second field**, for example `156=25.40,SW,0,1`.
> They are triggered by `_param.grab_mode() == 4`, and the only thing that sets `grab_mode` to 4 is `SW` in tag 156 (`Parameters.java:11874`).
> A JFAM NINJA order **without** 156, or with a different second field (e.g. `156=25.40,5X,0`), is left untouched.
> 156 must still be sent by the trader: the rules do not add it.

Add at the **end** of `config/ai.fixmsg.properties`. Every matching rule is applied and the last one wins, so nothing below can overwrite these.

```
#JFAM NINJA GRAB sweep (156=<limit>,SW,0,1): cap = order size, take at client limit, cancel leftovers fast
9012=1785=<js>"" + _param.size() </js> :: algorithm=NINJA, basket~.*JFAM.*, <js> _param.grab_mode() == 4 </js>, tag9012(1785)=null
9012=1784=1 :: algorithm=NINJA, basket~.*JFAM.*, <js> _param.grab_mode() == 4 </js>, tag9012(1784)=null
9012=248=1 :: algorithm=NINJA, basket~.*JFAM.*, <js> _param.grab_mode() == 4 </js>, tag9012(248)=null
```

**How the conditions work:**

| Condition | Meaning |
|---|---|
| `algorithm=NINJA` | NINJA only (not ICENINJA). Use `NINJA^ICENINJA` to include both. |
| `basket~.*JFAM.*` | Basket name **contains** `JFAM` (e.g. `JFAM`, `JFAM_20261215`, `XJFAM1`). Write `.*JFAM.*`, not `JFAM*`. |
| `<js> _param.grab_mode() == 4 </js>` | The order came with `156=...,SW,...`. |
| `tag9012(X)=null` | Only if the trader did not already send that tag, so a manual value wins. |

The cheap conditions come first, so the JavaScript only runs for JFAM + NINJA orders.

---

## 5. Before go-live: checks on one test order

1. **Rules fired:** the `CombinedFixMsg` log line shows `1785=<order size>^1784=1^248=1`. A non-JFAM or non-NINJA order must **not** show them.
2. **Sweep venue exists:** the log must **not** show `no SWEEP venue for <order>`. If there is no SWEEP venue for the market, `SW` falls back to the normal single take venue. **Also:** with no SWEEP venue *and* only one take venue, `getOneSweepVenue` reads an empty array (`TakeWorker.java:562-563`) and would throw an error. Confirm the SWEEP venue is set up before using this on a market.
3. **Grab size:** the `<before issuing grab goal:` log line shows `size:` equal to the remaining shares, not 1.
4. **Grab price:** the `<calcGrabPrice>` log line shows `grab_price:` equal to the limit.
5. **Grab fired at all:** the grab trigger check (`Statics.checkGrabChance`) is **not in this repo**. It may also need enough size shown at the best price (`grab_qs`, which falls back to `grab_quote_size_default` for `SW`). Watch for the `GrabPriceReached` alert.
6. **Size not cut:** no `createWorkOrder(size_over_limit)` in the log. One further size check (`VenuePacker.computeValidOrderSize`) is not in this repo.
7. **Grab price accepted:** the order is not rejected with `INVALIDGRAB` (grab price too far from the reference price, beyond `grab_price_range` bps).
8. **`0` shares works end to end:** the code that marks a grab as done is not in this repo. Check the grab is not marked done before it sends. If it is, put the order size in the third field instead of `0`.
9. **Leftover handling:** what NINJA does with the unfilled shares after the grab.
10. **Amends:** if traders change the order size, check that 1785 follows the new size.
11. **Production rules source:** production may also load rules from Q (`fixmsg_table`). Make sure the lines go into the source production actually reads.

---

## 6. Code check summary

| Step | Verified in code | Where |
|---|---|---|
| Tag 156 is parsed **before** the rules run, so `grab_mode() == 4` works in a rule | Yes | `Parameters.java:11286` then `11338` |
| `_param.size()` is the order size when the rules run | Yes | set in the constructor, `Parameters.java:950-975` |
| Rules can compute a value with `<js>` | Yes | `FixMsgConfig.java:150-164`; existing use at `ai.fixmsg.properties:622` |
| `SW` → grab_mode 4 → sweep venue set up and used | Yes | `Parameters.java:11874`, `ConcertStrategy.java:1008`, `TakeWorker.java:740` |
| Third field `0` = all remaining shares; `100P` = 1 share | Yes | `CandidateProcessor.java:3492-3494` |
| Fourth field `1` = grab priced at the trigger price | Yes | `CandidateProcessor.java:3591` |
| 1784 prices the sweep at the client limit | Yes | `ConcertStrategy.java:3534`, `AggressionLevel.java:92` |
| 1785 is the per-order size cap | Yes | `ConcertStrategy.java:3490-3499` |
| 248 sets the sweep's lifetime (IOC-type) | Yes | `AggressionLevel.java:98`, `ConcertStrategy.java:3507-3510` |
| Grab trigger condition | **Not in repo** | `Statics.checkGrabChance` |
| Grab "done" logic with `0` shares | **Not in repo** | order info class |
| Final size validation | **Not in repo** | `VenuePacker.computeValidOrderSize` |
