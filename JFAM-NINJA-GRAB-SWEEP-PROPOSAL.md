# Proposal: NINJA sweep to limit for JFAM baskets

**Goal:** for NINJA orders in any basket whose name contains `JFAM`, take **100% of the liquidity available up to the client limit, in one aggressive sweep**, with **no code change**: only order tags plus `fixmsg.properties` rules.

**Status:** proposal. Not yet in `config/ai.fixmsg.properties`. Test on one order first (see section 5).

---

## 1. What the trader sends

Only two things on the order:

| What | Value | Example |
|---|---|---|
| Algo | `NINJA` | `NINJA` |
| Limit price | the client limit | `25.40` |
| Tag **156** (GRAB) | `<limit>,SW,100P` | `156=25.40,SW,100P` |

The rules in section 4 add everything else automatically for JFAM + NINJA.

---

## 2. What each tag does

| Tag | Set by | Value | Meaning |
|---|---|---|---|
| **156** | trader | `<limit>,SW,100P` | **GRAB.** Three fields: **trigger price** (use the client limit: the grab fires once the market is at or inside it), **`SW`** (send to the **sweep** venue: the router picks the venues and gets the full size), **`100P`** (grab 100% of the order). |
| **1784** | rule | `1` | **Take at client limit.** The take order is priced at the client limit instead of the algo's internal working price, so it can reach every price level up to the limit. |
| **1785** | rule | order size | **Max child order size.** Set to the order's own size, so the sweep is never cut into smaller pieces, without using an arbitrary huge number. |
| **248** | rule | `1` | **Take duration (seconds).** Anything the sweep does not fill is cancelled after ~1 second, so nothing rests on the book. |

Code references:
- 156 parsing: `Parameters.java:11844` (`SW` → `grab_mode = 4`)
- Sweep venue selection: `ConcertStrategy.java:1008`, `TakeWorker.java:740`
- 1784: `ConcertStrategy.java:3534`
- 1785: `ConcertStrategy.java:3490`
- 248: `Parameters.java:3499`, `ConcertStrategy.java:3510`

---

## 3. Example behaviour

**Order:** JFAM basket, NINJA, **buy 50,000 @ limit 25.40**, `156=25.40,SW,100P`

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
3. One take order is sent: **50,000 @ 25.40** to the sweep venue.
4. The router takes every level up to 25.40: 8,000 + 12,000 + 10,000 + 5,000 = **35,000 filled**.
5. **25.41 is never touched**: it is above the limit.
6. The unfilled 15,000 on that take is **cancelled after ~1 second** (tag 248).
7. The remaining 15,000 stays on the NINJA order. *How NINJA works the leftover after the grab still needs to be checked in the test.*

"100%" means the sweep **asks** for all remaining shares. The fill is whatever is actually available up to the limit at that moment.

---

## 4. `fixmsg.properties` rules

> **The rules only apply when the order carries tag 156 with `SW` as its second field**, for example `156=25.40,SW,100P`.
> They are triggered by `_param.grab_mode() == 4`, and the only thing that sets `grab_mode` to 4 is `SW` in tag 156 (`Parameters.java:11874`).
> A JFAM NINJA order **without** 156, or with a different second field (e.g. `156=25.40,5X,100P` → grab_mode 1), is left untouched.
> 156 must still be sent by the trader: the rules do not add it.

Add at the **end** of `config/ai.fixmsg.properties`. Every matching rule is applied and the last one wins, so nothing below can overwrite these.

```
#JFAM NINJA GRAB sweep (156=<limit>,SW,...): cap = order size, take at client limit, cancel leftovers fast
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
2. **Sweep venue exists:** the log shows `setupSweep`. If no SWEEP venue is set up for that market, `SW` quietly falls back to the normal single take venue.
3. **Size not cut:** no `createWorkOrder(size_over_limit)` in the log. One further size check (`VenuePacker.computeValidOrderSize`) is not in this repo and cannot be verified from the code.
4. **Grab price accepted:** the order is not rejected with `INVALIDGRAB`. A grab price too far from the reference price (beyond `grab_price_range` bps) is rejected.
5. **Leftover handling:** what NINJA does with the unfilled shares after the grab.
6. **Amends:** if traders change the order size, check that 1785 follows the new size.
7. **Production rules source:** production may also load rules from Q (`fixmsg_table`). Make sure the lines go into the source production actually reads.
