// Small inline-SVG charts, no library. Thin marks, hairline grids, one hover tooltip, and a
// table twin for every chart so no value hides behind a hover.

import { h, s } from "./dom.js";

const tip = () => document.getElementById("tooltip");

export function showTip(target, head, rows) {
  const el = tip();
  el.replaceChildren(
    head ? h("div", { class: "tt-head" }, head) : null,
    ...rows.map(([color, value, label]) =>
      h("div", { class: "tt-row" }, color ? h("span", { class: "key", style: { background: color } }) : null, h("b", {}, value), label ? h("span", { class: "muted" }, label) : null)),
  );
  el.hidden = false;
  const r = target.getBoundingClientRect();
  const w = el.offsetWidth;
  const x = Math.min(window.innerWidth - w - 8, Math.max(8, r.left + r.width / 2 - w / 2));
  const y = r.top - el.offsetHeight - 8 < 8 ? r.bottom + 8 : r.top - el.offsetHeight - 8;
  el.style.left = `${x}px`;
  el.style.top = `${y}px`;
}

export function hideTip() {
  tip().hidden = true;
}

function hover(el, head, rows) {
  el.setAttribute("tabindex", "0");
  const on = () => showTip(el, head, rows);
  el.addEventListener("pointerenter", on);
  el.addEventListener("focus", on);
  el.addEventListener("pointerleave", hideTip);
  el.addEventListener("blur", hideTip);
  return el;
}

// A value against its limit. The fill turns warning, then critical, as it nears the limit.
export function meter(value, max, { warnAt = 0.8, label = "", levels = true } = {}) {
  const share = max > 0 ? Math.min(1, value / max) : 0;
  const level = !levels ? "" : share >= 1 ? "critical" : share >= warnAt ? "warning" : "";
  return h("div", { class: `meter ${level}`, role: "meter", "aria-valuemin": 0, "aria-valuemax": max, "aria-valuenow": value, "aria-label": label },
    h("span", { style: { width: `${(share * 100).toFixed(1)}%` } }));
}

// A de-emphasized trend with the latest point in the accent.
export function sparkline(values, { label = "trend" } = {}) {
  const w = 120;
  const hgt = 26;
  const max = Math.max(1e-9, ...values);
  const step = values.length > 1 ? w / (values.length - 1) : w;
  const pts = values.map((v, i) => [i * step, hgt - 3 - (v / max) * (hgt - 6)]);
  const last = pts[pts.length - 1] || [0, hgt];
  return s("svg", { class: "spark", viewBox: `0 0 ${w} ${hgt}`, preserveAspectRatio: "none", role: "img", "aria-label": label },
    s("polyline", { class: "line", points: pts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ") }),
    s("circle", { class: "now", cx: last[0], cy: last[1], r: 3.5 }));
}

function niceMax(v) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}

// Columns over time; several series stack. rows: [{label, values: [n, ...], tip}]
export function columns(rows, series, { height = 180, format = String, ref = null, title = "", width = 560 } = {}) {
  const pad = { l: 40, r: ref ? 64 : 8, t: 10, b: 24 };
  const totals = rows.map((r) => r.values.reduce((a, b) => a + b, 0));
  const max = niceMax(Math.max(ref?.value || 0, ...totals));
  const plotH = height - pad.t - pad.b;
  const y = (v) => pad.t + plotH * (1 - v / max);
  const band = (width - pad.l - pad.r) / Math.max(1, rows.length);
  const bw = Math.min(24, Math.max(3, band - 4));
  const svg = s("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": title });
  for (const f of [0, 0.5, 1]) {
    svg.append(s("line", { class: f === 0 ? "base-line" : "grid-line", x1: pad.l, x2: width - pad.r, y1: y(max * f), y2: y(max * f) }),
      s("text", { class: "num", x: pad.l - 7, y: y(max * f) + 3.5, "text-anchor": "end" }, format(max * f)));
  }
  rows.forEach((r, i) => {
    const x = pad.l + i * band + (band - bw) / 2;
    let base = 0;
    const stack = r.values.map((v, k) => ({ v, k })).filter((p) => p.v > 0);
    stack.forEach(({ v, k }, j) => {
      const top = j === stack.length - 1;
      const y0 = y(base);
      const y1 = y(base + v);
      const hgt = Math.max(1, y0 - y1 - (j > 0 ? 2 : 0)); // 2px surface gap between segments
      svg.append(s("path", { class: `s${series[k].slot}`, d: bar(x, y1, bw, hgt, top ? 3 : 0) }));
      base += v;
    });
    const hit = s("rect", { class: "hit mark", x: pad.l + i * band, y: pad.t, width: band, height: plotH });
    hover(hit, r.label, series.map((sr, k) => [`var(--series-${sr.slot})`, format(r.values[k]), sr.name]));
    svg.append(hit);
    const every = Math.ceil(rows.length / 7);
    if ((rows.length - 1 - i) % every === 0) { // count back from today, so labels never collide
      svg.append(s("text", { x: x + bw / 2, y: height - 7, "text-anchor": "middle" }, r.label));
    }
  });
  if (ref) {
    svg.append(s("line", { class: "ref-line", x1: pad.l, x2: width - pad.r, y1: y(ref.value), y2: y(ref.value) }),
      s("text", { x: width - pad.r + 6, y: y(ref.value) - 2 }, ref.name),
      s("text", { class: "num label-strong", x: width - pad.r + 6, y: y(ref.value) + 11 }, format(ref.value)));
  }
  return h("div", { class: "chart" }, svg);
}

