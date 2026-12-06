/* Macro tab: rate expectations, CPI nowcast, oil and risk signals, how sectors move
   together and with those signals, which signals lead sector moves, and graph-ready
   downloads. Data: macro.json and graph/*.csv, built by macro.py. */
(() => {
const M = { data: null, loading: null, fedGroup: "First cut of a cycle", fedFund: "XLF", cwin: "Last year", ckind: "beta",
  swin: "Last 2 years", tv: "Held up", tlimit: 40, evk: "FOMC" };
const $m = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const sgn = (x, d = 1) => x == null ? "–" : (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toFixed(d);
const col = x => `var(${x < 0 ? "--sell" : x > 0 ? "--buy" : "--muted"})`;
const HN = { 1: "next day", 5: "5 days", 20: "20 days", 60: "60 days" };

document.head.insertAdjacentHTML("beforeend", `<style>
#v-macro section { margin-top: 22px; }
#v-macro .seg { flex-wrap: wrap; }
#v-macro .mrow { display: flex; flex-wrap: wrap; gap: 8px 14px; align-items: center; margin-bottom: 10px; }
#v-macro td.l { white-space: normal; min-width: 180px; }
#v-macro .zb { display: inline-block; vertical-align: middle; }
#v-macro .zb .ax { stroke: var(--line); } #v-macro .zb .m { stroke: var(--muted); stroke-width: 1; stroke-dasharray: 2 2; }
#v-macro .zb .d { stroke: var(--surface); stroke-width: 2; }
#v-macro .sp { vertical-align: middle; } #v-macro .sp path { fill: none; stroke: var(--accent); stroke-width: 1.5; }
#v-macro .chart { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 12px 12px 6px; position: relative; }
#v-macro .chart svg { display: block; width: 100%; height: auto; overflow: visible; }
#v-macro .chart .grid { stroke: var(--line); } #v-macro .chart .zero { stroke: var(--muted); stroke-width: 1; }
#v-macro .chart text { fill: var(--muted); font-size: 11px; font-family: var(--f-body); }
#v-macro .chart .ln { fill: none; stroke-width: 2; stroke-linejoin: round; }
#v-macro .chart .dec { stroke: var(--warn); stroke-dasharray: 4 3; }
#v-macro .chart .hv { stroke: var(--muted); stroke-width: 1; }
#v-macro .tip { position: absolute; pointer-events: none; background: var(--surface); border: 1px solid var(--line); border-radius: 6px; padding: 6px 8px; font-size: 12px; box-shadow: 0 2px 8px rgba(0,0,0,.12); white-space: nowrap; }
#v-macro .two { display: grid; grid-template-columns: minmax(0,1fr) minmax(0,1fr); gap: 12px; }
@media (max-width: 760px) { #v-macro .two { grid-template-columns: minmax(0,1fr); } }
#v-macro .hm td { text-align: center; font: 500 12px/1 var(--f-mono); padding: 7px 4px; min-width: 38px; }
#v-macro .hm th { font-size: 12px; }
#v-macro .lg { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); margin-right: 12px; }
#v-macro .lg i { display: inline-block; width: 14px; height: 3px; border-radius: 2px; }
#v-macro .lg i.dot { width: 9px; height: 9px; border-radius: 50%; }
#v-macro .stat { display: grid; grid-template-columns: repeat(4, minmax(0,1fr)); border: 1px solid var(--line); border-radius: 10px; background: var(--surface); }
#v-macro .stat > div { padding: 12px 14px; display: grid; gap: 4px; border-left: 1px solid var(--line); }
#v-macro .stat > div:first-child { border-left: 0; }
#v-macro .stat .v { font: 600 21px/1.1 var(--f-mono); font-variant-numeric: tabular-nums; }
#v-macro .stat .n { font-size: 13px; color: var(--muted); }
@media (max-width: 760px) { #v-macro .stat { grid-template-columns: repeat(2, minmax(0,1fr)); } #v-macro .stat > div:nth-child(3) { border-left: 0; } #v-macro .stat > div:nth-child(n+3) { border-top: 1px solid var(--line); } }
#v-macro .dl a { margin-right: 14px; }
</style>`);

function load() {
  if (M.data) return Promise.resolve(M.data);
  return M.loading ||= fetch("macro.json", { cache: "no-cache" }).then(r => { if (!r.ok) throw 0; return r.json(); })
    .then(d => { M.data = d; if (!d.fed?.groups?.[M.fedGroup]) M.fedGroup = Object.keys(d.fed?.groups || {})[0]; return d; })
    .catch(() => { M.loading = null; return null; });
}
const fname = k => M.data.features[k]?.label || k;
const fund = t => `<b>${esc(t)}</b> <span class="sub">${esc(M.data.funds[t] || "")}</span>`;
const seg = (id, items, cur, attr) => `<div class="seg" id="${id}" role="group">${items.map(([v, l]) => `<button type="button" data-${attr}="${esc(v)}" aria-pressed="${v === cur}">${esc(l)}</button>`).join("")}</div>`;

/* z-score bar: where today sits vs its own past 3 years (−3 … +3) */
function zbar(z) {
  if (z == null) return `<span class="sub">–</span>`;
  const W = 96, x = v => 4 + (Math.max(-3, Math.min(3, v)) + 3) / 6 * (W - 8);
  const c = Math.abs(z) >= 2 ? "var(--warn)" : "var(--accent)";
  return `<svg class="zb" width="${W}" height="14" role="img" aria-label="z-score ${z}"><title>${sgn(z, 1)} standard deviations from its 3-year average</title>`
    + `<line class="ax" x1="4" x2="${W - 4}" y1="7" y2="7"/><line class="m" x1="${x(0)}" x2="${x(0)}" y1="1" y2="13"/>`
    + `<circle class="d" cx="${x(z)}" cy="7" r="5" fill="${c}"/></svg>`;
}
function spark(vs) {
  const xs = vs.filter(v => v != null); if (xs.length < 3) return "";
  const lo = Math.min(...xs), hi = Math.max(...xs), W = 90, H = 22;
  const pts = vs.map((v, i) => v == null ? null : [i / (vs.length - 1) * W, H - 2 - (hi > lo ? (v - lo) / (hi - lo) : .5) * (H - 4)]);
  let d = "", pen = false;
  for (const p of pts) { if (!p) { pen = false; continue; } d += (pen ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1); pen = true; }
  return `<svg class="sp" width="${W}" height="${H}" aria-hidden="true"><path d="${d}"/></svg>`;
}
function fmtv(c) {
  const v = c.v, u = c.unit;
  if (u === "%" && ["y2"].includes(c.k)) return v.toFixed(2) + "%";
  if (u === "%" || u === "pp") return sgn(v, 2) + (u === "pp" ? " pp" : "%");
  if (u === "bp") return sgn(v, 0) + " bp";
  return v.toFixed(1);
}

/* line chart, one y axis; series = [{name, color, ys, dash}] over shared x values */
function lineChart(id, xs, series, { yfmt = v => v, xfmt = v => v, mark = null, h = 220 } = {}) {
  const W = 640, H = h, L = 44, R = 10, T = 10, B = 24;
  const all = series.flatMap(s => s.ys.filter(v => v != null)); if (!all.length) return `<p class="sub">No data yet.</p>`;
  let lo = Math.min(0, ...all), hi = Math.max(0, ...all); if (hi === lo) hi = lo + 1;
  const pad = (hi - lo) * .08; lo -= pad; hi += pad;
  const X = i => L + i / (xs.length - 1) * (W - L - R), Y = v => T + (hi - v) / (hi - lo) * (H - T - B);
  const ticks = []; const step = niceStep((hi - lo) / 4); for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) ticks.push(v);
  let s = `<svg viewBox="0 0 ${W} ${H}" id="${id}" role="img" aria-label="${esc(series.map(x => x.name).join(", "))}">`;
  s += ticks.map(v => `<line class="grid" x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${yfmt(+v.toFixed(6))}</text>`).join("");
  s += `<line class="zero" x1="${L}" x2="${W - R}" y1="${Y(0)}" y2="${Y(0)}"/>`;
  const xt = [0, Math.floor((xs.length - 1) / 4), Math.floor((xs.length - 1) / 2), Math.floor(3 * (xs.length - 1) / 4), xs.length - 1];
  s += xt.map(i => `<text x="${X(i)}" y="${H - 6}" text-anchor="middle">${esc(xfmt(xs[i]))}</text>`).join("");
  if (mark != null) s += `<line class="dec" x1="${X(mark)}" x2="${X(mark)}" y1="${T}" y2="${H - B}"/>`;
  for (const se of series) {
    let d = "", pen = false;
    se.ys.forEach((v, i) => { if (v == null) { pen = false; return; } d += (pen ? "L" : "M") + X(i).toFixed(1) + " " + Y(v).toFixed(1); pen = true; });
    s += se.dots ? se.ys.map((v, i) => v == null ? "" : `<circle cx="${X(i)}" cy="${Y(v)}" r="4" fill="${se.color}" stroke="var(--surface)" stroke-width="2"/>`).join("")
      : `<path class="ln" d="${d}" stroke="${se.color}"${se.dash ? ` stroke-dasharray="${se.dash}"` : ""}/>`;
  }
  s += `<line class="hv" id="${id}-hv" y1="${T}" y2="${H - B}" visibility="hidden"/><rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent" data-chart="${id}"/></svg>`;
  CH[id] = { xs, series, X, W, L, R, xfmt, yfmt };
  return s;
}
const CH = {};
function niceStep(x) { const p = 10 ** Math.floor(Math.log10(x || 1)), f = x / p; return (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * p; }
document.addEventListener("pointermove", e => {
  const r = e.target.closest?.("rect[data-chart]"); const tip = $m("#m-tip");
  if (!r) { if (tip && !tip.hidden) { tip.hidden = true; document.querySelectorAll("#v-macro .hv").forEach(l => l.setAttribute("visibility", "hidden")); } return; }
  const c = CH[r.dataset.chart], svg = r.ownerSVGElement, box = svg.getBoundingClientRect();
  const sx = (e.clientX - box.left) / box.width * c.W;
  const i = Math.max(0, Math.min(c.xs.length - 1, Math.round((sx - c.L) / (c.W - c.L - c.R) * (c.xs.length - 1))));
  const hv = svg.querySelector(".hv"); hv.setAttribute("x1", c.X(i)); hv.setAttribute("x2", c.X(i)); hv.setAttribute("visibility", "visible");
  const host = svg.closest(".chart"), hb = host.getBoundingClientRect();
  tip.innerHTML = `<b>${esc(c.xfmt(c.xs[i]))}</b>` + c.series.map(s => s.ys[i] == null ? "" : `<div><span class="lg"><i class="${s.dots ? "dot" : ""}" style="background:${s.color}"></i>${esc(s.name)}</span> <span class="num">${esc(c.yfmt(s.ys[i]))}</span></div>`).join("");
  host.appendChild(tip); tip.hidden = false;
  const x = e.clientX - hb.left + 14; tip.style.left = Math.min(x, hb.width - tip.offsetWidth - 4) + "px"; tip.style.top = (e.clientY - hb.top + 10) + "px";
});

/* diverging cell: red for negative, blue for positive, gray near zero */
function cell(v, scale = 1, title = "") {
  if (v == null) return `<td class="sub">–</td>`;
  const a = Math.min(1, Math.abs(v) / scale), pct = Math.round(a * 70);
  const bg = `color-mix(in oklab, var(${v < 0 ? "--sell" : "--accent"}) ${pct}%, var(--surface))`;
  return `<td style="background:${bg};color:${pct > 45 ? "var(--surface)" : "var(--ink)"}"${title ? ` title="${esc(title)}"` : ""}>${sgn(v, 2)}</td>`;
}

function render() {
  const el = $m("#v-macro"); const d = M.data;
  if (!d) { el.innerHTML = `<section><div class="sec-head"><h1>Macro signals</h1></div><p class="sub">${M.loading ? "Loading…" : "Macro data isn't available yet. It appears after the next daily run."}</p></section>`; return; }
  const S = d.lead.summary;
  el.innerHTML = `
  <section><div class="sec-head"><h1>Macro signals and sectors</h1><span class="sub">${esc(d.from)} to ${esc(d.to)} · updated ${esc(d.generated || "")}</span></div>
    <p class="caveat">Sectors react to what traders <b>expect</b> rates to be and to <b>surprises</b> in inflation reports, so this tab tracks the 2-year Treasury and its gap to the Fed's rate, a CPI nowcast built mostly from gasoline and oil, and oil, volatility, credit and dollar moves. Every sector move is <b>beta-adjusted</b>: the fund's return minus its usual share of SPY's move. ${d.exact_dates ? "CPI, PPI and jobs numbers count from the day they were first published, at their first-published value." : "<b>CPI, PPI and jobs release dates are estimated</b> until a FRED API key is set, so results tied to report days are rough."} History, not a forecast, and not investment advice.</p></section>
  <section><div class="sec-head"><h2>Early warnings now</h2><span class="sub">Tested signals that are at an extreme today</span></div><div id="m-watch"></div></section>
  <section><div class="sec-head"><h2>Today's signals</h2><span class="sub">The dot shows where each sits against its own past 3 years; orange = unusual (beyond 2 standard deviations)</span></div>
    <div class="tbl"><table><thead><tr><th>Signal</th><th>Group</th><th class="r">Now</th><th>vs past 3 years</th><th>Last year</th><th>As of</th></tr></thead><tbody id="m-now"></tbody></table></div></section>
  <section><div class="sec-head"><h2>Before or after the Fed?</h2><span class="sub">Average path from 60 trading days before a change in the Fed's target rate to 40 after</span></div>
    <div class="mrow" id="m-fedctl"></div><p id="m-fedline"></p><div class="two"><div class="chart" id="m-fed2"></div><div class="chart" id="m-fedf"></div></div></section>
  <section><div class="sec-head"><h2>CPI nowcast</h2><span class="sub" id="m-ncline"></span></div><div id="m-nc"></div></section>
  <section><div class="sec-head"><h2>Reaction on report days</h2><span class="sub">The 2-year yield's move that day is the market's own surprise measure</span></div><div class="mrow" id="m-evctl"></div><div id="m-ev"></div></section>
  <section><div class="sec-head"><h2>How sectors move together</h2><span class="sub">Correlation of daily moves</span></div><div class="mrow" id="m-cctl"></div><div id="m-corr"></div></section>
  <section><div class="sec-head"><h2>What moves each sector</h2><span class="sub">Correlation of each fund's beta-adjusted weekly move with each driver's weekly change</span></div><div class="mrow" id="m-sctl"></div><div id="m-sens"></div></section>
  <section><div class="sec-head"><h2>Which signals lead sector moves?</h2><span class="sub">${S.tests} tests · ${S.pass_q10} pass after correcting for multiple tests · ${S.held} held up in the last third of history</span></div>
    <p class="note">Each test asks whether a signal today (as a z-score) predicts a fund's beta-adjusted move over the next 1, 5, 20 or 60 trading days, after removing the fund's own prior 60-day move. Score = rank correlation. p = share of ${S.shifts} time-shifted copies of the signal that did as well; q corrects p for running ${S.tests} tests. <b>Held up</b> = q under 0.10 and the same direction in the first two thirds and the last third of history. <b>Faded</b> = passed overall but not in the last third. Tail = how often a big move (beyond the fund's own 5th or 95th percentile, 5% each way by chance) followed an extreme reading. ${S.tail_pass} of ${S.tail_tests} tail tests pass q under 0.10.</p>
    <div class="mrow" id="m-tctl"></div><div class="tbl"><table><thead><tr><th>Signal</th><th>Fund</th><th>Horizon</th><th class="r">Score</th><th class="r">q</th><th class="r">Early · late</th><th>After a high reading</th><th>After a low reading</th><th>Verdict</th></tr></thead><tbody id="m-tests"></tbody></table><div class="more" id="m-tmore"></div></div></section>
  <section><div class="sec-head"><h2>Data for graph modeling</h2><span class="sub">Point-in-time features and timestamped edges, rebuilt every run</span></div>
    <p class="dl" id="m-dl"></p>
    <p class="note">nodes.csv: indicators, signals, sector and industry funds, sector groups. edges.csv: <i>moves_with_beta_adj</i> (fund–fund correlation of beta-adjusted daily moves) and <i>drives_5d</i> (indicator–fund weekly correlation, with slope and t-stat), each as a quarterly snapshot over the prior 2 years, stamped with the window's end date <i>t</i>; <i>leads_Nd</i> edges for signals that held up; <i>member_of</i> for sector groups. indicator_daily.csv: every signal by trading day, each counting only from the day it was public, plus z-scores. sector_daily.csv: daily return, beta-adjusted return and prior-year beta per fund. events.csv: FOMC decisions and CPI releases with the surprise vs the nowcast.</p></section>
  <p class="note">Sources: FRED (St. Louis Fed: Treasury yields, fed funds, breakevens, real yields, oil, gasoline, VIX, credit spreads, dollar, CPI, PPI, payrolls, jobless claims), Zillow observed rent index, Federal Reserve FOMC calendar, daily fund closes from Yahoo Finance or Stooq. Correlation is not cause; relationships shift over time (for example, utilities have traded partly like a tech play on AI power demand).</p>
  <div class="tip" id="m-tip" hidden></div>`;
  renderWatch(); renderNow(); renderFed(); renderNc(); renderEv(); renderCorr(); renderSens(); renderTests(); renderDl();
}

function renderWatch() {
  const w = M.data.watch || [];
  $m("#m-watch").innerHTML = !w.length
    ? `<p class="sub">No tested macro signal is at an extreme reading today${M.data.lead.summary.held ? "" : ", and none held up in testing yet"}. Unusual readings still show in orange below.</p>`
    : `<div class="tbl"><table><thead><tr><th>Level</th><th>Signal</th><th>Fund</th><th>Horizon</th><th class="r">Reading</th><th>History after readings like this</th></tr></thead><tbody>${w.map(r => {
        const t = r.tail; const tl = t ? `big drop ${Math.round(t.down * 100)}%, big rise ${Math.round(t.up * 100)}% of ${t.days} days (${t.episodes} episodes), vs 5% each by chance` : "";
        return `<tr><td><span class="chip lvl-${r.level}">${r.level}</span></td><td class="l">${esc(fname(r.sig))}</td><td>${fund(r.fund)}</td><td>${HN[r.h]}</td><td class="r num">z ${sgn(r.z, 1)}</td><td class="l">Leans <b>${r.dir}</b>${tl ? "; " + tl : ""}</td></tr>`; }).join("")}</tbody></table></div>`;
}

function renderNow() {
  const fams = ["Rates", "Inflation", "Oil", "Risk", "Jobs", "Rotation"];
  const cs = [...M.data.current].sort((a, b) => fams.indexOf(a.fam) - fams.indexOf(b.fam));
  $m("#m-now").innerHTML = cs.map(c => `<tr><td class="l">${esc(c.label)}${c.z != null && Math.abs(c.z) >= 2 ? ` <span class="chip warn">Unusual</span>` : ""}</td><td>${esc(c.fam)}</td><td class="r num">${fmtv(c)}</td><td>${zbar(c.z)}</td><td>${spark(c.spark)}</td><td class="sub">${esc(c.asof)}</td></tr>`).join("");
}

function renderFed() {
  const f = M.data.fed; if (!f || !Object.keys(f.groups).length) { $m("#m-fedline").textContent = "Not enough rate changes in the data yet."; return; }
  const g = f.groups[M.fedGroup]; const funds = Object.keys(M.data.funds).filter(t => g.paths[t]);
  if (!g.paths[M.fedFund]) M.fedFund = funds[0];
  $m("#m-fedctl").innerHTML = seg("m-fg", Object.keys(f.groups).map(k => [k, `${k} (${f.groups[k].n})`]), M.fedGroup, "mfg")
    + `<select id="m-ff" aria-label="Fund">${funds.map(t => `<option value="${t}"${t === M.fedFund ? " selected" : ""}>${t} ${esc(M.data.funds[t])}</option>`).join("")}</select>`;
  const b = f.rel.indexOf(0), y2 = g.paths["2y"]?.avg || [];
  const sh = g.share_before;
  $m("#m-fedline").innerHTML = sh == null ? "" : `On average <b>${sh >= 1 ? "all" : Math.round(sh * 100) + "%"}</b> of the 2-year yield's move from 60 days before to 40 days after happened <b>before</b> the decision (dashed line). ${sh >= .6 ? "Markets mostly priced it in ahead of time." : sh >= .4 ? "About half was priced in ahead of time." : "Much of the move came after."} Last few: ${g.dates.slice(-4).map(esc).join(", ")}.`;
  const xf = v => (v > 0 ? "+" : "") + v + "d";
  $m("#m-fed2").innerHTML = `<div class="sub" style="margin-bottom:4px">2-year yield, change since day −60 (bp)</div>` + lineChart("m-c2y", f.rel, [{ name: "2-year yield", color: "var(--accent)", ys: y2 }], { mark: b, xfmt: xf, yfmt: v => sgn(v, 0) + " bp" });
  const p = g.paths[M.fedFund];
  $m("#m-fedf").innerHTML = `<div class="sub" style="margin-bottom:4px">${esc(M.fedFund)} beta-adjusted, cumulative since day −60 (%) · ${p?.n || 0} events</div>` + lineChart("m-cff", f.rel, [{ name: M.fedFund + " vs market", color: "var(--k-mem)", ys: p?.avg || [] }], { mark: b, xfmt: xf, yfmt: v => sgn(v, 1) + "%" });
}

function renderNc() {
  const nc = M.data.nowcast; if (!nc || !nc.headline) { $m("#m-nc").innerHTML = `<p class="sub">Not enough CPI history yet.</p>`; return; }
  const H = nc.headline, C = nc.core;
  const lastA = H.hist.filter(r => r.actual != null).slice(-1)[0]?.m || "";
  const pend = H.hist.filter(r => r.actual == null && r.m > lastA);
  const pc = r => r == null ? "–" : sgn(r, 2) + "%";
  const lastR = H.hist.filter(r => r.actual != null).slice(-1)[0];
  $m("#m-ncline").textContent = `Month-over-month %, seasonally adjusted. Error out of sample: ${H.rmse} pts vs ${H.rmse_naive} for "same as last month" (${H.n} months)`;
  const NAMES = { gasoline: "Gasoline", oil: "Oil", core_3m: "Core, last 3 months", shelter_1m: "Shelter, last month", food_1m: "Food, last month", ppi_1m: "PPI, last month", used_cars_1m: "Used cars, last month", rents_9m_ago: "Market rents, 9 months ago", base: "Baseline" };
  const contrib = H.latest.contrib || {};
  const cRows = Object.entries(contrib).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]));
  const hist = H.hist.filter(r => r.m >= (H.hist[H.hist.length - 1].m.slice(0, 4) - 3) + H.hist[H.hist.length - 1].m.slice(4));
  const coreBy = Object.fromEntries((C?.hist || []).map(r => [r.m, r]));
  $m("#m-nc").innerHTML = `<div class="stat">
      ${pend.map(r => `<div><span class="n">Nowcast for ${esc(r.m)}</span><span class="v">${pc(r.nowcast)}</span><span class="n">core ${pc(coreBy[r.m]?.nowcast)}</span></div>`).join("")}
      ${lastR ? `<div><span class="n">Last report (${esc(lastR.m)})</span><span class="v">${pc(lastR.actual)}</span><span class="n">nowcast was ${pc(lastR.nowcast)}, surprise ${sgn(lastR.surprise, 2)}</span></div>` : ""}
      <div><span class="n">Typical miss, last 5 years</span><span class="v">±${H.rmse_5y ?? "–"}</span><span class="n">percentage points</span></div></div>
    <div class="two" style="margin-top:12px"><div class="chart"><div class="mrow" style="margin:0 0 4px"><span class="lg"><i class="dot" style="background:var(--k-fund)"></i>Actual</span><span class="lg"><i style="background:var(--accent)"></i>Nowcast</span></div>
      ${lineChart("m-cnc", hist.map(r => r.m), [{ name: "Nowcast", color: "var(--accent)", ys: hist.map(r => r.nowcast) }, { name: "Actual", color: "var(--k-fund)", ys: hist.map(r => r.actual), dots: true }], { yfmt: v => sgn(v, 2) + "%" })}</div>
      <div class="tbl"><table><thead><tr><th>What drives the ${esc(H.latest.m)} nowcast</th><th class="r">Pts</th></tr></thead><tbody>
      ${cRows.map(([k, v]) => `<tr><td>${esc(NAMES[k] || k)}</td><td class="r num" style="color:${col(v)}">${sgn(v, 3)}</td></tr>`).join("")}</tbody></table>
      ${nc.shelter_lead?.length ? `<p class="note" style="padding:8px 12px">Market rents (Zillow) lead CPI shelter: correlation with shelter inflation ${nc.shelter_lead.map(s => `${s.lag} mo later ${sgn(s.corr, 2)}`).join(", ")}.</p>` : ""}</div></div>
    ${nc.goods_leads?.length ? `<h3 style="margin:18px 0 8px">Do factory, production and import figures lead goods prices?</h3>
    <div class="tbl"><table><thead><tr><th>Figure</th><th class="r">Correlation with core goods CPI 1 · 2 · 3 · 6 months later</th><th class="r">Nowcast error without · with it</th><th class="r">Better by</th><th>Verdict</th></tr></thead><tbody>
    ${nc.goods_leads.map(g => `<tr><td class="l">${esc(g.label)} <span class="sub">since ${esc(g.from)}</span></td><td class="r num">${[1, 2, 3, 6].map(l => g.corr[l] == null ? "–" : sgn(g.corr[l], 2)).join(" · ")}</td><td class="r num">${g.rmse_base} · ${g.rmse_with}</td><td class="r num" style="color:${col(g.gain)}">${sgn(g.gain * 100, 1)}%</td><td><span class="chip ${g.gain > 0 && g.t >= 2 ? "dS" : "dU"}">${g.gain > 0 && g.t >= 2 ? "Helps" : g.gain > 0 ? "Slight, could be luck" : "No help"}</span></td></tr>`).join("")}</tbody></table>
    <p class="note" style="padding:8px 12px">Core goods = CPI goods excluding food and energy (cars, apparel, furniture, appliances). The nowcast uses goods' own last 3 months; "with it" adds the figure from 1 and 2 months earlier (already public), refit each month on past data only. "Helps" = lower error out of sample with a paired t of 2 or more over ${nc.goods_leads[0].n}+ months.</p></div>` : ""}`;
}

