# Actors and test accounts (agent guide)

Read this before picking, pinning or adding test accounts, or before `check_before_run`. The safety rules (UAT database
read only, credentials, naming accounts) are in `AGENTS.md` and always apply.

- Logins come from the shared UAT test passwords in `.env` (`SCOUT_UAT_TEST_PASSWORD`, then `_2`, `_3` ... for every
  further password; any account may use any of them, and Scout matches each account's stored hash locally), never a
  password in chat. With the database set, Scout picks a fitting account at run time and reads
  that account's email from the database, keeping it for that run only. A username the user pins with
  `set_actor_accounts`, or names for the run, always wins over the automatic pick.
- `check_before_run` and `run_suite_by_actor` (dry run) report the automatic picks under `auto_picked`; show them with
  `fixes` before a real run so the user can pin a different account where they want one. Only a per-actor login in
  `.env` or the shared password counts as a saved login; `logins_missing` lists actors with neither.
- Before adding an actor with `save_actor`, ask whether the case needs a different account. A ticket amount or
  avatar style is a condition on the case. Show the dry run and save only after the user approves.
- `ready` means the account fits, not that the case's steps are right. Confirm `check_on_phone` items on the device.
