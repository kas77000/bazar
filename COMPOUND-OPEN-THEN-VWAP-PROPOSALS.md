# Open auction then VWAP: two compound proposals

**Goal:** trade the open auction (a % of auction volume, like SMOO), then switch to VWAP for the rest of the quantity. It must wait for the **real** open, even when the open is late (for example a Japan stock opening at 09:06 instead of 09:00).

**Why not the time-based compound (`139=3`)?** It switches at a fixed time and doesn't wait for the real open. In Japan, the SMOO leg was cancelled at 09:00:05 while the stock only opened at 09:06.

There are two proposals:

| | Proposal 1: VWAP/VWAP on first fill | Proposal 2: JS trigger on market status |
|---|---|---|
| Setup | FIX tags only | New JS file plus a config line (IT) |
| Switches when | The order gets its first fill | The stock's status is "opened" |
| Waits for a late open | Yes | Yes |
| Can get stuck | No (both legs are VWAP) | No |
| Fresh VWAP curve for the continuous session | Yes, except up to the first fill when the auction gets nothing | Yes, always |

---

## Proposal 1: VWAP/VWAP compound, switch on the first fill

### Order string

```
9001=COMPOUND;9012=139=1;9060=0_1=VWAP^217=1^283=2,0.01_1=VWAP^15=1
```

If the client sets `218`, `LOR` or `155` on the parent order, add `237=218,LOR,155` to `9012` so they are copied into the legs:

```
9001=COMPOUND;9012=139=1^237=218,LOR,155;9060=0_1=VWAP^217=1^283=2,0.01_1=VWAP^15=1
```

### What each part does

| Part | Meaning |
|---|---|
| `9001=COMPOUND` | The parent is a compound order: it runs one leg (sub-order) at a time. |
| `139=1` | Switching is based on **position**, meaning the % of the order filled (`RelayScheduler.handleCompoundPosition`). |
| `237=218,LOR,155` | Copies these parent tags into every leg. If a leg sets the same tag itself, the leg's own value wins. |
| `9060=...` | The list of legs, separated by `,`. Each leg is `<threshold>_<leg parameters>`. |
| `0_` | Leg 1 runs while 0% to 0.01% of the order is filled. |
| `1=VWAP` | Leg 1 is a VWAP order. |
| `217=1` | Turns on the open-auction (smart open) logic inside leg 1. Before the open, it joins the auction like an SMOO, for a % of auction volume (`218`). |
| `283=2` | The base price source for the auction order. |
| `0.01_` | Leg 2 starts once **0.01%** of the order is filled. The code multiplies by 0.01, so the threshold is 0.0001 (the smallest value it accepts). In practice that means **any fill**. |
| `1=VWAP^15=1` | Leg 2 is a VWAP with `15=1`. |

### Behaviour

1. **Before the open:** leg 1 (VWAP with `217`) is sent for the **full** quantity. The position cap doesn't apply to `217` legs before the open (`FlexOrderStream.relaySubParamOrder`). It runs the SMOO auction logic (`trySmartOpen`) and follows `218`, `LOR` and `283`.
2. **Late open:** leg 1 keeps waiting until the stock **really** opens. There is no fixed switch time.
3. **Auction fills:** the fill is above 0.01%, so on the next cycle leg 1 is closed and leg 2 starts as a **new** VWAP. Its volume curve is set up fresh from that moment.
4. **Auction doesn't fill:** leg 1 carries on as a normal VWAP in continuous trading until its first fill, then switches to leg 2. Nothing gets stuck, because both legs can trade in continuous.

### Things to know

- **In logs, leg 1 shows as VWAP, not SMOO.** It behaves like an SMOO in the auction, but its algo is VWAP.
- **`217` must stay inside leg 1.** You can also put it on the parent (see the variant below), but leg 1 always needs it.
- **Switch check is per cycle.** The switch is checked once per cycle, so leg 1 keeps whatever it fills before the check (the auction fill, or one child order in continuous). That's expected.
- **Stale curve without an auction fill.** If the auction doesn't fill, the slice up to the first fill is traded on leg 1's original curve. That's one child order at most.

### Variant: `217` on the parent as well

This is for when the client (or IT) also puts `217` on the parent order:

```
9001=COMPOUND;9012=139=1^217=1;9060=0_1=VWAP^217=1^283=2,0.01_1=VWAP^15=1
```

`217` can also come as a tag the client sets on the parent instead of inside `9012`. The result is the same.

**What changes:** before the first leg is sent, the compound checks the parent (`FlexOrderStream.relaySmartOpenOrder`). If the parent has `217` and the stock isn't open yet, leg 1 is turned into a **real SMOO**, even though it is written `1=VWAP`. The parent itself doesn't become a smart-open order, because its relay is already COMPOUND (`Parameters.setSmartOpenRelay`).

**Behaviour:**

1. **Before the open:** leg 1 runs as an **SMOO** for the full quantity. It waits for the real open, so a late open is handled.
2. **At the open:** the SMOO closes itself, whether or not it got a fill.
3. **Auction filled:** the fill is above 0.01%, so leg 2 starts as a new VWAP. This is the same as the main version.
4. **Auction did not fill:** the fill is still 0%, so the compound sends leg 1 **again**, this time as a VWAP. It is sent after the open, so its size is capped at the 0.01% threshold, rounded up to about **one lot**. When that lot fills, leg 2 starts as a new VWAP.