function renderEv() {
  const ev = M.data.events || {}; const ks = Object.keys(ev);
  if (!ks.length) { $m("#m-ev").innerHTML = `<p class="sub">Needs exact report dates${M.data.exact_dates ? "" : " (set FRED_API_KEY)"} and FOMC dates.</p>`; return; }
  if (!ev[M.evk]) M.evk = ks[0];
  const e = ev[M.evk];
  $m("#m-evctl").innerHTML = seg("m-evs", ks.map(k => [k, k === "FOMC" ? "Fed decision days" : "CPI days"]), M.evk, "mev") + `<span class="sub">${e.n} days · typical 2-year move ±${e.sd_bp} bp</span>`;
  const rows = Object.entries(e.funds).sort((a, b) => (a[1]["0"]?.per10 ?? 0) - (b[1]["0"]?.per10 ?? 0));
  const c = x => x ? `<td class="r num" style="color:${Math.abs(x.t) >= 2 ? col(x.per10) : "var(--muted)"}" title="r ${x.r}, t ${x.t}">${sgn(x.per10, 2)}%${Math.abs(x.t) >= 2 ? "" : "*"}</td>` : `<td class="r">–</td>`;
  $m("#m-ev").innerHTML = `<div class="tbl"><table><thead><tr><th>Fund</th><th class="r">Same day</th><th class="r">Next 5 days</th><th class="r">Next 20 days</th></tr></thead><tbody>
    ${rows.map(([t, r]) => `<tr><td>${fund(t)}</td>${c(r["0"])}${c(r["5"])}${c(r["20"])}</tr>`).join("")}</tbody></table>
    <p class="note" style="padding:8px 12px">Beta-adjusted move per <b>10 bp rise</b> in the 2-year yield on the day (a hawkish surprise). Negative = the fund falls when rate expectations jump. * = not clearly different from zero (|t| under 2).</p></div>`;
}

