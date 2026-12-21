// Agents: each role's live work and history, and every run's transcript.

import { ago, h, icon, pct, roleTag, span, taskRef, usd, when } from "../dom.js";
import { finishedRuns, findRun, liveJobs, ts } from "../data.js";
import { hbars, meter, sparkline } from "../charts.js";
import { state as store, watchTranscript } from "../store.js";
import { outcomeWord } from "./tasks.js";

const ROLES = {
  builder: { name: "Builder", icon: "terminal", what: "Writes the change in a fresh container, runs the checks, and hands back a commit." },
  reviewer: { name: "Reviewer", icon: "shield", what: "Reads the contract, the diff and the evidence, and returns findings. Never sees the builder's reasoning." },
  "test-writer": { name: "Test writer", icon: "check-circle", what: "Writes acceptance tests from the contract before the builder starts. Planned." },
};
const JOBS = { evidence: "Gates and checks", publish: "Publish", "merge-check": "Merge check" };
const DAY = 864e5;

export function render(el, st, route) {
  if (route.view === "runs" && route.params[0]) return run(el, st, route.params[0]);
  if (route.params[0] && ROLES[route.params[0]]) return role(el, st, route.params[0]);
  overview(el, st);
}

function stats(runs, role) {
  const now = Date.now();
  const mine = runs.filter((r) => r.role === role);
  const week = mine.filter((r) => ts(r.finished_at) >= now - 7 * DAY);
  const ok = week.filter((r) => r.outcome === "succeeded").length;
  const perDay = Array.from({ length: 14 }, (_, i) => {
    const from = now - (14 - i) * DAY;
    return mine.filter((r) => ts(r.finished_at) >= from && ts(r.finished_at) < from + DAY).length;
  });
  const took = week.map((r) => ts(r.finished_at) - ts(r.started_at));
  return {
    today: mine.filter((r) => ts(r.finished_at) >= now - DAY).length,
    rate: week.length ? ok / week.length : null,
    cost: week.length ? week.reduce((a, r) => a + (r.cost_usd || 0), 0) / week.length : null,
    took: took.length ? took.reduce((a, b) => a + b, 0) / took.length : null,
    perDay,
    total: mine.length,
  };
}

// prompts.json names each repository's model; a blank one means the harness default.
function modelName(prompts, repo) {
  const models = prompts?.models || {};
  const names = new Set((repo ? [models[repo]] : Object.values(models)).filter(Boolean));
  return [...names].join(", ") || "harness default";
}

function overview(el, st) {
  const runs = finishedRuns(st);
  const jobs = liveJobs(st);
  el.append(h("div", { class: "page-head" }, h("div", {}, h("h2", {}, "Agents"),
    h("p", {}, `Each role runs Claude Code headless in its own container. ${jobs.filter((j) => j.agent).length} working now.`))));
  el.append(h("div", { class: "grid cols-3", style: { marginBottom: "16px" } }, Object.entries(ROLES).map(([key, r]) => {
    const planned = key === "test-writer";
    const s = stats(runs, key);
    const working = jobs.filter((j) => j.job.kind === key);
    return h(planned ? "div" : "a", { class: "card", href: planned ? null : `#/agents/${key}`, style: { textDecoration: "none", opacity: planned ? ".62" : null } },
      h("div", { class: "card-head" }, h("h3", {}, icon(r.icon), r.name),
        h("div", { class: "aside" }, planned ? h("span", { class: "tag" }, "Planned")
          : working.length ? h("span", { class: "state s-running" }, `${working.length} working`) : h("span", { class: "state" }, "Idle"))),
      h("div", { class: "card-body stack", style: { gap: "12px" } },
        h("p", { class: "note", style: { margin: 0 } }, r.what),
        planned ? null : [
          h("dl", { class: "kv" },
            h("dt", {}, "Runs today"), h("dd", {}, s.today),
            h("dt", {}, "Succeeded, 7 days"), h("dd", {}, pct(s.rate)),
            h("dt", {}, "Average cost"), h("dd", {}, usd(s.cost)),
            h("dt", {}, "Average time"), h("dd", {}, span(s.took)),
            h("dt", {}, "Model"), h("dd", { class: "mono" }, modelName(store.prompts, st.repo))),
          h("div", {}, h("div", { class: "note", style: { marginBottom: "4px" } }, "Runs per day, 14 days"), sparkline(s.perDay, { label: `${r.name} runs per day` })),
        ]));
  })));
  const others = jobs.filter((j) => !j.agent);
  el.append(h("div", { class: "grid cols-main" },
    recent(runs.slice(0, 18), "Recent runs"),
    h("section", { class: "card" },
      h("div", { class: "card-head" }, h("h3", {}, icon("jobs"), "Other jobs", h("span", { class: "count" }, others.length)),
        h("div", { class: "aside" }, "not agents: no model")),
      h("p", { class: "note", style: { padding: "12px 18px 0", margin: 0 } }, "Gates and checks, publishing a commit, and the merge check run as plain jobs, so their failures are never blamed on an agent."),
      others.length ? h("div", { class: "list" }, others.map(({ job, task }) => h("a", { class: "row", href: `#/tasks/${encodeURIComponent(task.task.id)}` },
        h("span", { class: "row-icon i-info" }, icon(job.kind === "merge-check" ? "merge" : "shield")),
        h("div", { class: "row-main" }, h("div", { class: "row-title" }, JOBS[job.kind] || job.kind),
          h("div", { class: "row-meta" }, h("span", {}, task.task.contract?.objective || task.task.id), h("span", {}, `started ${ago(job.launched_at)}`))))))
        : h("p", { class: "empty" }, "None running."))));
}

