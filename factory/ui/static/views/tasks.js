// Tasks: a board of every task by where it is, and each task's full story.

import { ago, h, icon, roleTag, safeUrl, short, span, stateTag, taskRef, usd, when } from "../dom.js";
import { activeTasks, describe, history, stepsOf, taskCost, ts } from "../data.js";
import { meter } from "../charts.js";

const LANES = [
  ["Queued", ["ready", "waiting", "draft"]],
  ["Working", ["running", "checking", "reviewing"]],
  ["Waiting on you", ["awaiting_approval", "needs_decision"]],
  ["Merging", ["merging"]],
  ["Stopped", ["blocked", "failed"]],
  ["Merged this week", ["done"]],
];

export function render(el, st, route) {
  if (route.params[0]) return detail(el, st, route.params[0]);
  const q = (route.query.get("q") || "").toLowerCase();
  const view = route.query.get("view") || "board";
  const live = activeTasks(st).map((t) => ({
    id: t.task.id, objective: t.task.contract?.objective || t.task.id, repo: t.repo, state: t.task.state,
    cost: taskCost(t.task), runs: (t.task.runs || []).length, at: ts(t.task.approved_at), reason: t.task.reason,
    risk: t.task.contract?.risk, pr: t.pr_url,
  }));
  const ids = new Set(live.map((t) => t.id));
  const weekAgo = Date.now() - 7 * 864e5;
  const done = [...history(st).values()]
    .filter((t) => !ids.has(t.id) && t.state === "done" && t.mergedAt >= weekAgo)
    .map((t) => ({ id: t.id, objective: t.objective, repo: t.repo, state: "done", cost: [...t.runs.values()].reduce((a, r) => a + (r.cost_usd || 0), 0),
      runs: t.runs.size, at: t.mergedAt }))
    .sort((a, b) => b.at - a.at);
  const all = [...live, ...done].filter((t) => !q || `${t.objective} ${t.id} ${t.repo}`.toLowerCase().includes(q));
  el.append(h("div", { class: "page-head" },
    h("div", {}, h("h2", {}, "Tasks"), h("p", {}, q ? `${all.length} matching “${q}”` : `${live.length} active, ${done.length} merged this week`)),
    h("div", { class: "chips", role: "group", "aria-label": "Layout" },
      ["board", "list"].map((v) => h("button", { type: "button", class: view === v ? "on" : null, "aria-pressed": String(view === v),
        onclick: () => { location.hash = `#/tasks?view=${v}${q ? `&q=${encodeURIComponent(q)}` : ""}`; } }, v === "board" ? "Board" : "List")))));
  if (view === "list") {
    el.append(h("section", { class: "card" }, h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, ["Task", "State", "Repository", "Runs", "Cost", "Since"].map((c, i) => h("th", { class: i >= 3 && i <= 4 ? "num" : null }, c)))),
      h("tbody", {}, all.map((t) => h("tr", { class: "link", onclick: () => { location.hash = `#/tasks/${encodeURIComponent(t.id)}`; } },
        h("td", {}, h("div", { class: "row-title" }, t.objective), h("div", { class: "row-meta mono" }, taskRef(t.id))),
        h("td", {}, stateTag(t.state)), h("td", {}, t.repo), h("td", { class: "num" }, t.runs), h("td", { class: "num" }, usd(t.cost)),
        h("td", { class: "muted" }, ago(t.at)))))))));
    return;
  }
  el.append(h("div", { class: "board" }, LANES.map(([title, states]) => {
    const cards = all.filter((t) => states.includes(t.state));
    return h("section", { class: "lane", "aria-label": title },
      h("div", { class: "lane-head" }, title, h("span", { class: "count" }, cards.length)),
      h("div", { class: "lane-body" }, cards.length ? cards.slice(0, 14).map(card) : h("p", { class: "note", style: { padding: "4px 6px" } }, "None")));
  })));
}

