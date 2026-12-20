// Inbox: everything that needs the maintainer, oldest first. The factory only goes as fast
// as this page empties, so each item says what it needs and links where to act.

import { h, icon, safeUrl, span, stateTag, taskRef, usd } from "../dom.js";
import { inbox, taskCost } from "../data.js";

const NEEDS = {
  approval: "Review and approve the pull request on GitHub. The factory merges it after a final check.",
  flagged: "A gate flagged something for your judgment. Check it in the pull request before approving.",
  decision: "The agent stopped on a question. Answer it by editing the contract and submitting it again.",
  blocked: "The factory lacks something it can't get itself: access, a credential or a decision.",
  failed: "It used its attempts without passing. Re-submit with a clearer contract, or close it.",
};

export function render(el, st) {
  const groups = inbox(st);
  const total = groups.reduce((n, g) => n + g.items.length, 0);
  const oldest = groups.flatMap((g) => g.items).reduce((m, i) => Math.min(m, i.since), Infinity);
  el.append(h("div", { class: "page-head" }, h("div", {},
    h("h2", {}, "Inbox"),
    h("p", {}, total ? `${total} item${total === 1 ? "" : "s"} waiting on you. The oldest has waited ${span(Date.now() - oldest)}.` : "Nothing is waiting on you."))));
  if (!total) {
    el.append(h("section", { class: "card" }, h("p", { class: "empty" }, "All clear. Approved work merges on its own, and new work starts as the review queue has room.")));
    return;
  }
  for (const g of groups) {
    if (!g.items.length) continue;
    el.append(h("section", { class: "card", style: { marginBottom: "16px" } },
      h("div", { class: "card-head" },
        h("h3", {}, icon(g.icon), g.title, h("span", { class: "count" }, g.items.length)),
        h("div", { class: "aside" }, NEEDS[g.key])),
      h("div", { class: "list" }, g.items.map((t) => item(g, t)))));
  }
}

function item(g, t) {
  const task = t.task;
  const pr = safeUrl(t.pr_url);
  const flags = (task.gates || []).filter((x) => x.status !== "pass");
  const blocking = (task.findings || []).filter((f) => f.severity === "blocking").length;
  const notes = (task.findings || []).length - blocking;
  const builds = (task.runs || []).filter((r) => r.role === "builder").length;
  return h("div", { class: "row" },
    h("span", { class: `row-icon i-${g.tone}` }, icon(g.icon)),
    h("div", { class: "row-main" },
      h("a", { class: "row-title", href: `#/tasks/${encodeURIComponent(task.id)}`, style: { textDecoration: "none", display: "block" } }, task.contract?.objective || task.id),
      h("div", { class: "row-meta" },
        stateTag(task.state), h("span", {}, t.repo), h("span", { class: "mono" }, taskRef(task.id)),
        h("span", {}, `risk ${task.contract?.risk || "standard"}`),
        h("span", {}, `${builds} build${builds === 1 ? "" : "s"}`),
        h("span", {}, usd(taskCost(task))),
        task.checks ? h("span", {}, task.checks.failing.length ? `checks failing: ${task.checks.failing.join(", ")}` : "checks passed") : null,
        g.key === "approval" || g.key === "flagged" ? h("span", {}, notes ? `${notes} review note${notes === 1 ? "" : "s"}` : "no review notes") : null),
      flags.length ? h("div", { class: "row-meta" }, flags.map((f) => h("span", { class: "tag flag" }, `${f.name.replace("_", " ")}: ${f.message}`))) : null,
      task.reason ? h("div", { class: "doing" }, icon("question", { size: 12 }), h("span", {}, task.reason)) : null),
    h("div", { class: "row-side" },
      h("span", { class: "num" }, `waiting ${span(Date.now() - t.since)}`),
      pr ? h("a", { class: `btn btn-sm${g.key === "approval" || g.key === "flagged" ? " btn-primary" : ""}`, href: pr, target: "_blank", rel: "noopener noreferrer" }, "Pull request", icon("external", { size: 12 })) : null,
      h("a", { class: "btn btn-sm", href: `#/tasks/${encodeURIComponent(task.id)}` }, "Details")));
}

export function crumb(st) {
  const n = inbox(st).reduce((m, g) => m + g.items.length, 0);
  return n ? `${n} waiting` : null;
}