function recent(runs, title) {
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, icon("activity"), title, h("span", { class: "count" }, runs.length))),
    runs.length ? h("div", { class: "table-wrap", "data-scroll": "runs" }, h("table", {},
      h("thead", {}, h("tr", {}, ["Run", "Task", "Finished", "Took", "Outcome", "Cost"].map((c, i) => h("th", { class: i >= 5 ? "num" : null }, c)))),
      h("tbody", {}, runs.map((r) => h("tr", { class: "link", onclick: () => { location.hash = `#/runs/${encodeURIComponent(r.id)}`; } },
        h("td", {}, roleTag(r.role)),
        h("td", {}, h("div", { class: "row-title", style: { maxWidth: "340px", whiteSpace: "nowrap" } }, r.objective), h("div", { class: "row-meta" }, r.repo)),
        h("td", { class: "muted" }, ago(r.finished_at)),
        h("td", { class: "num" }, span(ts(r.finished_at) - ts(r.started_at))),
        h("td", {}, outcomeWord(r.outcome)),
        h("td", { class: "num" }, usd(r.cost_usd)))))))
      : h("p", { class: "empty" }, "No runs in the last month."));
}

function role(el, st, key) {
  const r = ROLES[key];
  const runs = finishedRuns(st).filter((x) => x.role === key);
  const s = stats(runs, key);
  const jobs = liveJobs(st).filter((j) => j.job.kind === key);
  const counts = {};
  for (const x of runs) counts[x.outcome] = (counts[x.outcome] || 0) + 1;
  const order = ["succeeded", "failed", "unclear_requirement", "missing_access", "infra_error", "provider_error", "timed_out", "cancelled"];
  const words = { succeeded: "Succeeded", failed: "Gave up", unclear_requirement: "Unclear requirement", missing_access: "Missing access",
    infra_error: "Infrastructure error", provider_error: "Provider error", timed_out: "Timed out", cancelled: "Cancelled" };
  el.append(h("div", { class: "crumbs" }, h("a", { href: "#/agents" }, "Agents"), icon("chevron-right", { size: 12 }), r.name));
  el.append(h("div", { class: "page-head" }, h("div", {}, h("h2", {}, r.name), h("p", {}, r.what))));
  el.append(h("div", { class: "tiles", style: { gridTemplateColumns: "repeat(4, minmax(0, 1fr))" } },
    mini("Working now", jobs.length, ""), mini("Succeeded, 7 days", pct(s.rate), `${runs.length} runs this month`),
    mini("Average cost", usd(s.cost), "per run, 7 days"), mini("Average time", span(s.took), "per run, 7 days")));
  el.append(h("div", { class: "grid cols-main", style: { marginBottom: "16px" } },
    h("section", { class: "card" },
      h("div", { class: "card-head" }, h("h3", {}, icon(r.icon), "Working now", h("span", { class: "count" }, jobs.length))),
      jobs.length ? h("div", { class: "list" }, jobs.map(({ job, task }) => liveRow(st, job, task))) : h("p", { class: "empty" }, "Idle.")),
    h("section", { class: "card" },
      h("div", { class: "card-head" }, h("h3", {}, icon("analytics"), "Outcomes, last month")),
      runs.length ? hbars(order.filter((o) => counts[o]).map((o) => ({ label: words[o], value: counts[o] })), { title: "Run outcomes", width: 420 })
        : h("p", { class: "empty" }, "No runs yet."))));
  el.append(recent(runs.slice(0, 60), "Run history"));
}

