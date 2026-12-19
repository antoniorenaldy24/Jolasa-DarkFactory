"""Self-contained operations dashboard and its HTML response type."""

CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
       "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "font-src 'self' data:; connect-src 'self'")


class HTML:
    """Mark a payload for HTML rather than JSON serialization."""

    def __init__(self, text: str):
        self.text = text


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Exposure operations</title>
<style>
:root { font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  color: #172033; background: #f3f6fb; line-height: 1.45; }
* { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin: 0; }
main { width: min(1120px, 100%); margin: 0 auto; padding: 24px 16px 40px; }
header { margin-bottom: 20px; }
h1, h2, h3, p { margin-top: 0; }
h1 { margin-bottom: 6px; font-size: clamp(1.65rem, 5vw, 2.25rem); }
h2 { font-size: 1.15rem; margin-bottom: 14px; }
h3 { font-size: .82rem; margin-bottom: 5px; color: #526079; font-weight: 650; }
.subtitle { color: #526079; margin-bottom: 0; }
.panel, .summary-card, .exposures-panel { background: #fff; border: 1px solid #dce3ee;
  border-radius: 12px; box-shadow: 0 2px 8px #1720330a; }
.panel { padding: 18px; }
.access-controls { display: flex; flex-wrap: wrap; align-items: end; gap: 12px; }
.token-control { flex: 1 1 240px; min-width: 0; }
label { display: block; font-size: .88rem; font-weight: 650; margin-bottom: 5px; }
input, select, button { font: inherit; }
input, select { width: 100%; min-height: 42px; border: 1px solid #aebacd; border-radius: 7px;
  background: #fff; color: #172033; padding: 8px 10px; }
input:focus, select:focus, button:focus { outline: 3px solid #7aa7ff; outline-offset: 2px; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; }
button { min-height: 42px; border: 1px solid #1859b7; border-radius: 7px; padding: 8px 16px;
  background: #1859b7; color: #fff; font-weight: 650; cursor: pointer; }
button.secondary { background: #fff; color: #1859b7; }
.error { margin: 14px 0 0; padding: 10px 12px; border-radius: 7px; color: #8b1e2d;
  background: #fff0f2; border: 1px solid #efb7c0; overflow-wrap: anywhere; }
.summary-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(150px, 100%), 1fr));
  gap: 12px; margin: 16px 0; }
.summary-card { padding: 15px; min-width: 0; }
.summary-card output { display: block; font-size: 1.65rem; font-weight: 750;
  font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.exposures-panel { padding: 18px; }
.exposure-heading { display: flex; flex-wrap: wrap; align-items: end; justify-content: space-between;
  gap: 12px; margin-bottom: 12px; }
.exposure-heading h2 { margin: 0; }
.filter { width: min(230px, 100%); }
.filter label { margin-bottom: 4px; }
.rows { display: grid; gap: 8px; }
.empty-result { color: #526079; margin: 12px 0 0; }
.exposure { display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 1.4fr) minmax(0, 1fr) minmax(0, 1fr);
  gap: 10px; padding: 11px 12px; border: 1px solid #e0e6ef; border-radius: 8px;
  background: #fafbfe; align-items: center; }
.exposure span { min-width: 0; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.exposure span:last-child { font-weight: 700; }
@media (max-width: 600px) {
  main { padding: 18px 12px 30px; }
  .panel, .exposures-panel { padding: 14px; }
  .exposure { grid-template-columns: minmax(0, 1fr); gap: 4px; }
  .actions, .actions button { width: 100%; }
}
</style>
</head>
<body>
<main>
<header>
<h1>Exposure operations</h1>
<p class="subtitle">Open the fleet with an operations token to inspect current risk.</p>
</header>
<section class="panel" aria-labelledby="access-title">
<h2 id="access-title">Fleet access</h2>
<div class="access-controls">
<div class="token-control">
<label for="dashboard-token">Ops token</label>
<input id="dashboard-token" data-testid="dashboard-token" type="text" autocomplete="off" spellcheck="false">
</div>
<div class="actions">
<button id="dashboard-open" data-testid="dashboard-open" type="button">Open fleet</button>
<button id="dashboard-refresh" data-testid="dashboard-refresh" class="secondary" type="button">Refresh</button>
</div>
</div>
<p id="dashboard-error" data-testid="dashboard-error" class="error" role="alert" hidden></p>
</section>
<section id="fleet" aria-label="Fleet operations" hidden>
<div class="summary-grid" aria-label="Fleet summary">
<article class="summary-card"><h3>Day</h3><output id="summary-day" data-testid="summary-day"></output></article>
<article class="summary-card"><h3>Open exposures</h3><output id="summary-open-exposures" data-testid="summary-open-exposures"></output></article>
<article class="summary-card"><h3>Overdue</h3><output id="summary-overdue" data-testid="summary-overdue"></output></article>
<article class="summary-card"><h3>Exploited open</h3><output id="summary-exploited-open" data-testid="summary-exploited-open"></output></article>
<article class="summary-card"><h3>Risk</h3><output id="summary-risk" data-testid="summary-risk"></output></article>
</div>
<section class="exposures-panel" aria-labelledby="exposures-title">
<div class="exposure-heading">
<h2 id="exposures-title">Open exposures</h2>
<div class="filter">
<label for="exposures-ecosystem">Ecosystem</label>
<select id="exposures-ecosystem" data-testid="exposures-ecosystem">
<option value="">Every ecosystem</option>
<option value="plain">plain</option>
<option value="wren">wren</option>
<option value="heron">heron</option>
<option value="crane">crane</option>
</select>
</div>
</div>
<div id="exposures" data-testid="exposures" class="rows" aria-live="polite"></div>
<p id="exposures-empty" data-testid="exposures-empty" class="empty-result" role="status" hidden></p>
</section>
</section>
</main>
<script>
(() => {
  "use strict";
  const byId = (id) => document.getElementById(id);
  const tokenInput = byId("dashboard-token");
  const ecosystemInput = byId("exposures-ecosystem");
  const fleet = byId("fleet");
  const errorBox = byId("dashboard-error");
  const exposuresBox = byId("exposures");
  const emptyBox = byId("exposures-empty");
  const summaryFields = {
    day: "summary-day",
    open_exposures: "summary-open-exposures",
    overdue: "summary-overdue",
    exploited_open: "summary-exploited-open",
    risk: "summary-risk"
  };
  let sequence = 0;
  let controller = null;
  let hasOpened = false;

  // Quote integer tokens before JSON.parse so even arbitrarily large days stay exact.
  function parseJSON(text) {
    let converted = "";
    let inString = false;
    let escaped = false;
    for (let index = 0; index < text.length; index += 1) {
      const char = text[index];
      if (inString) {
        converted += char;
        if (escaped) escaped = false;
        else if (char === "\\") escaped = true;
        else if (char === '"') inString = false;
        continue;
      }
      if (char === '"') {
        inString = true;
        converted += char;
        continue;
      }
      if (char === "-" || (char >= "0" && char <= "9")) {
        let end = index + 1;
        while (end < text.length && /[0-9eE+.\\-]/.test(text[end])) end += 1;
        const token = text.slice(index, end);
        converted += /^-?(0|[1-9][0-9]*)$/.test(token) ? `"${token}"` : token;
        index = end - 1;
        continue;
      }
      converted += char;
    }
    return JSON.parse(converted);
  }

  async function getJSON(path, token, signal) {
    const headers = token ? {Authorization: `Bearer ${token}`} : {};
    const response = await fetch(path, {headers, signal, cache: "no-store"});
    const text = await response.text();
    let data = null;
    try {
      data = parseJSON(text);
    } catch (_error) {
      if (response.ok) throw new Error("The service returned an invalid response.");
    }
    if (!response.ok) {
      const message = data && data.error && data.error.message;
      throw new Error(message || `The fleet request failed (${response.status}).`);
    }
    return data;
  }

  function clearFleet() {
    fleet.hidden = true;
    exposuresBox.replaceChildren();
    emptyBox.hidden = true;
    emptyBox.textContent = "";
    Object.values(summaryFields).forEach((id) => { byId(id).textContent = ""; });
  }

  function showError(message) {
    hasOpened = false;
    clearFleet();
    errorBox.textContent = `Unable to read the fleet: ${message}`;
    errorBox.hidden = false;
  }

  function decimal(value) {
    return typeof value === "string" ? value : String(value);
  }

  function exposureRow(exposure) {
    const identity = `${exposure.deployment_id}/${exposure.advisory_id}`;
    const row = document.createElement("article");
    row.className = "exposure";
    row.setAttribute("data-testid", `exposure-${identity}`);
    const state = exposure.exploited ? "exploited" : (exposure.overdue ? "overdue" : "open");
    const fields = [
      ["package", `${exposure.ecosystem} ${exposure.package}`],
      ["version", exposure.version],
      ["due", decimal(exposure.fix_by)],
      ["state", state]
    ];
    fields.forEach(([name, value]) => {
      const cell = document.createElement("span");
      cell.setAttribute("data-testid", `exposure-${identity}-${name}`);
      cell.textContent = value;
      row.appendChild(cell);
    });
    return row;
  }

  function render(summary, exposureData, ecosystem) {
    Object.entries(summaryFields).forEach(([field, id]) => {
      byId(id).textContent = decimal(summary[field]);
    });
    const rows = exposureData.exposures.slice(0, 50).map(exposureRow);
    exposuresBox.replaceChildren(...rows);
    emptyBox.textContent = rows.length ? "" : (ecosystem
      ? "No open exposures match the selected ecosystem."
      : "No open exposures.");
    emptyBox.hidden = rows.length > 0;
    errorBox.hidden = true;
    errorBox.textContent = "";
    fleet.hidden = false;
    hasOpened = true;
  }

  async function loadFleet() {
    const serial = ++sequence;
    if (controller) controller.abort();
    controller = new AbortController();
    const signal = controller.signal;
    const token = tokenInput.value;
    const ecosystem = ecosystemInput.value;
    const parameters = new URLSearchParams({limit: "50"});
    if (ecosystem) parameters.set("ecosystem", ecosystem);
    errorBox.hidden = true;
    errorBox.textContent = "";
    clearFleet();
    try {
      const [summary, exposureData] = await Promise.all([
        getJSON("/summary", token, signal),
        getJSON(`/exposures?${parameters.toString()}`, token, signal)
      ]);
      if (serial !== sequence) return;
      render(summary, exposureData, ecosystem);
    } catch (error) {
      if (serial !== sequence || error.name === "AbortError") return;
      showError(error.message || "The request could not be completed.");
    }
  }

  byId("dashboard-open").addEventListener("click", loadFleet);
  byId("dashboard-refresh").addEventListener("click", loadFleet);
  ecosystemInput.addEventListener("change", () => { if (hasOpened) loadFleet(); });
})();
</script>
</body>
</html>
"""