function renderCorr() {
  const C = M.data.corr; const W = C.windows[M.cwin] || Object.values(C.windows)[0];
  $m("#m-cctl").innerHTML = seg("m-cw", Object.keys(C.windows).map(k => [k, k]), M.cwin, "mcw") + seg("m-ck", [["beta", "Beta-adjusted"], ["raw", "Raw returns"]], M.ckind, "mck")
    + `<span class="sub">${esc(W.from)} to ${esc(W.to)}</span>`;
  const m = W[M.ckind], f = C.funds;
  const pairs = [];
  f.forEach((a, i) => f.forEach((b, j) => { if (j > i && m[i][j] != null) pairs.push([a, b, m[i][j]]); }));
  pairs.sort((x, y) => x[2] - y[2]);
  $m("#m-corr").innerHTML = `<div class="tbl"><table class="hm"><thead><tr><th></th>${f.map(t => `<th title="${esc(M.data.funds[t])}">${t}</th>`).join("")}</tr></thead><tbody>
    ${f.map((a, i) => `<tr><th title="${esc(M.data.funds[a])}">${a}</th>${f.map((b, j) => i === j ? `<td class="sub">·</td>` : cell(m[i][j], 1, `${a} ${M.data.funds[a]} vs ${b} ${M.data.funds[b]}: ${m[i][j]}`)).join("")}</tr>`).join("")}</tbody></table>
    <p class="note" style="padding:8px 12px">${M.ckind === "beta" ? "With the market's pull removed, a <b>negative</b> number means the two tend to move in opposite directions relative to the market (rotation). " : "Raw returns: nearly everything moves with the market, so most numbers are positive. "}Most opposite: ${pairs.slice(0, 4).map(p => `${p[0]}/${p[1]} ${sgn(p[2], 2)}`).join(", ")}. Most alike: ${pairs.slice(-3).reverse().map(p => `${p[0]}/${p[1]} ${sgn(p[2], 2)}`).join(", ")}.</p></div>`;
}

