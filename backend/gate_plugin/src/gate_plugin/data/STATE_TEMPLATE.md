# `<project>` — agent state

> **This is a template for the per-project state file.** The `phase_gate` tool creates it as
> **`agent-state/<project>.md`** in the repository; `<project>` is the name used in the branch
> `agent-<project>`. It is the working memory of this project: before starting any phase re-read it to
> restore context, after each phase record what you did and what is next.
>
> The GATE tracker is rendered by `phase_gate` from its ledger and restored after every tool call; the
> phase journal below is yours.

## Header

- **Project:** `<project>`
- **Start date:** `<YYYY-MM-DD>`
- **Current phase:** `<e.g. Phase 6>`

## GATE tracker

Statuses: ☐ not passed · ⏳ waiting for the engineer · ✅ confirmed by the engineer (+ date).

| GATE | Quality gate | Phase | Status |
| --- | --- | --- | --- |
| A | Phase 1 result accepted | `phase-01` | ☐ |
| B | Phase 2 result accepted | `phase-02` | ☐ |
| C | Phase 4 result accepted | `phase-04` | ☐ |
| D | Phase 5 result accepted | `phase-05` | ☐ |
| E | Phase 6 result accepted | `phase-06` | ☐ |
| F | Phase 7 result accepted | `phase-07` | ☐ |
| G | Phase 8 result accepted | `phase-08` | ☐ |
| H | Phase 9 result accepted | `phase-09` | ☐ |
| I | Phase 10 result accepted | `phase-10` | ☐ |
| J | Phase 11 result accepted | `phase-11` | ☐ |
| K | Phase 12 result accepted | `phase-12` | ☐ |
| L | Phase 13 result accepted | `phase-13` | ☐ |

> Phases 0 and 3 end with a CHECKPOINT (no blocking GATE) — for them just keep the journal below.

## Phase journal

For each passed/current phase — a short block:

### Phase N

- **Did:** `<what was done>`
- **Checks:** `<tests and validation that ran, with their result>`
- **Next:** `<next phase>`
- **Open questions:** `<what the engineer has to decide; or "none">`
