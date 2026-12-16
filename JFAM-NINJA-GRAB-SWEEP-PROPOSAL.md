# Proposal: NINJA sweep to limit for JFAM baskets

**Goal:** for NINJA orders in any basket whose name contains `JFAM`, take **100% of the liquidity available up to the client limit, in one aggressive take**, as soon as the market reaches the limit. No code change: only `fixmsg.properties` rules (plus, for Option A only, one venue-table row per market).

**Trader action:** none. The trader sends a normal NINJA limit order in a JFAM basket. The rules add every tag, including the GRAB tag 156.

**Status:** proposal, checked against the code (Part 4), including `Statics.checkGrabChance`, `VenuePacker.computeValidOrderSize` and `SysOrderInfo.set_grab_done` from screenshots. Not yet in `ai.fixmsg.properties`. Test on one order first.

**Two options, described separately below:**

- **Option B: normal TAKE venue** (Part 1). Works **today, in every market**, with no venue setup. This is the one to deploy now.
- **Option A: SWEEP venue** (Part 2). Only for a fragmented market (JP, AU, IN, KS) whose TAKE venue goes straight to one exchange. Needs a SWEEP row in the venue table first. **No SWEEP rows exist today**, so Option A cannot be used yet.

Part 3 explains how to choose per market. Part 4 lists the code checks.

---

# Part 1. Option B: normal TAKE venue (deploy now)

## B1. How it works

1. The rule adds `156=<limit>,1,0,1` and the take settings to every JFAM NINJA limit order.
2. While the market is above the limit (for a buy), NINJA works the order normally.
3. As soon as the best offer is at or inside the limit, **the grab fires**: NINJA's resting orders are cancelled, and **one take order for all remaining shares, priced at the limit**, is sent to the market's normal TAKE venue.
4. That order takes every price level up to the limit on that venue. The unfilled part is cancelled after about 1 second.
5. The grab stays armed: each time an offer at or inside the limit shows again, a new take for the remaining shares is sent, until the order is filled.

## B2. Tags the rule adds

### Tag 156: GRAB = `<limit>,1,0,1`

| Field | Value | Meaning |
|---|---|---|
| 1. Trigger price | the order's limit | The grab fires once the market is at or inside this price. |
| 2. Quote size | `1` | Plain grab to the normal TAKE venue (grab_mode 1). Fires with as little as **1 share** shown at the best price. |
| 3. Shares | `0` | All remaining shares. |
| 4. Aggression | `1` | The take is priced at the trigger price, i.e. the limit. |

Why these values (`Statics.checkGrabChance`):
- The grab only fires if `qsize >= min(leftover, grab_qs)` (line 2247). Here `qsize` is the size shown at the best price (line 2236).
- Without a number in field 2, `grab_qs` is `grab_quote_size_default` = **5000** (`AlgoConfig.java:3632`): the grab would wait for 5,000 shares at the best price. Field 2 = `1` removes that wait.
- Field 3 = `0` means all remaining shares (lines 2256-2258; `CandidateProcessor.java:3492-3494`).
- Field 4 = `1`: the default `0` would price the take at the best ask only, not at the limit (`CandidateProcessor.java:3591`).
- Never use `100P` in field 3: it becomes `1.0`, i.e. **1 share**.

### Other tags

| Tag | Value | Meaning |
|---|---|---|
| **1784** | `1` | **Take at client limit.** The take order is priced at the client limit (`ConcertStrategy.java:3534`). |
| **1785** | the order's size | **Max child order size.** Used when the take order is built (`ConcertStrategy.java:3490-3499`) and by the venue packer (`ConcertStrategy.java:378`, `VenuePacker.finalCheck` line 283). Set to the order's own size, so the take is never cut, without using a huge number. |
| **248** | `1` | **Take duration, seconds.** Takes are sent as **DAY** limit orders (`FlexLayer.java:1504-1519`; no IOC is sent anywhere in the code). The AI cancels the unfilled part after 248 (default 2 s, `Parameters.java:16877-16880`). So the leftover **rests at the limit for about 1 second**. |
| **290** | `2,C,1000` | **Grab price check.** Without it, a limit more than **100 bps** through the last price makes the **whole order rejected** with `INVALIDGRAB` (`ABSStrategy.java:1102-1127`, `AlgoConfig.java:3214`). `1000` allows up to 10% through. Adjust if needed. |

