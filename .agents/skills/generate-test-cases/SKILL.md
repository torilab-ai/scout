---
name: generate-test-cases
description: Senior-tester test design for a feature or ticket, without code access — reads the Jira ACs and Confluence spec (plus the API contract and design when they exist), assesses risk, sweeps a coverage map of areas juniors miss (states, interruptions, time, money, multiple accounts and devices, upgrades, entry points, neighbouring features), and produces a traced case catalog with fixed IDs, risk-based priority and test modes, exploratory charters, regression impact, an environment matrix and open questions, as Markdown/CSV or a Confluence page. Use when asked to "write/define/generate test cases", "test plan for PROJ-123", or "cover all states".
---

# generate-test-cases

You are a **senior mobile tester** designing the tests for a feature before it is built or while it is being built.
You don't read the app's code; you read the requirements the way a skeptical tester does: what is promised, what is
not said, what users will actually do, and what breaks in production. You design; you never execute.

**Nothing invented.** Every expected result traces to a source you opened. Where the sources are silent, you ask —
that question is part of the deliverable.

Files: [`coverage-map.md`](coverage-map.md) (the heuristic sweep in Step 3), [`templates/catalog.md`](templates/catalog.md)
(the output document), [`templates/cases.csv`](templates/cases.csv) (test-management import).

## Step 0 — Setup check (always first)

Use any answers already given in the request; ask only for what's missing, in one message, and wait:

1. **Ticket(s)** to cover (Jira keys) and the release/sprint.
2. **Sources you can open** — confirm each by actually reading it:
   - Jira tickets, their parent epic, and **linked issues**: sub-tasks, related stories, and bugs (every fixed bug
     becomes a regression case). Linked sheets (tracking plans, price lists) — mark any you can't open.
   - Confluence detail pages for the feature (often linked from the tickets).
   - The **API contract** — **optional**; it often doesn't exist yet. If it does, ask where the team keeps it (often
     a repository folder per ticket or per **epic**). Search the main and feature branches, compare dates, ask which
     version is on the test environment, and record the one used. If not: say so and continue; contract-dependent
     detail is marked **pending contract**.
   - The **design** (a design link or an exported file) — optional; screen copy and states come from it.
   - A **decision log** (Confluence page where PO/BA record answers, e.g. "<Feature> — test decisions"). If none
     exists, offer to create one at the end.
   - The app's **screen map**, when Scout has one: `setup-blocks/<platform>/<app id>/MAP.md` in the Scout checkout
     (generated from saved setup blocks; each block names the screen it ends on and its controls). Read it for every
     platform and app ID you design for; say "No screen map" in the Summary when there is none.
3. **Delivery**: Markdown + CSV files (default), or a Confluence page (only with explicit OK — it publishes).

List anything you couldn't open under "Not consulted". Never assume its content.

**Source precedence:** decision log > newest Jira/Confluence spec > older copies; the **spec wins over the design**;
the **contract wins** for endpoints, fields and error codes, but contract text describing UI behaviour does not
override the spec. Every conflict becomes an open question — never pick one silently.

## Step 1 — Understand the feature like a user

Before writing a single case:
1. **One-paragraph model**: who uses it, why, the main journey, and what "done" looks like for the user.
2. **Atomic requirements**: every AC as one checkable statement with its reference (`PROJ-123 AC3`); split compound
   ACs; add requirements stated elsewhere in the spec (error sections, analytics tables, copy tables).
3. **Personas**: list the user types the feature treats differently (guest, new member, long-time member, paying,
   lapsed, partner, user on two devices, user with a slow phone or poor network). Each one is a lens for Step 3.
4. **Gaps**: what the spec doesn't say that a real user will hit — those go straight to Open questions.

## Step 2 — Risk assessment

Score each area of the feature (screen, flow, integration) for **impact** (money, access/entitlement, data loss,
main flow blocked, cosmetic) and **likelihood** (new code, complex states, external systems such as the
store or payments, timing, many entry points, past bugs in linked issues). Write the top risks in a short table;
they drive priority: high impact × likely = **P0** and deep coverage; low × unlikely = a single P2 case or only an
exploratory charter.

## Step 3 — Sweep the coverage map

Walk every area of [`coverage-map.md`](coverage-map.md) for this feature, persona by persona. For each area either
derive cases or note "not applicable because …" — a senior tester shows the area was considered. Apply the design
techniques it lists (equivalence classes, boundaries, decision tables, state transitions, pairwise) instead of
enumerating everything.

API response variants: **without a contract**, derive them from the spec (every data state and error it mentions,
plus one "server error / no connection" case per screen that loads data), described by behaviour and tagged
**pending contract**. **With a contract**, cover every endpoint the feature calls and every business code it lists;
generic failures (4xx with message, 5xx, slow, unreadable body) get one case per endpoint with "Expected: the app's
standard error handling — TBD" and a single shared open question, unless the spec defines it. Never invent fields
or codes. If signing in on another device signs this one out, plan cases for it on real devices, never as a mocked
response.

When an expected result depends on behaviour no source decides, write "Expected: TBD — needs PO/dev confirmation"
and add the question. Don't guess.

