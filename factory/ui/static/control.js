// The factory's state in one word, and the Stop control, shared by the shell and pages.

import { h, icon } from "./dom.js";
import { liveJobs, spent, ts } from "./data.js";
import { setControl } from "./store.js";

export function factoryState(st) {
  const status = st.status;
  const now = Date.now();
  if (!status) return { word: "No status yet", tone: "warn", icon: "clock" };
  if (st.control.stopped) {
    return status.control.stopped
      ? { word: "Stopped", tone: "bad", icon: "stop" }
      : { word: "Stop requested", tone: "bad", icon: "stop" };
  }
  if (status.breaker_open) return { word: "Breaker open", tone: "bad", icon: "zap" };
  if (now - ts(status.at) > 25 * 60e3) return { word: "Dispatcher silent", tone: "warn", icon: "alert" };
  if (spent(st, now - 864e5) >= status.limits.max_day_usd) return { word: "Daily cap reached", tone: "warn", icon: "dollar" };
  const working = liveJobs(st).filter((j) => j.agent).length;
  return working ? { word: "Running", tone: "ok", icon: "activity" } : { word: "Idle", tone: "ok", icon: "check" };
}

export function askStop() {
  const reason = h("input", { class: "input", name: "reason", placeholder: "Why? (shown on the dashboard)", maxlength: 200, autocomplete: "off" });
  const dialog = h("dialog", { "aria-labelledby": "stop-title" },
    h("form", { method: "dialog" },
      h("h3", { id: "stop-title" }, "Stop the factory?"),
      h("p", {}, "No new agent run starts from the dispatcher's next run on. Runs already going finish within their budget and timeout. Checks and merges of approved work continue."),
      reason,
      h("div", { class: "buttons" },
        h("button", { class: "btn", value: "cancel", type: "submit" }, "Cancel"),
        h("button", { class: "btn btn-danger", value: "stop", type: "submit" }, icon("stop", { size: 14 }), "Stop the factory"))));
  dialog.addEventListener("close", () => {
    if (dialog.returnValue === "stop") setControl(true, reason.value.trim()).catch((e) => alert(e.message));
    dialog.remove();
  });
  document.body.append(dialog);
  dialog.showModal();
  reason.focus();
}