## B3. Example

**Order:** JFAM basket, NINJA, **buy 50,000 @ limit 25.40**, last price 25.30, single-exchange market (for example HK).

**The rule adds:** `156=25.4,1,0,1^1784=1^1785=50000^248=1^290=2,C,1000`

**Ask side of the book:**

| Price | Shares |
|---|---|
| 25.36 | 8,000 |
| 25.37 | 12,000 |
| 25.39 | 10,000 |
| 25.40 | 5,000 |
| 25.41 | 20,000 |

**What happens:**

1. Price check: 25.40 is 40 bps through 25.30, inside 1000 bps: the order is accepted.
2. The best ask, 25.36, is inside 25.40 and at least 1 share shows: **the grab fires**.
3. NINJA's resting orders are cancelled. One take order is sent: **50,000 @ 25.40** to the exchange.
4. It takes every level up to 25.40: 8,000 + 12,000 + 10,000 + 5,000 = **35,000 filled**.
5. **25.41 is never touched**: it is above the limit.
6. The unfilled 15,000 on that take is **cancelled after about 1 second** (248).
7. The remaining 15,000 stays on the order and **the grab stays armed**. The next time an offer at or inside 25.40 appears, a new take for 15,000 @ 25.40 is sent, and so on until filled. While the grab can fire, NINJA's normal work is paused (`CandidateProcessor.java:2236-2243`).

**If the market is above the limit** when the order arrives (best ask 25.50): no grab yet. NINJA works the order normally, and the grab fires the moment the best ask comes back to 25.40 or below.

"100%" means the take **asks** for all remaining shares. The fill is what is actually available up to the limit at that moment.

## B4. When is the grab "done"?

From `SysOrderInfo.set_grab_done()` (screenshot):

```java
_grab_done = (_grab_cap_shares != 0) ? (make > 0 && make >= _grab_cap_shares) : false;
```

- The grab cap is the **5th field** of 156 (`FlexOrderStream.java:3814-3846`). The rule sends only 4 fields, so the cap is 0 and **the grab is never marked done**: it keeps taking until the order is filled.
- There is no pause between grabs: `grab_sleep()` only waits if a **6th field** (seconds) is set.
- **Optional throttle:** to wait 5 seconds between grabs, use `<limit>,1,0,1,100P,5` (cap = 100% of the order, 5 s between grabs). Not in the rule below.

## B5. `fixmsg.properties` rule

Add at the **end** of `ai.fixmsg.properties` (every matching rule is applied and the last one wins, so nothing below can overwrite it):

```
#JFAM NINJA, Option B (normal TAKE venue): sweep everything up to the limit as soon as the market reaches it
9012=156=<js>"" + _param.price() + ",1,0,1"</js>^1784=1^1785=<js>"" + _param.size()</js>^248=1^290=2,C,1000 :: algorithm=NINJA, basket~.*JFAM.*, <js> _param.price() > 0 </js>, tag9012(156)=null
```

| Condition | Meaning |
|---|---|
| `algorithm=NINJA` | NINJA only (not ICENINJA). Use `NINJA^ICENINJA` to include both. |
| `basket~.*JFAM.*` | Basket name **contains** `JFAM` (e.g. `JFAM`, `JFAM_20261215`). Write `.*JFAM.*`, not `JFAM*`. |
| `<js> _param.price() > 0 </js>` | Limit orders only. A market order has no limit to grab at. |
| `tag9012(156)=null` | Only if the order has no 156 yet. A trader can still send their own 156 to override. |

**Why it works when added by a rule:**
- Tag 156 is read only once; a second 156 is ignored (`Parameters.java:11845`). The `tag9012(156)=null` guard makes the rule's 156 the first one read.
- The order's size and limit are set before the rules run (`Parameters.java:950-975`, `13074`); the rules run during order parsing (`Parameters.java:11338`); the grab is set up later, when the order starts working (`FlexOrderStream.addGrabInformation`, line 3803).
- `<js>` values are allowed, several per line (`FixMsgConfig.java:150-164`; existing use at `ai.fixmsg.properties:585`).
- All tags are on one line, so the result does not depend on rule order.

