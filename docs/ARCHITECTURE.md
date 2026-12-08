# System Architecture & Technical Glossary

This document outlines the system architecture, component data flows, and canonical terminology for Schrödinger's Server.
Every description is grounded in and traceable to the system specification [SPEC] and repository documentation [README].

---

## 1. System Architecture Diagram

```mermaid
graph TD
    subgraph INGRESS ["Ingress Tier [SPEC §4]"]
        VISITOR["Adversary / Inbound Traffic"] --> SENSOR["Cowrie SSH Sensor [SPEC §5.1]"]
    end

    subgraph TELEMETRY ["Telemetry & Decision Tier [SPEC §4, §5.2]"]
        SENSOR -->|"JSON Event Stream [SPEC §5.1]"| GATEKEEPER["Gatekeeper Decision Engine [SPEC §5.2]"]
        GATEKEEPER -->|"HMAC-SHA256 Visitor Identity [SPEC §5.2]"| MEMORY["Visitor Memory (SQLite WAL) [SPEC §5.2]"]
        GATEKEEPER -->|"Monotone Upward Policy [SPEC §5.2, §5.3]"| POLICY["Escalation Policy & Budget Guard [SPEC §5.2]"]
    end

    subgraph DECEPTION ["Deception Personas [SPEC §4, §5.1]"]
        POLICY -->|"Default Triage [SPEC §5.1]"| T1["Tier T1: Lite Persona (Shell Emulation) [SPEC §5.1]"]
        POLICY -->|"Escalation [SPEC §5.1, §5.3]"| T2["Tier T2: Hardened Persona (Custom Filesystem) [SPEC §5.1]"]
        POLICY -.->|"DEFERRED [SPEC §0, §5.1]"| T3["Tier T3: Real VM (Full Virtualization) - DEFERRED [SPEC §0, §5.1]"]
    end

    subgraph OBSERVABILITY ["Observability & Reporting [SPEC §4, §5.6]"]
        GATEKEEPER -->|"Decision Audit Stream [SPEC §5.2]"| DB[("Decision Log [SPEC §5.2]")]
        DB --> DASHBOARD["Read-Only Dashboard [SPEC §5.6, README §4]"]
    end
```

---

## 2. Technical Glossary

- **Visitor**: A derived HMAC-SHA256 identifier. Salt configuration has a public development fallback. Sensor logs have separate privacy constraints (gatekeeper/visitor_memory.py, DATA.md).
- **Sensor (Cowrie)**: The pinned SSH honeypot daemon that ingests inbound traffic, enforces a consistent identity profile (Debian 12 bookworm, OpenSSH 9.2p1, kernel 6.1.0-21-amd64), and publishes structured event telemetry via adaptive Conch hooks (Status: lab-verified on loopback only; see results/exp0/ASTRA2_REPORT.md and HANDOFF.md) [SPEC §5.1, README §3].
- **Gatekeeper**: The centralized decision engine responsible for extracting stage features, computing model scores, enforcing budget constraints, tracking visitor history, and assigning honeypot tiers [SPEC §5.2, README §3].
- **Tier T1 (Lite)**: Low-interaction baseline emulation shell maintaining a matched identity profile with measured resource usage described in results/cost/COST_PER_TIER.md [SPEC §3, SPEC §5.1, README §3].
- **Tier T2 (Hardened)**: Medium-interaction emulation environment featuring a custom fake filesystem overlay, rich command outputs, and local decoy artifacts [SPEC §3, SPEC §5.1, README §3].
- **Tier T3 (Real VM - DEFERRED)**: High-interaction environment utilizing a proxy to sandboxed Linux virtual machine guests; explicitly marked as deferred pending hardware virtualization verification and gating [SPEC §0, SPEC §5.1, README §3].
- **Stage S1 (Handshake)**: The decision point following SSH key exchange and protocol version negotiation [SPEC §3, SPEC §5.1].
- **Stage S2 (Authentication)**: The decision point following credential submission and login verification [SPEC §3, SPEC §5.1].
- **Stage S3 (Session Setup)**: The decision point following channel allocation and pseudo-terminal or subsystem requests [SPEC §3, SPEC §5.1].
- **Stage S4 (First Command)**: The decision point immediately upon receiving the initial shell command [SPEC §3, SPEC §5.1].
- **Stage S5 (Command Burst)**: The decision point following the execution of multiple subsequent commands [SPEC §3, SPEC §5.1].
- **Model V**: The early-stage triage classifier evaluated on aggregate proxy features (results/exp0/POSTHOC_ML_EVAL.md) for the activity-based target defined in EXPERIMENT0.md [SPEC §3, SPEC §5.2, README §1].
- **Escalation Budget**: A pre-declared operational ceiling restricting the fraction of sessions escalated to higher tiers as exercised by budget tests (gatekeeper/test_session_budget.py) [SPEC §3, SPEC §5.2, README §3].
- **Gate 0**: The pre-registered empirical milestone evaluating whether learned statistical models demonstrate recall improvement over simple pre-declared baseline rules [SPEC §0, README §2].
- **Oracle Arm**: The retrospective hindsight simulation baseline that computes upper-bound yield efficiency assuming full post-hoc knowledge of session activity [SPEC §3, README §3].
- **Identity Profile**: A uniform system configuration across hostnames (`srv-app-01`), distribution banners (Debian 12 bookworm), OpenSSH version (`SSH-2.0-OpenSSH_9.2p1 Debian-2+deb12u3`), kernel versions (`6.1.0-21-amd64`), and account names shared across tiers for consistent presentation (config/identity.yaml) [SPEC §3, SPEC §5.1, README §3].

## Dashboard navigation

Dashboard (/), Mission Control (/mission), Session Forensics (/session), Visitor Atlas (/visitors), Deception Engine (/deception) and Model & Research (/ml). The Evidence & Proof footer links to Evidence Vault, Resource Observatory, Replay, Detector and Lab Console.
