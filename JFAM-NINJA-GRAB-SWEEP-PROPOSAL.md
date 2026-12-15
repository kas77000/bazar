# Proposal: NINJA sweep to limit for JFAM baskets

**Goal:** for NINJA orders in any basket whose name contains `JFAM`, take **100% of the liquidity available up to the client limit, in one aggressive take**, as soon as the market reaches the limit. No code change: only `fixmsg.properties` rules, plus one venue-table row per fragmented market.

**Trader action:** none. The trader sends a normal NINJA limit order in a JFAM basket. The rules add every tag, including the GRAB tag 156.

**Status:** proposal, checked against the code (section 8), including `Statics.checkGrabChance`, `VenuePacker.computeValidOrderSize` and `SysOrderInfo.set_grab_done` from screenshots. Not yet in `ai.fixmsg.properties`. Test on one order first (section 7).

---

## 1. Two options, chosen per market by the rules

| | **Option A: sweep venue** | **Option B: normal take venue** |
|---|---|---|
| Markets | **Fragmented**: JP, AU, IN, KS, **once their SWEEP venues exist (none today)** | **All markets for now**; single-exchange markets permanently |
| Tag 156 added | `<limit>,SW,<order size>,1` | `<limit>,1,0,1` |
| Where the take goes | the SWEEP venue: a router that takes every venue up to the limit | the market's normal take venue: one exchange, which holds the whole book |
| Venue setup | **needs a SWEEP row in the venue table** (section 5) | none |
| grab_mode | 4 | 1 |

> **Never use Option A in a market without a SWEEP venue.** With no SWEEP venue:
> - if the market has **one** normal take venue, `getOneSweepVenue` reads an empty list and **throws an error** (`TakeWorker.java:562-563`): the grab is never sent;
> - if it has **several**, it falls back to **one** of them, picked at random: no sweep.
>
> So only list a market under Option A after its SWEEP venue is live.

---

## 1b. Fragmented markets: the caveat today, and what the SWEEP venue fixes

### The caveat with the normal take venue (Option B, today)

In a fragmented market, the take goes to **one** TAKE venue, picked by weight (`TakeWorker.java:552-558`). It sweeps **that venue's** book up to the limit. Liquidity at or inside the limit on the **other** venues is missed.

**Example: Japan, buy 30,000 @ limit 25.40**

| Venue | Offers at or inside 25.40 |
|---|---|
| TSE | 20,000 (levels from 25.36 to 25.40) |
| Cboe Japan | 8,000 @ 25.38 |
| Japannext | 2,000 @ 25.39 |
| **Whole market** | **30,000** |

| | Option B (normal TAKE venue = TSE direct) | Option A (SWEEP venue = smart router) |
|---|---|---|
| Take sent | 30,000 @ 25.40 to TSE | 30,000 @ 25.40 to the router |
| Filled | **20,000** (TSE only) | **30,000** (all three venues) |
| Left on other venues | 8,000 on Cboe Japan, 2,000 on Japannext | nothing |
| What happens next | The unfilled 10,000 rests on TSE at 25.40 for ~1 s, then is cancelled (248). The grab re-arms because the market still shows offers inside 25.40, but the next take goes to a TAKE venue picked by weight again: it may hit TSE, find nothing, and be cancelled after ~1 s. | Done. |

**When the caveat does not apply:** if the market's TAKE venue routes to the **broker's smart order router** (its `fixid`), the router splits the order across venues itself, and Option B already gives the full sweep. Check with:

```q
select id, fixid, aggression, tradable_code, weight from f_venues[] where aggression=`TAKE, tradable_code in `JP`AU`IN`KS
```

### SWEEP venue vs TAKE venue: the AI treats them the same

Both options send **one order to one venue row**. The AI never splits an order across exchanges itself.

| | TAKE venue | SWEEP venue |
|---|---|---|
| Order type, price, size | same: DAY limit at the client limit, all remaining shares, cancelled after 248 | same |
| Counts as a take level | yes (`AggressionLevel.java:92-104`) | yes (`AggressionLevel.java:92-104`) |
| Venues per take | one row, picked by weight | one row, picked by weight (`TakeWorker.java:560-566`) |
| **What is different** | the **destination** (`fixid`): usually one exchange, sometimes a router | the **destination** (`fixid`): meant to be the broker's smart order router |

**The sweep across venues is done by the broker's router, not by the AI.** The code says so for `SW`: `grab_mode = 4; // SOR/ABOVE make decision on SWEEP` (`Parameters.java:11875`).