function card(t) {
  return h("a", { class: "tcard", href: `#/tasks/${encodeURIComponent(t.id)}` },
    h("div", { class: "row-title" }, t.objective),
    h("div", { class: "row-meta" }, stateTag(t.state), h("span", {}, t.repo.split("/")[1])),
    h("div", { class: "row-meta" }, h("span", { class: "mono" }, taskRef(t.id)), h("span", {}, `${t.runs} run${t.runs === 1 ? "" : "s"}`), h("span", {}, usd(t.cost)),
      t.risk === "high" ? h("span", { class: "tag risk-high" }, "high risk") : null),
    t.reason ? h("div", { class: "doing" }, h("span", {}, t.reason.length > 90 ? `${t.reason.slice(0, 90)}…` : t.reason)) : null);
}

// ---- one task ----

function detail(el, st, id) {
  const live = activeTasks(st).find((t) => t.task.id === id) || (st.status?.tasks || []).find((t) => t.task.id === id);
  const past = history(st).get(id);
  if (!live && !past) {
    el.append(h("p", { class: "empty" }, "This task isn't in the status or the last month of the log."));
    return;
  }
  const task = live?.task;
  const contract = task?.contract || past?.contract;
  const objective = contract?.objective || id;
  const state = task?.state || past?.state;
  const repo = live?.repo || past?.repo;
  const runs = task?.runs || [...(past?.runs.values() || [])];
  const cost = runs.reduce((a, r) => a + (r.cost_usd || 0), 0);
  const pr = safeUrl(live?.pr_url);
  const source = live?.source || "";
  el.append(h("div", { class: "crumbs" }, h("a", { href: "#/tasks" }, "Tasks"), icon("chevron-right", { size: 12 }), h("span", { class: "mono" }, taskRef(id))));
  el.append(h("div", { class: "detail-title" },
    h("div", {}, h("h2", {}, objective),
      h("div", { class: "row-meta" }, stateTag(state), h("span", {}, repo), h("span", { class: "mono" }, id),
        task?.head_sha ? h("span", { class: "mono" }, `at ${short(task.head_sha)}`) : null,
        task?.reason ? h("span", {}, task.reason) : null)),
    h("div", { class: "row-side" },
      pr ? h("a", { class: "btn btn-primary", href: pr, target: "_blank", rel: "noopener noreferrer" }, icon("pr", { size: 14 }), "Pull request") : null,
      safeUrl(source) ? h("a", { class: "btn", href: safeUrl(source), target: "_blank", rel: "noopener noreferrer" }, "Source", icon("external", { size: 12 })) : null)));

  const entries = past?.entries || [];
  const timeline = [];
  for (const e of entries) {
    if (e.event.kind === "tick" && !e.reason) continue;
    timeline.push({ at: e.at, ...describe(e) });
    for (const x of stepsOf(e)) timeline.push({ at: e.at, ...x });
  }
  const budget = contract?.budget_usd ?? st.status?.limits.max_attempt_usd ?? 10;
  const maxAttempts = st.status?.limits.max_attempts ?? 3;
  const builds = runs.filter((r) => r.role === "builder").length;

  el.append(h("div", { class: "grid cols-main" },
    h("div", { class: "stack" },
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("activity"), "Timeline"), h("div", { class: "aside" }, `${timeline.length} steps`)),
        timeline.length
          ? h("ol", { class: "timeline" }, timeline.map((x) => h("li", { class: x.tone },
            h("span", { class: "t" }, when(x.at)), h("span", { class: "pin" }),
            h("div", { class: "what" }, x.text, x.detail ? h("small", {}, x.detail) : null))))
          : h("p", { class: "empty" }, "No log entries in the last month.")),
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("terminal"), "Runs", h("span", { class: "count" }, runs.length))),
        runs.length ? h("div", { class: "table-wrap" }, h("table", {},
          h("thead", {}, h("tr", {}, ["Run", "Started", "Took", "Outcome", "Cost"].map((c, i) => h("th", { class: i >= 4 ? "num" : null }, c)))),
          h("tbody", {}, runs.map((r) => h("tr", { class: "link", onclick: () => { location.hash = `#/runs/${encodeURIComponent(r.id)}`; } },
            h("td", {}, roleTag(r.role), " ", h("span", { class: "mono muted" }, r.id.split("-").pop())),
            h("td", { class: "muted" }, when(r.started_at)),
            h("td", { class: "num" }, r.finished_at ? span(ts(r.finished_at) - ts(r.started_at)) : `${span(Date.now() - ts(r.started_at))}…`),
            h("td", {}, r.outcome ? outcomeWord(r.outcome) : h("span", { class: "state s-running" }, "working")),
            h("td", { class: "num" }, usd(r.cost_usd)))))))
          : h("p", { class: "empty" }, "No runs yet."))),
    h("div", { class: "stack" },
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("prompts"), "Contract"), h("div", { class: "aside" }, `risk ${contract?.risk || "standard"}`)),
        h("div", { class: "card-body stack", style: { gap: "12px" } },
          h("ul", { class: "criteria" }, (contract?.acceptance || []).map((c) =>
            h("li", {}, icon("check-circle"), h("div", {}, c.text, h("code", { class: "mono" }, c.check))))),
          contract?.context ? h("dl", { class: "kv" }, h("dt", {}, "Context"), h("dd", {}, contract.context)) : null,
          contract?.exclusions ? h("dl", { class: "kv" }, h("dt", {}, "Exclusions"), h("dd", {}, contract.exclusions)) : null,
          (contract?.access || []).length ? h("dl", { class: "kv" }, h("dt", {}, "Access"), h("dd", {}, contract.access.join(", "))) : null,
          source && !safeUrl(source) ? h("dl", { class: "kv" }, h("dt", {}, "Source"), h("dd", { class: "mono" }, source)) : null)),
      task ? evidence(task) : null,
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("dollar"), "Budget")),
        h("div", { class: "card-body stack", style: { gap: "10px" } },
          h("dl", { class: "kv" },
            h("dt", {}, "Spent"), h("dd", {}, usd(cost)),
            h("dt", {}, "Builder attempts"), h("dd", {}, `${builds} of ${maxAttempts}`),
            h("dt", {}, "Review repairs"), h("dd", {}, `${task?.review_repairs ?? 0} of ${st.status?.limits.max_review_repairs ?? 1}`),
            h("dt", {}, "Per attempt"), h("dd", {}, `up to ${usd(budget)}`)),
          meter(builds, maxAttempts, { warnAt: 0.67, label: "attempts used" }))))));
}

