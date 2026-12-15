# Proposal: NINJA sweep to limit for JFAM baskets

**Goal:** for NINJA orders in any basket whose name contains `JFAM`, take **100% of the liquidity available up to the client limit, in one aggressive take**, with **no code change**: only order tags, `fixmsg.properties` rules, and (for fragmented markets) one venue-table row.

**Status:** proposal, checked against the code (section 8). Not yet in `config/ai.fixmsg.properties`. Test on one order first (section 7).

---

## 1. Two options, chosen per market

| | **Option A: sweep venue** | **Option B: normal take venue** |
|---|---|---|
| For | **Fragmented** markets (several lit venues) | **Single-exchange** markets |
| Tag 156 | `<limit>,SW,0,1` | `<limit>,0,0,1` |
| Where the take goes | the SWEEP venue: a router that takes every venue up to the limit | the market's normal take venue: one exchange, which holds the whole book |
| Venue setup | **needs a SWEEP row in the venue table** (section 5) | none |
| grab_mode | 4 | 1 |

Which option for which market: section 6.

> **Never send `SW` in a market without a SWEEP venue.** With no SWEEP venue:
> - if the market has **one** normal take venue, `getOneSweepVenue` reads an empty list and **throws an error** (`TakeWorker.java:562-563`): the grab is never sent;
> - if it has **several**, it falls back to **one** of them, picked at random: no sweep.

---

## 2. What the trader sends

| What | Option A (fragmented) | Option B (single exchange) |
|---|---|---|
| Algo | `NINJA` | `NINJA` |
| Limit price | client limit, e.g. `25.40` | client limit, e.g. `25.40` |
| Tag 156 | `156=25.40,SW,0,1` | `156=25.40,0,0,1` |

The rules in section 4 add everything else automatically for JFAM + NINJA.

> **Do not use `100P`.** In both options the third field is read as a **number of shares**. `100P` becomes `1.0`, which is **1 share** (`Parameters.java:11864-11874`, `CandidateProcessor.java:3492-3494`). Use `0`, which means "all remaining shares".

---

## 3. What each tag does

### Tag 156 (sent by the trader)

| Field | Option A | Option B | Meaning |
|---|---|---|---|
| 1. Trigger price | `<limit>` | `<limit>` | The grab fires once the market is at or inside this price. Use the client limit. |
| 2. Quote size / mode | `SW` | `0` | `SW` = send to the **sweep** venue (grab_mode 4). `0` = plain grab to the normal take venue (grab_mode 1), with no quote-size setting of its own. |
| 3. Shares | `0` | `0` | `0` = **all remaining shares** (`CandidateProcessor.java:3494`). |
| 4. Aggression | `1` | `1` | Grab price = trigger price. The default `0` would price the grab at the **best ask only** (`CandidateProcessor.java:3591`). |

### Tags added by the rules (both options)

| Tag | Value | Meaning |
|---|---|---|
| **1784** | `1` | **Take at client limit.** The take order is priced at the client limit (`ConcertStrategy.java:3534`). SWEEP and TAKE both count as take levels (`AggressionLevel.java:92`). |
| **1785** | order size | **Max child order size.** Set to the order's own size, so the take is never cut into smaller pieces (`ConcertStrategy.java:3490-3499`). |
| **248** | `1` | **Take duration (seconds).** SWEEP and TAKE orders are IOC-type (`AggressionLevel.java:98`), so their lifetime is set to 248 (`ConcertStrategy.java:3507-3510`): anything unfilled is cancelled after ~1 second. |

1784 and field 4 of 156 both put the price at the limit. Keeping both means the take still goes to the limit if one of them is missing.

### Example behaviour

**Order:** JFAM basket, NINJA, **buy 50,000 @ limit 25.40**

**Ask side of the book:**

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
4. One take order is sent: **50,000 @ 25.40**, to the SWEEP venue (Option A) or to the exchange (Option B).
5. It takes every level up to 25.40: 8,000 + 12,000 + 10,000 + 5,000 = **35,000 filled**.
6. **25.41 is never touched**: it is above the limit.
7. The unfilled 15,000 on that take is **cancelled after ~1 second** (tag 248).
8. The remaining 15,000 stays on the NINJA order. *How NINJA works the leftover after the grab still needs to be checked in the test.*

In Option A the book above is the whole market across venues. In Option B it is the one exchange, which in a single-exchange market is the whole market.

"100%" means the take **asks** for all remaining shares. The fill is whatever is actually available up to the limit at that moment.

---

## 4. `fixmsg.properties` rules

