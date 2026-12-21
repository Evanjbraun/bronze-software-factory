// The shell: navigation, the top bar with the Stop control, the status footer, and routing.

import { ago, h, icon, usd } from "./dom.js";
import { inboxCount, liveJobs, repos, spent } from "./data.js";
import { askStop, factoryState } from "./control.js";
import { changed, setControl, setRepo, start, state, subscribe, watchTranscript } from "./store.js";
import * as home from "./views/home.js";
import * as inbox from "./views/inbox.js";
import * as tasks from "./views/tasks.js";
import * as agents from "./views/agents.js";
import * as prompts from "./views/prompts.js";
import * as analytics from "./views/analytics.js";
import * as controls from "./views/controls.js";

const VIEWS = { home, inbox, tasks, agents, prompts, analytics, controls, runs: agents };
const NAV = [
  ["home", "Home", "home"], ["inbox", "Inbox", "inbox"], ["tasks", "Tasks", "tasks"], ["agents", "Agents", "agents"],
  ["prompts", "Prompts", "prompts"], ["analytics", "Analytics", "analytics"], ["controls", "Controls", "controls"],
];

const navEl = document.getElementById("nav");
const topEl = document.getElementById("topbar");
const mainEl = document.getElementById("main");
const statusEl = document.getElementById("status");
let route = parse();

function decode(part) {
  try {
    return decodeURIComponent(part);
  } catch {
    return part; // a hand-typed "%" that isn't an escape
  }
}

