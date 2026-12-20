// Tiny DOM builders. Strings become text nodes, never HTML: task text and agent output are
// untrusted, so nothing here ever parses markup.

const SVG_NS = "http://www.w3.org/2000/svg";

export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  setAttrs(el, attrs);
  append(el, children);
  return el;
}

export function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  setAttrs(el, attrs);
  append(el, children);
  return el;
}

function setAttrs(el, attrs) {
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.setAttribute("class", v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else el.setAttribute(k, v === true ? "" : String(v));
  }
}

function append(el, children) {
  for (const c of children) {
    if (c == null || c === false) continue;
    if (Array.isArray(c)) append(el, c);
    else el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

export function icon(name, { size = 16, label = null } = {}) {
  const svg = s("svg", {
    class: "ui-icon", width: size, height: size, viewBox: "0 0 24 24", fill: "none",
    stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round",
    focusable: "false", "aria-hidden": label ? null : "true", role: label ? "img" : null, "aria-label": label,
  });
  const use = s("use");
  use.setAttribute("href", `/static/icons.svg#${encodeURIComponent(name)}`);
  svg.append(use);
  return svg;
}

// ---- formats ----

export function ago(iso, now = Date.now()) {
  if (!iso) return "never";
  const secs = Math.round((now - new Date(iso).getTime()) / 1000);
  const t = Math.abs(secs);
  const out = t < 60 ? `${t}s` : t < 3600 ? `${Math.floor(t / 60)}m` : t < 86400 ? `${Math.floor(t / 3600)}h` : `${Math.floor(t / 86400)}d`;
  return secs < 0 ? `in ${out}` : `${out} ago`;
}

export function span(ms) {
  if (ms == null || !isFinite(ms)) return "—";
  const m = Math.round(ms / 60000);
  if (m < 1) return `${Math.max(1, Math.round(ms / 1000))}s`;
  if (m < 60) return `${m}m`;
  const hrs = m / 60;
  return hrs < 48 ? `${hrs < 10 ? hrs.toFixed(1) : Math.round(hrs)}h` : `${Math.round(hrs / 24)}d`;
}

export function usd(n, { exact = false } = {}) {
  if (n == null || !isFinite(n)) return "—";
  if (!exact && n >= 1000) return `$${(n / 1000).toFixed(1)}K`;
  return `$${n.toFixed(2)}`;
}

// A limit: whole dollars when it is whole.
export function cap(n) {
  return Number.isInteger(n) ? `$${n}` : usd(n);
}

export function pct(n) {
  return n == null || !isFinite(n) ? "—" : `${Math.round(n * 100)}%`;
}

export function clock(iso) {
  const d = new Date(iso);
  return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

export function dayLabel(iso) {
  return new Date(iso).toLocaleDateString([], { month: "short", day: "numeric" });
}

export function when(iso) {
  const d = new Date(iso);
  const today = new Date();
  const same = d.toDateString() === today.toDateString();
  return same ? clock(iso) : `${dayLabel(iso)}, ${clock(iso)}`;
}

export function short(sha) {
  return sha ? sha.slice(0, 7) : "";
}

export function taskRef(id) {
  return id ? `#${id.slice(-6)}` : "";
}

// Links leave only for the web; anything else is dropped.
export function safeUrl(url) {
  try {
    const u = new URL(url);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch {
    return null;
  }
}

export function stateTag(state) {
  const words = {
    draft: "Draft", waiting: "Waiting", ready: "Queued", running: "Building", checking: "Checking",
    reviewing: "Reviewing", awaiting_approval: "Needs approval", merging: "Merging", done: "Merged",
    needs_decision: "Needs decision", blocked: "Blocked", failed: "Failed", cancelled: "Closed",
  };
  return h("span", { class: `state s-${state}` }, words[state] || state);
}

export function roleTag(role) {
  return h("span", { class: `tag role-${role}` }, role === "builder" ? "Builder" : role === "reviewer" ? "Reviewer" : role);
}