> **The rules only apply when the order carries tag 156 in one of the two forms above.**
> - Option A is recognised by `grab_mode() == 4`, set only by `SW` in tag 156 (`Parameters.java:11874`).
> - Option B is recognised by `grab_mode() == 1` **and** a second field of exactly `0`, so other JFAM NINJA grabs (for example `156=25.40,5X,...`) are left untouched.
> - 156 must still be sent by the trader: the rules do not add it.

Add at the **end** of `config/ai.fixmsg.properties`. Every matching rule is applied and the last one wins, so nothing below can overwrite these.

```
#JFAM NINJA GRAB take to limit. Option A: 156=<limit>,SW,0,1  Option B: 156=<limit>,0,0,1
#Adds: cap = order size, take at client limit, cancel leftovers fast
9012=1785=<js>"" + _param.size() </js> :: algorithm=NINJA, basket~.*JFAM.*, <js> _param.grab_mode() == 4 || (_param.grab_mode() == 1 && "0".equals(_param.grab_quotesize_str())) </js>, tag9012(1785)=null
9012=1784=1 :: algorithm=NINJA, basket~.*JFAM.*, <js> _param.grab_mode() == 4 || (_param.grab_mode() == 1 && "0".equals(_param.grab_quotesize_str())) </js>, tag9012(1784)=null
9012=248=1 :: algorithm=NINJA, basket~.*JFAM.*, <js> _param.grab_mode() == 4 || (_param.grab_mode() == 1 && "0".equals(_param.grab_quotesize_str())) </js>, tag9012(248)=null
```

**How the conditions work:**

| Condition | Meaning |
|---|---|
| `algorithm=NINJA` | NINJA only (not ICENINJA). Use `NINJA^ICENINJA` to include both. |
| `basket~.*JFAM.*` | Basket name **contains** `JFAM` (e.g. `JFAM`, `JFAM_20261215`, `XJFAM1`). Write `.*JFAM.*`, not `JFAM*`. |
| `_param.grab_mode() == 4` | Option A: the order came with `156=...,SW,...`. |
| `_param.grab_mode() == 1 && "0".equals(_param.grab_quotesize_str())` | Option B: the order came with `156=...,0,...`. `grab_quotesize_str()` is the trimmed, upper-case second field (`Parameters.java:11854`, `15577`). |
| `tag9012(X)=null` | Only if the trader did not already send that tag, so a manual value wins. |

The cheap conditions come first, so the JavaScript only runs for JFAM + NINJA orders.

---

## 5. Option A only: setting up a SWEEP venue

Venues are loaded from kdb, not from a properties file:

- The server reads `venue_table: f_venues[]` (`config/ai.server.properties:133`) from the security-master kdb (`ExchangeMaster.java:398`).
- `f_venues` selects from `d_venues` where `sbroker` is empty or `AB` (`kdb/blp_lib.q:185-190`).
- Each row's `aggression` column puts the venue in a level. The SWEEP list is every venue with `aggression = SWEEP` that trades the stock's market (`ExchangeMaster.java:997-1023`).

**Add one row per fragmented market** to `d_venues`. Copy an existing TAKE row for that market, then change:

| Column | Value |
|---|---|
| `aggression` | `SWEEP` |
| `fixid` | the FIX destination of the broker's sweep / smart-router route for that market |
| `id` | a new venue id (for example the TAKE row's id with a `-SWEEP` suffix) |
| `sbroker` | empty or `AB` (any other value is filtered out) |
| `weight` | greater than 0 |
| `tradable_code` | the market's exchange code (keep the TAKE row's value) |

**Then:**

1. **Restart the AI server.** The venue lists are built once at start-up (`ExchangeMaster.java:231`).
2. **Check the start-up log:** the line `SWEEP: <venue ids>` must list the new venue.
3. **No automatic fallback:** `SWEEP` has no backup level (`AggressionLevel.java:55`). It is either set up for a market or it is not.
4. Check with the routing / connectivity team that the `fixid` destination really sweeps every venue at or inside the limit price.

---

## 6. APAC markets: fragmented or not

From general market structure knowledge (not from this code base). **Confirm against the venue table:** if a market has **more than one TAKE venue** in `d_venues`, treat it as fragmented.

