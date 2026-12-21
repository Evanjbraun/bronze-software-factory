// Derived views of the feed: tasks, the inbox, runs, spend and analytics. Pure functions of the
// state, cached on the inputs they read.

const AGENTS = new Set(["builder", "reviewer"]);

export const ts = (iso) => (iso ? new Date(iso).getTime() : NaN);

function memo(fn) {
  let key = [];
  let value;
  return (...args) => {
    if (args.length === key.length && args.every((a, i) => a === key[i])) return value;
    key = args;
    value = fn(...args);
    return value;
  };
}

// ---- tasks: the active ones from the status, the rest from the log ----

export function repos(state) {
  const all = new Set();
  for (const t of state.status?.tasks || []) all.add(t.repo);
  for (const e of state.events) if (e.repo) all.add(e.repo);
  return [...all].sort();
}

// The status also lists the month's finished tasks, whose cost still counts against the caps.
const FINISHED = new Set(["done", "cancelled"]);

export function activeTasks(state) {
  return (state.status?.tasks || []).filter((t) => !FINISHED.has(t.task.state) && (!state.repo || t.repo === state.repo));
}

const buildHistory = memo((events, repo) => {
  const tasks = new Map();
  for (const e of events) {
    if (repo && e.repo !== repo) continue;
    const id = e.event.task;
    let t = tasks.get(id);
    if (!t) {
      t = { id, repo: e.repo, objective: "", entries: [], runs: new Map(), approvedAt: null, readyAt: null,
        approvedPrAt: null, mergedAt: null, endedAt: null, prAt: null, state: e.after, changes: 0, builds: 0 };
      tasks.set(id, t);
    }
    t.entries.push(e);
    t.state = e.after;
    const at = ts(e.at);
    const kind = e.event.kind;
    if (kind === "contract_approved") {
      t.objective = e.event.contract?.objective || t.objective;
      t.contract = e.event.contract;
      if (t.approvedAt == null) t.approvedAt = at;
    }
    if (e.after === "awaiting_approval" && e.before !== "awaiting_approval" && t.readyAt == null) t.readyAt = at;
    if (kind === "pr_approved" && e.after === "merging") t.approvedPrAt = at;
    if (kind === "merged" && e.after === "done") t.mergedAt = at;
    if (kind === "changes_requested" && e.before === "awaiting_approval") t.changes += 1;
    if (["failed", "cancelled", "done"].includes(e.after)) t.endedAt = at;
    if (e.commands?.some((c) => c.kind === "publish") && t.prAt == null) t.prAt = at;
    if (e.commands?.some((c) => c.kind === "launch_run" && c.role === "builder")) t.builds += 1;
    if (e.run) t.runs.set(e.run.id, { ...e.run, task: id, repo: e.repo });
  }
  return tasks;
});

export function history(state) {
  return buildHistory(state.events, state.repo);
}

export function objectiveOf(state, id) {
  const live = (state.status?.tasks || []).find((t) => t.task.id === id);
  return live?.task.contract?.objective || history(state).get(id)?.objective || id;
}

// When the task entered the state it's in now.
export function since(state, item) {
  const h = history(state).get(item.task.id);
  const entries = h?.entries || [];
  for (let i = entries.length - 1; i >= 0; i--) {
    if (entries[i].before !== item.task.state && entries[i].after === item.task.state) return ts(entries[i].at);
  }
  return ts(item.task.approved_at);
}

export function taskCost(task) {
  return (task.runs || []).reduce((sum, r) => sum + (r.cost_usd || 0), 0);
}

// ---- the inbox: what waits on the maintainer ----