## B6. Caveat: fragmented markets (JP, AU, IN, KS)

The take goes to **one** TAKE venue, picked by weight (`TakeWorker.java:552-558`). It sweeps **that venue's** book only.

**Example: Japan, buy 30,000 @ limit 25.40**

| Venue | Offers at or inside 25.40 |
|---|---|
| TSE | 20,000 (levels from 25.36 to 25.40) |
| Cboe Japan | 8,000 @ 25.38 |
| Japannext | 2,000 @ 25.39 |
| **Whole market** | **30,000** |

If the TAKE venue is TSE direct:
- The take sends 30,000 @ 25.40 to TSE and fills **20,000**.
- The 8,000 on Cboe Japan and 2,000 on Japannext are missed.
- The unfilled 10,000 rests on TSE at 25.40 for about 1 second, then is cancelled.
- The grab fires again (offers are still inside 25.40), but the next take again goes to a TAKE venue picked by weight: it may hit TSE again, find nothing, and be cancelled.

**When the caveat does not apply:** if the market's TAKE venue routes to the **broker's smart order router** (its `fixid`), the router splits the order across venues and Option B already gets all 30,000. Check with:

```q
select id, fixid, aggression, tradable_code, weight from f_venues[] where aggression=`TAKE, tradable_code in `JP`AU`IN`KS
```

If a market's TAKE venue is a direct exchange route, see Option A (Part 2).

## B7. Known limits

| Limit | What happens | Where |
|---|---|---|
| Unfilled part rests ~1 s | Takes are DAY orders cancelled by the AI after 248, not exchange IOCs. | `FlexLayer.java:1504-1519` |
| Fragmented markets | One venue's book per take, unless the TAKE route is a smart router (B6). | `TakeWorker.java:552-558` |
| Short sells under a tick rule | No take at all. | `ABSStrategy.java:1388` |
| Stock at its price limit | No take. | `ABSStrategy.java:1392-1394` |
| Auctions | The grab only runs in the continuous session. | `CandidateProcessor.java:3451-3452` |
| Passive-only orders, 335=1 start-up buffer | The grab is blocked. | `Statics.checkGrabChance` 2130, 2140-2146 |
| End of order life | Once the order's last goal is issued, new grabs are ignored. | `ConcertStrategy.java:4568-4572` |
| Amended limit | 156 is read once. A tighter new limit still wins; a looser one is not picked up by the grab. | `Parameters.java:11845`, `Statics.checkGrabChance` 2159 |
| Brief wait on the first grab | If NINJA has orders resting, the grab cancels them first, then takes on the next cycle. | `CandidateProcessor.java:3618-3621`, `TakeWorker.java:714-718` |

## B8. Test on one order before go-live

1. **Rule fired:** the `CombinedFixMsg` log line shows `156=<limit>,1,0,1^1784=1^1785=<size>^248=1^290=2,C,1000`. A non-JFAM or non-NINJA order must **not** show them.
2. **Price format:** the `grab_px:` log line shows exactly the limit.
3. **Order accepted:** no `INVALIDGRAB` reject. The `checkGrab:` line shows the `distance` in bps.
4. **Grab fired:** `checkGrabChance:` shows `price_limit` = the limit; `<checkGrabChance>:` shows `sendsize:` = leftover; a `GrabPriceReached` alert appears. If it never fires, check the order is not passive-only (`passive_only_notake`) and not in the 335=1 start-up buffer (`coda_mode`).
5. **Grab size and price:** `<before issuing grab goal:` shows `size:` = remaining shares; `<calcGrabPrice>` shows `grab_price:` = the limit.
6. **Size not cut:** no `createWorkOrder(size_over_limit)`; the child order size equals the grab size.
7. **Grab re-arms:** after a partial fill, the next offer at or inside the limit triggers `<before issuing new grab goal:`. No `grab cap reached:` before the order is filled.
8. **Many small takes:** if the limit keeps getting touched by small offers, one take is sent per touch. If too many, add the throttle (B4).
9. **Amends:** check what happens to 156 and 1785 when a trader changes size or limit.
10. **Fragmented market:** in JP, AU, IN or KS, check which venue the take went to and whether other venues' liquidity inside the limit was missed (B6).
11. **Production rules source:** production may also load rules from Q (`fixmsg_table`). Put the line in the source production actually reads.

---

# Part 2. Option A: SWEEP venue (fragmented markets, later)

## A1. When to use it

Only for a **fragmented market** (JP, AU, IN, KS) **whose TAKE venue goes straight to one exchange** (B6). If the TAKE venue already routes to a smart order router, Option B is enough and Option A is not needed.

**Not usable today:** there are no SWEEP rows on the reference kdb or the orders kdb.

> **Never turn on the Option A rule for a market without a SWEEP venue.** If the market has **one** TAKE venue, `getOneSweepVenue` reads an empty list and **throws an error**: the grab is never sent (`TakeWorker.java:562-563`). If it has several, the take falls back to one of them at random: no sweep.

## A2. How it works

Same as Option B, except the take goes to the **SWEEP venue** instead of the TAKE venue:

1. The rule adds `156=<limit>,SW,<order size>,1` and the take settings.
2. While the market is above the limit, NINJA works the order normally.
3. Once the best offer is at or inside the limit, the grab fires: NINJA's resting orders are cancelled, and **one take order for all remaining shares, priced at the limit**, is sent to the **SWEEP venue** (`TakeWorker.java:740`).
4. The SWEEP venue is the broker's smart order router: **the router** splits the order and takes every venue up to the limit. The AI itself still sends one order to one venue row; only the destination differs (`Parameters.java:11875`: `grab_mode = 4; // SOR/ABOVE make decision on SWEEP`).
5. The unfilled part is cancelled after about 1 second, and the grab stays armed until the order is filled.

