// Analytics: is the factory getting better? Throughput, where problems get caught, what it
// costs, and how long work waits. All of it reads the event log.

import { dayLabel, h, icon, pct, span, usd } from "../dom.js";
import { analytics, nowBucket } from "../data.js";
import { columns, hbars, legend, table, withTable } from "../charts.js";

const RANGES = [7, 14, 30];

export function render(el, st, route) {
  const days = RANGES.includes(Number(route.query.get("days"))) ? Number(route.query.get("days")) : 30;
  const a = analytics(st.events, st.repo, days, nowBucket());
  const cap = st.status?.limits.max_day_usd;
  el.append(h("div", { class: "page-head" }, h("div", {}, h("h2", {}, "Analytics"),
    h("p", {}, "The goal is accepted work per hour of your attention, at acceptable quality and cost. Counts are diagnostics."))));
  el.append(h("div", { class: "filters" },
    h("div", { class: "chips", role: "group", "aria-label": "Date range" }, RANGES.map((d) =>
      h("button", { type: "button", class: d === days ? "on" : null, "aria-pressed": String(d === days),
        onclick: () => { location.hash = `#/analytics?days=${d}`; } }, `Last ${d} days`))),
    h("span", { class: "note" }, st.repo ? `Repository: ${st.repo}` : "All repositories")));

  el.append(h("div", { class: "tiles" },
    kpi("Pull requests opened", a.created, ""),
    kpi("Merged", a.merged, `${a.closed} closed or failed`),
    kpi("Merged on the first try", pct(a.firstPass), "no repairs needed"),
    kpi("Cost per merged PR", usd(a.perMerged), `${usd(a.total)} in total`),
    kpi("Median wait on you", span(a.medianWait), "ready to approved"),
    kpi("Spend on failed runs", usd(a.wasted), a.total ? `${pct(a.wasted / a.total)} of all spend` : "")));

  const label = (d) => dayLabel(d.day);
  const grid = h("div", { class: "grid cols-2" });

  const tp = card("Throughput", "merge", "pull requests per day");
  const tpChart = h("div", {}, columns(a.perDay.map((d) => ({ label: label(d), values: [d.merged, d.closed] })),
    [{ name: "Merged", slot: 1 }, { name: "Closed or failed", slot: 2 }], { title: "Pull requests merged and closed per day" }),
  legend([["s1", "Merged"], ["s2", "Closed or failed"]]));
  tp.append(...withTable(tp, tpChart, table(["Day", "Opened", "Merged", "Closed or failed"], a.perDay.map((d) => [label(d), d.created, d.merged, d.closed]))));
  grid.append(tp);

  const sp = card("Spend per day", "dollar", "model cost at API rates");
  const spChart = h("div", {}, columns(a.perDay.map((d) => ({ label: label(d), values: [d.cost] })), [{ name: "Spend", slot: 1 }],
    { format: (v) => usd(v), ref: cap ? { value: cap, name: "Daily cap" } : null, title: "Spend per day" }));
  sp.append(...withTable(sp, spChart, table(["Day", "Spend"], a.perDay.map((d) => [label(d), usd(d.cost)]))));
  grid.append(sp);

  const funnel = [
    { label: "Gates", value: a.funnel.gates, note: "protected paths, frozen tests, test erosion, diff size" },
    { label: "Checks", value: a.funnel.checks, note: "the repository's tests and linters" },
    { label: "AI reviewer", value: a.funnel.reviewer, note: "blocking findings" },
    { label: "You", value: a.funnel.human, note: "changes requested on the pull request" },
    { label: "Merge check", value: a.funnel.merge, note: "rejected against the current default branch" },
  ];
  const fc = card("Where problems were caught", "shield", "in pipeline order");
  const fcChart = h("div", {}, hbars(funnel, { title: "Problems caught at each stage" }),
    h("p", { class: "note", style: { padding: "0 18px 14px", margin: 0 } },
      `Catching more, earlier, is the goal: every catch after the reviewer costs your time. Gates also flagged ${a.flags} change${a.flags === 1 ? "" : "s"} for your judgment.`));
  fc.append(...withTable(fc, fcChart, table(["Stage", "Caught"], funnel.map((f) => [f.label, f.value]))));
  grid.append(fc);

  const cycle = [
    { label: "Approved to ready", value: (a.cycle.build || 0) / 36e5, note: "the factory's time" },
    { label: "Waiting on you", value: (a.cycle.wait || 0) / 36e5, note: "ready to approved" },
    { label: "Approved to merged", value: (a.cycle.merge || 0) / 36e5, note: "the merge check and merge" },
  ];
  const cc = card("Cycle time", "clock", "median, merged pull requests");
  const ccChart = h("div", {}, hbars(cycle, { format: (v) => span(v * 36e5), title: "Median hours per stage" }));
  cc.append(...withTable(cc, ccChart, table(["Stage", "Median"], cycle.map((c) => [c.label, span(c.value * 36e5)]))));
  grid.append(cc);
  el.append(grid);

  const words = { succeeded: "Succeeded", failed: "Gave up", unclear_requirement: "Unclear requirement", missing_access: "Missing access",
    infra_error: "Infrastructure error", provider_error: "Provider error", timed_out: "Timed out", cancelled: "Cancelled" };
  const outcomes = Object.keys(words).filter((o) => a.outcomes.builder?.[o] || a.outcomes.reviewer?.[o]);
  el.append(h("section", { class: "card", style: { marginTop: "16px" } },
    h("div", { class: "card-head" }, h("h3", {}, icon("agents"), "Run outcomes by agent"), h("div", { class: "aside" }, "infrastructure, provider and timeout failures open the circuit breaker")),
    table(["Outcome", "Builder", "Reviewer"], outcomes.map((o) => [words[o], a.outcomes.builder?.[o] || 0, a.outcomes.reviewer?.[o] || 0]))));
}

function kpi(label, value, foot) {
  return h("div", { class: "tile" }, h("div", { class: "tile-label" }, label), h("div", { class: "tile-value" }, String(value)), h("div", { class: "tile-foot" }, foot));
}

function card(title, iconName, aside) {
  return h("section", { class: "card" }, h("div", { class: "card-head" }, h("h3", {}, icon(iconName), title), h("div", { class: "aside" }, aside)));
}

export function crumb(_st, route) {
  const d = Number(route.query.get("days")) || 30;
  return `last ${d} days`;
}
