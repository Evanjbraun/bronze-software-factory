// Prompts: the role prompts each repository gives its agents, every version, how each version
// did, and what changed. Read-only: prompts change through a reviewed pull request.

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
    st.meta.demo ? h("span", { class: "note" }, "Per-version results are demo data until runs record their prompt version.") : null));

  const entry = doc.repos[repo]?.[roleKey];
  if (!entry) return;
  const versions = entry.versions;
  const pick = route.query.get("v") || versions[0].sha;
  const i = Math.max(0, versions.findIndex((v) => v.sha === pick));
  const shown = versions[i];
  const before = versions[i + 1];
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
          h("tbody", {}, versions.map((v) => h("tr", { class: `link${v.sha === shown.sha ? " on" : ""}`,
            onclick: () => { location.hash = `#/prompts?repo=${encodeURIComponent(repo)}&role=${roleKey}&v=${v.sha}`; } },
          h("td", {}, h("div", { class: "row-title" }, v.message), h("div", { class: "row-meta" }, h("span", { class: "mono" }, v.sha.slice(0, 7)), h("span", {}, when(v.at)))),
          h("td", { class: "num" }, v.runs), h("td", { class: "num" }, pct(v.success_rate)), h("td", { class: "num" }, usd(v.avg_cost_usd)))))))),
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
          h("dt", {}, "Model"), h("dd", { class: "mono" }, doc.model || "harness default"),
          h("dt", {}, "Tools"), h("dd", {}, roleKey === "builder" ? "Bash (allowed commands only), Read, Edit, Write, Glob, Grep" : "Read, Glob, Grep")))))));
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
