// Home: the factory at a glance. Six figures against their limits, what waits on you, what
// is running now, and everything that just happened.

import { ago, cap, h, icon, pct, roleTag, safeUrl, span, stateTag, taskRef, usd } from "../dom.js";
import { analytics, describe, inbox, liveJobs, monthStart, nowBucket, spent, spentByDay, stepsOf, ts } from "../data.js";
import { columns, meter, segments, sparkline } from "../charts.js";
import { askStop } from "../control.js";

const DAY = 864e5;
const TONE = { ok: "var(--series-1)", warn: "var(--warning)", bad: "var(--critical)" };

export function render(el, st) {
  const status = st.status;
  if (!status) {
    el.append(h("p", { class: "empty" }, "The dispatcher hasn't published a status yet. It writes one at the end of every run."));
    return;
  }
  const now = Date.now();
  const limits = status.limits;
  const jobs = liveJobs(st);
  const agents = jobs.filter((j) => j.agent);
  const groups = inbox(st);
  const waiting = groups.flatMap((g) => g.items.map((item) => ({ ...item, group: g })));
  const day = spent(st, now - DAY);
  const month = spent(st, monthStart(now));
  const known = st.eventsReady;
  const money = (v) => (known ? usd(v) : "—");
  const week = analytics(st.events, st.repo, 7, nowBucket());
  const queued = (status.tasks || []).filter((t) => t.task.state === "ready" && (!st.repo || t.repo === st.repo)).length;

  el.append(h("div", { class: "page-head" },
    h("div", {}, h("h2", {}, greeting()),
      h("p", {}, `${agents.length} agent${agents.length === 1 ? "" : "s"} working, ${waiting.length} item${waiting.length === 1 ? "" : "s"} waiting on you${known ? `, ${usd(day)} spent in the last 24 hours` : ""}.`))));

  el.append(...banners(st));

  const oldest = waiting.reduce((m, w) => Math.min(m, w.since), Infinity);
  const daysIn = new Date(now).getUTCDate();
  const daysInMonth = new Date(new Date(now).getUTCFullYear(), new Date(now).getUTCMonth() + 1, 0).getDate();
  const pace = (month / Math.max(1, daysIn)) * daysInMonth;
  const merged7 = week.perDay.map((d) => d.merged);
  el.append(h("div", { class: "tiles" },
    tile("Agents working", "agents", "#/agents", agents.length, `of ${limits.max_workers}`,
      meter(agents.length, limits.max_workers, { levels: false, label: "agents working" }),
      status.breaker_open ? ["Circuit breaker is open", "bad"] : [queued ? `${queued} queued` : "Nothing queued", ""]),
    tile("Open pull requests", "pr", "#/tasks", status.open_prs, `of ${limits.max_open_prs}`,
      meter(status.open_prs, limits.max_open_prs, { warnAt: 0.84, label: "open pull requests" }),
      status.open_prs >= limits.max_open_prs ? ["Full: new work waits", "warn"] : [`Room for ${limits.max_open_prs - status.open_prs} more`, ""]),
    tile("Waiting on you", "inbox", "#/inbox", waiting.length, "",
      segments(groups.map((g) => ({ name: g.title, value: g.items.length, color: TONE[g.tone] })), { label: groups.map((g) => `${g.items.length} ${g.title}`).join(", ") }),
      waiting.length ? [`Oldest waiting ${span(now - oldest)}`, now - oldest > DAY ? "warn" : ""] : ["Nothing waiting", ""]),
    tile("Spend, last 24 hours", "dollar", "#/analytics", money(day), `of ${cap(limits.max_day_usd)}`,
      meter(day, limits.max_day_usd, { label: "spend in the last 24 hours" }),
      [known ? `${pct(day / limits.max_day_usd)} of the daily cap` : "Reading the log…", day >= limits.max_day_usd ? "bad" : ""]),
    tile("Spend, this month", "dollar", "#/analytics", money(month), `of ${cap(limits.max_month_usd)}`,
      meter(month, limits.max_month_usd, { label: "spend this month" }),
      [known ? `On pace for ${usd(pace)}` : "Reading the log…", pace > limits.max_month_usd ? "warn" : ""]),
    tile("Merged, last 7 days", "merge", "#/analytics", known ? week.merged : "—", "",
      sparkline(merged7, { label: "merged per day" }),
      [!known ? "Reading the log…" : week.firstPass == null ? "No merges yet" : `${pct(week.firstPass)} merged on the first try`, ""])));

  el.append(h("div", { class: "grid cols-main" },
    h("div", { class: "stack" }, waitingCard(waiting), activityCard(st)),
    h("div", { class: "stack" }, runningCard(st, jobs), spendCard(st))));
}

