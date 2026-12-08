# Real catalog path (feeds / APIs) — N8 stub

**Status:** design stub only (Tue Dec 8, 2026). No ingest code yet.  
**Supersedes for G1/G5:** polite HTML scrape freeze (`LIVE.md`, PR #126).  
**Parent plan:** [`NEXT.md`](NEXT.md) work package **N8** and decision **D6**.

## Why feeds

CommerceBench still needs a **large frozen real catalog** if frozen scores are to predict Live
(G1 / G5). Capture via polite page fetch failed: yield was too low and twins were not reproducible.
The next attempt is **structured product data**, not browsing:

| Source | Why it might work | Risk |
|--------|-------------------|------|
| Merchant **product feed** (CSV/TSV/XML/JSON) | Stable SKUs, prices, variants | Access + freshness SLA |
| **Shopify** bulk export / Admin API dump | Common stack; variant matrix intact | ToS / partner agreement |
| Partner **catalog dump** (one-time snapshot) | Deterministic index hash | Negotiation; PII scrub |

## Done when (N8)

1. Written ingest: feed or dump → `data/index/<name>/` with `manifest.json` sha256.  
2. One frozen errand pair smoke (same tools as Live; graded on the frozen twin).  
3. Methodology note that synthetic hard-wave remains the graded board until that smoke is green.

## Non-goals

- Re-opening HTML scrape at scale.  
- Real money or live Amazon checkout in CI.  
- Claiming G5 before a frozen↔live probe exists.

## Pointers

- Live track limits: [`LIVE.md`](LIVE.md)  
- Hard-wave (synthetic) board of record for difficulty: [`HARD.md`](HARD.md)  
- Phase decisions: [`NEXT.md`](NEXT.md) §6 D6–D7