So, per fragmented market:

| The market's TAKE venue routes to... | Result with Option B | What to do |
|---|---|---|
| the broker's **smart order router** | full sweep across venues | nothing: Option B is enough, no SWEEP row needed |
| **one exchange** directly | that exchange only (the caveat above) | either **add a SWEEP row** pointing to the router (Option A: only JFAM grabs use the router; NINJA's normal takes stay direct), or **change the TAKE row's `fixid`** to the router (simpler, but every algo's takes in that market then go through the router) |

**Several SWEEP venues** (for example two brokers' routers) only spread flow or give a backup: each take still goes to one of them, picked by weight. Quirk: if the market has exactly one TAKE venue, the first SWEEP venue is always used and the weights are ignored (`TakeWorker.java:562-563`).

**Start by running the TAKE-routing query above.** If JP, AU, IN and KS already route to a smart router, Option B covers every market and Option A can be dropped.

### What is required to use the SWEEP venue (Option A) in a fragmented market

Only needed for a market whose TAKE venue is a **direct exchange route**. Steps, in order:

| # | Step | Who | Detail |
|---|---|---|---|
| 1 | **Get a sweep route** | Broker / connectivity team | A FIX destination (`fixid`) that takes every venue at or inside the limit price for that market (smart order router in sweep mode). Confirm it accepts a DAY limit order and sweeps immediately. |
| 2 | **Add a SWEEP row to the `venues` table** | kdb / reference data team | Copy the market's TAKE row and set `aggression` = `SWEEP`, a new `id`, the `fixid` from step 1, `removed` = false, `sbroker` empty or `AB`, `weight` > 0, no `maxsize` limit. Write it to the on-disk table so it survives a restart (section 5). |
| 3 | **Reload the reference kdb, restart the AI server** | Support | Venue lists are built once at start-up (`ExchangeMaster.java:231`). |
| 4 | **Check the server loaded it** | Support | Start-up log line `SWEEP: <venue ids>` lists the new venue. |
| 5 | **Turn on Option A for that market** | Config owner | In `ai.fixmsg.properties`: uncomment the Option A rule and list the market in `compositeExchangeCode=...`; add `compositeExchangeCode!=<same markets>` to the Option B rule (section 4). |
| 6 | **Test one order** | Desk / support | Section 7, including check 4 (the sweep venue is found, no `no SWEEP venue` in the log). |

**Order matters:** steps 1-4 must be done **before** step 5. With Option A on and no SWEEP venue, a market with one TAKE venue throws an error and never grabs (`TakeWorker.java:562-563`).

---

## 2. Tags the rules add

### Tag 156: GRAB

| Field | Option A | Option B | Meaning |
|---|---|---|---|
| 1. Trigger price | order limit | order limit | The grab fires once the market is at or inside this price. |
| 2. Quote size / mode | `SW` | `1` | `SW` = send to the **sweep** venue (grab_mode 4). `1` = plain grab to the normal take venue (grab_mode 1), firing with as little as 1 share shown at the best price. |
| 3. Shares | order size | `0` | Option A: the order size, which is both the trigger size gate and the grab size. Option B: `0` = all remaining shares. |
| 4. Aggression | `1` | `1` | Grab price = trigger price = limit. The default `0` would price the grab at the best ask only (`CandidateProcessor.java:3591`). |

**Why the values differ** (`Statics.checkGrabChance` lines 2163-2270). The grab only fires if `qsize >= min(leftover, grab_qs)` (line 2247), and `grab_qs` falls back to `grab_quote_size_default` = **5000** (`AlgoConfig.java:3632`) unless the second field gives a number.
- **Option A:** `qsize` is the third field (line 2165). `0` would never fire. The order size clears the gate, and the grab size becomes all remaining shares (lines 2260-2270; `CandidateProcessor.java:3492-3494`).
- **Option B:** `qsize` is the size shown at the best price (line 2236). A second field of `1` sets `grab_qs = 1`, so there is no 5000-share gate. The third field `0` means all remaining shares (lines 2256-2258).

Never use `100P` in the third field: it becomes `1.0`, which is **1 share**.

### Other tags

| Tag | Value | Meaning |
|---|---|---|
| **1784** | `1` | **Take at client limit.** The take order is priced at the client limit (`ConcertStrategy.java:3534`). SWEEP and TAKE both count as take levels (`AggressionLevel.java:92`). |
| **1785** | order size | **Max child order size.** Used both when the take order is built (`ConcertStrategy.java:3490-3499`) and by the venue packer (`ConcertStrategy.java:378` → `VenuePacker.finalCheck` line 283). Set to the order's own size, so the take is never cut. |
| **248** | `1` | **Take duration (seconds).** Take orders are sent as **DAY** limit orders (`FlexLayer.java:1504-1519`; no IOC is sent anywhere in the code). Their lifetime is set to 248 because SWEEP and TAKE are take levels (`AggressionLevel.java:98`, `ConcertStrategy.java:3507-3510`), and the AI cancels whatever is unfilled when it expires. Default without 248: 2 seconds (`Parameters.java:16877-16880`). So any unfilled part **rests on the book at the limit for about 1 second**, unless the venue's route is itself IOC. |
| **290** | `2,C,1000` | **Grab price check.** Fields: risk mode, reference-price mode (`C`, the server default), allowed range in bps. Without it the range is **100 bps** (`AlgoConfig.java:3214`): if the limit is more than 1% through the last price, the **whole order is rejected** with `INVALIDGRAB` (`ABSStrategy.java:1102-1127`). `1000` allows a limit up to 10% through the last price. |

---

## 3. Example behaviour

**Order:** JFAM basket, NINJA, **buy 50,000 @ limit 25.40**, last price 25.30.

**The rules add** (Option A market): `156=25.4,SW,50000,1^1784=1^1785=50000^248=1^290=2,C,1000`
(Option B market: `156=25.4,1,0,1^...` with the same other tags.)

**Ask side of the book:**

| Price | Shares |
|---|---|
| 25.36 | 8,000 |
| 25.37 | 12,000 |
| 25.39 | 10,000 |
| 25.40 | 5,000 |
| 25.41 | 20,000 |

**What happens:**

1. Grab price check: 25.40 is 40 bps through 25.30, within 1000 bps: the order is accepted.
2. Best ask (25.36) is at or inside 25.40, and the size gate is cleared, so **the grab triggers**.
3. Grab size = all remaining = 50,000. Grab price = 25.40.
4. One take order is sent: **50,000 @ 25.40**, to the SWEEP venue (Option A) or to the exchange (Option B).
5. It takes every level up to 25.40: 8,000 + 12,000 + 10,000 + 5,000 = **35,000 filled**.
6. **25.41 is never touched**: it is above the limit.
7. The unfilled 15,000 on that take is **cancelled after ~1 second** (tag 248).
8. The remaining 15,000 stays on the order, and **the grab stays armed**: it is never marked done (section 3b). Each time an offer at or inside 25.40 appears again, a new take for the remaining shares is sent, until the order is filled. While a grab can fire, NINJA's normal work is blocked (`CandidateProcessor.java:2236-2243`).

### 3b. When is the grab "done"?

From `SysOrderInfo.set_grab_done()` (screenshot):

```java
int make = parameters().grab_cap_tmake() ? sysorder.makes() : this._make_grab;
_grab_done = (_grab_cap_shares != 0) ? (make > 0 && make >= _grab_cap_shares) : false;
```

- `_grab_cap_shares` is only set when tag 156 has a **5th field** (the grab cap) (`FlexOrderStream.java:3814-3846`).
- These rules send **no 5th field**, so the cap stays 0 and **the grab is never marked done**. It re-arms for the leftover until the order is filled. This is the "sniper" behaviour: every time liquidity shows at or inside the limit, it is taken.
- `grab_sleep()` only pauses between grabs if a **6th field** (seconds) is set. Without it there is no pause.

**Optional throttle:** to wait N seconds between grabs, add a 5th and 6th field, e.g. `...,1,100P,5`: cap = 100% of the order (done once the grab has filled the whole order), 5 seconds between grabs. Not used in the rules below.

**If the market is above the limit** when the order arrives (best ask 25.50): no grab yet. NINJA works the order normally, and the grab fires the moment the best ask comes back to 25.40 or below.

"100%" means the take **asks** for all remaining shares. The fill is whatever is actually available up to the limit at that moment.

---

## 4. `fixmsg.properties` rules

Add at the **end** of `ai.fixmsg.properties`. Every matching rule is applied and the last one wins, so nothing below can overwrite these.

```
#JFAM NINJA: sweep everything up to the limit as soon as the market reaches it (156 GRAB + take settings)
#Option A, fragmented markets with a SWEEP venue: grab via the sweep venue, gate/size = order size
#DISABLED: no SWEEP venue exists yet on the reference kdb. Uncomment and list the markets once their SWEEP rows are live.
#9012=156=<js>"" + _param.price() + ",SW," + _param.size() + ",1"</js>^1784=1^1785=<js>"" + _param.size()</js>^248=1^290=2,C,1000 :: algorithm=NINJA, basket~.*JFAM.*, compositeExchangeCode=JP^AU^IN, <js> _param.price() > 0 </js>, tag9012(156)=null
#Option B, all markets for now (single-exchange markets permanently): grab via the normal take venue, no quote-size gate, all remaining shares
#When Option A is enabled, add compositeExchangeCode!=<Option A markets> to this rule.
9012=156=<js>"" + _param.price() + ",1,0,1"</js>^1784=1^1785=<js>"" + _param.size()</js>^248=1^290=2,C,1000 :: algorithm=NINJA, basket~.*JFAM.*, <js> _param.price() > 0 </js>, tag9012(156)=null
```

**How the conditions work:**

| Condition | Meaning |
|---|---|
| `algorithm=NINJA` | NINJA only (not ICENINJA). Use `NINJA^ICENINJA` to include both. |
| `basket~.*JFAM.*` | Basket name **contains** `JFAM` (e.g. `JFAM`, `JFAM_20261215`, `XJFAM1`). Write `.*JFAM.*`, not `JFAM*`. |
| `compositeExchangeCode=JP^AU^IN` / `!=JP^AU^IN` | Picks Option A or B. Move a market into the A list only once its SWEEP venue is live (KS: after Nextrade is set up). |
| `<js> _param.price() > 0 </js>` | Limit orders only. A market order has no limit to grab at. |
| `tag9012(156)=null` | Only if the order has no 156 yet. A trader can still send their own 156 to override. |

**Why one rule per option, not one rule per tag:** every tag is set together, so the result does not depend on rule order or on `combine_fix_msg_config`.

**Why this works when added by a rule:**
- Tag 156 is only read once: `parseGrabModeStr` ignores it if a 156 was already parsed (`Parameters.java:11845`). The `tag9012(156)=null` guard makes the rule fire only when there is none, so the rule's 156 is the first one read.
- The order's size and limit are set before the rules run (`Parameters.java:950-975`, `13074`), and the rules run during order parsing (`Parameters.java:11338`). The grab itself is set up later, when the order starts working (`FlexOrderStream.addGrabInformation`, line 3803).
- Rule values can be computed with `<js>`, several per line (`FixMsgConfig.java:150-164`; existing use at `ai.fixmsg.properties:585`).

---

## 5. Option A only: setting up a SWEEP venue

> **Status (checked):** there are **no SWEEP rows** today, on the reference kdb or the orders kdb. Option A is therefore disabled in section 4, and **Option B is used for every market**. In a fragmented market, Option B only reaches the normal take venue (see the note below).

**Where the table lives:**
- The AI server reads venues from the **security-master / reference kdb**, `q_securitymaster_port: 17043` in `ai.server.properties:30` (17043 is the AP port; scripts in the repo reach it as `<host>:17043`, e.g. `client_ool_report.q:37`). The host comes from the production `ai.server.properties`.
- That reference kdb process loads the on-disk reference tables from `$QRDBDIR/ref` and `$QHDBDIR/ref` at start-up (`ref.q:4-5`), which includes `venues`, then loads `blp_lib.q` with `f_venues` / `d_venues` (`ref.q:6`).
- So a new row must be **written to the `venues` table in `$QRDBDIR/ref` (or `$QHDBDIR/ref`, wherever the file actually is)** (so it survives a restart), then the reference kdb reloaded, then the AI server restarted.

**Option B in a fragmented market:** the take goes to one TAKE venue (picked by weight, `TakeWorker.java:552-558`). It still sweeps **that venue's** book up to the limit. What it misses is the liquidity at or inside the limit on the **other** venues.

Example, Japan, buy limit 25.40: TSE offers 20,000 up to 25.40, Cboe Japan offers 8,000 at 25.38. If the take goes to TSE, it fills 20,000 and the 8,000 on Cboe Japan stays. The grab re-arms because the market still shows an offer inside the limit, but the next take goes to a TAKE venue picked by weight again, so it may hit the same venue and find nothing.

- If the TAKE venue's `fixid` is the **broker's smart order router**, the router splits the order across venues: full sweep, no problem.
- If it is a **direct exchange route**, you get one venue's liquidity per take.

Check what the market's TAKE rows route to:

```q
select id, fixid, aggression, tradable_code, weight from f_venues[] where aggression=`TAKE, tradable_code in `JP`AU`IN`KS
```

Venues are loaded from kdb, not from a properties file:

- The server reads `venue_table: f_venues[]` (`ai.server.properties:133`) from the security-master kdb (`ExchangeMaster.java:398`).
- `f_venues` selects from `d_venues[today]` where `sbroker` is empty or `AB` (`blp_lib.q:185-190`).
- `d_venues` selects from the **`venues` table** where `not removed` (`blp_lib.q:397-398`). **This is the table to edit.**
- Each row's `aggression` column puts the venue in a level. The SWEEP list is every venue with `aggression = SWEEP` that trades the stock's market (`ExchangeMaster.java:997-1023`).

**See what exists today** (security-master kdb):

```q
select id, fixid, aggression, tradable_code, weight from f_venues[] where aggression=`SWEEP
select id, fixid, aggression, tradable_code from f_venues[] where aggression in `TAKE`SWEEP, tradable_code=`JP
```

**Add one row per fragmented market** to the `venues` table. Copy an existing TAKE row for that market, then change:

| Column | Value |
|---|---|
| `aggression` | `SWEEP` |
| `fixid` | the FIX destination of the broker's sweep / smart-router route for that market |
| `id` | a new venue id (for example the TAKE row's id with a `-SWEEP` suffix) |
| `sbroker` | empty or `AB` (any other value is filtered out) |
| `removed` | false |
| `weight` | greater than 0 |
| `tradable_code` | the market's exchange code (keep the TAKE row's value) |
| `maxsize` (if the table has it) | empty / 0, or at least the largest order size: a venue max size cuts the take (`VenuePacker.finalCheck` lines 288-289) |

**Then:**

1. **Restart the AI server.** The venue lists are built once at start-up (`ExchangeMaster.java:231`).
2. **Check the start-up log:** the line `SWEEP: <venue ids>` must list the new venue.
3. **No automatic fallback:** `SWEEP` has no backup level (`AggressionLevel.java:55`). It is either set up for a market or it is not.
4. Check with the routing / connectivity team that the `fixid` destination really sweeps every venue at or inside the limit price.

---

## 6. APAC markets: fragmented or not

From general market structure knowledge (not from this code base). **Confirm against the venue table:** if a market has **more than one TAKE venue** in `f_venues[]`, treat it as fragmented.

| Code | Market | Lit venues | Fragmented? | Option |
|---|---|---|---|---|
| **JP** | Japan | TSE + PTS (Japannext, Cboe Japan, ODX) | **Yes** | **A** |
| **AU** | Australia | ASX + Cboe Australia | **Yes** | **A** |
| **IN** | India | NSE (IS) + BSE (IB), most large stocks on both | **Yes** | **A**. An order routed to BSE cannot hit NSE offers (see AI3-APAC-MARKET-LIMITATIONS, IN-8) |
| **KS** | Korea | KRX + Nextrade (ATS, live since March 2025) | **Yes**, if Nextrade is connected | **B** until a Nextrade SWEEP venue is in the `venues` table, then **A** |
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

## 6b. Known limits of this approach

Checked in the code. None of them needs a code change; they are things to know.

| Limit | What happens | Where |
|---|---|---|
| **Unfilled part rests ~1 s** | Takes are DAY orders cancelled by the AI after 248, not exchange IOCs. For about 1 second the leftover is visible at the limit. | `FlexLayer.java:1504-1519` |
| **Fragmented markets on Option B** | The take sweeps one TAKE venue's book. Liquidity at or inside the limit on other venues is missed, unless that TAKE venue's route is a smart order router (section 5). | `TakeWorker.java:552-558` |
| **Short sells under a tick rule** | No take at all, so no grab fill. | `ABSStrategy.java:1388` |
| **Stock at its price limit** | No take. | `ABSStrategy.java:1392-1394` |
| **Auctions** | The grab only runs in the continuous session (`isIntraday`). | `CandidateProcessor.java:3451-3452` |
| **Passive-only orders, 335=1 start-up buffer** | The grab is blocked. | `Statics.checkGrabChance` 2130, 2140-2146 |
| **End of order life** | Once the order's last goal is issued, new grab goals are ignored. | `ConcertStrategy.java:4568-4572` |
| **Amended limit** | 156 is read once, so the trigger keeps the original limit. A tighter new limit still wins (the trigger is capped by the current limit); a looser one is not picked up. | `Parameters.java:11845`, `Statics.checkGrabChance` 2159 |
| **A brief wait on the first grab** | If NINJA has orders resting, the grab first cancels them, then takes on the next cycle. | `CandidateProcessor.java:3618-3621`, `TakeWorker.java:714-718` |

---

## 7. Before go-live: checks on one test order

Run one test per option, and one per market where Option A is used.

1. **Rules fired:** the `CombinedFixMsg` log line shows `156=<limit>,SW,<size>,1` (A) or `156=<limit>,1,0,1` (B), plus `1784=1^1785=<size>^248=1^290=2,C,1000`. A non-JFAM or non-NINJA order must **not** show them.
2. **Price format:** the limit in 156 must parse back to the exact limit (check the `grab_px:` log line). `_param.price()` prints as a plain number (e.g. `25.4`).
3. **Order accepted:** no `INVALIDGRAB` reject. The `checkGrab:` log line shows the `distance` in bps against the reference price.
4. **Option A, sweep venue found:** the log must **not** show `no SWEEP venue for <order>`, and `<exchangesByAggression> ... SWEEP, returns` must list the venue.
5. **Grab fired:** the `checkGrabChance:` log line shows `price_limit` = the limit, and the `<checkGrabChance>:` line shows `sendsize:` = leftover. Watch for the `GrabPriceReached` alert. If it never fires, check the order is not passive-only (`passive_only_notake`) and not in the 335=1 start-up buffer (`coda_mode`), both of which block the grab (`Statics.checkGrabChance` lines 2130, 2140-2146).
6. **Grab size and price:** the `<before issuing grab goal:` line shows `size:` = remaining shares, and `<calcGrabPrice>` shows `grab_price:` = the limit.
7. **Size not cut:** no `createWorkOrder(size_over_limit)` in the log, and the child order size equals the grab size.
8. **Grab re-arms:** after a partial fill, the next offer at or inside the limit triggers a new take (`<before issuing new grab goal:` in the log). The log must **not** show `grab cap reached:` before the order is filled.
9. **Many small takes:** because the grab re-arms, an order whose limit keeps getting touched sends one take order per touch. If that is too many orders, add the throttle in section 3b.
10. **Amends:** if traders change the order size or limit, check what happens to 156 and 1785. 156 is only read once, so an amended limit does **not** move the grab trigger.
11. **Production rules source:** production may also load rules from Q (`fixmsg_table`). Make sure the lines go into the source production actually reads.

---

## 8. Code check summary

| Step | Verified in code | Where |
|---|---|---|
| Rules run during order parsing, after size and limit are set | Yes | `Parameters.java:950-975`, `11338`, `13074` |
| Rule-added 156 is parsed if the order had none; a second 156 is ignored | Yes | `Parameters.java:2678-2681`, `11845` |
| Rules can compute values with `<js>`, several per line | Yes | `FixMsgConfig.java:150-164`; `ai.fixmsg.properties:585` |
| `SW` → grab_mode 4 → sweep venue set up and used | Yes | `Parameters.java:11874`, `ConcertStrategy.java:1008`, `TakeWorker.java:740` |
| Second field `1` → grab_mode 1, `grab_qs = 1` → normal take venue | Yes | `Parameters.java:11864-11871`, `FlexOrderStream.java:3865-3874`, `TakeWorker.java:743-744` |
| No SWEEP venue + one take venue → error; several → one random venue | Yes | `TakeWorker.java:560-566` |
| SWEEP venues come from the kdb venue table, built at start-up, no fallback level | Yes | `ExchangeMaster.java:231`, `398`, `997-1023`; `AggressionLevel.java:55`; `blp_lib.q:185` |
| Grab trigger: price at or inside the limit, and `qsize >= min(leftover, grab_qs)`; `grab_qs` default 5000 | Yes (screenshots of `Statics.java`) | `Statics.checkGrabChance` 2163-2166, 2236, 2243-2250; `AlgoConfig.java:3632` |
| Option A: third field = order size fires with size = leftover; `0` never fires | Yes (screenshots) | `Statics.checkGrabChance` 2165, 2260-2270 |
| Option B: third field `0` = all remaining shares | Yes | `Statics.checkGrabChance` 2256-2258; `CandidateProcessor.java:3492-3494` |
| Fourth field `1` = grab priced at the trigger price | Yes | `CandidateProcessor.java:3591` |
| Grab price more than `grab_price_range` bps (default 100) through the reference price rejects the order; 290 sets the range | Yes | `ABSStrategy.java:1102-1127`, `Parameters.java:3830-3838`, `AlgoConfig.java:3214-3218` |
| 1784 prices the take at the client limit | Yes | `ConcertStrategy.java:3534`, `AggressionLevel.java:92` |
| 1785 caps the order in `createAndScheduleWorkOrder` and in the venue packer | Yes | `ConcertStrategy.java:378`, `3490-3499`; `VenuePacker.finalCheck` 283-287 (screenshots) |
| Venue packer, one venue: size cut only by 1785, the venue's `maxsize`, a switched-off venue, or round-lot rounding when not the last slice | Yes (screenshots of `VenuePacker.java`) | `VenuePacker.computeValidOrderSize` 1081-1085, `finalCheck` 276-305 |
| Takes are sent as DAY orders; 248 sets their lifetime, then the AI cancels the rest (default 2 s) | Yes | `FlexLayer.java:1504-1519`, `AggressionLevel.java:98`, `ConcertStrategy.java:3507-3510`, `Parameters.java:16877-16880` |
| When a grab fires, NINJA's resting orders are cancelled to free the shares the grab needs | Yes | `CandidateProcessor.java:3618-3621` |
| Grab goals are ignored once the order's last goal is issued, and before a relay sub-order's first slice time | Yes | `ConcertStrategy.java:4563-4572` |
| No take while: short sell under a tick rule (`regSHO`), stock at its price limit, or limit out of the money | Yes | `ABSStrategy.java:1387-1394` |
| Grab blocks NINJA's normal work while it can fire; grab only tried while not done and not sleeping | Yes | `CandidateProcessor.java:2236-2243`, `3453-3475` |
| Grab "done" rule: with no 5th field (cap) in 156, the grab is never done and re-arms for the leftover | Yes (screenshot of `SysOrderInfo.java`) | `SysOrderInfo.set_grab_done()`, `grab_sleep()`; `FlexOrderStream.java:3814-3846` |