export function inbox(state) {
  const tasks = activeTasks(state);
  const flagged = (t) => (t.task.gates || []).some((g) => g.status === "flag" || g.status === "untrusted");
  const pick = (fn) => tasks.filter(fn).map((t) => ({ ...t, since: since(state, t) })).sort((a, b) => a.since - b.since);
  return [
    { key: "approval", title: "Ready for your approval", icon: "pr", tone: "ok",
      items: pick((t) => t.task.state === "awaiting_approval" && !flagged(t)) },
    { key: "flagged", title: "Flagged by a gate", icon: "flag", tone: "warn",
      items: pick((t) => t.task.state === "awaiting_approval" && flagged(t)) },
    { key: "decision", title: "Needs a decision", icon: "question", tone: "warn",
      items: pick((t) => t.task.state === "needs_decision") },
    { key: "blocked", title: "Blocked", icon: "lock", tone: "bad", items: pick((t) => t.task.state === "blocked") },
    { key: "failed", title: "Failed within budget", icon: "x-circle", tone: "bad", items: pick((t) => t.task.state === "failed") },
  ];
}

export function inboxCount(state) {
  return inbox(state).reduce((n, g) => n + g.items.length, 0);
}

// ---- runs and jobs ----

export function liveJobs(state) {
  const out = [];
  for (const t of activeTasks(state)) {
    for (const job of t.jobs || []) {
      const run = (t.task.runs || []).find((r) => r.id === job.run);
      out.push({ job, task: t, run, agent: AGENTS.has(job.kind) });
    }
  }
  return out.sort((a, b) => ts(a.job.launched_at) - ts(b.job.launched_at));
}

export function finishedRuns(state) {
  const runs = [];
  for (const t of history(state).values()) {
    for (const r of t.runs.values()) if (r.finished_at) runs.push({ ...r, objective: t.objective });
  }
  return runs.sort((a, b) => ts(b.finished_at) - ts(a.finished_at));
}

export function findRun(state, id) {
  for (const t of activeTasks(state)) {
    const run = (t.task.runs || []).find((r) => r.id === id);
    if (run) return { run, task: t.task.id, repo: t.repo, objective: t.task.contract?.objective || "", live: t };
  }
  for (const t of history(state).values()) {
    const run = t.runs.get(id);
    if (run) return { run, task: t.id, repo: t.repo, objective: t.objective };
  }
  return null;
}

// ---- spend, from the log: finished tasks leave the status, their cost doesn't ----

function runCosts(state) {
  const costs = new Map();
  for (const t of history(state).values()) {
    for (const r of t.runs.values()) if (r.finished_at) costs.set(r.id, { at: ts(r.finished_at), cost: r.cost_usd || 0 });
  }
  return [...costs.values()];
}

export function spent(state, from) {
  return runCosts(state).filter((c) => c.at >= from).reduce((sum, c) => sum + c.cost, 0);
}

export function spentByDay(state, days, now) {
  const starts = dayStarts(now, days);
  const out = starts.slice(0, days).map((day) => ({ day, cost: 0 }));
  for (const c of runCosts(state)) {
    const i = dayIndex(starts, c.at);
    if (i >= 0) out[i].cost += c.cost;
  }
  return out;
}

export function monthStart(now) {
  const d = new Date(now);
  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1);
}

// Local midnights, from `days - 1` days before `now`'s day to the one after it. Built from the
// calendar, not by adding 24 hours: a day that changes the clocks is 23 or 25 hours long.
function dayStarts(now, days) {
  const d = new Date(now);
  return Array.from({ length: days + 1 }, (_, i) =>
    new Date(d.getFullYear(), d.getMonth(), d.getDate() - (days - 1) + i).getTime());
}

// Which of those days `t` falls in, or -1 outside them.
function dayIndex(starts, t) {
  if (!(t >= starts[0] && t < starts[starts.length - 1])) return -1;
  let i = 0;
  while (t >= starts[i + 1]) i += 1;
  return i;
}

// ---- describing log entries ----

const OUTCOME = {
  succeeded: "finished", failed: "gave up", unclear_requirement: "stopped: the requirement is unclear",
  missing_access: "stopped: access is missing", infra_error: "hit an infrastructure error",
  provider_error: "hit a model provider error", timed_out: "timed out", cancelled: "was cancelled",
};

