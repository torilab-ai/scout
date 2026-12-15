# CA-6030 Emotion pack: test cases

[cases.csv](cases.csv) holds 38 cases: 21 LIVE, 10 MOCK, 4 BE, 2 MANUAL, 1 DEV. This is a trial set, not a finished catalog:
there is no risk table, charters or regression list yet.

Sources: Jira CA-6030 (34 ACs) and the API contract `ca-6030-emotion-pack`.
Not consulted: the PRD (404), the design prototype, details of the linked bugs.

## Not covered yet
AC3, AC4, AC6, AC23 and AC28 have no case.

## Open questions
1. PO: does the launch price end on Jan 7 (AC7) or Jan 15 (contract, and seen on the device)?
2. PO/BE: who can buy? The contract says exactly one outfit, any style. AC1, AC3 and AC8 say it differently.
3. PO: refund text. "{n} tickets refunded" (contract) or "2 tickets refunded" (AC30)?
4. BE: the contract says it is not deployed to UAT, while the ticket says "Uat Deployed".
5. PO/dev: what does the app show when the purchase is refused (7000, 7001) and when the pack state cannot load?

## Accounts still needed
- An own avatar that can still get the pack (one outfit, pack not bought): most LIVE cases need it.
- The same with fewer than 2 tickets.
- An account without an avatar.
- Another user's public avatar, and an Exclusive one, that have the pack.
