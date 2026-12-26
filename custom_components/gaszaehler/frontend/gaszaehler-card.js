/* Gaszähler card: statistics tiles, progress bars, monthly chart and reading input.
 * No dependencies. Entities are found by their translation key, so the card works
 * in every language without any configuration:
 *   type: custom:gaszaehler-card
 * Optional: title, entities: {key: entity_id} to override single entities.
 */
const COLORS = { amber: "#ffc233", green: "#2fd39a", red: "#ff4d6d", cyan: "#22c4e8" };

const STYLE = `
:host { display:block; }
ha-card { display:block; font-family:var(--primary-font-family, Roboto, system-ui, -apple-system, sans-serif); background:#1c1c1f; color:#f2f2f5; border-radius:26px; padding:18px; border:1px solid #2c2c31; }
.head { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:16px; }
.title { display:flex; align-items:center; gap:12px; font-size:22px; font-weight:700; }
.badge { width:40px; height:40px; border-radius:12px; background:#173a40; color:#22c4e8; display:grid; place-items:center; }
.seg { display:flex; background:#232326; border:1px solid #34343a; border-radius:999px; padding:3px; }
.seg button { border:0; background:none; color:#8c8c95; font-family:inherit; font-weight:600; font-size:14px; padding:7px 14px; border-radius:999px; cursor:pointer; }
.seg button.on { background:#173a40; color:#22c4e8; box-shadow:inset 0 0 0 1px #22c4e855; }
.grid { display:grid; grid-template-columns:1fr 1fr; gap:12px; }
.tile, .wide { border-radius:22px; padding:16px; border:1px solid color-mix(in srgb, var(--c) 30%, transparent); background:linear-gradient(160deg, color-mix(in srgb, var(--c) 14%, transparent), transparent 65%), #202023; min-width:0; }
.wide { margin-top:12px; background:#232326; border-color:#34343a; }
.lbl { display:flex; align-items:flex-start; gap:8px; font-size:12px; font-weight:700; letter-spacing:.14em; text-transform:uppercase; color:#a5a5ad; }
.dot { width:9px; height:9px; border-radius:50%; background:var(--c); margin-top:3px; flex:none; box-shadow:0 0 8px var(--c); }
.val { font-size:34px; font-weight:800; color:var(--c); margin:10px 0 8px; line-height:1.1; }
.val small { font-size:17px; font-weight:700; opacity:.75; margin-left:4px; }
.row { display:flex; justify-content:space-between; gap:8px; font-size:14px; color:#9a9aa3; padding:2px 0; }
.row span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; min-width:0; }
.row b { color:#fff; white-space:nowrap; }
.bigrow { display:flex; justify-content:space-between; align-items:baseline; margin:12px 0 6px; }
.sub { text-align:right; color:#9a9aa3; font-size:15px; margin-bottom:12px; }
.bar { height:14px; border-radius:99px; background:#2b2b30; overflow:hidden; position:relative; margin-top:6px; }
.bar i { display:block; height:100%; border-radius:99px; background:linear-gradient(90deg,color-mix(in srgb, var(--c) 60%, transparent),var(--c)); transition:width .6s; }
.bar.thin { height:8px; opacity:.8; }
.barlbl { display:flex; justify-content:space-between; font-size:12px; color:#8c8c95; margin-top:4px; }
.chart { display:flex; align-items:flex-end; gap:6px; height:120px; margin-top:12px; }
.chart > div { flex:1; display:flex; flex-direction:column; justify-content:flex-end; align-items:center; height:100%; min-width:0; }
.chart i { width:100%; border-radius:7px 7px 3px 3px; background:linear-gradient(180deg,#2ad0f0,#127a8c); min-height:3px; }
.chart i.part { opacity:.45; }
.pair { display:flex; align-items:flex-end; gap:2px; height:100%; width:100%; }
.pair i { flex:1; }
.chart i.rough { background-image:repeating-linear-gradient(135deg, rgba(0,0,0,.35) 0 3px, transparent 3px 6px), linear-gradient(180deg,#2ad0f0,#127a8c); }
.pair i.prev.rough { background-image:repeating-linear-gradient(135deg, rgba(0,0,0,.35) 0 3px, transparent 3px 6px), linear-gradient(180deg,#8a8a96,#4a4a54); }
.pair i.prev { background:linear-gradient(180deg,#8a8a96,#4a4a54); }
.chart span { font-size:10px; color:#8c8c95; margin-top:4px; }
.form { display:flex; flex-wrap:wrap; gap:8px; margin-top:12px; }
.form input { flex:1 1 120px; min-width:0; background:#17171a; color:#fff; border:1px solid #3a3a41; border-radius:12px; padding:11px 12px; font-family:inherit; font-size:15px; color-scheme:dark; }
.form button { background:#22c4e8; color:#06232a; border:0; border-radius:12px; padding:11px 18px; font-family:inherit; font-weight:700; font-size:14px; cursor:pointer; }
.msg { font-size:13px; margin-top:8px; min-height:16px; color:#2fd39a; } .msg.err { color:#ff4d6d; }
@media (max-width:420px){ .val{font-size:30px} .lbl{font-size:11px} }
`;