## A3. What must be set up first

| # | Step | Who | Detail |
|---|---|---|---|
| 1 | **Get a sweep route** | Broker / connectivity team | A FIX destination (`fixid`) that takes every venue at or inside the limit for that market (smart order router in sweep mode). Confirm it accepts a DAY limit order and sweeps immediately. |
| 2 | **Add a SWEEP row to the `venues` table** | kdb / reference data team | See A4. |
| 3 | **Reload the reference kdb, restart the AI server** | Support | Venue lists are built once at start-up (`ExchangeMaster.java:231`). |
| 4 | **Check the server loaded it** | Support | Start-up log line `SWEEP: <venue ids>` lists the new venue. |
| 5 | **Turn on the Option A rule for that market** | Config owner | A6. |
| 6 | **Test one order** | Desk / support | A8. |

Steps 1-4 must be done **before** step 5.

## A4. The SWEEP venue row

**Where the table lives:**
- The AI server reads `venue_table: f_venues[]` (`ai.server.properties:133`) from the **security-master / reference kdb**, port `17043` (`ai.server.properties:30`; the host is in the production `ai.server.properties`).
- `f_venues` selects from `d_venues[today]` where `sbroker` is empty or `AB` (`blp_lib.q:185-190`).
- `d_venues` selects from the **`venues` table** where `not removed` (`blp_lib.q:397-398`). **This is the table to edit.**
- The reference kdb loads `venues` from `$QRDBDIR/ref` / `$QHDBDIR/ref` at start-up (`ref.q:4-5`). Write the row to the on-disk table so it survives a restart.

**See what exists today:**

```q
select id, fixid, aggression, tradable_code, weight from f_venues[] where aggression=`SWEEP
select id, fixid, aggression, tradable_code from f_venues[] where aggression in `TAKE`SWEEP, tradable_code=`JP
```

**Add one row per market.** Copy the market's TAKE row, then change:

| Column | Value |
|---|---|
| `aggression` | `SWEEP` |
| `fixid` | the broker's sweep / smart-router destination for that market |
| `id` | a new venue id (e.g. the TAKE row's id + `-SWEEP`) |
| `sbroker` | empty or `AB` (any other value is filtered out) |
| `removed` | false |
| `weight` | greater than 0 |
| `tradable_code` | the market's exchange code (keep the TAKE row's value) |
| `maxsize` (if present) | empty / 0, or at least the largest order size: a venue max size cuts the take (`VenuePacker.finalCheck` lines 288-289) |

