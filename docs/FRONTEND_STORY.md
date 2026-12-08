# Frontend Story & Conceptual Foundation

**Project:** Schrödinger's Server — Adaptive SSH Deception Research Platform  
**Specification Reference:** `SPEC.md`, `README.md`, `EVAL.md`, `docs/FRONTEND_CONTRACT.md`  
**Date:** November 2026  

---

## 1. Page Purposes & Takeaways

| Page / Route | One-Line Purpose ("What question this page answers") | One-Line Takeaway |
|---|---|---|
| **Mission Control** (`/mission`) | What is happening, and is the demo ready? | A cheap gatekeeper decides from initial events which sessions receive higher-fidelity deception. |
| **Session Forensics** (`/session`) | What exactly happened in one session? | Individual session progression reveals the exact moment and mechanism of tier escalation. |
| **Visitor Atlas** (`/visitors`) | What happens when someone returns? | Visitor memory tracks past interactions across sessions while Docker bridge limitations merge lab identities. |
| **Deception Engine** (`/deception`) | How does the technology work? | In-process session adaptation switches personas dynamically between T1 Lite and T2 Hardened. |
| **Model & Research** (`/ml`) | What we measured, and what we could not prove. | Displays the verdict from the experiment report. |
| **Resource Observatory** (`/cost`) | What hardware resources do tiers consume? | Shows measured container resources across repeats. |
| **Evidence Vault** (`/evidence`) | What verified research artifacts support these findings? | Pre-registered results and empirical data files remain accessible for independent inspection. |
| **Lab Console** (`/lab`) | What is the operational status of the local lab components? | Verified loopback probes and progress checklists report transparent component posture. |

---

## 2. Claims checked against repository evidence

| Display or removed claim | Source | Verdict |
|---|---|---|
| Overall verdict | results/exp1/EXPERIMENT1_RESULT.md:10 | TRUE, read at runtime |
| Report budget | results/exp1/EXPERIMENT1_RESULT.md:12 | TRUE, joined to the matching metrics record |
| Static ledger and secondary summaries | dashboard/evidence.py:9 | REMOVED, catalog supplies title, status and source |
| Minimal persona divergence | results/cost/COST_PER_TIER.md:3 | REMOVED, shared process limits interpretation |

## 3. Named Constants and Caps

| Constant Name | Value | Purpose / Rationale |
|---|---|---|
| `MAX_GALAXY_PARTICLES` | `50` | Prevents canvas rendering lag and DOM bloat during multi-session particle replay. |
| `MAX_GRAPH_NODES` | `30` | Bounds SVG constellation complexity to preserve 60fps interaction and mobile legibility. |
| `TIME_BUCKET_MINUTES` | `60` | Aggregation interval for session activity sparklines. |
| `TOUR_STEPS` | `5` | Five sequential steps in the interactive 2-minute demonstration tour. |
| `MAX_EXPERIMENT_ITEMS` | `30` | Maximum entries displayed in the experiment ledger timeline. |
| `MAX_RECENT_SESSIONS` | `50` | Maximum recent session rows loaded for real-time trajectory feeds. |

---

## 4. Backend Requests

The following requests are noted for future backend enhancement (no modifications made outside permitted files):
1. **Static Asset Route (`/static/<path>`)**: `dashboard/app.py` currently serves HTML via inline styles/scripts. Adding an endpoint to serve static assets from `dashboard/static/` would allow decoupling stylesheets.
2. **Recorded Terminal Output in Evidence API**: `results/demo/*proof*.json` currently records exit codes and stage decisions, but does not capture raw stdout/pty output. Adding a sanitized terminal transcript to demo evidence would enable terminal side-by-side comparison in Session Forensics.

---

## 5. NOT RUN Items

1. **Phase H**: **NOT RUN: waiting for docs/UI_PICKS.md**  
   (Implementation of React Bits / Motion primitives deferred until specification is provided).
2. **Visual Inspection Screenshots**: **NOT RUN: Chromium / Playwright not installed in local environment**  
   (Environment strictly preserved with zero unapproved external dependencies per project safety rules).

---

## 6. How to Start and View

Start the dashboard locally on loopback IPv4:
```bash
python -m dashboard.app --db gatekeeper/gatekeeper.db --mode LAB --port 8080
```
Open your browser to:
- Mission Control: `http://127.0.0.1:8080/mission`
- Session Forensics: `http://127.0.0.1:8080/session`
- Visitor Atlas: `http://127.0.0.1:8080/visitors`
- Deception Engine: `http://127.0.0.1:8080/deception`
- Model & Research: `http://127.0.0.1:8080/ml`
Decisions / Hour shows “Not enough time spread to draw a trend” when fewer than two distinct clock hours are observed. Trends cover up to the latest twenty hourly buckets.