function renderSens() {
  const S = M.data.sens[M.swin] || Object.values(M.data.sens)[0]; const D = M.data.drivers; const f = Object.keys(M.data.funds);
  $m("#m-sctl").innerHTML = seg("m-sw", Object.keys(M.data.sens).map(k => [k, k]), M.swin, "msw");
  $m("#m-sens").innerHTML = `<div class="tbl"><table class="hm"><thead><tr><th>Fund</th>${Object.values(D).map(n => `<th>${esc(n)}</th>`).join("")}</tr></thead><tbody>
    ${f.map(t => `<tr><th style="text-align:left">${t} <span class="sub">${esc(M.data.funds[t])}</span></th>${Object.keys(D).map(k => { const v = S[t + "|" + k];
      return v ? cell(v.r, .5, `${t} vs ${D[k]}: correlation ${v.r}; ${sgn(v.s, 2)}% beta-adjusted weekly move per 1 standard deviation weekly change (${v.sd}); t ${v.t}; ${v.n} weeks`) : `<td class="sub">–</td>`; }).join("")}</tr>`).join("")}</tbody></table>
    <p class="note" style="padding:8px 12px">Blue = the fund beats the market when the driver rises; red = it lags. Rising 2-year yields typically help banks (XLF, KRE) and hurt utilities and real estate; rising oil helps energy and hurts airlines. Hover a cell for the size of the move.</p></div>`;
}