| Code | Market | Lit venues | Fragmented? | Option |
|---|---|---|---|---|
| **JP** | Japan | TSE + PTS (Japannext, Cboe Japan, ODX) | **Yes** | **A** |
| **AU** | Australia | ASX + Cboe Australia | **Yes** | **A** |
| **IN** | India | NSE (IS) + BSE (IB), most large stocks on both | **Yes** | **A**. An order routed to BSE cannot hit NSE offers (see AI3-APAC-MARKET-LIMITATIONS, IN-8) |
| **KS** | Korea | KRX + Nextrade (ATS, live since March 2025) | **Yes**, if Nextrade is connected | **A** if a Nextrade venue is in `d_venues`, else **B** |
| **HK** | Hong Kong | HKEX only (broker dark pools aside) | No | **B** |
| **CH / C1 / C2** | China A-shares | SSE or SZSE, one per stock | No | **B** |
| **TT** | Taiwan | TWSE or TPEx, one per stock | No | **B** |
| **SP** | Singapore | SGX | No | **B** |
| **MK** | Malaysia | Bursa Malaysia | No | **B** |
| **TB** | Thailand | SET | No | **B** |
| **IJ** | Indonesia | IDX | No | **B** |
| **PM** | Philippines | PSE | No | **B** |
| **NZ** | New Zealand | NZX | No | **B** |

Dark pools and broker crossing exist in several markets (for example HK, JP and AU). Neither option reaches them: both send to lit venues only.

---

## 7. Before go-live: checks on one test order

Run one test per option, and one per market where Option A is used.

1. **Rules fired:** the `CombinedFixMsg` log line shows `1785=<order size>^1784=1^248=1`. A non-JFAM or non-NINJA order must **not** show them.
2. **Option A, sweep venue found:** the log must **not** show `no SWEEP venue for <order>`, and `<exchangesByAggression> ... SWEEP, returns` must list the venue.
3. **Grab size:** the `<before issuing grab goal:` log line shows `size:` equal to the remaining shares, not 1.
4. **Grab price:** the `<calcGrabPrice>` log line shows `grab_price:` equal to the limit.
5. **Grab fired at all:** the grab trigger check (`Statics.checkGrabChance`) is **not in this repo**. It may need enough size shown at the best price (`grab_qs`, which falls back to `grab_quote_size_default` for both `SW` and `0`). Watch for the `GrabPriceReached` alert.
6. **Size not cut:** no `createWorkOrder(size_over_limit)` in the log. One further size check (`VenuePacker.computeValidOrderSize`) is not in this repo.
7. **Grab price accepted:** the order is not rejected with `INVALIDGRAB` (grab price too far from the reference price, beyond `grab_price_range` bps).
8. **`0` shares works end to end:** the code that marks a grab as done is not in this repo. Check the grab is not marked done before it sends. If it is, put the order size in the third field instead of `0`.
9. **Leftover handling:** what NINJA does with the unfilled shares after the grab.
10. **Amends:** if traders change the order size, check that 1785 follows the new size.
11. **Production rules source:** production may also load rules from Q (`fixmsg_table`). Make sure the lines go into the source production actually reads.

---

## 8. Code check summary

| Step | Verified in code | Where |
|---|---|---|
| Tag 156 is parsed **before** the rules run, so `grab_mode()` works in a rule | Yes | `Parameters.java:11286` then `11338` |
| `_param.size()` is the order size when the rules run | Yes | set in the constructor, `Parameters.java:950-975` |
| Rules can compute a value with `<js>` | Yes | `FixMsgConfig.java:150-164`; existing use at `ai.fixmsg.properties:622` |
| `SW` → grab_mode 4 → sweep venue set up and used | Yes | `Parameters.java:11874`, `ConcertStrategy.java:1008`, `TakeWorker.java:740` |
| Second field `0` → grab_mode 1 → normal take venue | Yes | `Parameters.java:11864-11871`, `TakeWorker.java:743-744` |
| No SWEEP venue + one take venue → error; several → one random venue | Yes | `TakeWorker.java:560-566` |
| SWEEP venues come from the kdb venue table, built at start-up, no fallback level | Yes | `ExchangeMaster.java:231`, `398`, `997-1023`; `AggressionLevel.java:55`; `kdb/blp_lib.q:185` |
| Third field `0` = all remaining shares; `100P` = 1 share | Yes | `CandidateProcessor.java:3492-3494` |
| Fourth field `1` = grab priced at the trigger price | Yes | `CandidateProcessor.java:3591` |
| 1784 prices the take at the client limit | Yes | `ConcertStrategy.java:3534`, `AggressionLevel.java:92` |
| 1785 is the per-order size cap | Yes | `ConcertStrategy.java:3490-3499` |
| 248 sets the take's lifetime (IOC-type) | Yes | `AggressionLevel.java:98`, `ConcertStrategy.java:3507-3510` |
| Grab trigger condition | **Not in repo** | `Statics.checkGrabChance` |
| Grab "done" logic with `0` shares | **Not in repo** | order info class |
| Final size validation | **Not in repo** | `VenuePacker.computeValidOrderSize` |