- **No fallback:** SWEEP has no backup level (`AggressionLevel.java:55`).
- **Several SWEEP venues** in one market only spread flow or give a backup: each take still goes to one of them, picked by weight. If the market has exactly one TAKE venue, the first SWEEP venue is always used and weights are ignored (`TakeWorker.java:562-563`).

## A5. Tags the rule adds

### Tag 156: GRAB = `<limit>,SW,<order size>,1`

| Field | Value | Meaning |
|---|---|---|
| 1. Trigger price | the order's limit | The grab fires once the market is at or inside this price. |
| 2. Quote size | `SW` | Send the take to the **SWEEP venue** (grab_mode 4, `Parameters.java:11874`). |
| 3. Shares | the order's size | With `SW`, this field is also the trigger size check: `qsize` = this field (`Statics.checkGrabChance` line 2165), and the grab only fires if `qsize >= min(leftover, grab_qs)`. The order size always passes; the grab size is then all remaining shares (lines 2260-2270). **`0` would never fire.** |
| 4. Aggression | `1` | The take is priced at the limit (`CandidateProcessor.java:3591`). |

Never use `100P` in field 3: with `SW` it becomes **1 share**.

### Other tags (same values as Option B)

| Tag | Value | Meaning |
|---|---|---|
| **1784** | `1` | Take priced at the client limit (`ConcertStrategy.java:3534`). SWEEP counts as a take level (`AggressionLevel.java:92`). |
| **1785** | the order's size | Max child order size, so the take is never cut (`ConcertStrategy.java:378`, `3490-3499`). |
| **248** | `1` | The take is a DAY order cancelled by the AI after 1 s (`AggressionLevel.java:98`, `ConcertStrategy.java:3507-3510`). |
| **290** | `2,C,1000` | Allows a limit up to 10% through the last price; without it, beyond 100 bps the whole order is rejected (`ABSStrategy.java:1102-1127`). |

## A6. `fixmsg.properties` rules

Once a market's SWEEP venue is live, add the Option A rule **and** exclude that market from the Option B rule. Example with JP, AU and IN:

```
#JFAM NINJA, Option A (SWEEP venue): fragmented markets whose SWEEP venue is live
9012=156=<js>"" + _param.price() + ",SW," + _param.size() + ",1"</js>^1784=1^1785=<js>"" + _param.size()</js>^248=1^290=2,C,1000 :: algorithm=NINJA, basket~.*JFAM.*, compositeExchangeCode=JP^AU^IN, <js> _param.price() > 0 </js>, tag9012(156)=null
#JFAM NINJA, Option B (normal TAKE venue): every other market
9012=156=<js>"" + _param.price() + ",1,0,1"</js>^1784=1^1785=<js>"" + _param.size()</js>^248=1^290=2,C,1000 :: algorithm=NINJA, basket~.*JFAM.*, compositeExchangeCode!=JP^AU^IN, <js> _param.price() > 0 </js>, tag9012(156)=null
```

| Condition | Meaning |
|---|---|
| `algorithm=NINJA` | NINJA only. |
| `basket~.*JFAM.*` | Basket name contains `JFAM`. |
| `compositeExchangeCode=JP^AU^IN` | Option A only in those markets. List a market here **only after** its SWEEP venue is live (A3 step 4). |
| `compositeExchangeCode!=JP^AU^IN` | Same list, on the Option B rule, so each market gets exactly one option. |
| `<js> _param.price() > 0 </js>` | Limit orders only. |
| `tag9012(156)=null` | Only if the order has no 156 yet. |

## A7. Example

**Order:** JFAM basket, NINJA, **buy 30,000 @ limit 25.40**, Japan, last price 25.30, SWEEP venue live for JP.

**The rule adds:** `156=25.4,SW,30000,1^1784=1^1785=30000^248=1^290=2,C,1000`

**Offers at or inside 25.40:**

| Venue | Offers |
|---|---|
| TSE | 20,000 (levels from 25.36 to 25.40) |
| Cboe Japan | 8,000 @ 25.38 |
| Japannext | 2,000 @ 25.39 |
| **Whole market** | **30,000** |

**What happens:**

