// Prompts: the role prompts each repository gives its agents, every version, how each version
// did, and what changed. Read-only: prompts change through a reviewed pull request.

import { finishedRuns } from "../data.js";
import { ago, h, icon, pct, usd, when } from "../dom.js";

const ROLES = [["builder", "Builder"], ["reviewer", "Reviewer"]];

export function render(el, st, route) {
  const doc = st.prompts;
  el.append(h("div", { class: "page-head" }, h("div", {}, h("h2", {}, "Prompts"),
    h("p", {}, "What each agent is told, per repository. These live in the repository under .factory/roles/ and change through a reviewed pull request."))));
  if (!doc?.repos) {
    el.append(h("section", { class: "card" }, h("p", { class: "empty" }, "The feed has no prompts file yet. The dispatcher will publish one with each repository's role prompts.")));
    return;
  }
  const repos = Object.keys(doc.repos);
  const repo = route.query.get("repo") || (st.repo && doc.repos[st.repo] ? st.repo : repos[0]);
  const roleKey = route.query.get("role") || "builder";
  const go = (r, ro) => { location.hash = `#/prompts?repo=${encodeURIComponent(r)}&role=${ro}`; };
  el.append(h("div", { class: "filters" },
    h("div", { class: "chips", role: "group", "aria-label": "Repository" }, repos.map((r) =>
      h("button", { type: "button", class: r === repo ? "on" : null, "aria-pressed": String(r === repo), onclick: () => go(r, roleKey) }, r))),
    h("div", { class: "chips", role: "group", "aria-label": "Role" }, ROLES.map(([k, name]) =>
      h("button", { type: "button", class: k === roleKey ? "on" : null, "aria-pressed": String(k === roleKey), onclick: () => go(repo, k) }, name))),
    h("span", { class: "note" }, "Results are from runs in the last 31 days. Infrastructure and provider failures don't count against a prompt.")));

  const entry = doc.repos[repo]?.[roleKey];
  if (!entry) return;
  const versions = entry.versions;
  const pick = route.query.get("v") || versions[0].sha;
  const i = Math.max(0, versions.findIndex((v) => v.sha === pick));
  const shown = versions[i];
  const before = versions[i + 1];
  const results = versionResults(st, repo, roleKey);
  const none = { runs: 0, rate: null, cost: null };
  el.append(h("div", { class: "grid cols-main" },
    h("div", { class: "stack" },
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("prompts"), h("span", { class: "mono" }, entry.path)),
          h("div", { class: "aside" }, i === 0 ? h("span", { class: "state s-done" }, "In use") : h("span", { class: "state" }, "Earlier version"),
            h("span", { class: "mono" }, shown.sha.slice(0, 7)), `changed ${ago(shown.at)}`)),
        h("pre", { class: "prompt mono" }, shown.text)),
      before ? h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("jobs"), "What changed"), h("div", { class: "aside" }, shown.message)),
        diff(before.text, shown.text)) : null),
    h("div", { class: "stack" },
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("analytics"), "Versions", h("span", { class: "count" }, versions.length))),
        h("div", { class: "table-wrap" }, h("table", { class: "versions" },
          h("thead", {}, h("tr", {}, ["Version", "Runs", "Succeeded", "Avg cost"].map((c, k) => h("th", { class: k ? "num" : null }, c)))),
          h("tbody", {}, versions.map((v) => { const r = results.get(v.sha) || none; return h("tr", { class: `link${v.sha === shown.sha ? " on" : ""}`,
            onclick: () => { location.hash = `#/prompts?repo=${encodeURIComponent(repo)}&role=${roleKey}&v=${v.sha}`; } },
          h("td", {}, h("div", { class: "row-title" }, v.message), h("div", { class: "row-meta" }, h("span", { class: "mono" }, v.sha.slice(0, 7)), h("span", {}, when(v.at)))),
          h("td", { class: "num" }, st.eventsReady ? r.runs : "—"), h("td", { class: "num" }, pct(r.rate)), h("td", { class: "num" }, usd(r.cost))); }))))),
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("tasks"), "How a run's prompt is built")),
        h("ol", { class: "timeline" }, (roleKey === "builder"
          ? ["This role prompt", "The task contract: objective, acceptance criteria and their checks, context, exclusions, access", "The commands the builder may run, from .factory/workflow.yml", "On a repair: what failed last time"]
          : ["This role prompt", "The task contract", "The evidence: gates and check results for the commit", "The diff against the base commit"]
        ).map((step, k) => h("li", { class: "info" }, h("span", { class: "t" }, String(k + 1)), h("span", { class: "pin" }), h("div", { class: "what" }, step))))),
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("agents"), "Model")),
        h("div", { class: "card-body" }, h("dl", { class: "kv" },
          h("dt", {}, "Harness"), h("dd", {}, "Claude Code, headless"),
          h("dt", {}, "Model"), h("dd", { class: "mono" }, doc.models?.[repo] || doc.model || "harness default"),
          h("dt", {}, "Tools"), h("dd", {}, roleKey === "builder" ? "Bash (allowed commands only), Read, Edit, Write, Glob, Grep" : "Read, Glob, Grep")))))));
}

// How each version of a role's prompt did: runs that reached an agent outcome, the share that
// succeeded, and their average cost. Runs record the commit of the prompt they ran with.
const SETUP = new Set(["infra_error", "provider_error", "cancelled"]); // not the prompt's doing

function versionResults(st, repo, role) {
  const out = new Map();
  for (const run of finishedRuns({ ...st, repo: "" })) {
    if (run.repo !== repo || run.role !== role || !run.prompt_sha || SETUP.has(run.outcome)) continue;
    const r = out.get(run.prompt_sha) || { runs: 0, good: 0, spent: 0 };
    r.runs += 1;
    r.good += run.outcome === "succeeded" ? 1 : 0;
    r.spent += run.cost_usd || 0;
    out.set(run.prompt_sha, r);
  }
  for (const r of out.values()) Object.assign(r, { rate: r.good / r.runs, cost: r.spent / r.runs });
  return out;
}

// A line diff: longest common subsequence, then additions and removals with a little context.
function diff(a, b) {
  const x = a.split("\n");
  const y = b.split("\n");
  const n = x.length;
  const m = y.length;
  const lcs = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) lcs[i][j] = x[i] === y[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
  const out = [];
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && x[i] === y[j]) { out.push(["ctx", x[i]]); i++; j++; }
    else if (j < m && (i >= n || lcs[i][j + 1] >= lcs[i + 1][j])) { out.push(["add", y[j]]); j++; }
    else { out.push(["del", x[i]]); i++; }
  }
  const keep = out.map((_, k) => out.slice(Math.max(0, k - 2), k + 3).some(([t]) => t !== "ctx"));
  return h("div", { class: "diff mono" }, out.filter((_, k) => keep[k]).map(([t, line]) =>
    h("div", { class: t }, `${t === "add" ? "+ " : t === "del" ? "− " : "  "}${line}`)));
}

export function crumb(_st, route) {
  return route.query.get("repo") || null;
}
