# MedBridge demo script (about 6 minutes)

Reset first: `cd backend && python -m scripts.seed --reset`. Servers: backend :8000, frontend :5173. Sign in from the picker; use **Switch user** to change role.
All data is simulated (a header strip says so). Figures below were checked on screen on 30 Nov 2026 with the illness forecast on; re-check before presenting.
If a Gemini key is set the agent runs in AI mode, otherwise (or if the model fails) it says "Rules mode - no AI used". Both are fine; do not claim AI mode unless the run says so.

## 1. Illness outlook (30 s) - Ada Okafor (pharmacist, R)
**Illness outlook**: 4-week malaria forecast, method label, backtest against baselines, demand factor (about 1.22 for R). Simulated data; no accuracy claim.

## 2. Shortage rescue (90 s)
**Shortage rescue**: Artemether-Lumefantrine pack, 60 available, 4.9 days of cover, **need 111** (80 without the outlook), projected stockout shown. A can offer **25**; B can supply the full **111** (it can safely spare more, 152, but the request is capped at the need). Click **Ask agent to resolve**: it requests 111 from B. The agent only requests; people approve.

## 3. Approval and delivery (90 s)
Chidi (B): **Approve and reserve** (tick the physical check). Ada (R): **Accept offer**. Chidi: **Start preparing**, **Mark ready for pickup**, **Dispatch** (optional expected arrival). Ada: **Mark arrived**, then **Confirm receipt**. Overview for R now shows **171 available, 14.0 days of cover**. Updates are staff-recorded, not GPS.

## 4. Incoming orders (45 s) - Ada, **Supply planning**
Show this while R still has its shortage (before step 2's request, or after a reset), then cancel the order (or use **Mark received** to show the stock is added once); once R is restocked there is no shortage left to reduce. Record an order for the Artemether-Lumefantrine pack due in 2 days: it is labelled **Counted: due before stockout** and reduces the need. An order due on or after the projected stockout date is **Later**, and a past-due one is **Overdue**; neither is counted. Incoming stock never increases what a facility can share.

## 5. Expiry rescue (60 s) - Bayo (pharmacist, A)
Overview shows **200 units unlikely to be used before expiry** (ORS, 500 on hand, 60 days). **Shortage rescue**, **Expiring stock**, **Offer unused stock to a nearby facility**. The agent requests 200 from B. Bayo approves, Chidi accepts, Bayo prepares and dispatches, Chidi records arrival and confirms receipt. B's ORS goes from 100 to 300. The cold-chain insulin vial is blocked (temperature-sensitive).

## 6. Safe disposition (60 s) - Tunde Lawal (waste officer, R)
**Disposition**, **Flag an item**, choose `PCM-0412-R`: rule D3, regulated disposal. Confirm route, **Record handover** to the simulated handler (not a real company), **Close with certificate**. A person confirms every route; MedBridge records waste, it never treats it.

## 7. Stock plan (45 s) - Ada, **Supply planning**, **Stock plan**
**This hospital**: Artemether-Lumefantrine, simulated 6-month restock schedule. Show the action cards, the early gap with its action date (R runs out before the next delivery; an order at that delivery cannot fix it), and the low / expected / high table. Then **Example scenario**: fixed invented numbers (order 630, up to 136 units may be offered early). Say that for an item with a schedule the plan limits expiry warnings, rescue surplus and what a donor may share (it can only lower the limit); the default demo donors have no schedule, so the earlier steps are unchanged. Long-range accuracy is untested.

## 8. Overview and History
Overview shows needs-attention counts and simulated results; **History** shows the audit trail.

## Be ready to say
- Gemini has been exercised with a real key (tool-calling runs through the worker and from the UI); the model can skip steps or make invalid calls, which the backend rejects. Free-tier quota can force Rules mode.
- The background worker is a separate process (`python -m scripts.run_worker`); it is not running unless you start it.
- No real sign-in (demo-user picker), simulated data, legality not confirmed, no accuracy or lives-saved claims.