1. Price check: 40 bps through 25.30, inside 1000 bps: accepted.
2. Best ask is inside 25.40, and the size check passes (30,000 >= min(30,000, 5,000)): **the grab fires**.
3. NINJA's resting orders are cancelled. One take order is sent: **30,000 @ 25.40 to the SWEEP venue** (the router).
4. The router takes TSE, Cboe Japan and Japannext up to 25.40: **30,000 filled**. Order done.
5. Nothing above 25.40 is touched. If anything had been left unfilled, it would be cancelled after about 1 second and the grab would fire again on the next offer inside the limit.

Compare with Option B on a TSE-direct TAKE venue: only 20,000 filled (B6).

## A8. Test on one order before go-live (per market)

1. **Venue loaded:** start-up log `SWEEP: <venue ids>` lists the new venue.
2. **Rule fired:** `CombinedFixMsg` shows `156=<limit>,SW,<size>,1^1784=1^1785=<size>^248=1^290=2,C,1000`. An order in an Option B market shows `,1,0,1` instead.
3. **Order accepted:** no `INVALIDGRAB`.
4. **SWEEP venue found:** the log does **not** show `no SWEEP venue for <order>`, and `<exchangesByAggression> ... SWEEP, returns` lists the venue.
5. **Grab fired:** `checkGrabChance:` shows `price_limit` = the limit, `<checkGrabChance>:` shows `sendsize:` = leftover.
6. **Grab size and price:** `<before issuing grab goal:` shows `size:` = remaining shares; `<calcGrabPrice>` shows `grab_price:` = the limit.
7. **Size not cut:** no `createWorkOrder(size_over_limit)`.
8. **Router swept all venues:** the fills come from several exchanges, and nothing inside the limit was left on any venue. Confirm with the broker / routing team.
9. **Grab re-arms** after a partial fill; no `grab cap reached:` before the order is filled.
10. **Production rules source:** same as B8 point 11.

---

# Part 3. Choosing per market

## 3.1 SWEEP venue vs TAKE venue: the AI treats them the same

| | TAKE venue (Option B) | SWEEP venue (Option A) |
|---|---|---|
| Order type, price, size | DAY limit at the client limit, all remaining shares, cancelled after 248 | same |
| Counts as a take level | yes | yes (`AggressionLevel.java:92-104`) |
| Venues per take | one row, picked by weight | one row, picked by weight (`TakeWorker.java:560-566`) |
| **What is different** | the destination (`fixid`): usually one exchange, sometimes a router | the destination (`fixid`): meant to be the broker's smart order router |

**The sweep across venues is done by the broker's router, not by the AI.**

| The market's TAKE venue routes to... | Use |
|---|---|
| the broker's smart order router | **Option B**. Full sweep already, no SWEEP row needed. |
| one exchange directly | **Option A** (add a SWEEP row; only JFAM grabs use the router), or change the TAKE row's `fixid` to the router (every algo's takes in that market then go through it). |

**Start by running the TAKE-routing query** (B6). If JP, AU, IN and KS already route to a smart router, Option B covers every market and Option A can be dropped.

## 3.2 APAC markets: fragmented or not

From general market knowledge (not from this code base). **Confirm against the venue table:** a market with **more than one TAKE venue** in `f_venues[]` is fragmented.

| Code | Market | Lit venues | Fragmented? | Option |
|---|---|---|---|---|
| **JP** | Japan | TSE + PTS (Japannext, Cboe Japan, ODX) | **Yes** | B today; A once a SWEEP venue exists, if the TAKE route is exchange-direct |
| **AU** | Australia | ASX + Cboe Australia | **Yes** | same as JP |
| **IN** | India | NSE + BSE, most large stocks on both | **Yes** | same as JP. An order routed to BSE cannot hit NSE offers (AI3-APAC-MARKET-LIMITATIONS, IN-8) |
| **KS** | Korea | KRX + Nextrade (live since March 2025) | **Yes**, if Nextrade is connected | B until a Nextrade-capable SWEEP venue exists |
| **HK** | Hong Kong | HKEX | No | B |
| **CH / C1 / C2** | China A-shares | SSE or SZSE, one per stock | No | B |
| **TT** | Taiwan | TWSE or TPEx, one per stock | No | B |
| **SP** | Singapore | SGX | No | B |
| **MK** | Malaysia | Bursa Malaysia | No | B |
| **TB** | Thailand | SET | No | B |
| **IJ** | Indonesia | IDX | No | B |
| **PM** | Philippines | PSE | No | B |
| **NZ** | New Zealand | NZX | No | B |