function mini(label, value, foot) {
  return h("div", { class: "tile" }, h("div", { class: "tile-label" }, label), h("div", { class: "tile-value" }, String(value)), h("div", { class: "tile-foot" }, foot));
}

function liveRow(st, job, task) {
  const elapsed = Date.now() - ts(job.launched_at);
  const limit = job.timeout_min * 60e3;
  const doing = st.meta.activity?.[job.id];
  return h("a", { class: "row", href: `#/runs/${encodeURIComponent(job.run)}` },
    h("span", { class: `row-icon i-${job.kind}` }, icon(job.kind === "reviewer" ? "shield" : "terminal")),
    h("div", { class: "row-main" },
      h("div", { class: "row-title" }, task.task.contract?.objective || task.task.id),
      h("div", { class: "row-meta" }, h("span", {}, task.repo), h("span", { class: "mono" }, taskRef(task.task.id)), h("span", {}, `budget ${usd(job.budget_usd)}`)),
      doing ? h("div", { class: "doing" }, icon("chevron-right", { size: 12 }), h("span", { class: "mono" }, doing)) : null,
      h("div", { class: "progress" }, meter(elapsed, limit, { warnAt: 0.75, label: "time against the timeout" }), h("span", { class: "note num" }, `${span(elapsed)} of ${span(limit)}`))));
}

// ---- one run ----

function run(el, st, id) {
  const found = findRun(st, id);
  watchTranscript(id, Boolean(found?.run.finished_at));
  if (!found) {
    el.append(h("p", { class: "empty" }, "This run isn't in the status or the last month of the log."));
    return;
  }
  const { run: r, task, repo, objective, live } = found;
  const lines = st.transcripts[id] || [];
  const running = !r.finished_at;
  const took = (r.finished_at ? ts(r.finished_at) : Date.now()) - ts(r.started_at);
  const job = live?.jobs?.find((j) => j.id === id);
  el.append(h("div", { class: "crumbs" }, h("a", { href: "#/agents" }, "Agents"), icon("chevron-right", { size: 12 }),
    h("a", { href: `#/agents/${r.role}` }, ROLES[r.role]?.name || r.role), icon("chevron-right", { size: 12 }), h("span", { class: "mono" }, id.split("-").slice(-2).join(" "))));
  el.append(h("div", { class: "detail-title" },
    h("div", {}, h("h2", {}, objective || task),
      h("div", { class: "row-meta" }, roleTag(r.role), running ? h("span", { class: "state s-running" }, "Working") : outcomeWord(r.outcome),
        h("span", {}, repo), h("a", { class: "mono", href: `#/tasks/${encodeURIComponent(task)}` }, taskRef(task)))),
    h("div", { class: "row-side" }, h("a", { class: "btn", href: `#/tasks/${encodeURIComponent(task)}` }, "Task"))));
  el.append(h("div", { class: "grid cols-main" },
    h("section", { class: "card" },
      h("div", { class: "card-head" }, h("h3", {}, icon("terminal"), "Transcript"),
        h("div", { class: "aside" }, running ? [h("span", { class: "dot ok live" }), "live, as the agent writes it"] : `${lines.length} lines`)),
      lines.length ? transcript(lines, running) : h("p", { class: "empty" }, running ? "Waiting for the agent's first output…" : "No transcript was kept for this run. Transcripts stay 30 days, then move to cold storage.")),
    h("div", { class: "stack" },
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("clock"), "Run")),
        h("div", { class: "card-body" }, h("dl", { class: "kv" },
          h("dt", {}, "Started"), h("dd", {}, when(r.started_at)),
          h("dt", {}, running ? "Running for" : "Took"), h("dd", {}, span(took)),
          h("dt", {}, "Cost"), h("dd", {}, running ? "reported when it ends" : usd(r.cost_usd)),
          job ? [h("dt", {}, "Budget"), h("dd", {}, usd(job.budget_usd)), h("dt", {}, "Timeout"), h("dd", {}, `${job.timeout_min} min`)] : null,
          h("dt", {}, "Branch"), h("dd", { class: "mono" }, `factory-runs/${id}`),
          r.summary ? [h("dt", {}, "Summary"), h("dd", {}, r.summary)] : null)),
        running ? h("div", { class: "card-body", style: { paddingTop: 0 } }, h("div", { class: "progress" },
          meter(took, (job?.timeout_min || 90) * 60e3, { warnAt: 0.75, label: "time against the timeout" }), h("span", { class: "note num" }, `${span(took)} of ${job?.timeout_min || 90}m`))) : null),
      promptCard(st, r, repo, objective))));
}