function renderTests() {
  const all = M.data.lead.tests; const vs = ["Held up", "Faded", "Noise"];
  const counts = Object.fromEntries(vs.map(v => [v, all.filter(x => x.v === v).length]));
  $m("#m-tctl").innerHTML = seg("m-tv", [["Held up", `Held up (${counts["Held up"]})`], ["Faded", `Faded (${counts.Faded})`], ["Tail", "Tail warnings"], ["Noise", "Closest misses"]], M.tv, "mtv");
  let rows = M.tv === "Tail" ? all.filter(x => Object.values(x.tail).some(t => (t.q ?? 1) < .1)) : all.filter(x => x.v === M.tv);
  rows = rows.sort((a, b) => a.p - b.p || Math.abs(b.ic) - Math.abs(a.ic));
  const tl = t => !t ? `<span class="sub">–</span>` : `<span class="num">${Math.round(t.down * 100)}% drop · ${Math.round(t.up * 100)}% rise</span> <span class="sub">${t.episodes} ep${t.q != null && t.q < .1 ? ", q " + t.q.toFixed(2) : ""}</span>`;
  $m("#m-tests").innerHTML = rows.slice(0, M.tlimit).map(x => `<tr><td class="l">${esc(fname(x.sig))}</td><td>${fund(x.fund)}</td><td>${HN[x.h]}</td><td class="r num" style="color:${col(x.ic)}">${sgn(x.ic, 3)}</td><td class="r num">${x.q.toFixed(2)}</td><td class="r num">${sgn(x.early, 3)} · ${sgn(x.late, 3)}</td><td>${tl(x.tail.hi)}</td><td>${tl(x.tail.lo)}</td><td><span class="chip ${x.v === "Held up" ? "dS" : x.v === "Faded" ? "dM" : "dU"}">${x.v}</span></td></tr>`).join("")
    || `<tr><td colspan="9" class="sub">${M.tv === "Held up" ? "No signal held up yet. That is a real result: with this many tests, chance alone produces a few apparent patterns, and none survived the correction." : "None."}</td></tr>`;
  $m("#m-tmore").innerHTML = rows.length > M.tlimit ? `<span>${M.tlimit} of ${rows.length}</span><button class="btn" type="button" id="m-tm">Show more</button>` : "";
}