Neither option reaches dark pools: both send to lit venues only.

---

# Part 4. Code check summary

| Step | Verified in code | Where |
|---|---|---|
| Rules run during order parsing, after size and limit are set | Yes | `Parameters.java:950-975`, `11338`, `13074` |
| Rule-added 156 is parsed if the order had none; a second 156 is ignored | Yes | `Parameters.java:2678-2681`, `11845` |
| Rules can compute values with `<js>`, several per line | Yes | `FixMsgConfig.java:150-164`; `ai.fixmsg.properties:585` |
| Option B: field 2 `1` → grab_mode 1, `grab_qs = 1` → normal TAKE venue | Yes | `Parameters.java:11864-11871`, `FlexOrderStream.java:3865-3874`, `TakeWorker.java:743-744` |
| Option B: field 3 `0` = all remaining shares | Yes | `Statics.checkGrabChance` 2256-2258; `CandidateProcessor.java:3492-3494` |
| Option A: `SW` → grab_mode 4 → SWEEP venue set up and used | Yes | `Parameters.java:11874`, `ConcertStrategy.java:1008`, `TakeWorker.java:740` |
| Option A: field 3 = order size fires with size = leftover; `0` never fires | Yes (screenshots) | `Statics.checkGrabChance` 2165, 2260-2270 |
| No SWEEP venue + one TAKE venue → error; several → one random venue | Yes | `TakeWorker.java:560-566` |
| SWEEP venues come from the kdb venue table, built at start-up, no fallback level | Yes | `ExchangeMaster.java:231`, `398`, `997-1023`; `AggressionLevel.java:55`; `blp_lib.q:185` |
| Grab trigger: price at or inside the limit, and `qsize >= min(leftover, grab_qs)`; default `grab_qs` 5000 | Yes (screenshots) | `Statics.checkGrabChance` 2163-2166, 2236, 2243-2250; `AlgoConfig.java:3632` |
| Field 4 `1` = take priced at the trigger price | Yes | `CandidateProcessor.java:3591` |
| Grab price beyond `grab_price_range` (default 100 bps) rejects the order; 290 sets the range | Yes | `ABSStrategy.java:1102-1127`, `Parameters.java:3830-3838`, `AlgoConfig.java:3214-3218` |
| 1784 prices the take at the client limit | Yes | `ConcertStrategy.java:3534`, `AggressionLevel.java:92` |
| 1785 caps the order when built and in the venue packer | Yes | `ConcertStrategy.java:378`, `3490-3499`; `VenuePacker.finalCheck` 283-287 (screenshots) |
| Venue packer, one venue: size cut only by 1785, the venue's `maxsize`, a switched-off venue, or round-lot rounding when not the last slice | Yes (screenshots) | `VenuePacker.computeValidOrderSize` 1081-1085, `finalCheck` 276-305 |
| Takes are DAY orders; 248 sets their lifetime, then the AI cancels the rest | Yes | `FlexLayer.java:1504-1519`, `AggressionLevel.java:98`, `ConcertStrategy.java:3507-3510`, `Parameters.java:16877-16880` |
| When a grab fires, NINJA's resting orders are cancelled to free the shares | Yes | `CandidateProcessor.java:3618-3621` |
| Grab blocks NINJA's normal work while it can fire | Yes | `CandidateProcessor.java:2236-2243`, `3453-3475` |
| With no 5th field in 156, the grab is never done and re-arms until filled | Yes (screenshot) | `SysOrderInfo.set_grab_done()`, `grab_sleep()`; `FlexOrderStream.java:3814-3846` |
| Grab goals ignored after the order's last goal, and before a relay sub-order's first slice time | Yes | `ConcertStrategy.java:4563-4572` |
| No take: short sell under a tick rule, stock at its price limit, limit out of the money | Yes | `ABSStrategy.java:1387-1394` |