// A rect with only its top corners rounded: the data end. Square at the baseline.
function bar(x, y, w, hgt, r) {
  r = Math.min(r, hgt, w / 2);
  return `M${x},${y + hgt}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + hgt}Z`;
}

// Horizontal bars in a fixed order, one hue, the value at each tip. rows: [{label, value, note}]
export function hbars(rows, { format = String, title = "", width = 560 } = {}) {
  const rowH = 30;
  const labelW = Math.min(190, Math.max(70, Math.max(...rows.map((r) => r.label.length)) * 6.4 + 14));
  const height = rows.length * rowH + 6;
  const max = Math.max(1e-9, ...rows.map((r) => r.value));
  const plotW = width - labelW - 60;
  const svg = s("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": title });
  svg.append(s("line", { class: "base-line", x1: labelW, x2: labelW, y1: 0, y2: height - 4 }));
  rows.forEach((r, i) => {
    const yy = i * rowH + 6;
    const w = r.value > 0 ? Math.max(2, (r.value / max) * plotW) : 0;
    svg.append(s("text", { x: labelW - 10, y: yy + 13, "text-anchor": "end", class: "label-strong" }, r.label));
    if (w) svg.append(s("path", { class: "s1", d: hbar(labelW, yy + 4, w, 12, 3) }));
    svg.append(s("text", { class: "num", x: labelW + w + 7, y: yy + 13.5 }, format(r.value)));
    const hit = s("rect", { class: "hit mark", x: 0, y: yy, width, height: rowH - 4 });
    hover(hit, r.label, [["var(--series-1)", format(r.value), r.note || ""]]);
    svg.append(hit);
  });
  return h("div", { class: "chart" }, svg);
}

function hbar(x, y, w, hgt, r) {
  r = Math.min(r, w, hgt / 2);
  return `M${x},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + hgt - r}Q${x + w},${y + hgt} ${x + w - r},${y + hgt}H${x}Z`;
}

export function legend(items) {
  return h("ul", { class: "legend" }, items.map(([cls, name]) =>
    h("li", {}, h("span", { class: `sw ${cls}`, style: cls.startsWith("s") ? { background: `var(--series-${cls.slice(1)})` } : {} }), name)));
}

// A chart and its table, with a toggle in the card head.
export function withTable(card, chart, table) {
  table.hidden = true;
  const btn = h("button", { type: "button", class: "btn btn-sm", "aria-pressed": "false",
    onclick: () => {
      table.hidden = !table.hidden;
      chart.hidden = !table.hidden;
      btn.textContent = table.hidden ? "Table" : "Chart";
      btn.setAttribute("aria-pressed", String(!table.hidden));
    } }, "Table");
  card.querySelector(".card-head .aside")?.append(btn);
  return [chart, table];
}

export function table(head, rows) {
  return h("div", { class: "table-wrap chart-table" }, h("table", {},
    h("thead", {}, h("tr", {}, head.map((c, i) => h("th", { class: i ? "num" : null }, c)))),
    h("tbody", {}, rows.map((r) => h("tr", {}, r.map((c, i) => h("td", { class: i ? "num" : null }, c)))))));
}

// One whole split into parts, read beside the figures that name them: 6px, no text.
export function segments(parts, { label = "" } = {}) {
  const total = parts.reduce((a, p) => a + p.value, 0);
  return h("div", { class: "segments", role: "img", "aria-label": label },
    total ? parts.filter((p) => p.value > 0).map((p) => h("span", { style: { flexGrow: String(p.value), background: p.color }, title: `${p.name}: ${p.value}` })) : h("span", { class: "none" }));
}