function evidence(task) {
  const gates = task.gates || [];
  const findings = task.findings || [];
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, icon("shield"), "Evidence"), h("div", { class: "aside mono" }, task.head_sha ? short(task.head_sha) : "")),
    h("div", { class: "card-body stack", style: { gap: "12px" } },
      gates.length ? h("div", { class: "gates" }, gates.map((g) => h("span", {
        class: `pill ${g.status === "pass" ? "pill-ok" : g.status === "flag" ? "pill-warn" : "pill-bad"}`, title: g.message || "passed" },
      icon(g.status === "pass" ? "check" : g.status === "flag" ? "flag" : "x-circle", { size: 12 }), g.name.replace("_", " ")))) : h("p", { class: "note" }, "Gates haven't run on this commit."),
      task.checks ? h("p", { class: "note" }, task.checks.failing.length ? `Checks failing: ${task.checks.failing.join(", ")}` : "All checks passed.") : null,
      findings.length ? h("ul", { class: "findings" }, findings.map((f) => h("li", { class: f.severity },
        h("span", { class: "mono" }, `${f.severity} · ${f.location}`), f.issue))) : null));
}

export function outcomeWord(outcome) {
  const map = {
    succeeded: ["done", "Succeeded"], failed: ["failed", "Gave up"], unclear_requirement: ["needs_decision", "Unclear"],
    missing_access: ["blocked", "No access"], infra_error: ["failed", "Infra error"], provider_error: ["failed", "Provider error"],
    timed_out: ["failed", "Timed out"], cancelled: ["cancelled", "Cancelled"],
  };
  const [cls, word] = map[outcome] || ["", outcome];
  return h("span", { class: `state s-${cls}` }, word);
}

export function crumb(st, route) {
  if (!route.params[0]) return null;
  const id = route.params[0];
  const live = (st.status?.tasks || []).find((t) => t.task.id === id);
  return live?.task.contract?.objective || history(st).get(id)?.objective || null;
}
