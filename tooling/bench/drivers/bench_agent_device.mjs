// Benchmark agent-device on the same loop bench_appium.py runs, through its Node client (one daemon, no CLI start-up
// per command). Run from tooling/bench/drivers:
//
//   node bench_agent_device.mjs --serial SERIAL --package PKG --out results/agent-device.json
import { createAgentDeviceClient } from 'agent-device';
import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { parseArgs } from 'node:util';

const { values: a } = parseArgs({
  options: {
    serial: { type: 'string' },
    package: { type: 'string' },
    target: { type: 'string', default: 'Relationship to you' },
    'sheet-text': { type: 'string', default: 'How does Mio fit into your life?' },
    nav: { type: 'string', default: 'Account,Edit' },
    rounds: { type: 'string', default: '20' },
    out: { type: 'string' },
  },
});
if (!a.serial || !a.package || !a.out) throw new Error('--serial, --package and --out are required');
const rounds = Number(a.rounds);
const sheetText = a['sheet-text'];
const shots = join(dirname(a.out), 'shots-agent-device');
mkdirSync(shots, { recursive: true });

const now = () => performance.now();
const ms = (start) => Math.round((now() - start) * 10) / 10;
const sel = { platform: 'android', serial: a.serial };
// Every string a node carries, so a text check sees the same screen text Scout's Screen.text does.
const texts = (node) => Object.values(node).filter((v) => typeof v === 'string');
const hasText = (snap, text) => snap.nodes.some((n) => texts(n).some((s) => s.includes(text)));
// Full tree, like Appium's page source; agent-device's interactive-only mode would read less.
const snapshot = () => client.capture.snapshot({ ...sel, interactiveOnly: false });

async function waitFor(predicate, timeoutMs) {
  const start = now();
  let reads = 0;
  for (;;) {
    const snap = await snapshot();
    reads += 1;
    if (predicate(snap)) return [ms(start), reads];
    if (now() - start > timeoutMs) throw new Error(`condition not met after ${reads} reads`);
  }
}

const samples = Object.fromEntries(
  ['observe', 'screenshot', 'tap_cmd', 'tap_to_sheet', 'back_cmd', 'back_to_screen', 'swipe_cmd', 'poll_reads'].map((k) => [k, []]),
);
const meta = { driver: 'agent-device', version: '0.21.46', serial: a.serial, package: a.package, rounds };
const client = createAgentDeviceClient({ session: 'scout-driver-bench', lockPolicy: 'reject', lockPlatform: 'android' });

try {
  // apps.open sends a launcher intent, which restarted Twomi on its home feed. Address the device by serial
  // instead and act on the screen already in front, as Scout's activate_app resume does.
  let t = now();
  let snap = await snapshot();
  meta.first_read_ms = ms(t);
  if (snap.appBundleId !== a.package) throw new Error(`${a.package} is not in front (found ${snap.appBundleId}).`);
  // Reach the target screen the way driver mode confirmed (home -> Account -> Edit). Not timed.
  const byText = (s, text) => s.nodes.find((n) => n.ref && !n.systemBar && texts(n).some((v) => v === text));
  const navLabels = a.nav.split(',');
  const known = (s) => [a.target, ...navLabels].some((l) => byText(s, l));
  for (let i = 0; i < 40 && !known(snap); i += 1) { await new Promise((r) => setTimeout(r, 500)); snap = await snapshot(); }
  for (const label of navLabels) {
    if (byText(snap, a.target)) break;
    const step = byText(snap, label);
    if (step) {
      await client.interactions.press({ ...sel, ref: `@${step.ref}` });
      await new Promise((r) => setTimeout(r, 2000));
      snap = await snapshot();
      for (let i = 0; i < 10 && !known(snap); i += 1) { await new Promise((r) => setTimeout(r, 500)); snap = await snapshot(); }
    }
  }
  meta.navigated_to_target = Boolean(byText(snap, a.target));
  if (hasText(snap, sheetText)) throw new Error('The sheet is already open; close it and start on the screen that has the target.');
  meta.tree_nodes = snap.nodes.length;
  meta.tree_json_bytes = JSON.stringify(snap.nodes).length;
  const vp = snap.viewport;
  meta.viewport = vp;

  for (let i = 0; i < rounds; i += 1) {
    t = now(); snap = await snapshot(); samples.observe.push(ms(t));
    if (i % 2 === 0) {
      t = now(); await client.capture.screenshot({ ...sel, path: join(shots, `${String(i).padStart(3, '0')}.png`) });
      samples.screenshot.push(ms(t));
    }

    const target = byText(snap, a.target);
    if (!target) throw new Error(`${JSON.stringify(a.target)} is not on screen (round ${i}).`);
    t = now(); await client.interactions.press({ ...sel, ref: `@${target.ref}` }); samples.tap_cmd.push(ms(t));
    let [waited, reads] = await waitFor((s) => hasText(s, sheetText), 10000);
    samples.tap_to_sheet.push(Math.round((samples.tap_cmd.at(-1) + waited) * 10) / 10); samples.poll_reads.push(reads);

    t = now(); await client.command.back({ ...sel, mode: 'system' }); samples.back_cmd.push(ms(t));
    [waited, reads] = await waitFor((s) => !hasText(s, sheetText), 10000);
    samples.back_to_screen.push(Math.round((samples.back_cmd.at(-1) + waited) * 10) / 10); samples.poll_reads.push(reads);

    if (i % 2 === 0 && vp) {
      const x = Math.round(vp.width / 2);
      for (const [y1, y2] of [[0.7, 0.4], [0.4, 0.7]]) {
        t = now();
        // Command time only, as in bench_appium.py; skip the post-gesture double read.
        await client.interactions.swipe({ ...sel, from: { x, y: Math.round(vp.height * y1) }, to: { x, y: Math.round(vp.height * y2) }, postGestureStabilization: false });
        samples.swipe_cmd.push(ms(t));
      }
      await new Promise((r) => setTimeout(r, 800));
    }
    process.stderr.write(`round ${i + 1}/${rounds}\n`);
  }
} finally {
  await client.sessions.close().catch(() => {});
}

writeFileSync(a.out, JSON.stringify({ meta, samples }, null, 1));
const median = (v) => [...v].sort((x, y) => x - y)[Math.floor(v.length / 2)];
console.log(JSON.stringify(Object.fromEntries(Object.entries(samples).filter(([, v]) => v.length).map(([k, v]) => [k, median(v)]))));