function promptCard(st, r, repo, objective) {
  const role = r.role;
  const versions = st.prompts?.repos?.[repo]?.[role]?.versions || [];
  // The version it ran with, once it reports one; until then, the latest.
  const current = r.prompt_sha ? versions.find((v) => v.sha === r.prompt_sha) : versions[0];
  const missing = r.prompt_sha && !current ? `Prompt ${r.prompt_sha.slice(0, 7)} is older than the versions the feed keeps.` : "";
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, icon("prompts"), "What it was sent"),
      h("div", { class: "aside" }, current ? h("a", { href: `#/prompts?repo=${encodeURIComponent(repo)}&role=${role}` }, `prompt ${current.sha.slice(0, 7)}`) : null)),
    h("p", { class: "note", style: { padding: "10px 18px 0", margin: 0 } },
      role === "builder" ? "The role prompt, then the contract, the commands it may run, and last attempt's failures." : "The role prompt, then the contract, the evidence and the diff."),
    h("pre", { class: "prompt mono", style: { maxHeight: "300px", marginTop: "10px" } },
      current ? `${current.text.trim()}\n\n## Task contract\n\nObjective: ${objective}\n…` : missing || "The prompt arrives with the feed's prompts file."));
}

// Claude Code's stream-json: system init, assistant text and tool calls, tool results, result.
function transcript(lines, running) {
  const items = [];
  const calls = new Map();
  for (const line of lines) {
    if (line.type === "system") {
      items.push(h("li", {}, icon("server"), h("div", { class: "say muted" }, `Session started · ${line.model || "model"} · tools: ${(line.tools || []).join(", ")}`)));
    } else if (line.type === "assistant") {
      for (const c of line.message?.content || []) {
        if (c.type === "text") items.push(h("li", {}, icon("agents"), h("div", { class: "say" }, c.text)));
        if (c.type === "tool_use") {
          const out = h("div", { class: "out" });
          calls.set(c.id, out);
          items.push(h("li", {}, icon(c.name === "Bash" ? "terminal" : "prompts"),
            h("div", {}, h("div", { class: "call" }, h("b", {}, c.name), h("code", { class: "mono" }, argOf(c))), out)));
        }
      }
    } else if (line.type === "user") {
      for (const c of line.message?.content || []) {
        if (c.type === "tool_result" && calls.has(c.tool_use_id)) {
          const text = typeof c.content === "string" ? c.content : JSON.stringify(c.content);
          calls.get(c.tool_use_id).textContent = text.length > 400 ? `${text.slice(0, 400)}…` : text;
        }
      }
    } else if (line.type === "result") {
      items.push(h("li", { class: "result" }, icon(line.is_error ? "x-circle" : "check-circle"),
        h("div", {}, h("div", { class: "say" }, line.result || ""),
          h("div", { class: "out" }, `${usd(line.total_cost_usd)} · ${line.num_turns} turns · ${span(line.duration_ms)}`))));
    }
  }
  if (running) items.push(h("li", { class: "working" }, icon("activity"), h("div", { class: "say muted" }, "Working…")));
  return h("ol", { class: "transcript", "data-scroll": "transcript", "data-stick": "end" }, items);
}

function argOf(c) {
  const i = c.input || {};
  return i.command || i.file_path || (i.pattern ? `${i.pattern}${i.path ? ` in ${i.path}` : ""}` : JSON.stringify(i).slice(0, 120));
}

export function crumb(st, route) {
  if (route.view === "runs" && route.params[0]) return findRun(st, route.params[0])?.objective || null;
  return route.params[0] ? ROLES[route.params[0]]?.name : null;
}
