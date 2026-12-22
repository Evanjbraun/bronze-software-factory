// Controls: Stop and Resume, the circuit breaker, the limits in force, the repositories, and
// the deployment this page reads.

import { ago, h, icon, usd, when } from "../dom.js";
import { finishedRuns, history, spent, ts } from "../data.js";
import { setControl } from "../store.js";

const LIMITS = {
  max_workers: ["Agent runs at once", (v) => v],
  max_open_prs: ["Open pull requests before new work waits", (v) => v],
  max_attempts: ["Builder attempts per approval", (v) => v],
  max_review_repairs: ["Repairs after blocking review findings", (v) => v],
  max_attempt_usd: ["Budget per attempt", usd],
  max_day_usd: ["Spend cap, rolling 24 hours", usd],
  max_month_usd: ["Spend cap, calendar month", usd],
  attempt_timeout_min: ["Timeout per run", (v) => `${v} min`],
  preview_ttl_hours: ["Preview environment lifetime", (v) => `${v} h`],
};

export function render(el, st) {
  const status = st.status;
  const c = st.control;
  const pending = c.stopped !== Boolean(status?.control.stopped);
  el.append(h("div", { class: "page-head" }, h("div", {}, h("h2", {}, "Controls"),
    h("p", {}, "Stop is the one control that always works. Everything else here is read-only: limits come from FACTORY_* settings, prompts and policy from the repositories."))));

  const reason = h("input", { class: "input", placeholder: "Reason (optional)", maxlength: 200, "aria-label": "Reason for stopping" });
  el.append(h("section", { class: "card", style: { marginBottom: "16px" } }, h("div", { class: "control-hero" },
    h("span", { class: `big ${c.stopped ? "halt" : "run"}` }, icon(c.stopped ? "stop" : "activity")),
    h("div", {},
      h("h3", {}, c.stopped ? (pending ? "Stop requested" : "The factory is stopped") : "The factory is running"),
      h("p", {}, c.stopped
        ? `${c.by ? `By ${c.by}` : "Stopped"}${c.at ? `, ${ago(c.at)}` : ""}${c.reason ? `: “${c.reason}”` : ""}. ${pending ? "It takes effect at the dispatcher's next run." : "No agent run starts until you resume."}`
        : c.at ? `Resumed by ${c.by || "someone"} ${ago(c.at)}. Agent runs start within the limits below.` : "Agent runs start within the limits below.")),
    h("form", { onsubmit: (e) => {
      e.preventDefault();
      if (c.stopped) setControl(false).catch((err) => alert(err.message));
      else setControl(true, reason.value.trim()).catch((err) => alert(err.message));
    } },
    c.stopped ? null : reason,
    c.stopped
      ? h("button", { class: "btn btn-primary", type: "submit" }, icon("play", { size: 14 }), "Resume")
      : h("button", { class: "btn btn-danger", type: "submit" }, icon("stop", { size: 14 }), "Stop the factory")))));

  const infra = finishedRuns(st).filter((r) => ["infra_error", "provider_error", "timed_out"].includes(r.outcome)).slice(0, 5);
  const limits = status?.limits || {};
  const defaults = st.meta.limit_defaults || {};
  el.append(h("div", { class: "grid cols-main" },
    h("div", { class: "stack" },
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("controls"), "Limits"), h("div", { class: "aside" }, "set by FACTORY_* environment variables")),
        h("div", { class: "table-wrap" }, h("table", {},
          h("thead", {}, h("tr", {}, ["Limit", "Setting", "Value", "Default"].map((x, i) => h("th", { class: i >= 2 ? "num" : null }, x)))),
          h("tbody", {}, Object.entries(LIMITS).map(([key, [label, fmt]]) => h("tr", {},
            h("td", {}, label), h("td", { class: "mono muted" }, `FACTORY_${key.toUpperCase()}`),
            h("td", { class: "num" }, limits[key] == null ? "—" : fmt(limits[key]),
              defaults[key] != null && limits[key] !== defaults[key] ? h("span", { class: "tag", style: { marginLeft: "6px" } }, "changed") : null),
            h("td", { class: "num muted" }, defaults[key] == null ? "—" : fmt(defaults[key])))))))),
      reposCard(st)),
    h("div", { class: "stack" },
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("zap"), "Circuit breaker"),
          h("div", { class: "aside" }, status?.breaker_open ? h("span", { class: "state s-failed" }, "Open") : h("span", { class: "state s-done" }, "Closed"))),
        h("div", { class: "card-body stack", style: { gap: "10px" } },
          h("p", { class: "note", style: { margin: 0 } }, "Opens after 3 runs in a row fail for infrastructure, provider or timeout reasons, and closes an hour after the last one. While open, no new work starts."),
          infra.length ? h("ul", { class: "findings" }, infra.map((r) => h("li", {},
            h("span", { class: "mono" }, `${r.outcome.replace("_", " ")} · ${ago(r.finished_at)}`), r.summary || r.objective))) : h("p", { class: "note" }, "No infrastructure failures in the last month."))),
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, icon("server"), "Deployment")),
        h("div", { class: "card-body" }, h("dl", { class: "kv" },
          h("dt", {}, "Feed"), h("dd", { class: "mono" }, st.meta.feed || "—"),
          h("dt", {}, "Dispatcher"), h("dd", {}, status ? `last ran ${ago(status.at)} (${when(status.at)})` : "no status yet"),
          h("dt", {}, "Sweep"), h("dd", {}, "every 10 minutes, and on every event"),
          h("dt", {}, "Submissions"), h("dd", {}, "taken within a minute of arriving"),
          h("dt", {}, "Parked"), h("dd", {}, status?.parked ? `${status.parked}: fix the cause, then redrive them to the ingest queue` : "none"),
          h("dt", {}, "This page"), h("dd", {}, "reads the feed only; it can write the Stop switch and nothing else"),
          h("dt", {}, "Version"), h("dd", {}, st.meta.version || "—")),
          st.meta.demo ? h("p", { class: "note", style: { marginBottom: 0 } }, "Demo: a month of invented work, made by the real state machine. Stop and Resume work here too.") : null)))));
}