function greeting() {
  const hour = new Date().getHours();
  return hour < 5 ? "Working late" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
}

export function banners(st) {
  const out = [];
  const status = st.status;
  if (st.control.stopped) {
    const c = st.control;
    out.push(h("div", { class: "banner" }, icon("stop"),
      h("div", { class: "grow" }, h("b", {}, status.control.stopped ? "The factory is stopped." : "Stop requested."),
        ` ${c.by ? `By ${c.by}` : ""}${c.at ? ` ${ago(c.at)}` : ""}${c.reason ? `: ${c.reason}` : ""}. No agent run starts until you resume.`),
      h("a", { class: "btn btn-sm", href: "#/controls" }, "Controls")));
  }
  if (status.breaker_open) {
    out.push(h("div", { class: "banner" }, icon("zap"),
      h("div", { class: "grow" }, h("b", {}, "The circuit breaker is open."), " The last runs failed for infrastructure or provider reasons; dispatch pauses for an hour."),
      h("a", { class: "btn btn-sm", href: "#/controls" }, "Details")));
  }
  if (status.parked > 0) {
    const n = status.parked, them = n === 1 ? "it" : "them";
    out.push(h("div", { class: "banner warn" }, icon("alert"),
      h("div", { class: "grow" }, h("b", {}, n === 1 ? "1 submission is parked." : `${n} submissions are parked.`),
        ` The factory couldn't take ${them} after repeated tries; the dispatcher's log says why. Fix that, then redrive ${them} to the ingest queue. Parked submissions are kept 14 days.`)));
  }
  if (Date.now() - ts(status.at) > 25 * 60e3) {
    out.push(h("div", { class: "banner warn" }, icon("alert"),
      h("div", { class: "grow" }, h("b", {}, "The dispatcher has been silent."), ` Its last status is from ${ago(status.at)}; the sweep runs every 10 minutes.`)));
  }
  return out;
}

function tile(label, iconName, href, value, of, figure, [foot, tone]) {
  return h("a", { class: "tile", href },
    h("div", { class: "tile-label" }, label, icon(iconName, { size: 14 })),
    h("div", { class: "tile-value" }, String(value), of ? h("small", {}, of) : null),
    figure,
    h("div", { class: `tile-foot ${tone}` }, foot));
}

function waitingCard(waiting) {
  const items = [...waiting].sort((a, b) => a.since - b.since).slice(0, 6);
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, icon("inbox"), "Waiting on you", h("span", { class: "count" }, waiting.length)),
      h("div", { class: "aside" }, h("a", { href: "#/inbox" }, "Open inbox"))),
    items.length
      ? h("div", { class: "list" }, items.map((w) => {
        const pr = safeUrl(w.pr_url);
        return h("div", { class: "row" },
          h("span", { class: `row-icon i-${w.group.tone}` }, icon(w.group.icon)),
          h("a", { class: "row-main", href: `#/tasks/${encodeURIComponent(w.task.id)}`, style: { textDecoration: "none" } },
            h("div", { class: "row-title" }, w.task.contract?.objective || w.task.id),
            h("div", { class: "row-meta" }, stateTag(w.task.state), h("span", {}, w.repo), h("span", {}, `waiting ${span(Date.now() - w.since)}`),
              w.task.reason ? h("span", { class: "dim" }, w.task.reason.length > 70 ? `${w.task.reason.slice(0, 70)}…` : w.task.reason) : null)),
          h("div", { class: "row-side" },
            pr && w.task.state === "awaiting_approval" ? h("a", { class: "btn btn-sm btn-primary", href: pr, target: "_blank", rel: "noopener noreferrer" }, "Review PR", icon("external", { size: 12 })) : null));
      }))
      : h("p", { class: "empty" }, "Nothing needs you. New work starts as reviews clear."));
}