export function describe(e) {
  const ev = e.event;
  const role = e.run?.role === "reviewer" ? "Reviewer" : "Builder";
  switch (ev.kind) {
    case "contract_approved":
      return e.after === "needs_decision"
        ? { text: "Contract needs a decision", detail: e.reason, tone: "warn", icon: "question" }
        : { text: "Contract approved; queued", tone: "info", icon: "check" };
    case "start":
      return { text: `${role} started`, detail: e.run ? `run ${e.run.id.split("-").slice(-2).join(" ")}` : "", tone: "info", icon: e.run?.role === "reviewer" ? "shield" : "terminal" };
    case "run_finished": {
      const words = OUTCOME[ev.outcome] || ev.outcome;
      const blocking = (ev.findings || []).filter((f) => f.severity === "blocking").length;
      if (e.run?.role === "reviewer" && ev.outcome === "succeeded") {
        return blocking
          ? { text: `Reviewer found ${blocking} blocking issue${blocking > 1 ? "s" : ""}`, detail: ev.findings.find((f) => f.severity === "blocking").issue, tone: "bad", icon: "shield" }
          : { text: "Reviewer passed it", detail: ev.findings?.length ? `${ev.findings.length} note(s)` : "", tone: "ok", icon: "shield" };
      }
      const tone = ev.outcome === "succeeded" ? "ok" : ["unclear_requirement", "missing_access"].includes(ev.outcome) ? "warn" : "bad";
      return { text: `${role} ${words}`, detail: ev.summary, tone, icon: tone === "ok" ? "check-circle" : "alert" };
    }
    case "gates_finished": {
      const bad = ev.results.filter((g) => g.status === "fail" || g.status === "untrusted");
      const flags = ev.results.filter((g) => g.status === "flag");
      if (bad.length) return { text: `Gate failed: ${bad.map((g) => g.name.replace("_", " ")).join(", ")}`, detail: bad[0].message, tone: "bad", icon: "shield" };
      if (flags.length) return { text: `Gate flagged: ${flags[0].name.replace("_", " ")}`, detail: flags[0].message, tone: "warn", icon: "flag" };
      return { text: "Gates passed", tone: "ok", icon: "shield" };
    }
    case "checks_finished":
      return ev.checks.failing.length
        ? { text: "Checks failed", detail: ev.checks.failing.join(", "), tone: "bad", icon: "x-circle" }
        : { text: "Checks passed", tone: "ok", icon: "check-circle" };
    case "pr_approved":
      return { text: "Approved by the maintainer", tone: "ok", icon: "check" };
    case "changes_requested":
      return { text: "Maintainer requested changes", detail: (ev.notes || []).join(" "), tone: "warn", icon: "pr" };
    case "merged":
      return { text: "Merged", tone: "ok", icon: "merge" };
    case "merge_rejected":
      return { text: "Merge check rejected it", detail: ev.reason, tone: "bad", icon: "merge" };
    case "pr_closed":
      return { text: "Pull request closed without merging", tone: "bad", icon: "x-circle" };
    case "cancel":
      return { text: "Closed", detail: ev.reason, tone: "bad", icon: "x-circle" };
    case "tick":
      return { text: e.after === "blocked" ? "Blocked" : "Run timed out", detail: e.reason, tone: "bad", icon: "clock" };
    default:
      return { text: ev.kind, tone: "info", icon: "activity" };
  }
}

export function stepsOf(e) {
  // Follow-ups worth a line of their own: the PR going out and the hand-off to you.
  const out = [];
  if (e.commands?.some((c) => c.kind === "publish")) out.push({ text: "Pushed to the pull request", tone: "info", icon: "pr" });
  if (e.commands?.some((c) => c.kind === "mark_ready")) out.push({ text: "Ready for your approval", tone: "warn", icon: "inbox" });
  return out;
}