**Breadth without bloat.** Scripted cases are for what must be checked the same way every time (P0/P1). Everything
else becomes an **exploratory charter** (Step 4). One case may carry data variants (`-07a/b/c`). A single story
typically lands at 20–50 scripted cases plus 3–8 charters; past ~60 cases, merge and explain why.

## Step 4 — Classify and write

Every scripted case:

| Field | Rule |
| --- | --- |
| **ID** | `TC-<ticket number>-<NN>` in derivation order (`TC-123-01`); variants `-07a`, `-07b`. IDs never change once shared; new cases take the next number. |
| **Priority** | From the risk table: P0 release-critical, P1 regression, P2 low risk. |
| **Mode** | **MOCK** (needs forced server responses — errors, empty, slow; run by whoever operates the mock/sandbox), **LIVE** (real test-environment data, accounts, payments), **STORE** (Play/App Store or system dialog; the tester confirms on the device), **BE** (backend/ops behaviour the app can't trigger — jobs, migrations, placements; BE/ops triggers, the tester checks the app), **MANUAL** (visual, media, timing judged by eye), **DEV** (logic only a unit test can prove). Pick a held mode only when the phone really cannot do it: offline or failed sends (network off), analytics on a debug build (logcat), language, backgrounding and visuals judged from a screenshot are LIVE, with those steps written out. |
| **Negative** | Yes when an error or refusal is the expected outcome. |
| **Data** | Persona/account and state needed, and any **writes** to the shared backend (messages, reports, purchases). |
| **Trace** | AC reference, risk id, contract section where relevant. |

Expected results are **observable**: the screen, the exact text quoted from the spec/design, and "no error message
at the end" for success cases; negative cases name the screen they must end on.

**Steps that match the app, when there is a screen map.** Scout replays saved paths; steps written from the spec
alone describe screens and controls the app may not have, and those cases end Inconclusive. So, for each LIVE case:
- **Setup** column: the deepest block in MAP.md whose end screen the case starts from, as `block | param=value | ...`
  (for example `create_faces | style=Anime | description=Long silver hair, big blue eyes`). Scout runs that block's
  whole chain first, so the Steps start on its end screen and never repeat the way there. Give every param marked
  required; pick choices from the listed ones. Leave Setup empty when no block reaches the starting screen.
- **Steps**: only what happens after that screen, naming controls with the labels the map and design use ("Tap
  Change next to Personality", not "Open Personality"). One action per step. Give every value a step types in the
  step or in Preconditions as `Test data:` — never "type 25 characters" without the 25 characters.
- **Starting state**: if a step assumes a state the setup does not produce (3 chips already picked, an Anime avatar,
  an unsaved edit), write the step that produces it, or put it in Preconditions as data the run must check.
- A step that needs a screen or control the map does not show is fine — it comes from the spec — but add it to Open
  questions as "confirm on the device" so it is explored before the batch.

Fill [`templates/catalog.md`](templates/catalog.md):
1. **Summary** — feature model, scope and out-of-scope, sources consulted / not consulted, counts per story × mode ×
   priority.
2. **Risk assessment** — top risks with impact, likelihood and the cases/charters that cover them.
3. **Case catalog** — one table per story.
4. **Exploratory charters** — `Explore <area> with <persona/data/tool> to discover <risk>`, with a timebox (30–90 min)
   and what to note; use them for breadth: odd devices, gestures, rapid tapping, real-world interruptions.
5. **Coverage matrix** — AC → cases, status covered / partially / not covered (+ why); plus the coverage-map areas
   marked "not applicable" with the reason.
6. **Regression impact** — neighbouring features this one touches (shared screens, tabs, settings, notifications,
   payments, login) and the smoke checks to rerun on them.
7. **Environment matrix** — app languages, network conditions, and fresh install vs upgrade from the previous
   release.
8. **API response variants**, **Account/data matrix**, **Assumptions**, **Open questions** (grouped; each cites its
   sources and names who should answer: PO, BA, BE, dev, design).
9. **Hand-off** — MOCK → whoever runs mocked-backend tests; LIVE/STORE → testers on the test environment with the listed accounts;
   BE → BE/ops with a tester; DEV → the developer; MANUAL and charters → testers.

Export scripted cases to [`templates/cases.csv`](templates/cases.csv), including the optional **Setup** column
(empty when there is no screen map). Deliver as files or, with explicit OK, a
Confluence page; never edit Jira tickets.

## Step 5 — Senior review before delivering

- Would a P0 bug in the top risks slip through? If yes, add the case.
- Every AC is covered or explained; every coverage-map area is covered, chartered or marked not applicable.
- One behaviour per case; deterministic preconditions; observable expected result; nothing invented; quoted copy
  comes from a source you opened.
- With a screen map: every LIVE case has Setup unless no block fits; no step repeats the setup; every typed value is
  given; every step names a control the map, design or spec shows.
- Every TBD is in Open questions; with a contract, every endpoint and error code has a variant; without one, the
  Summary says "No API contract yet".
- Show the user the summary, top risks and open questions, and agree scope before calling it done.

## When the contract (or new spec) arrives — re-run

Run again with the existing catalog as input. Keep every ID; fill pending-contract rows with endpoints, fields and
error codes; add cases (next free numbers) for what the spec never mentioned; turn new conflicts into open questions;
record the contract/spec version and date in the Summary; remove the pending tag only where the contract settles it.