class GaszaehlerCard extends HTMLElement {
  setConfig(config) {
    this._config = { title: "Gas", ...config };
    this._range = "month";
    this._cmp = "raw";
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      this.shadowRoot.innerHTML = `<style>${STYLE}</style><ha-card>
        <div class="head"><div class="title"><div class="badge"><ha-icon icon="mdi:fire"></ha-icon></div><span id="t"></span></div>
        <div class="seg"><button data-r="month">Monat</button><button data-r="year">Jahr</button></div></div>
        <div id="tiles"></div><div id="contract"></div><div id="chart"></div>
        <div class="wide" style="--c:${COLORS.cyan}"><div class="lbl"><span class="dot"></span><span id="inlbl"></span></div>
        <div class="form"><input id="val" type="text" inputmode="decimal"><input id="day" type="date"><button id="save"></button></div>
        <div class="msg" id="msg"></div></div></ha-card>`;
      this.shadowRoot.querySelectorAll("button[data-r]").forEach((b) =>
        b.addEventListener("click", () => { this._range = b.dataset.r; this._render(); }));
      this.shadowRoot.getElementById("chart").addEventListener("click", (ev) => {
        const b = ev.target.closest("button[data-c]");
        if (b) { this._cmp = b.dataset.c; this._render(); }
      });
      this.shadowRoot.getElementById("save").addEventListener("click", () => this._save());
      this.shadowRoot.getElementById("day").value = new Date().toISOString().slice(0, 10);
    }
    this.shadowRoot.getElementById("t").textContent = this._config.title;
  }

  set hass(hass) {
    this._hass = hass;
    this._map = null;
    const sig = JSON.stringify(Object.values(this._entities()).map((e) => hass.states[e]?.state + (hass.states[e]?.last_updated || "")));
    if (sig !== this._sig) { this._sig = sig; this._render(); }
  }

  _de() { return (this._hass?.locale?.language || "de").startsWith("de"); }
  _t(de, en) { return this._de() ? de : en; }

  _entities() {
    if (this._map) return this._map;
    const map = {};
    for (const [id, e] of Object.entries(this._hass?.entities || {})) {
      if (e.platform === "gaszaehler" && e.translation_key && id.startsWith("sensor.")) map[e.translation_key] = id;
    }
    this._map = { ...map, ...(this._config?.entities || {}) };
    return this._map;
  }

  _s(key) {
    const id = this._entities()[key];
    const st = id && this._hass.states[id];
    if (!st || ["unknown", "unavailable"].includes(st.state)) return null;
    return st;
  }
  _n(key) { const s = this._s(key); return s ? Number(s.state) : null; }
  _f(v, d = 0, unit = "") {
    if (v === null || v === undefined || Number.isNaN(v)) return "–";
    return new Intl.NumberFormat(this._hass.locale?.language || "de", { maximumFractionDigits: d, minimumFractionDigits: d }).format(v) + unit;
  }
  _fd(iso) { return iso ? new Date(iso).toLocaleDateString(this._hass.locale?.language || "de", { day: "2-digit", month: "2-digit", year: "numeric" }) : ""; }
  _val(v, d, unit, color) { return `<div class="val" style="--c:${color}">${this._f(v, d)}<small>${unit}</small></div>`; }
  _row(l, v) { return `<div class="row"><span>${l}</span><b>${v}</b></div>`; }
  _tile(color, label, v, d, unit, rows) {
    return `<div class="tile" style="--c:${color}"><div class="lbl"><span class="dot"></span><span>${label}</span></div>${this._val(v, d, unit, color)}${rows.join("")}</div>`;
  }

  _render() {
    if (!this._hass || !this.shadowRoot) return;
    const root = this.shadowRoot, m = this._range === "month";
    root.querySelectorAll("button[data-r]").forEach((b) => b.classList.toggle("on", b.dataset.r === this._range));
    root.querySelector('[data-r="month"]').textContent = this._t("Monat", "Month");
    root.querySelector('[data-r="year"]').textContent = this._t("Jahr", "Year");
    root.getElementById("inlbl").textContent = this._t("Neuer Zählerstand", "New meter reading");
    root.getElementById("save").textContent = this._t("Speichern", "Save");
    const heat = !this._entities().consumption_month_m3; // kWh meter (district heating): no volume sensors
    root.getElementById("val").placeholder = heat
      ? this._t("Stand in kWh, z. B. 21954", "Reading in kWh, e.g. 21954")
      : this._t("Stand in m³, z. B. 2195,4", "Reading in m³, e.g. 2195.4");

    const kwh = m ? this._n("consumption_month_kwh") : this._n("consumption_year_kwh");
    const cost = m ? this._n("cost_month") : this._n("cost_year");
    const bal = this._n("balance_forecast");
    const eff = this._n("kwh_per_hdd_last_month") ?? this._n("heating_kwh_per_hdd");
    const tiles = [
      this._tile(COLORS.amber, this._t("Verbrauch", "Consumption"), kwh, 0, "kWh", [
        ...(heat ? [] : [this._row(this._t("Gas", "Gas"), this._f(m ? this._n("consumption_month_m3") : this._n("consumption_year_m3"), 1, " m³"))]),
        this._row(this._t("Ø 30 Tage", "Avg 30 days"), this._f(this._n("avg_daily_kwh_30d"), 1, " kWh"))]),
      this._tile(COLORS.red, this._t(heat ? "Kosten" : "Gaskosten", heat ? "Cost" : "Gas cost"), cost, 0, "€", [
        this._row(this._t("Vormonat", "Prev. month"), this._f(this._n("cost_last_month"), 2, " €")),
        this._row(this._t("Prognose", "Forecast"), this._f(this._n("year_forecast_cost"), 0, " €"))]),
      this._tile(bal !== null && bal < 0 ? COLORS.red : COLORS.green, bal !== null && bal < 0 ? this._t("Nachzahlung", "Back payment") : this._t("Guthaben", "Credit"),
        bal === null ? null : Math.abs(bal), 0, "€", [
        this._row(this._t("Stand heute", "Today"), this._f(this._n("balance_now"), 0, " €")),
        this._row(this._t("Prognose kWh", "Forecast kWh"), this._f(this._n("year_forecast_kwh"), 0, " kWh"))]),
      this._tile(COLORS.cyan, this._t("Heizeffizienz", "Heating efficiency"), eff, 2, "kWh/Kd", [
        this._row(this._t("Grundlast", "Base load"), this._f(this._n("base_load_kwh_day"), 1, " kWh/d")),
        this._row(this._t("Heizgradtage", "Degree days"), this._f(m ? this._n("hdd_month") : null, 0, m ? " Kd" : ""))]),
    ];
    root.getElementById("tiles").innerHTML = `<div class="grid">${tiles.join("")}</div>`;

    const used = this._n("contract_used_percent_year"), fc = this._n("forecast_percent_of_contract");
    const rest = this._n("contract_remaining_year_kwh"), total = this._n("contract_used_percent_total");
    const annual = this._s("contract_remaining_year_kwh")?.attributes?.annual_contract_kwh;
    const col = (used ?? 0) > 100 ? COLORS.red : COLORS.amber;
    const term = this._s("contract_remaining_total_kwh")?.attributes;
    let html = "";
    if (used !== null) {
      html += `<div class="wide" style="--c:${col}"><div class="lbl"><span class="dot"></span><span>${this._t("Vertragsmenge dieses Jahr", "Contract quantity this year")}</span></div>
        <div class="bigrow"><div class="val" style="--c:${col};margin:0">${this._f(used, 0)}<small>%</small></div>
        <div class="val" style="--c:${col};margin:0">${this._f(rest, 0)}<small>kWh ${this._t("offen", "left")}</small></div></div>
        ${annual ? `<div class="sub">${this._t("von", "of")} ${this._f(annual, 0)} kWh ${this._t("Vertragsmenge", "contract quantity")}</div>` : ""}
        <div class="bar" style="--c:${col}"><i style="width:${Math.min(used, 100)}%"></i></div>
        ${fc !== null ? `<div class="barlbl"><span>${this._t("Prognose bis Jahresende", "Forecast to year end")}</span><span>${this._f(fc, 0)} %</span></div>
        <div class="bar thin" style="--c:${COLORS.cyan}"><i style="width:${Math.min(fc, 100)}%"></i></div>` : ""}</div>`;
    }
    if (total !== null) {
      html += `<div class="wide" style="--c:${COLORS.green}"><div class="lbl"><span class="dot"></span><span>${this._t("Gesamte Vertragslaufzeit", "Whole contract term")}</span></div>
        <div class="bigrow"><div class="val" style="--c:${COLORS.green};margin:0">${this._f(total, 0)}<small>%</small></div>
        <div class="val" style="--c:${COLORS.green};margin:0">${this._f(this._n("contract_remaining_total_kwh"), 0)}<small>kWh ${this._t("offen", "left")}</small></div></div>
        ${term ? `<div class="sub" style="margin:8px 0 0">${this._t("von", "of")} ${this._f(term.contract_kwh_total, 0)} kWh · ${this._fd(term.contract_start)} – ${this._fd(term.contract_end)}</div>` : ""}
        <div class="bar" style="--c:${COLORS.green}"><i style="width:${Math.min(total, 100)}%"></i></div></div>`;
    }
    const f60 = this._n("forecast_next_60d_kwh");
    if (f60 !== null) {
      const c60 = this._n("forecast_next_60d_cost"), until = this._s("forecast_next_60d_kwh")?.attributes?.until;
      html += `<div class="wide" style="--c:${COLORS.cyan}"><div class="lbl"><span class="dot"></span><span>${this._t("Prognose nächste 60 Tage", "Forecast next 60 days")}</span></div>
        <div class="bigrow"><div class="val" style="--c:${COLORS.cyan};margin:0">${this._f(f60, 0)}<small>kWh</small></div>
        <div class="val" style="--c:${COLORS.cyan};margin:0">${this._f(c60, 0)}<small>€</small></div></div>
        ${until ? `<div class="sub" style="margin:0">${this._t("bis", "until")} ${this._fd(until)}</div>` : ""}</div>`;
    }
    root.getElementById("contract").innerHTML = html;

    const all = this._s("monthly_overview")?.attributes?.months || [];
    const adj = this._cmp === "adj", MIN_HDD = 100;
    const value = (x) => (!x ? null : adj ? (x.hdd >= MIN_HDD ? x.kwh / x.hdd : null) : x.kwh);
    const prevOf = (x) => all.find((y) => y.month === `${Number(x.month.slice(0, 4)) - 1}${x.month.slice(4)}`);
    const months = all.slice(-12);
    const max = Math.max(0.001, ...months.flatMap((x) => [value(x), value(prevOf(x))]).filter((v) => v !== null));
    const roughOf = (x) => (x && x.rough ? " rough" : "");
    const bar = (v, cls, tip) => `<i class="${cls}" title="${tip}" style="height:${v === null ? 0 : Math.max(3, (100 * v) / max)}%"></i>`;
    const unit = adj ? "kWh/Kd" : "kWh";
    const ytd = months.filter((x) => x.complete && !x.rough && prevOf(x) && prevOf(x).complete && !prevOf(x).rough && value(x) !== null && value(prevOf(x)) !== null);
    let summary = "";
    if (ytd.length) {
      const now = ytd.reduce((t, x) => t + x.kwh, 0), before = ytd.reduce((t, x) => t + prevOf(x).kwh, 0);
      const pct = before ? (100 * (now - before)) / before : 0;
      const hdd = adj ? ytd.reduce((t, x) => t + x.hdd, 0) / ytd.reduce((t, x) => t + prevOf(x).hdd, 0) : null;
      const effNow = adj ? now / ytd.reduce((t, x) => t + x.hdd, 0) : null;
      const effBefore = adj ? before / ytd.reduce((t, x) => t + prevOf(x).hdd, 0) : null;
      const delta = adj ? (100 * (effNow - effBefore)) / effBefore : pct;
      summary = `<div class="row"><span>${adj ? this._t("kWh/Kd, Veränderung", "kWh/Kd, change") : this._t("Verbrauch, Veränderung", "Consumption, change")} (${ytd.length} ${this._t("volle Monate", "full months")})</span><b style="color:${delta <= 0 ? COLORS.green : COLORS.red}">${delta > 0 ? "+" : ""}${this._f(delta, 1, " %")}</b></div>`;
      if (adj) summary += `<div class="row"><span>${this._t("Heizgradtage gegenüber Vorjahr", "Degree days vs last year")}</span><b>${hdd > 1 ? "+" : ""}${this._f(100 * (hdd - 1), 0, " %")}</b></div>`;
    }
    if (!ytd.length && months.length) summary = `<div class="row"><span>${this._t("Noch keine belastbaren Monate im Vergleich", "No reliable months to compare yet")}</span><b>–</b></div>`;
    const wa = this._n("weather_adjusted_diff_kwh");
    if (adj && wa !== null) summary += `<div class="row"><span>${this._t("Dieses Jahr vs. Vorjahresmodell", "This year vs last year's model")}</span><b style="color:${wa <= 0 ? COLORS.green : COLORS.red}">${wa > 0 ? "+" : ""}${this._f(wa, 0, " kWh")}</b></div>`;
    root.getElementById("chart").innerHTML = months.length
      ? `<div class="wide" style="--c:${COLORS.cyan}"><div class="head" style="margin:0 0 4px"><div class="lbl"><span class="dot"></span><span>${this._t("Vergleich mit dem Vorjahr", "Compared with last year")} (${unit})</span></div>
        <div class="seg"><button data-c="raw" class="${adj ? "" : "on"}">${this._t("Roh", "Raw")}</button><button data-c="adj" class="${adj ? "on" : ""}">${this._t("Wetterber.", "Weather adj.")}</button></div></div>
        <div class="chart">${months.map((x) => `<div><div class="pair">${bar(value(prevOf(x)), "prev" + roughOf(prevOf(x)), `${prevOf(x)?.month ?? ""}: ${this._f(value(prevOf(x)), adj ? 2 : 0, " " + unit)}`)}${bar(value(x), (x.complete ? "" : "part") + roughOf(x), `${x.month}: ${this._f(value(x), adj ? 2 : 0, " " + unit)}`)}</div><span>${x.month.slice(5)}</span></div>`).join("")}</div>
        <div class="barlbl"><span><b style="color:#7b7b86">■</b> ${this._t("Vorjahr", "Last year")} &nbsp; <b style="color:#22c4e8">■</b> ${this._t("aktuell", "current")} &nbsp; ▨ ${this._t("grob geschätzt", "rough estimate")}</span>${adj ? `<span>${this._t("Monate unter 100 Kd ausgeblendet", "months under 100 Kd hidden")}</span>` : ""}</div>
        <div style="margin-top:8px">${summary}</div></div>`
      : "";
  }

  async _save() {
    const root = this.shadowRoot, msg = root.getElementById("msg");
    const raw = root.getElementById("val").value.trim();
    const value = parseFloat(raw.includes(",") ? raw.replace(/\./g, "").replace(",", ".") : raw);
    msg.className = "msg";
    if (!Number.isFinite(value)) { msg.className = "msg err"; msg.textContent = this._t("Bitte eine Zahl eingeben.", "Please enter a number."); return; }
    try {
      await this._hass.callService("gaszaehler", "add_reading", { value, date: root.getElementById("day").value });
      msg.textContent = this._t("Gespeichert.", "Saved.");
      root.getElementById("val").value = "";
    } catch (err) { msg.className = "msg err"; msg.textContent = err.message || String(err); }
  }

  getCardSize() { return 12; }
  static getStubConfig() { return { title: "Gas" }; }
}
customElements.define("gaszaehler-card", GaszaehlerCard);
window.customCards = window.customCards || [];
window.customCards.push({ type: "gaszaehler-card", name: "Gaszähler", description: "Verbrauch, Kosten, Vertragsmenge und Eingabe" });
