/* Returns tab: estimated investment returns ranked by period, with a drill-down
   per investor. Data: perf.json, built by performance.py. Each period figure is
   [worst, likely, best return, worst, likely, best gain $, money at work, S&P 500 return, purchases]. */
(() => {
const P = { data: null, loading: null, hold: null, hloading: null, group: "Congress", period: "1y", order: "best", q: "", min: 3, cap: 15000, limit: 100, sel: null, open: new Set() };
const $p = s => document.querySelector(s);
const escp = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const GROUP = { Congress: "members of Congress", Executive: "executive-branch officials", Insider: "company insiders" };

document.head.insertAdjacentHTML("beforeend", `<style>
#v-returns .seg { flex-wrap: wrap; }
#v-returns td.inv { white-space: normal; min-width: 200px; }
#v-returns tr.pick { cursor: pointer; } #v-returns tr.pick:hover td { background: var(--bg); }
#v-returns .rb { display: inline-block; vertical-align: middle; margin-right: 6px; }
#p-detail, #p-rank-sec { scroll-margin-top: 90px; }
#v-returns .rb .rl { stroke: var(--muted); stroke-width: 2; stroke-linecap: round; }
#v-returns .rb .z { stroke: var(--line); stroke-width: 1; }
#v-returns .rb .up { fill: var(--buy); stroke: var(--surface); stroke-width: 2; } #v-returns .rb .dn { fill: var(--sell); stroke: var(--surface); stroke-width: 2; }
#v-returns .pt { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); border: 1px solid var(--line); border-radius: 10px; background: var(--surface); }
#v-returns .pt > div { padding: 14px 16px; display: grid; gap: 6px; border-left: 1px solid var(--line); }
#v-returns .pt > div:first-child { border-left: 0; }
#v-returns .pt .v { font: 600 22px/1 var(--f-mono); font-variant-numeric: tabular-nums; }
#v-returns .pt .n { font-size: 13px; color: var(--muted); }
@media (max-width: 760px) { #v-returns .pt { grid-template-columns: repeat(2, minmax(0, 1fr)); } #v-returns .pt > div:nth-child(3) { border-left: 0; } #v-returns .pt > div:nth-child(n+3) { border-top: 1px solid var(--line); } }
#v-returns .trs td { background: var(--bg); font-size: 13px; white-space: normal; }
#v-returns .pill.b { background: var(--buy-soft); color: var(--buy); } #v-returns .pill.s { background: var(--sell-soft); color: var(--sell); }
</style>`);

const pc = (x, dp = 1) => x == null ? "–" : (x > 0 ? "+" : "") + (x * 100).toFixed(Math.abs(x) >= 10 ? 0 : dp) + "%";
const pcs = x => `<span class="num" style="color:var(${x < 0 ? "--sell" : x > 0 ? "--buy" : "--muted"})">${pc(x)}</span>`;
const usd = x => { if (x == null) return "–"; const a = Math.abs(x), s = x < 0 ? "−$" : "$";
  return a >= 1e9 ? s + (a / 1e9).toFixed(1) + "B" : a >= 1e6 ? s + (a / 1e6).toFixed(1) + "M" : a >= 1e3 ? s + Math.round(a / 1e3) + "K" : s + Math.round(a); };
const gain = x => `<span class="num" style="color:var(${x < 0 ? "--sell" : x > 0 ? "--buy" : "--muted"})">${x > 0 ? "+" : ""}${usd(x)}</span>`;
const exact = s => s[0] === s[2];

function load() {
  if (P.data) return Promise.resolve(P.data);
  if (typeof DATA !== "undefined" && DATA && DATA.perf) return Promise.resolve(P.data = DATA.perf);
  return P.loading ||= fetch("perf.json", { cache: "no-cache" }).then(r => { if (!r.ok) throw 0; return r.json(); })
    .then(d => { P.data = d; if (!d.periods.some(p => p.key === P.period)) P.period = d.periods[0].key; return d; })
    .catch(() => { P.loading = null; return null; });
}

/* per-person holdings live in a second, larger file, fetched on the first drill-down */
const H = r => (P.hold && P.hold[r.id]) || [];
function loadHoldings() {
  if (P.hold) return Promise.resolve(P.hold);
  return P.hloading ||= fetch("perf-holdings.json", { cache: "no-cache" }).then(r => { if (!r.ok) throw 0; return r.json(); })
    .then(d => P.hold = d).catch(() => { P.hloading = null; toast("Couldn't load the holdings. Check your connection."); return null; });
}

/* worst-to-best line with the likely estimate as a dot, on a scale shared by the visible rows */
function bar(s, dom) {
  const W = 132, H = 18, [a, b] = dom, x = v => 6 + (Math.max(a, Math.min(b, v)) - a) / (b - a) * (W - 12);
  const tip = `Worst ${pc(s[0])}, likely ${pc(s[1])}, best ${pc(s[2])}`;
  return `<svg class="rb" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${tip}"><title>${tip}</title>`
    + `<line class="z" x1="${x(0)}" x2="${x(0)}" y1="2" y2="${H - 2}"/>`
    + (exact(s) ? "" : `<line class="rl" x1="${x(s[0])}" x2="${x(s[2])}" y1="${H / 2}" y2="${H / 2}"/>`)
    + `<circle class="${s[1] < 0 ? "dn" : "up"}" cx="${x(s[1])}" cy="${H / 2}" r="4.5"/></svg>`;
}
function domain(stats) {
  let lo = 0, hi = 0;
  for (const s of stats) { lo = Math.min(lo, s[0]); hi = Math.max(hi, s[2]); }
  lo = Math.max(lo, -1); hi = Math.min(Math.max(hi, 0.05), 3);
  return [lo - 0.02, hi + 0.02];
}

function rows() {
  const d = P.data, k = P.period, q = P.q.trim().toLowerCase();
  const out = d.investors.filter(r => r.group === P.group && r.p[k] && r.p[k][8] >= P.min && r.p[k][6] >= P.cap
    && (!q || (r.name + " " + r.sub).toLowerCase().includes(q)));
  const key = P.order === "gain" ? r => -r.p[k][4] : P.order === "worst" ? r => r.p[k][1] : r => -r.p[k][1];
  return out.sort((a, b) => key(a) - key(b));
}

function render() {
  const d = P.data;
  document.querySelectorAll("#p-group button").forEach(b => b.setAttribute("aria-pressed", b.dataset.pg === P.group));
  document.querySelectorAll("#p-order button").forEach(b => b.setAttribute("aria-pressed", b.dataset.po === P.order));
  if (!d) { $p("#p-line").textContent = "No return estimates yet. They appear after the next daily run fetches stock prices."; $p("#p-rank").innerHTML = ""; return; }
  $p("#p-period").innerHTML = d.periods.map(p => `<button type="button" data-pp="${p.key}" aria-pressed="${p.key === P.period}">${escp(p.label)}</button>`).join("");
  const per = d.periods.find(p => p.key === P.period), cov = d.coverage[P.group];
  const rs = rows();
  $p("#p-head").textContent = `${P.order === "worst" ? "Worst" : "Best"} ${P.order === "gain" ? "dollar gains among " : "returns among "}${GROUP[P.group]}, ${per.label.toLowerCase()}`;
  $p("#p-line").innerHTML = `${rs.length.toLocaleString()} people · ${per.start} to ${d.asOf} · S&amp;P 500 (SPY) ${pc(d.spy[P.period])} over the whole period`
    + (cov && cov > per.start ? ` · <b>our ${GROUP[P.group]} data starts ${cov}</b>, so earlier trades are missing` : "");
  const dom = domain(rs.slice(0, P.limit).map(r => r.p[P.period]));
  $p("#p-rank").innerHTML = rs.slice(0, P.limit).map((r, i) => { const s = r.p[P.period]; return `<tr class="pick" data-pi="${escp(r.id)}">
    <td class="r num">${i + 1}</td><td class="inv"><button class="link" type="button">${escp(r.name)}</button><div class="sub">${escp(r.sub)}</div></td>
    <td class="r"><b>${pcs(s[1])}</b></td><td>${bar(s, dom)}<span class="sub num">${exact(s) ? "exact" : pc(s[0]) + " … " + pc(s[2])}</span></td>
    <td class="r">${pcs(s[1] - s[7])}</td><td class="r">${gain(s[4])}</td><td class="r sub num">${s[3] === s[5] ? "" : usd(s[3]) + " … " + usd(s[5])}</td>
    <td class="r num">${usd(s[6])}</td><td class="r num">${s[8]}</td></tr>`; }).join("")
    || `<tr><td colspan="9" class="sub">Nobody matches. Try a lower minimum or another period.</td></tr>`;
  $p("#p-more").innerHTML = rs.length > P.limit ? `<button class="btn" type="button" id="p-showmore">Show more (${rs.length - P.limit} left)</button>` : "";
  $p("#p-note").textContent = `Prices: Yahoo Finance daily closes adjusted for splits and dividends (Stooq as a fallback), ${d.tickersPriced.toLocaleString()} tickers, to ${d.asOf}. `
    + `Trades: House Periodic Transaction Reports${d.coverage.Congress ? " from " + d.coverage.Congress : ""} and Senate reports when available; OGE Form 278-T for executive officials${d.coverage.Executive ? " from " + d.coverage.Executive : ""}; SEC Form 4 open-market buys and sales for insiders${d.coverage.Insider ? " from " + d.coverage.Insider : ""}. `
    + "Congressional figures include trades by spouses and dependents. A ranking of past disclosed trades, not of skill or future results. Not investment advice.";
  renderDetail();
}

function renderDetail() {
  const box = $p("#p-detail"), r = P.sel && P.data.investors.find(x => x.id === P.sel);
  box.hidden = !r;
  if (!r) { box.innerHTML = ""; return; }
  if (!P.hold) loadHoldings().then(h => h && renderDetail());
  const d = P.data, k = P.period, s = r.p[k], per = d.periods.find(p => p.key === k);
  const hs = H(r).filter(h => h.p[k]).sort((a, b) => b.p[k][4] - a.p[k][4]);
  const dom = domain(hs.map(h => h.p[k]));
  const tile = (label, v, n) => `<div><span class="label">${label}</span><span class="v">${v}</span><span class="n">${n}</span></div>`;
  const sk = r.skip || {}, notes = [];
  if (sk.unmatched) notes.push(`${sk.unmatched} sale${sk.unmatched > 1 ? "s" : ""} of shares we never saw bought${sk.unmatchedUsd ? ` (about ${usd(sk.unmatchedUsd)})` : ""}`);
  if (sk.unpriced) notes.push(`${sk.unpriced} purchase${sk.unpriced > 1 ? "s" : ""} with no price history (often delisted or merged companies)`);
  if (sk["options/crypto"]) notes.push(`${sk["options/crypto"]} option or crypto trade${sk["options/crypto"] > 1 ? "s" : ""}`);
  if (sk["no ticker"]) notes.push(`${sk["no ticker"]} trade${sk["no ticker"] > 1 ? "s" : ""} without a ticker (bonds, funds, private assets)`);
  box.innerHTML = `<div class="sec-head"><div><h1>${escp(r.name)}</h1><span class="sub">${escp(r.sub)}</span></div>
      <button class="btn" type="button" id="p-back">Back to ranking</button></div>
    ${s ? `<div class="pt">
      ${tile("Likely return", pcs(s[1]), exact(s) ? "exact sizes" : `worst ${pc(s[0])} · best ${pc(s[2])}`)}
      ${tile("vs S&amp;P 500", pcs(s[1] - s[7]), `SPY on the same dollars: ${pc(s[7])}`)}
      ${tile("Likely gain", gain(s[4]), s[3] === s[5] ? "exact sizes" : `${usd(s[3])} to ${usd(s[5])}`)}
      ${tile("Money at work", `<span class="num">${usd(s[6])}</span>`, `${s[8]} purchase${s[8] > 1 ? "s" : ""} held in the period`)}
    </div>` : `<p class="sub">No holdings in this period.</p>`}
    <div class="tbl" style="margin-top:16px"><table><thead><tr><th>Period</th><th class="r">Worst</th><th class="r">Likely</th><th class="r">Best</th><th class="r">vs S&amp;P 500</th><th class="r">Likely gain</th><th class="r">Money at work</th></tr></thead><tbody>
      ${d.periods.map(p => { const x = r.p[p.key]; return x ? `<tr><td>${escp(p.label)} <span class="sub">from ${x === s ? "<b>" + p.start + "</b>" : p.start}</span></td><td class="r">${pcs(x[0])}</td><td class="r"><b>${pcs(x[1])}</b></td><td class="r">${pcs(x[2])}</td><td class="r">${pcs(x[1] - x[7])}</td><td class="r">${gain(x[4])}</td><td class="r num">${usd(x[6])}</td></tr>` : `<tr><td>${escp(p.label)}</td><td colspan="6" class="sub">No holdings</td></tr>`; }).join("")}
    </tbody></table></div>
    <div class="sec-head" style="margin-top:20px"><h2>Holdings that returned most, ${escp(per.label.toLowerCase())}</h2><span class="sub">Sorted by likely dollar gain. Click a row for its trades.</span></div>
    <div class="tbl"><table><thead><tr><th>Ticker</th><th class="r">Likely return</th><th>Worst … best</th><th class="r">vs S&amp;P 500</th><th class="r">Likely gain</th><th class="r">Gain range</th><th class="r">Money at work</th><th class="r">Held now</th></tr></thead><tbody>
      ${hs.map(h => { const x = h.p[k], op = P.open.has(h.t); return `<tr class="pick" data-ph="${escp(h.t)}"><td class="inv"><b>${escp(h.t)}</b>${h.stale ? ` <span class="pill" title="No recent price: delisted, merged or renamed. Valued at its last close.">no recent price</span>` : ""}<div class="sub">${escp(h.asset)}</div></td>
        <td class="r"><b>${pcs(x[1])}</b></td><td>${bar(x, dom)}</td><td class="r">${pcs(x[1] - x[7])}</td><td class="r">${gain(x[4])}</td>
        <td class="r sub num">${x[3] === x[5] ? "" : usd(x[3]) + " … " + usd(x[5])}</td><td class="r num">${usd(x[6])}</td><td class="r num">${h.open > 0 ? "~" + usd(h.open) : "Sold"}</td></tr>`
        + (op ? `<tr class="trs"><td colspan="8">${h.tr.map(t => `<div><span class="num">${t[0]}</span> <span class="pill ${t[1]}">${t[1] === "b" ? "Buy" : "Sell"}</span> <span class="num">${t[2] === t[3] ? usd(t[2]) : usd(t[2]) + "–" + usd(t[3])}</span> ${t[4] ? `<a href="${escp(t[4])}" target="_blank" rel="noopener">filing</a>` : ""}</div>`).join("")}</td></tr>` : ""); }).join("")
        || `<tr><td colspan="8" class="sub">${P.hold ? "No holdings in this period." : "Loading holdings…"}</td></tr>`}
    </tbody></table></div>
    ${notes.length ? `<p class="note">Left out: ${notes.join("; ")}.</p>` : ""}`;
}

function csv() {
  const q = v => { const s = String(v ?? ""); return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
  const f = x => x == null ? "" : (x * 100).toFixed(2), k = P.period;
  const r = P.sel && P.data.investors.find(x => x.id === P.sel);
  if (r) return ["investor,ticker,asset,period,worst_return_pct,likely_return_pct,best_return_pct,sp500_same_dollars_pct,worst_gain_usd,likely_gain_usd,best_gain_usd,money_at_work_usd,held_now_usd"]
    .concat(H(r).filter(h => h.p[k]).map(h => { const s = h.p[k]; return [r.name, h.t, h.asset, k, f(s[0]), f(s[1]), f(s[2]), f(s[7]), s[3], s[4], s[5], s[6], h.open].map(q).join(","); })).join("\n");
  return ["rank,investor,detail,group,period,worst_return_pct,likely_return_pct,best_return_pct,sp500_same_dollars_pct,worst_gain_usd,likely_gain_usd,best_gain_usd,money_at_work_usd,purchases"]
    .concat(rows().map((r, i) => { const s = r.p[k]; return [i + 1, r.name, r.sub, r.group, k, f(s[0]), f(s[1]), f(s[2]), f(s[7]), s[3], s[4], s[5], s[6], s[8]].map(q).join(","); })).join("\n");
}
function pdf() {
  if (!window.jspdf) { toast("The PDF tool didn't load. Check your connection and try again."); return; }
  if (!P.data) { toast("No return estimates yet."); return; }
  const { jsPDF } = window.jspdf, doc = new jsPDF({ orientation: "landscape", unit: "pt", format: "letter" }), k = P.period;
  const per = P.data.periods.find(p => p.key === k), r = P.sel && P.data.investors.find(x => x.id === P.sel);
  doc.setFont("helvetica", "bold"); doc.setFontSize(18); doc.text("Insider Alert · Returns" + (r ? " · " + r.name : ""), 40, 46);
  doc.setFont("helvetica", "normal"); doc.setFontSize(9); doc.setTextColor(90);
  doc.text(doc.splitTextToSize(`${per.label}, ${per.start} to ${P.data.asOf}. Estimated from disclosed trades: purchases sized at the midpoint of their reported range (worst and best use the range ends) and priced at daily closes. Not investment advice.`, 710), 40, 62);
  const body = r ? H(r).filter(h => h.p[k]).sort((a, b) => b.p[k][4] - a.p[k][4]).map(h => { const s = h.p[k]; return [h.t, h.asset, pc(s[0]), pc(s[1]), pc(s[2]), pc(s[1] - s[7]), usd(s[4]), usd(s[3]) + " to " + usd(s[5]), usd(s[6])]; })
    : rows().map((x, i) => { const s = x.p[k]; return [i + 1, x.name + (x.sub ? " · " + x.sub : ""), pc(s[0]), pc(s[1]), pc(s[2]), pc(s[1] - s[7]), usd(s[4]), usd(s[3]) + " to " + usd(s[5]), usd(s[6])]; });
  doc.autoTable({ startY: 88, head: [[r ? "Ticker" : "#", r ? "Asset" : "Investor", "Worst", "Likely", "Best", "vs S&P 500", "Likely gain", "Gain range", "Money at work"]], body,
    styles: { fontSize: 8, cellPadding: 3 }, headStyles: { fillColor: [24, 32, 43] }, columnStyles: { 1: { cellWidth: 230 } } });
  save(r ? `returns-${r.name.replace(/\W+/g, "-").toLowerCase()}-${k}.pdf` : `best-investors-${P.group.toLowerCase()}-${k}.pdf`, doc.output("arraybuffer"));
}

/* events (this tab only) */
document.addEventListener("click", e => {
  if (!e.target.closest("#v-returns")) return;
  const g = e.target.closest("[data-pg]"); if (g) { P.group = g.dataset.pg; P.sel = null; P.limit = 100; render(); return; }
  const pp = e.target.closest("[data-pp]"); if (pp) { P.period = pp.dataset.pp; P.limit = 100; render(); return; }
  const po = e.target.closest("[data-po]"); if (po) { P.order = po.dataset.po; P.limit = 100; render(); return; }
  if (e.target.id === "p-showmore") { P.limit += 100; render(); return; }
  if (e.target.id === "p-back") { P.sel = null; P.open.clear(); renderDetail(); $p("#p-rank-sec").scrollIntoView({ block: "start" }); return; }
  if (e.target.closest("a")) return;
  const h = e.target.closest("[data-ph]"); if (h) { const t = h.dataset.ph; P.open.has(t) ? P.open.delete(t) : P.open.add(t); renderDetail(); return; }
  const pi = e.target.closest("[data-pi]"); if (pi) { P.sel = pi.dataset.pi; P.open.clear(); renderDetail(); $p("#p-detail").scrollIntoView({ block: "start" }); }
});
$p("#p-q").addEventListener("input", e => { P.q = e.target.value; P.limit = 100; render(); });
$p("#p-min").addEventListener("change", e => { P.min = +e.target.value; render(); });
$p("#p-cap").addEventListener("change", e => { P.cap = +e.target.value; render(); });
/* the header's export buttons: handle them here when this tab is showing */
const onTab = () => location.hash === "#returns";
$p("#exp-csv").addEventListener("click", e => { if (!onTab()) return; e.stopImmediatePropagation(); if (!P.data) { toast("No return estimates yet."); return; }
  const r = P.sel && P.data.investors.find(x => x.id === P.sel);
  save(r ? `returns-${r.name.replace(/\W+/g, "-").toLowerCase()}-${P.period}.csv` : `best-investors-${P.group.toLowerCase()}-${P.period}.csv`, csv()); }, true);
$p("#exp-pdf").addEventListener("click", e => { if (!onTab()) return; e.stopImmediatePropagation(); pdf(); }, true);

window.showReturns = () => { render(); load().then(render); };
if (onTab()) showReturns();
})();
