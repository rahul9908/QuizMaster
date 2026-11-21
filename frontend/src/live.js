// One shared live-update stream per tab (server-sent events from /api/events). The server only says
// *which* view changed ("library" or "boards"); subscribers then re-read their own data. EventSource
// reconnects by itself if the connection drops.
const BASE = import.meta.env.VITE_API_BASE || '/api';
const subs = { library: new Set(), boards: new Set() };
const statusSubs = new Set();
let source = null;
let connected = false;

function setConnected(v) {
  if (connected === v) return;
  connected = v;
  statusSubs.forEach((fn) => fn(v));
}

function ensure() {
  if (source || typeof EventSource === 'undefined') return;
  source = new EventSource(`${BASE}/events`);
  source.onopen = () => setConnected(true);
  source.onerror = () => setConnected(false); // the browser retries on its own
  for (const channel of Object.keys(subs)) {
    source.addEventListener(channel, () => subs[channel].forEach((fn) => fn()));
  }
}

export function onChange(channel, fn) {
  ensure();
  subs[channel].add(fn);
  return () => subs[channel].delete(fn);
}

export function onStatus(fn) {
  ensure();
  statusSubs.add(fn);
  fn(connected);
  return () => statusSubs.delete(fn);
}