So the only difference is an **extra one-lot VWAP sub-order** when the auction gets no fill (SMOO → one-lot VWAP → VWAP). It doesn't get stuck. The upside is that leg 1 shows as **SMOO** in the logs and the `compoundalgo` table.

| | Main version (`217` in leg 1 only) | Variant (`217` on parent and in leg 1) |
|---|---|---|
| Leg 1 before the open | VWAP running the auction logic | Real SMOO |
| Auction filled | → leg 2 VWAP | → leg 2 VWAP |
| No auction fill | Leg 1 VWAP continues until its first fill → leg 2 VWAP | One-lot VWAP → leg 2 VWAP |

> **Never put `217` on the parent only.** If leg 1 doesn't have it (directly or through `237`), leg 1 is sent before the open as a plain VWAP capped at about one lot. There is no auction participation.

---

## Proposal 2: JS trigger, switch when the market is opened

The compound asks a small JavaScript function every cycle which leg to run. The function looks at the stock's status: **not opened → leg 0 (SMOO), opened → leg 1 (VWAP)**.

### Order string

```
9001=COMPOUND;9012=139=OpenSwitch;9060=0_1=SMOO^217=1^283=2,1_1=VWAP^15=1
```

With the client tags on the parent:

```
9001=COMPOUND;9012=139=OpenSwitch^237=218,LOR,155;9060=0_1=SMOO^217=1^283=2,1_1=VWAP^15=1
```

### What each part does

| Part | Meaning |
|---|---|
| `9001=COMPOUND` | Compound parent order. |
| `139=OpenSwitch` | A non-numeric value means "use the JS trigger with this name" (`Parameters.__p_139`, compound mode 100). The name must match the one registered in the JS file. |
| `237=218,LOR,155` | Copies these parent tags into every leg. |
| `0_` / `1_` | Here these are only leg numbers. The JS function decides which leg runs. |
| `1=SMOO^217=1^283=2` | Leg 0: SMOO with smart-open rate type `217` and base price `283=2`. |
| `1=VWAP^15=1` | Leg 1: VWAP with `15=1`. |

### Behaviour

`RelayScheduler.handleCompoundTrigger` calls the JS function every cycle:

1. **Before the open:** the function returns 0, so the SMOO leg runs.
2. **Stock opens:** the function returns 1. The SMOO leg is closed and a **new** VWAP leg starts on the remaining quantity, with a fresh curve.
3. **SMOO got no fill:** VWAP still starts at the open. Nothing gets stuck.
4. **Late open:** it stays on SMOO until the stock is really "opened".
5. **After switching:** it never goes back to SMOO, even after a halt.

### When "opened" becomes true, by market

The config can force a stock's status to "opened" after a delay (the `320`/`162` rules in `ai.fixmsg.properties`). Those rules also apply here.

| Market | Switches to VWAP |
|---|---|
| Japan | At the real open (excluded from the forced rule) |
| Most other markets | At the real open, or at the latest 60 s after the scheduled open |
| KS | At the real open, or at the latest 180 s after the scheduled open |
| TB | At the real open, or at the latest 300 s after the scheduled open |

### Setup (IT)

**1. Create `config/ai.compoundtrigger_openswitch.js`.** It's based on the existing `ai.compoundtrigger_trowe_preopen.js`:

```js
var r = new IFCCompoundTrigger() {
    computeAlgo0: function(sorder, id, cfg) {
        if (cfg == null || cfg.algos == null || cfg.algos.length < 2) {
            flexorderstream.rejectOrderAndNotify(sorder, OrderErrorType.INVALIDCOMPOUND, "OpenSwitch needs 2 legs");
            return -1;
        }
        // once switched, never go back (e.g. after a halt)
        if (sorder.parameters().compoundAlgoTrigger().mode() > 0) return 1;
        if (sorder.stock().opened()) return 1;   // market opened -> VWAP leg
        return 0;                                 // not opened yet -> SMOO leg
    },
    computeAlgo: function(sorder, id, cfg) {
        var algoid = this.computeAlgo0(sorder, id, cfg);
        if (algoid >= 0) {
            flexorderstream.sendParamPortSym(sorder, "ALT_ALGO", cfg.algos[algoid] + "^ALGO_" + algoid);
        }
        return algoid;
    },
    positionPercent: function(sorder, id, cfg, algoIndex) {
        return 1.0;   // each leg gets the full remaining quantity
    }
};
RelayScheduler.addCompoundTrigger("OpenSwitch", r);
```

**2. Register the file.** Add one line to `config/ai.flexorderstream.properties`, under the existing triggers:

```
ai.compoundtrigger_spread.js
ai.compoundtrigger_trowe_preopen.js
ai.compoundtrigger_openswitch.js
```

**3. Restart or reload** the engine so the trigger is registered. After that, `139=OpenSwitch` is accepted. If the name isn't found, the order is rejected with `invalid compound algo mode tag139`.

**4. Don't reuse `TrowePreopen`.** When it switches, it adds `^10=vwap^263=vwap` to the second leg.

---

## Which one?

- **Proposal 1** needs no code change, so it can be set up right away with FIX tags.
- **Proposal 2** is cleaner: it switches exactly at the open, and the continuous session always runs on a fresh VWAP curve. It needs IT to deploy the JS file.

Neither has been tested yet. On the first test, check the `compoundalgo` table:
- The first leg runs the auction: VWAP for proposal 1, SMOO for proposal 2.
- The switch line appears right after the open (proposal 1: after the first fill).
- The second leg is a new VWAP.
