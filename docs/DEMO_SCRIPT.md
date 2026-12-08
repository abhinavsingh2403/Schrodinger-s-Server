# Ten-minute dashboard demonstration

## Before the demo

Use the native WSL checkout with the Cowrie environment active. Check listeners with `ss -ltnp`. Prepare the populated database in [the runbook](DEMO_RUNBOOK.md#populated-dashboard-on-loopback) and keep its printed path. The times below are speaking cues.

| Minute | Action and visual | Say |
|---|---|---|
| 0 | Run `bash harness/demo/start_live_demo.sh`. Save DEMO_DIR and the printed stop command. | We are running a loopback lab with scripted visitors. |
| 1 | Open the printed dashboard URL and point to the provenance on /. | These labels tell us where the displayed data came from. |
| 2 | Run the printed bot_like command and open /mission. | Each chip represents a stored decision. |
| 3 | Open that session on /session and read its final tier. | This is the tier recorded for this connection. |
| 4 | Run the printed interactive command and inspect its PTY decision. | LAB_DEMO_NOT_ML identifies a declared policy rule. |
| 5 | Open /deception and point out the persona associated with that tier. | The personas share one sensor process. |
| 6 | Run slow_recon and follow the same session on /mission. | Watch the recorded stage as commands arrive. |
| 7 | Inspect its sequence on /session. | We can check whether the same connection actually switched. |
| 8 | Repeat interactive from the same address and open /visitors. | The native lab lets us compare sessions for this masked visitor. |
| 9 | Open /ml, show the control verdicts, then run the printed stop command. | The controls found no validated ML gain [results/exp1/EXPERIMENT1_RESULT.md]. |

## If the live run fails

Stop the launcher using its printed command. Use the database created by the runbook's Python block. Run `python -m dashboard.app --db "DB_PATH" --mode LAB --host 127.0.0.1 --port 8105` with the printed path. Say “This is scripted SYNTHETIC data.” Walk through the stored sessions and report any missing transition as observed.

## Examiner questions

- **How is identity configuration shared across tiers?** T1 and T2 read the shared identity configuration. (Viva Q19)
- **What is the difference between Plan A and Plan B escalation mechanisms?** Plan A switches the in-process persona through the Cowrie adapter. (Viva Q20)
- **What safety restrictions are enforced regarding honeypot network egress?** Docker demonstrates internal service isolation and edge-only loopback publishing. (Viva Q21)
- **How does the repository guard against fabricated numbers in reports and UI?** Tests check for random updates, literal session arrays and selected copied base-rate values, and exercise provenance and unavailable data. (Viva Q22)
- **Which Docker network settings do the infrastructure tests check?** Infra tests check network membership and loopback publication on the edge. (Viva Q24)
- **How is offline/live feature parity verified?** The scoring tests compare feature vectors and predictions on fixture inputs. (Viva Q25)
- **Why was Tier T3 (Real VM) deferred in the current implementation?** The T3 guest is deferred. (Viva Q27)
- **What is the status of third-party detector evaluation (EVAL H4)?** H4 remains INCONCLUSIVE. (Viva Q29)

## Never say

Avoid claims of validated ML, savings, safety PASS, real attackers, T3 implemented, or completed human-study results.
