# CA-6119 Chat: hide messages by default, "Show messages" toggle — test cases

[cases.csv](cases.csv) holds 28 cases: 18 LIVE, 2 BE, 1 MOCK, 3 MANUAL, 4 DEV (tracking).

Sources: Jira CA-6119 (ACs, tracking), sub-tasks CA-6301/6302 (UAT Deployed), bug CA-6406 (iOS: tapping an empty
area no longer hides messages), the Claude Design export "Emotion Pack Prototype" (pill "Show messages: Off/On" with
a red dot), the Twomi Android screen map, and a driver-mode walk on the S22 with 1.22.0-UAT (2026-12-16).
No API contract for CA-6119. Not consulted: the tracking spreadsheet (Google Sheets, not opened).

## Seen on the device (Android 1.22.0-UAT, 2026-12-16)
- The pill is a control labelled `Show messages`, checked = On, unchecked = Off. Its visible "Off"/"On" text and the
  red dot are not in the UI tree (red dot needs a screenshot review).
- The sound button is `Avatar voice` (checked = sound on). The mute state persists between chat opens.
- A full-screen `Hide captions` button sits under the messages; tapping it hides everything and leaves
  `Show captions`. Scout refuses long-presses on messages because of it (TARGET_COVERED).
- hilarious_dog shows no Emotion pack heart in Sora or Hilarious Dog chats.

## Risks
| Risk | Impact | Cases |
| --- | --- | --- |
| Default not Off / not reset per open | main value lost | 01, 04, 13 |
| Muted user cannot follow the chat | access | 05, 06 |
| User misses replies, gift box or a failed send while Off | data/money | 11, 12, 19, 20 |
| Old clear-display tap lost (as on iOS, CA-6406) | regression | 17 |

## Exploratory charters
- Rapid double taps on the pill and on Avatar voice while a reply streams in (30 min): state and dot stay consistent.
- Pill with very long JP/ES/PT translations and large font size (30 min): no truncation of the state word.
- Incoming call / screen off while Off, then return (30 min).

## Open questions
1. PO/dev: returning from background — does it count as "opening the screen" (reset to Off) or keep the state? (TC-6119-24)
2. PO: the header for others' avatars shows no name today; AC "Header (back, name, menu) stay as today" — confirm no name is expected.
3. PO/dev: is the tap-anywhere clear display (Hide captions / Show captions) meant to stay alongside the pill? Android keeps it; iOS lost it (CA-6406).
4. Confirm on the device: the Emotion pack heart's label and which account has it (TC-6119-14/15).

## Accounts / data still needed
- An own avatar with the Emotion pack button (TC 14, 15, 22).
- BE triggers for the avatar-initiated push (18) and the Mari/Sora gift box (19).