// ---- analytics over a window ----

const median = (xs) => {
  if (!xs.length) return null;
  const s = [...xs].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};

export const analytics = memo((events, repo, days, nowBucket) => {
  const now = nowBucket;
  const starts = dayStarts(now, days);
  const from = starts[0];
  const tasks = buildHistory(events, repo);
  const inWindow = (t) => t != null && t >= from;
  const perDay = starts.slice(0, days).map((day) => ({ day, merged: 0, closed: 0, created: 0, cost: 0 }));
  const add = (t, key, n = 1) => {
    const i = dayIndex(starts, t);
    if (i >= 0) perDay[i][key] += n;
  };
  const funnel = { gates: 0, checks: 0, reviewer: 0, human: 0, merge: 0 };
  let flags = 0;
  const outcomes = { builder: {}, reviewer: {} };
  let wasted = 0;
  let total = 0;
  for (const e of events) {
    if (repo && e.repo !== repo) continue;
    const at = ts(e.at);
    if (!inWindow(at)) continue;
    const ev = e.event;
    if (ev.kind === "gates_finished") {
      if (ev.results.some((g) => g.status === "fail" || g.status === "untrusted")) funnel.gates += 1;
      if (ev.results.some((g) => g.status === "flag")) flags += 1;
    }
    if (ev.kind === "checks_finished" && ev.checks.failing.length) funnel.checks += 1;
    if (ev.kind === "run_finished" && e.run?.role === "reviewer" && (ev.findings || []).some((f) => f.severity === "blocking")) funnel.reviewer += 1;
    if (ev.kind === "changes_requested" && e.before === "awaiting_approval") funnel.human += 1;
    if (ev.kind === "merge_rejected" && e.before === "merging") funnel.merge += 1;
  }
  const merged = [];
  let created = 0;
  let closed = 0;
  const cycle = { build: [], wait: [], merge: [] };
  for (const t of tasks.values()) {
    if (inWindow(t.prAt)) { created += 1; add(t.prAt, "created"); }
    if (inWindow(t.mergedAt)) {
      merged.push(t);
      add(t.mergedAt, "merged");
      if (t.approvedAt && t.readyAt) cycle.build.push(t.readyAt - t.approvedAt);
      if (t.readyAt && t.approvedPrAt) cycle.wait.push(t.approvedPrAt - t.readyAt);
      if (t.approvedPrAt) cycle.merge.push(t.mergedAt - t.approvedPrAt);
    } else if (inWindow(t.endedAt) && (t.state === "cancelled" || t.state === "failed")) {
      closed += 1;
      add(t.endedAt, "closed");
    }
    for (const r of t.runs.values()) {
      const at = ts(r.finished_at);
      if (!inWindow(at)) continue;
      const cost = r.cost_usd || 0;
      total += cost;
      add(at, "cost", cost);
      if (r.outcome !== "succeeded") wasted += cost;
      const o = outcomes[r.role] || (outcomes[r.role] = {});
      o[r.outcome] = (o[r.outcome] || 0) + 1;
    }
  }
  const firstPass = merged.filter((t) => t.builds <= 1 && !t.changes).length;
  const waits = merged.map((t) => (t.readyAt && t.approvedPrAt ? t.approvedPrAt - t.readyAt : null)).filter((x) => x != null);
  return {
    from, perDay, funnel, flags, outcomes, created, closed, merged: merged.length, total, wasted,
    firstPass: merged.length ? firstPass / merged.length : null,
    perMerged: merged.length ? total / merged.length : null,
    cycle: { build: median(cycle.build), wait: median(cycle.wait), merge: median(cycle.merge) },
    medianWait: median(waits),
  };
});

export function nowBucket() {
  return Math.floor(Date.now() / 60000) * 60000; // recompute analytics at most once a minute
}