function parse() {
  const raw = location.hash.replace(/^#\/?/, "") || "home";
  const [path, query = ""] = raw.split("?");
  const [view, ...params] = path.split("/").map(decode);
  return { view: VIEWS[view] ? view : "home", params, query: new URLSearchParams(query) };
}

function renderNav() {
  const count = state.ready ? inboxCount(state) : 0;
  const working = state.ready ? liveJobs(state).filter((j) => j.agent).length : 0;
  const badges = { inbox: count || null, agents: working || null };
  const link = ([id, label, iconName]) => h("li", {}, h("a", {
    href: `#/${id}`, class: route.view === id || (id === "agents" && route.view === "runs") ? "active" : null,
    "aria-current": route.view === id ? "page" : null, title: label,
  }, icon(iconName), h("span", { class: "label" }, label),
  badges[id] ? h("span", { class: `badge${id === "inbox" ? "" : ""}`, "aria-label": `${badges[id]}` }, badges[id]) : null));
  const collapsed = document.documentElement.classList.contains("nav-collapsed");
  const backend = state.meta.demo ? "Demo feed" : state.meta.feed_kind === "s3" ? "AWS · S3 feed" : "Local feed";
  navEl.replaceChildren(
    h("a", { class: "brand", href: "#/home" },
      h("img", { src: "/static/brand.svg", alt: "", width: 26, height: 26 }),
      h("span", { class: "label" }, "Bronze", h("small", {}, "Software Factory")),
      state.meta.demo ? h("span", { class: "demo-tag", title: "Invented data; nothing is connected" }, "demo") : null),
    h("div", { class: "nav-section label" }, "Factory"),
    h("ul", {}, NAV.slice(0, 4).map(link)),
    h("div", { class: "nav-section label" }, "Insights"),
    h("ul", {}, NAV.slice(4).map(link)),
    h("div", { class: "nav-foot" },
      h("a", { class: "deploy-card", href: "#/controls", title: "Deployment" },
        h("span", { class: "mark" }, icon("server", { size: 15 })),
        h("div", {}, h("strong", {}, "Deployment"), h("span", {}, backend))),
      h("div", { class: "theme-switch", role: "group", "aria-label": "Color theme" },
        ["light", "dark"].map((t) => h("button", {
          type: "button", class: theme() === t ? "on" : null, "aria-pressed": String(theme() === t),
          title: t === "light" ? "Light theme" : "Dark theme", onclick: () => setTheme(t),
        }, icon(t === "light" ? "sun" : "moon", { size: 14 }), h("span", {}, t === "light" ? "Light" : "Dark")))),
      h("div", { class: "nav-foot-row" },
        h("span", {}, `v${state.meta.version || ""}`),
        h("button", { type: "button", class: "collapse", "aria-label": collapsed ? "Expand navigation" : "Collapse navigation",
          onclick: () => {
            document.documentElement.classList.toggle("nav-collapsed");
            localStorage.setItem("factory.navCollapsed", document.documentElement.classList.contains("nav-collapsed") ? "1" : "");
            renderNav();
          } }, icon(collapsed ? "chevron-right" : "chevron-left", { size: 15 })))));
}

function theme() {
  return localStorage.getItem("factory.theme") === "dark" ? "dark" : "light";
}

function setTheme(t) {
  localStorage.setItem("factory.theme", t);
  document.documentElement.dataset.theme = t;
  renderAll();
}

function renderTop() {
  if (topEl.contains(document.activeElement) && document.activeElement.tagName === "INPUT") return;
  const label = (NAV.find(([id]) => id === route.view) || ["", route.view === "runs" ? "Agents" : "Home"])[1];
  const sub = VIEWS[route.view].crumb?.(state, route);
  const fs = factoryState(state);
  const stopped = state.control.stopped;
  const repoList = repos(state);
  topEl.replaceChildren(
    h("div", { class: "title" }, h("h1", {}, label), sub ? h("span", { class: "crumb" }, sub) : null),
    h("div", { class: "actions" },
      state.ready ? h("span", { class: `pill pill-${fs.tone}`, title: state.status ? `Status written ${ago(state.status.at)}` : "" },
        icon(fs.icon, { size: 13 }), fs.word, state.status ? h("span", { class: "dim" }, `· ${ago(state.status.at)}`) : null) : null,
      repoList.length > 1 ? h("select", { class: "pill-select", "aria-label": "Repository", onchange: (e) => setRepo(e.target.value) },
        h("option", { value: "" }, "All repos"),
        repoList.map((r) => h("option", { value: r, selected: state.repo === r || null }, r))) : null,
      h("label", { class: "search" }, icon("search", { size: 14 }),
        h("input", { type: "search", placeholder: "Find a task…", "aria-label": "Find a task", value: route.view === "tasks" ? route.query.get("q") || "" : "",
          onkeydown: (e) => {
            if (e.key !== "Enter") return;
            const q = e.target.value.trim();
            location.hash = q ? `#/tasks?q=${encodeURIComponent(q)}` : "#/tasks";
            e.target.blur();
          } }), h("kbd", {}, "/")),
      stopped
        ? h("button", { class: "btn btn-primary", type: "button", onclick: () => setControl(false).catch(alert) }, icon("play", { size: 14 }), "Resume")
        : h("button", { class: "btn btn-stop", type: "button", onclick: askStop }, icon("stop", { size: 14 }), "Stop")));
}

function renderStatus() {
  const conn = state.connection;
  const working = state.ready ? liveJobs(state).filter((j) => j.agent).length : 0;
  const waiting = state.ready ? inboxCount(state) : 0;
  const today = state.ready ? spent(state, Date.now() - 864e5) : 0;
  const sep = () => h("span", { class: "sep" });
  statusEl.replaceChildren(
    h("div", { class: "grp" },
      h("span", { role: "status" }, h("span", { class: `dot ${conn === "connected" ? "ok live" : conn === "stale" ? "warn" : "bad"}` }),
        conn === "connected" ? "Live" : conn === "stale" ? "Catching up…" : "Can't reach the feed"),
      sep(), h("span", {}, state.status ? `Dispatcher ran ${ago(state.status.at)}` : "No dispatcher run yet"),
      sep(), h("span", {}, `${working} agent${working === 1 ? "" : "s"} working · ${waiting} waiting on you`),
      sep(), h("span", {}, `${usd(today)} in the last 24 h`),
      state.meta.demo ? [sep(), h("span", {}, "Demo data")] : null),
    h("div", { class: "grp" }, h("span", {}, state.meta.feed || ""), sep(), h("span", {}, `Bronze Software Factory ${state.meta.version || ""}`)));
}

// ---- rendering ----

function editing() {
  const el = document.activeElement;
  return el && mainEl.contains(el) && ["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName);
}

function renderMain(fresh = false) {
  if (!fresh && (editing() || document.querySelector("dialog[open]"))) return;
  const keep = {};
  for (const el of mainEl.querySelectorAll("[data-scroll]")) keep[el.dataset.scroll] = el.scrollTop;
  const pageScroll = mainEl.scrollTop;
  const view = h("div", { class: "view" });
  if (!state.ready) view.append(h("p", { class: "empty" }, "Reading the feed…"));
  else VIEWS[route.view].render(view, state, route);
  mainEl.replaceChildren(view);
  for (const el of mainEl.querySelectorAll("[data-scroll]")) el.scrollTop = keep[el.dataset.scroll] ?? (el.dataset.stick === "end" ? el.scrollHeight : 0);
  mainEl.scrollTop = fresh ? 0 : pageScroll;
}

function renderAll() {
  renderNav();
  renderTop();
  renderMain();
  renderStatus();
}

window.addEventListener("hashchange", () => {
  route = parse();
  watchTranscript(null);
  renderNav();
  renderTop();
  renderMain(true);
  mainEl.focus({ preventScroll: true });
});
document.addEventListener("keydown", (e) => {
  if (e.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) {
    e.preventDefault();
    topEl.querySelector(".search input")?.focus();
  }
});
document.querySelector(".skip").addEventListener("click", (e) => { e.preventDefault(); mainEl.focus(); });
document.addEventListener("factory:rerender", () => renderMain());
subscribe(renderAll);
start();
setInterval(() => changed(), 15000); // relative times stay honest