function reposCard(st) {
  const rows = new Map();
  const add = (repo) => rows.get(repo) || rows.set(repo, { repo, active: 0, prs: 0, merged: 0, last: 0 }).get(repo);
  for (const t of st.status?.tasks || []) {
    const r = add(t.repo);
    if (["done", "cancelled"].includes(t.task.state)) continue; // finished this month
    r.active += 1;
    if (t.task.head_sha) r.prs += 1;
  }
  const month = Date.now() - 30 * 864e5;
  for (const t of history({ ...st, repo: "" }).values()) {
    const r = add(t.repo);
    if (t.mergedAt >= month) r.merged += 1;
    r.last = Math.max(r.last, ...t.entries.map((e) => ts(e.at)));
  }
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, icon("pr"), "Repositories", h("span", { class: "count" }, rows.size)),
      h("div", { class: "aside" }, "each has .factory/ from factory init")),
    h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, ["Repository", "Active", "Open PRs", "Merged, 30 days", "Spend, 30 days", "Last activity"].map((x, i) => h("th", { class: i && i < 5 ? "num" : null }, x)))),
      h("tbody", {}, [...rows.values()].sort((a, b) => a.repo.localeCompare(b.repo)).map((r) => h("tr", {},
        h("td", {}, r.repo), h("td", { class: "num" }, r.active), h("td", { class: "num" }, r.prs), h("td", { class: "num" }, r.merged),
        h("td", { class: "num" }, usd(spent({ ...st, repo: r.repo }, month))), h("td", { class: "muted" }, r.last ? ago(r.last) : "—")))))));
}

export function crumb() {
  return null;
}