function renderDl() {
  $m("#m-dl").innerHTML = (M.data.graph_files || []).map(f => `<a href="graph/${esc(f)}" download>${esc(f)}</a>`).join("") || `<span class="sub">Files appear after the next run.</span>`;
}

function testsCsv() {
  const q = v => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const head = ["signal", "fund", "horizon_days", "score", "p", "q", "early", "late", "verdict", "hi_days", "hi_big_drop", "hi_big_rise", "hi_q", "lo_days", "lo_big_drop", "lo_big_rise", "lo_q"];
  return [head.join(","), ...M.data.lead.tests.map(x => [fname(x.sig), x.fund, x.h, x.ic, x.p, x.q, x.early, x.late, x.v,
    x.tail.hi?.days, x.tail.hi?.down, x.tail.hi?.up, x.tail.hi?.q, x.tail.lo?.days, x.tail.lo?.down, x.tail.lo?.up, x.tail.lo?.q].map(q).join(","))].join("\n");
}

document.addEventListener("click", e => {
  if (!e.target.closest("#v-macro")) return;
  const b = e.target.closest("button, [data-mfg]"); if (!b) return;
  const d = b.dataset;
  if (d.mfg) { M.fedGroup = d.mfg; renderFed(); }
  else if (d.mcw) { M.cwin = d.mcw; renderCorr(); }
  else if (d.mck) { M.ckind = d.mck; renderCorr(); }
  else if (d.msw) { M.swin = d.msw; renderSens(); }
  else if (d.mtv) { M.tv = d.mtv; M.tlimit = 40; renderTests(); }
  else if (d.mev) { M.evk = d.mev; renderEv(); }
  else if (b.id === "m-tm") { M.tlimit += 60; renderTests(); }
});
document.addEventListener("change", e => { if (e.target.id === "m-ff") { M.fedFund = e.target.value; renderFed(); } });
/* Export buttons: on this tab, CSV = the lead tests, PDF = print the page. */
const onMacro = () => location.hash === "#macro";
document.getElementById("exp-csv")?.addEventListener("click", e => { if (!onMacro() || !M.data) return; e.stopImmediatePropagation(); save("macro-signal-tests.csv", testsCsv()); }, true);
document.getElementById("exp-pdf")?.addEventListener("click", e => { if (!onMacro()) return; e.stopImmediatePropagation(); window.print(); }, true);

window.showMacro = () => { render(); load().then(render); };
if (onMacro()) window.showMacro();
})();