function activityCard(st) {
  const items = [];
  for (let i = st.events.length - 1; i >= 0 && items.length < 16; i--) {
    const e = st.events[i];
    if (st.repo && e.repo !== st.repo) continue;
    if (e.event.kind === "tick" && !e.reason) continue;
    const extra = stepsOf(e).find((x) => x.text.startsWith("Ready"));
    items.push({ e, d: extra || describe(e) });
  }
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, icon("activity"), "Live activity"), h("div", { class: "aside" }, h("span", { class: "dot ok live" }), "updates as the dispatcher runs")),
    items.length
      ? h("div", { class: "list feed", "data-scroll": "feed" }, items.map(({ e, d }) =>
        h("a", { class: "row", href: `#/tasks/${encodeURIComponent(e.event.task)}` },
          h("span", { class: `row-icon i-${d.tone}` }, icon(d.icon)),
          h("div", { class: "row-main" },
            h("div", { class: "row-title" }, h("b", {}, d.text), " · ", objective(st, e)),
            d.detail ? h("div", { class: "row-meta" }, d.detail) : null),
          h("span", { class: "when" }, ago(e.at)))))
      : h("p", { class: "empty" }, "No activity yet."));
}

function objective(st, e) {
  const live = (st.status?.tasks || []).find((t) => t.task.id === e.event.task);
  if (live) return live.task.contract?.objective || taskRef(e.event.task);
  for (const x of st.events) if (x.event.task === e.event.task && x.event.contract) return x.event.contract.objective;
  return taskRef(e.event.task);
}

function runningCard(st, jobs) {
  const now = Date.now();
  const activity = st.meta.activity || {};
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, icon("terminal"), "Running now", h("span", { class: "count" }, jobs.length)),
      h("div", { class: "aside" }, h("a", { href: "#/agents" }, "Agents"))),
    jobs.length
      ? h("div", { class: "list" }, jobs.map(({ job, task, agent }) => {
        const elapsed = now - ts(job.launched_at);
        const limit = job.timeout_min * 60e3;
        const title = task.task.contract?.objective || task.task.id;
        if (!agent) {
          const what = { evidence: "Gates and checks", publish: "Publishing the commit", "merge-check": "Merge check" }[job.kind] || job.kind;
          return h("a", { class: "row", href: `#/tasks/${encodeURIComponent(task.task.id)}` },
            h("span", { class: "row-icon i-info" }, icon(job.kind === "merge-check" ? "merge" : "shield")),
            h("div", { class: "row-main" }, h("div", { class: "row-title" }, what),
              h("div", { class: "row-meta" }, h("span", {}, title), h("span", {}, `started ${ago(job.launched_at)}`))));
        }
        return h("a", { class: "row", href: `#/runs/${encodeURIComponent(job.run)}` },
          h("span", { class: `row-icon i-${job.kind}` }, icon(job.kind === "reviewer" ? "shield" : "terminal")),
          h("div", { class: "row-main" },
            h("div", { class: "row-title" }, title),
            h("div", { class: "row-meta" }, roleTag(job.kind), h("span", {}, task.repo), h("span", {}, `budget ${usd(job.budget_usd)}`)),
            activity[job.id] ? h("div", { class: "doing" }, icon("chevron-right", { size: 12 }), h("span", { class: "mono" }, activity[job.id])) : null,
            h("div", { class: "progress" }, meter(elapsed, limit, { warnAt: 0.75, label: "time against the timeout" }),
              h("span", { class: "note num" }, `${span(elapsed)} of ${span(limit)}`))));
      }))
      : h("p", { class: "empty" }, st.control.stopped ? "Stopped: nothing new starts." : "Nothing running. New work starts when a task is approved."),
    st.control.stopped ? null : h("div", { class: "card-body", style: { paddingTop: "0" } },
      h("button", { class: "btn btn-sm btn-stop", type: "button", onclick: askStop }, icon("stop", { size: 13 }), "Stop new work")));
}

function spendCard(st) {
  const days = spentByDay(st, 14, Date.now());
  const limit = st.status.limits.max_day_usd;
  const label = (d) => new Date(d.day).toLocaleDateString([], { month: "short", day: "numeric" });
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, icon("dollar"), "Spend, 14 days"),
      h("div", { class: "aside" }, `${usd(days.reduce((a, d) => a + d.cost, 0))} in total`, h("a", { href: "#/analytics" }, "Analytics"))),
    columns(days.map((d) => ({ label: label(d), values: [d.cost] })), [{ name: "Spend", slot: 1 }],
      { format: (v) => usd(v), ref: { value: limit, name: "Daily cap" }, height: 150, width: 420, title: "Spend per day, 14 days" }));
}

export function crumb() {
  return null;
}
