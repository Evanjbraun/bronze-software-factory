// What the page knows: the latest status, the event log, prompts, and open transcripts.
// Everything comes from the server's small JSON API, which reads the feed.

export const state = {
  ready: false,
  connection: "connecting", // connected | stale | disconnected
  meta: {},
  status: null,
  control: { stopped: false },
  events: [],
  eventsReady: false, // until the log arrives, figures from it show a dash, not a zero
  prompts: null,
  transcripts: {},
  repo: localStorage.getItem("factory.repo") || "",
  lastOk: 0,
};

const listeners = new Set();
export function subscribe(fn) { listeners.add(fn); }
export function changed() { for (const fn of listeners) fn(state); }

async function get(path) {
  const res = await fetch(path, { cache: "no-store" });
  if (!res.ok) throw new Error(`${path}: ${res.status}`);
  return res.json();
}

export async function setControl(stopped, reason = "") {
  const res = await fetch("/api/control", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Factory-UI": "1" },
    body: JSON.stringify({ stopped, reason }),
  });
  if (!res.ok) throw new Error((await res.json()).error || "the control didn't save");
  state.control = await res.json();
  changed();
}

export function setRepo(repo) {
  state.repo = repo;
  localStorage.setItem("factory.repo", repo);
  changed();
}

let watching = null;
let ended = false; // the watched run has finished
let settled = false; // and its transcript was fetched since: it won't change again
let fetching = false;
export function watchTranscript(job, done = false) {
  ended = done;
  if (job === watching) return; // renders call this every time; fetch only on a new run
  watching = job;
  settled = false;
  if (job) pollTranscript();
}

async function pollTranscript() {
  const job = watching;
  if (!job || settled || fetching) return; // one request at a time, however slow the feed
  const final = ended;
  fetching = true;
  try {
    state.transcripts[job] = await get(`/api/transcript?job=${encodeURIComponent(job)}`);
    if (final && job === watching) settled = true;
    changed();
  } catch { /* keep the last one */ } finally {
    fetching = false;
  }
}

async function pollStatus() {
  try {
    const data = await get("/api/status");
    state.meta = data.meta;
    state.status = data.status;
    state.control = data.control;
    state.connection = "connected";
    state.lastOk = Date.now();
    state.ready = true;
  } catch {
    state.connection = Date.now() - state.lastOk > 20000 ? "disconnected" : "stale";
  }
  changed();
}

async function pollEvents() {
  try {
    state.events = await get("/api/events?days=31");
    state.eventsReady = true;
    changed();
  } catch { /* the status poll reports the connection */ }
}

async function pollPrompts() {
  try {
    state.prompts = await get("/api/prompts");
    changed();
  } catch { /* optional */ }
}

export function start() {
  pollStatus();
  pollEvents();
  pollPrompts();
  setInterval(pollStatus, 4000);
  setInterval(pollEvents, 9000);
  setInterval(pollPrompts, 60000);
  setInterval(pollTranscript, 3000);
}
