"use strict";
// Portal front end. No build step, no dependencies: fetches /api/snapshot, listens on
// /api/stream (server-sent events) and re-renders when a new hour of data lands.

const $ = (sel, root = document) => root.querySelector(sel);
const state = {
  league: new URLSearchParams(location.search).get("league"),
  snap: null, status: null, feed: "high", sort: { key: "vol_med", dir: -1 },
  freshHour: 0, detail: null, range: 48,
};

// ---------------------------------------------------------------- DOM + formatting
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;   // CSSOM, so the CSP needs no 'unsafe-inline'
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));   // names are untrusted
  }
  return el;
}
const SVG = "http://www.w3.org/2000/svg";
function s(tag, attrs = {}, text) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) el.setAttribute(k, v);
  if (text != null) el.textContent = text;
  return el;
}
function sig(x, digits = 3) {
  if (x == null || !isFinite(x)) return "–";
  const ax = Math.abs(x);
  if (ax >= 1e6) return (x / 1e6).toFixed(ax >= 1e7 ? 1 : 2) + "M";
  if (ax >= 1e4) return (x / 1e3).toFixed(ax >= 1e5 ? 0 : 1) + "k";
  if (ax >= 100) return x.toFixed(0);
  return Number(x.toPrecision(digits)).toString();
}
// A divine-denominated price in whichever core currency reads most naturally.
const CORE_IDS = /Currency(RerollRare|AddModToRare)$/;   // chaos and exalted: quote them in divine
function unitFor(div, id) {
  const r = state.snap.rates;
  if (div >= 1 || (id && CORE_IDS.test(id))) return { label: "div", k: 1 };
  if (div * r.chaos_per_div >= 1) return { label: "chaos", k: r.chaos_per_div };
  return { label: "ex", k: r.ex_per_div };
}
// The unit of a price is shown as that currency's icon. The alt text carries the unit, so
// the number still reads "47 div" with images off or in a screen reader.
const COIN_NAMES = { div: "Divine Orb", ex: "Exalted Orb", chaos: "Chaos Orb" };
function coin(label) {
  const c = (state.snap && state.snap.coins || {})[label];
  return c && c.icon
    ? h("img", { class: "coin", src: c.icon, alt: label, title: c.name || COIN_NAMES[label], width: 18, height: 18 })
    : h("span", { class: "coin-text" }, " " + label);
}
function amount(value, label, digits) {
  return h("span", { class: "amt" }, sig(value, digits), coin(label));
}
function price(div, id) {
  if (div == null) return "–";
  const u = unitFor(div, id);
  return amount(div * u.k, u.label);
}
// "16 → 47 [coin]": the old price and the new one in the same unit, with one icon.
function priceMove(was, now, id) {
  const u = unitFor(now, id);
  return h("span", { class: "amt", title: `Was ${sig(was * u.k)}, now ${sig(now * u.k)} ${COIN_NAMES[u.label]}` },
    h("span", { class: "was" }, sig(was * u.k)), h("span", { class: "to" }, "→"),
    sig(now * u.k), coin(u.label));
}
function pct(x) {
  if (x == null || !isFinite(x)) return "–";
  const v = x * 100, a = Math.abs(v);
  return (v > 0 ? "+" : v < 0 ? "−" : "") + (a >= 100 ? a.toFixed(0) : a.toFixed(1)) + "%";
}
function delta(x, flat = 0.005) {            // arrow + sign + colour: never colour alone
  if (x == null || !isFinite(x)) return h("span", { class: "muted" }, "–");
  const cls = x > flat ? "up" : x < -flat ? "down" : "muted";
  const arrow = x > flat ? "▲ " : x < -flat ? "▼ " : "";
  return h("span", { class: cls }, arrow + pct(x));
}
function times(x) { return x == null ? "–" : (x >= 10 ? x.toFixed(0) : x.toFixed(1)) + "×"; }
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const dayClock = (ts) => new Date(ts * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
function ago(ts) {
  const m = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  return m < 60 ? `${m}m ago` : m < 1440 ? `${Math.floor(m / 60)}h ${m % 60}m ago` : `${Math.floor(m / 1440)}d ago`;
}
const LIQ = { high: "Deep market", med: "Medium", low: "Thin" };
const icon = (src, size = 28) => src
  ? h("img", { src, alt: "", width: size, height: size, loading: "lazy" })
  : h("span", { style: `display:inline-block;width:${size}px` });
// An item shown by its icon alone: the name is the hover text (and the alt text). Items the
// catalog has no icon for fall back to their name, so nothing is ever anonymous.
const itemIcon = (src, name, size) => src
  ? h("img", { class: "it", src, alt: name, title: name, width: size, height: size, loading: "lazy" })
  : h("span", { class: "it-text", title: name }, name);

// ---------------------------------------------------------------- status + tiles
function renderStatus() {
  const st = state.status || { state: "offline" };
  const el = $("#status"), now = Date.now() / 1000;
  el.dataset.state = st.state;
  let text;
  if (st.state === "live" && st.last_hour) {
    const left = Math.max(0, Math.round(st.next_at - now));
    const mm = String(Math.floor(left / 60)).padStart(2, "0"), ss = String(left % 60).padStart(2, "0");
    text = `Live · data through ${clock(st.last_hour + 3600)} · next hour in ${mm}:${ss}`;
  } else if (st.state === "backfilling") {
    text = `Catching up — ${st.detail}`;
  } else if (st.state === "retrying") {
    text = `Waiting on the feed — ${st.detail}`;
  } else if (st.state === "error") {
    text = `Feed problem — ${st.detail}`;
  } else if (st.state === "offline") {
    text = "Disconnected from the portal server — retrying";
  } else {
    text = "Starting…";
  }
  $("#status-text").textContent = text;
}
function tile(k, v, d) {
  return h("div", { class: "tile" }, h("div", { class: "k" }, k), h("div", { class: "v" }, v),
    h("div", { class: "d" }, d));
}
function renderTiles() {
  const { rates: r, items, signals, arb } = state.snap;
  const chg = (now, then) => (then ? now / then - 1 : null);
  const deep = signals.filter((x) => x.family === "price" && x.sev === 3);
  const best = arb.routes[0];
  $("#tiles").replaceChildren(
    tile("1 Divine Orb buys", amount(r.ex_per_div, "ex", 4),
      [delta(chg(r.ex_per_div, r.ex_per_div_day_ago)), " vs 24h ago"]),
    tile("1 Divine Orb buys", amount(r.chaos_per_div, "chaos", 4),
      [delta(chg(r.chaos_per_div, r.chaos_per_div_day_ago)), " vs 24h ago"]),
    tile("Deep-market moves, 24h", String(deep.length),
      `${deep.filter((x) => x.dir === "up").length} up · ${deep.filter((x) => x.dir === "down").length} down`),
    tile("Best arbitrage route", best ? pct(best.profit_pct / 100) : "none",
      best ? `${best.streak}h running · ${arb.routes.length} route${arb.routes.length === 1 ? "" : "s"}` : "nothing above the gate this hour"),
    tile("Items trading", String(items.filter((x) => x.age === 0).length),
      `of ${items.length} seen in the last day`));
}

// ---------------------------------------------------------------- movers feed
const FEEDS = {
  high: { f: (x) => x.family === "price" && x.sev === 3,
    note: "Moves on the busiest markets. In testing against a week of history about 4 in 5 of these kept most of their move over the next six hours." },
  med: { f: (x) => x.family === "price" && x.sev >= 2,
    note: "Adds medium-depth markets. Roughly 6 in 10 of those hold; treat them as leads to check, not facts." },
  all: { f: (x) => x.family === "price",
    note: "Everything, including thin markets where a single odd trade can move the hourly average. Most thin-market moves revert." },
  supply: { f: (x) => x.family === "supply",
    note: "Units on offer far below (squeeze) or above (glut) their daily norm while price has not moved. Experimental: the evidence that this predicts price is weak." },
};
function signalText(x) {                       // the small print; the price itself sits beside it
  if (x.family === "supply") {
    return `${x.kind === "squeeze" ? "Only " : ""}${times(x.ask_x)} the usual amount on offer`;
  }
  return (x.window === "1h" ? "last hour" : "last 2 hours") + " vs 24h average"
    + (x.vol_x != null ? ` · volume ${times(x.vol_x)}` : "") + (x.again ? " · still moving" : "");
}
function renderFeed() {
  const cfg = FEEDS[state.feed];
  const rows = state.snap.signals.filter(cfg.f);
  $("#movers-note").textContent = cfg.note;
  $("#movers-count").textContent = `${rows.length} in the last 24h`;
  const out = [];
  let lastHour = null;
  for (const x of rows) {
    if (x.hour !== lastHour) {
      lastHour = x.hour;
      out.push(h("li", { class: "hour-sep" }, `${dayClock(x.hour + 3600)} · ${ago(x.hour + 3600)}`));
    }
    const label = x.family === "supply" ? (x.kind === "squeeze" ? "Squeeze" : "Glut") : pct(x.pct);
    out.push(h("li", {
      class: "row" + (x.hour === state.freshHour ? " fresh" : ""), tabindex: "0", role: "button", title: x.name,
      onclick: () => openDetail(x.item), onkeydown: (e) => e.key === "Enter" && openDetail(x.item),
    },
      itemIcon(x.icon, x.name, 36),
      h("span", { class: "move " + (x.dir === "up" ? "up" : "down") }, (x.dir === "up" ? "▲ " : "▼ ") + label),
      h("span", { class: "px" }, x.family === "supply" ? price(x.price, x.item) : priceMove(x.ref, x.price, x.item)),
      h("div", { class: "meta grow" }, signalText(x)),
      h("span", { class: "badge " + x.liq }, LIQ[x.liq])));
  }
  if (!out.length) out.push(h("li", { class: "empty" }, "Nothing in the last 24 hours."));
  $("#movers").replaceChildren(...out);
}

// ---------------------------------------------------------------- arbitrage
function renderArb() {
  const { routes, noise_pct } = state.snap.arb;
  $("#arb-count").textContent = routes.length ? `${routes.length} this hour` : "";
  $("#arb-note").textContent =
    "Three trades that ended with more than they started, at last hour's average prices. Each row follows "
    + "a stack through the trades, start to finish. An estimate, "
    + "not an open offer: you still have to get filled, and gold fees are not included. "
    + `Method error this hour ±${noise_pct.toFixed(1)}%. Routes that have run for several hours are the ones worth checking.`;
  const out = routes.map((r) => {
    // Follow a stack round the loop: "112 Chaos → 1 Medved's Felling → 5.6 Divine → 135 Chaos".
    // It starts at whatever size makes the smallest holding one whole item.
    const held = [1];
    for (const l of r.legs) held.push(held[held.length - 1] * l.rate);
    const scale = 1 / Math.min(...held);
    const path = h("div", { class: "path" });
    r.names.forEach((name, i) => {
      path.append(h("span", { class: "hop" + (i === r.names.length - 1 ? " end" : "") },
        i ? h("span", { class: "arrow" }, "→") : null,
        h("span", { class: "qty" }, sig(held[i] * scale)), itemIcon(r.icons[i], name, 28)));
    });
    const legs = r.legs.map((l, i) => `1 ${r.names[i]} → ${sig(l.rate, 4)} ${r.names[i + 1]}`).join(" · ");
    return h("li", { class: "row arb-row" },
      h("span", { class: "move up" }, "▲ " + pct(r.profit_pct / 100)),
      h("div", { class: "grow" }, h("div", { title: legs }, path),
        h("div", { class: "meta" }, "thinnest leg traded ", amount(r.cap_div, "div"), " last hour")),
      h("span", { class: "badge" + (r.streak >= 3 ? " high" : "") }, r.streak >= 2 ? `${r.streak}h running` : "new"));
  });
  if (!out.length) out.push(h("li", { class: "empty" }, "No route cleared the profit and volume gates this hour."));
  $("#arb").replaceChildren(...out);
}

// ---------------------------------------------------------------- market table
function sparkline(points) {
  const W = 132, H = 28, pad = 3;
  const svg = s("svg", { class: "spark", width: W, height: H, viewBox: `0 0 ${W} ${H}`, "aria-hidden": "true" });
  const vals = points.filter((p) => p != null);
  if (vals.length < 2) return svg;
  const lo = Math.min(...vals), hi = Math.max(...vals), span = hi - lo || 1;
  const x = (i) => pad + (i / (points.length - 1)) * (W - 2 * pad);
  const y = (v) => H - pad - ((v - lo) / span) * (H - 2 * pad);
  let d = "", pen = false, last = null;
  points.forEach((p, i) => {
    if (p == null) return;                       // bridge short gaps; hours with no trades
    d += (pen ? "L" : "M") + x(i).toFixed(1) + " " + y(p).toFixed(1);
    pen = true; last = [x(i), y(p)];
  });
  svg.append(s("path", { d }), s("circle", { cx: last[0], cy: last[1], r: 2.5 }));
  return svg;
}
function visibleItems() {
  const q = $("#q").value.trim().toLowerCase(), cat = $("#cat").value, liq = $("#liq").value;
  const { key, dir } = state.sort;
  const rows = state.snap.items.filter((it) =>
    (!q || it.name.toLowerCase().includes(q)) && (!cat || it.cat === cat)
    && (liq === "all" || q || (liq === "high" ? it.liq === "high" : it.liq !== "low")));
  rows.sort((a, b) => {
    const va = a[key], vb = b[key];
    if (va == null) return 1;
    if (vb == null) return -1;
    return typeof va === "string" ? dir * va.localeCompare(vb) : dir * (va - vb);
  });
  return rows;
}
function renderTable() {
  const rows = visibleItems();
  $("#market-count").textContent = `${rows.length} of ${state.snap.items.length} items`;
  document.querySelectorAll("#market th[data-sort]").forEach((th) => {
    if (th.dataset.sort === state.sort.key) th.setAttribute("aria-sort", state.sort.dir > 0 ? "ascending" : "descending");
    else th.removeAttribute("aria-sort");
  });
  $("#market tbody").replaceChildren(...rows.map((it) => h("tr", {
    tabindex: "0", onclick: () => openDetail(it.id), onkeydown: (e) => e.key === "Enter" && openDetail(it.id),
  },
    h("td", { class: "l" }, h("div", { class: "item" }, icon(it.icon),
      h("div", {}, h("div", { class: "nm" }, it.name),
        h("div", { class: "ct" }, `${it.cat} · ${LIQ[it.liq]}`)))),
    h("td", { class: "price" }, price(it.price, it.id), it.age ? h("span", { class: "stale", title: "Hours since it last traded" }, `${it.age}h old`) : null),
    h("td", {}, delta(it.c2h)), h("td", {}, delta(it.cday)), h("td", {}, delta(it.cweek)),
    h("td", {}, sig(it.vol_med)), h("td", {}, times(it.volx)), h("td", {}, times(it.askx)),
    h("td", { class: "l" }, sparkline(it.spark)))));
}
function renderCats() {
  const sel = $("#cat"), keep = sel.value;
  const cats = [...new Set(state.snap.items.map((i) => i.cat))].sort();
  sel.replaceChildren(h("option", { value: "" }, "All categories"), ...cats.map((c) => h("option", { value: c }, c)));
  sel.value = cats.includes(keep) ? keep : "";
}

// ---------------------------------------------------------------- item detail + charts
const PANELS = [
  { key: "p", title: "Price", color: "var(--series-1)", height: 210, kind: "line", zero: false },
  { key: "v", title: "Value traded per hour (divine)", color: "var(--series-2)", height: 96, kind: "bar", zero: true },
  { key: "ask", title: "Units on offer", color: "var(--series-3)", height: 96, kind: "line", zero: true },
];
function niceTicks(lo, hi, n = 4) {
  const span = hi - lo || Math.abs(hi) || 1, raw = span / n;
  const mag = 10 ** Math.floor(Math.log10(raw)), f = raw / mag;
  const step = (f > 5 ? 10 : f > 2 ? 5 : f > 1 ? 2 : 1) * mag;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(v);
  return out;
}
function drawChart() {
  const d = state.detail, host = $("#chart");
  if (!d) return;
  const all = d.series, rows = state.range ? all.filter((r) => r.t > all[all.length - 1].t - state.range * 3600) : all;
  const unit = d.unit, W = Math.max(320, host.clientWidth), L = 58, R = 14;
  const t0 = rows[0].t, t1 = rows[rows.length - 1].t, n = Math.round((t1 - t0) / 3600) + 1;
  const inset = 8;                                  // keeps the first/last bar off the axis labels
  const step = (W - L - R - 2 * inset) / Math.max(n - 1, 1);
  const xOf = (t) => L + inset + ((t - t0) / 3600) * step;
  const total = PANELS.reduce((a, p) => a + p.height + 26, 0) + 20;
  const svg = s("svg", { viewBox: `0 0 ${W} ${total}`, height: total, role: "img" });
  const hairs = [], dots = [];
  let top = 0;
  for (const p of PANELS) {
    const val = (r) => (p.key === "p" ? (r.p == null ? null : r.p * unit.k) : r[p.key]);
    const vals = rows.map(val).filter((v) => v != null);
    let lo = p.zero ? 0 : Math.min(...vals), hi = Math.max(...vals, p.zero ? 1e-9 : -Infinity);
    if (!p.zero) { const padY = (hi - lo || hi * 0.1) * 0.12; lo -= padY; hi += padY; }
    const y0 = top + 22, y1 = y0 + p.height;
    const yOf = (v) => y1 - ((v - lo) / (hi - lo || 1)) * p.height;
    svg.append(s("text", { class: "title", x: L, y: top + 13 }, p.key === "p" ? `Price (${unit.note})` : p.title));
    for (const tv of niceTicks(lo, hi)) {
      svg.append(s("line", { class: tv === 0 ? "baseline" : "gridline", x1: L, x2: W - R, y1: yOf(tv), y2: yOf(tv) }),
        s("text", { class: "tick", x: L - 8, y: yOf(tv) + 4, "text-anchor": "end" }, sig(tv)));
    }
    if (p.kind === "bar") {
      const bw = Math.max(1, step - (step >= 6 ? 2 : 1));
      for (const r of rows) {
        if (!r.v) continue;
        const yy = yOf(r.v), hh = Math.max(1, y1 - yy), rad = Math.min(2, bw / 2, hh);
        svg.append(s("path", { fill: p.color, d:
          `M${xOf(r.t) - bw / 2} ${y1}v${-(hh - rad)}q0 ${-rad} ${rad} ${-rad}h${bw - 2 * rad}q${rad} 0 ${rad} ${rad}v${hh - rad}z` }));
      }
      svg.append(s("line", { class: "baseline", x1: L, x2: W - R, y1, y2: y1 }));
    } else {
      let path = "", pen = false;
      for (const r of rows) {
        const v = val(r);
        if (v == null) { pen = false; continue; }           // a gap is a gap: no trades that hour
        path += (pen ? "L" : "M") + xOf(r.t).toFixed(1) + " " + yOf(v).toFixed(1);
        pen = true;
      }
      svg.append(s("path", { class: "line", d: path, stroke: p.color }));
    }
    if (p.key === "p") {
      for (const g of d.signals.filter((g) => g.family === "price" && g.hour >= t0)) {
        const r = rows.find((r) => r.t === g.hour);
        if (!r || r.p == null) continue;
        const cx = xOf(g.hour), cy = yOf(r.p * unit.k) + (g.dir === "up" ? -12 : 12), k = g.dir === "up" ? -1 : 1;
        svg.append(s("path", { class: "mark", d: `M${cx} ${cy + 5 * k}l-5 ${-9 * k}h10z` }));
      }
    }
    const hair = s("line", { class: "cross", y1: y0, y2: y1, visibility: "hidden" });
    const dot = s("circle", { class: "pt", r: 4, fill: p.color, visibility: "hidden" });
    svg.append(hair, dot);
    hairs.push(hair); dots.push({ dot, yOf, val });
    top = y1 + 4;
  }
  const ticks = Math.min(8, Math.max(2, Math.floor((W - L - R) / 110)));
  for (let i = 0; i < ticks; i++) {
    const t = t0 + Math.round(((n - 1) * i) / (ticks - 1)) * 3600;
    svg.append(s("text", { class: "tick", x: xOf(t), y: top + 12, "text-anchor": i === 0 ? "start" : i === ticks - 1 ? "end" : "middle" },
      new Date(t * 1000).toLocaleString([], n > 60 ? { month: "short", day: "numeric", hour: "numeric" }
        : { weekday: "short", hour: "numeric" })));
  }
  host.replaceChildren(svg);

  const tip = $("#tip");
  let cur = rows.length - 1;
  function show(i, clientX, clientY) {
    cur = Math.max(0, Math.min(rows.length - 1, i));
    const r = rows[cur], cx = xOf(r.t);
    hairs.forEach((hl) => { hl.setAttribute("x1", cx); hl.setAttribute("x2", cx); hl.setAttribute("visibility", "visible"); });
    dots.forEach(({ dot, yOf, val }) => {
      const v = val(r);
      dot.setAttribute("visibility", v == null ? "hidden" : "visible");
      if (v != null) { dot.setAttribute("cx", cx); dot.setAttribute("cy", yOf(v)); }
    });
    const line = (color, label, value) => h("div", { class: "r" },
      h("span", {}, h("span", { class: "key", style: `background:${color}` }), label), h("b", {}, value));
    const hit = d.signals.find((g) => g.hour === r.t && g.family === "price");
    tip.replaceChildren(...[
      h("div", { class: "t" }, `${dayClock(r.t)} – ${clock(r.t + 3600)}`),
      line("var(--series-1)", "Price", r.p == null ? "no trades" : amount(r.p * unit.k, unit.label, 4)),
      line("var(--series-2)", "Traded", amount(r.v, "div")),
      line("var(--series-3)", "On offer", sig(r.ask)),
      hit ? h("div", { class: "sig" }, `${hit.dir === "up" ? "▲" : "▼"} Alert: ${pct(hit.pct)} vs 24h average`) : null,
    ].filter(Boolean));
    tip.hidden = false;
    const box = host.getBoundingClientRect();
    const px = clientX ?? box.left + (cx / W) * box.width, py = clientY ?? box.top + 40;
    const tw = tip.offsetWidth;
    tip.style.left = Math.min(window.innerWidth - tw - 8, px + 16 + tw > window.innerWidth ? px - tw - 16 : px + 16) + "px";
    tip.style.top = Math.max(8, py - 20) + "px";
  }
  function hide() {
    tip.hidden = true;
    hairs.forEach((hl) => hl.setAttribute("visibility", "hidden"));
    dots.forEach(({ dot }) => dot.setAttribute("visibility", "hidden"));
  }
  host.onpointermove = (e) => {
    const box = host.getBoundingClientRect();
    const t = t0 + Math.round((((e.clientX - box.left) / box.width) * W - L - inset) / step) * 3600;
    let best = 0;                                  // nearest hour that has a row
    rows.forEach((r, i) => { if (Math.abs(r.t - t) < Math.abs(rows[best].t - t)) best = i; });
    show(best, e.clientX, e.clientY);
  };
  host.onpointerleave = hide;
  host.onblur = hide;
  host.onkeydown = (e) => {
    if (e.key === "ArrowLeft") { show(cur - 1); e.preventDefault(); }
    if (e.key === "ArrowRight") { show(cur + 1); e.preventDefault(); }
  };
}
async function openDetail(id) {
  const res = await fetch(`/api/item?league=${encodeURIComponent(state.snap.league)}&id=${encodeURIComponent(id)}`);
  if (!res.ok) return;
  const d = await res.json();
  const row = state.snap.items.find((i) => i.id === id);
  const priced = d.series.filter((r) => r.p != null);
  const mid = priced.length ? priced[priced.length - 1].p : 1, u = unitFor(mid, id);
  d.unit = { ...u, note: u.label === "div" ? "divine" : `${u.label}, converted at today's rate` };
  state.detail = d;
  $("#detail-icon").src = d.icon || "";
  $("#detail-icon").style.visibility = d.icon ? "visible" : "hidden";
  $("#detail-name").textContent = d.name;
  $("#detail-meta").replaceChildren(`${d.category} · trades mostly against`, coin(d.quote), row ? ` · ${LIQ[row.liq]}` : "");
  const stat = (k, v) => h("div", { class: "tile" }, h("div", { class: "k" }, k), h("div", { class: "v" }, v));
  $("#detail-stats").replaceChildren(...(row ? [
    stat("Price", price(row.price, id)), stat("2h vs 24h avg", delta(row.c2h)), stat("24h", delta(row.cday)),
    stat("7d", delta(row.cweek)), stat("Traded / hour", amount(row.vol_med, "div")),
    stat("On offer vs norm", times(row.askx)),
  ] : []));
  $("#detail-signals").replaceChildren(...d.signals.map((g) => h("li", {},
    `${g.dir === "up" ? "▲" : "▼"} ${g.family === "supply" ? g.kind : pct(g.pct)} · ${dayClock(g.hour + 3600)}`)));
  $("#dt-price").replaceChildren("Price", coin(d.unit.label));
  $("#dt-vol").replaceChildren("Traded", coin("div"));
  $("#dt-bid").replaceChildren("Bids", coin("div"));
  $("#detail-table tbody").replaceChildren(...[...d.series].reverse().map((r) => h("tr", {},
    h("td", { class: "l" }, dayClock(r.t)), h("td", {}, r.p == null ? "–" : sig(r.p * d.unit.k, 4)),
    h("td", {}, sig(r.v)), h("td", {}, sig(r.ask)), h("td", {}, sig(r.bid)))));
  const dlg = $("#detail");
  if (!dlg.open) dlg.showModal();
  history.replaceState(null, "", "#item=" + encodeURIComponent(id));
  drawChart();
}

// ---------------------------------------------------------------- data flow
function renderAll() {
  const sel = $("#league");
  sel.replaceChildren(...state.snap.leagues.map((l) => h("option", { value: l.name }, l.name)));
  sel.value = state.snap.league;
  $("#th-vol").replaceChildren("Traded / h", coin("div"));
  renderCats(); renderTiles(); renderFeed(); renderArb(); renderTable(); renderStatus();
}
async function load({ announce = false } = {}) {
  const url = "/api/snapshot" + (state.league ? `?league=${encodeURIComponent(state.league)}` : "");
  const res = await fetch(url);
  const body = await res.json();
  if (body.status) state.status = body.status;
  if (!res.ok) { renderStatus(); return; }
  const previous = state.snap && state.snap.league === body.league ? state.snap.hour : null;
  state.snap = body;
  state.league = body.league;
  if (previous != null && body.hour > previous) {
    state.freshHour = body.hour;
    if (announce) {
      const n = body.signals.filter((x) => x.hour === body.hour && x.family === "price" && x.sev === 3).length;
      toast(`New hour in: ${n} deep-market move${n === 1 ? "" : "s"}`);
    }
  }
  renderAll();
  if (state.detail && $("#detail").open) openDetail(state.detail.id);
}
function toast(text) {
  const el = $("#toast");
  el.textContent = text; el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 6000);
}
function connect() {
  const es = new EventSource("/api/stream");
  es.addEventListener("status", (e) => {
    const was = state.status && state.status.state;
    state.status = JSON.parse(e.data);
    renderStatus();
    if (!state.snap || (was && was !== "live" && state.status.state === "live")) load();
  });
  es.addEventListener("digest", () => load({ announce: true }));
  es.onerror = () => {
    state.status = { state: "offline" }; renderStatus();
    // A dropped connection reconnects on its own. A refused one (stream limit, restart
    // behind a proxy) is closed for good, so try again later and refresh by hand meanwhile.
    if (es.readyState === EventSource.CLOSED) { es.close(); setTimeout(() => { load(); connect(); }, 30000); }
  };
}

document.querySelectorAll("[data-feed]").forEach((b) => b.addEventListener("click", () => {
  state.feed = b.dataset.feed;
  document.querySelectorAll("[data-feed]").forEach((x) => x.classList.toggle("on", x === b));
  renderFeed();
}));
document.querySelectorAll("[data-range]").forEach((b) => b.addEventListener("click", () => {
  state.range = Number(b.dataset.range);
  document.querySelectorAll("[data-range]").forEach((x) => x.classList.toggle("on", x === b));
  drawChart();
}));
document.querySelectorAll("#market th[data-sort]").forEach((th) => th.addEventListener("click", () => {
  const key = th.dataset.sort;
  state.sort = { key, dir: state.sort.key === key ? -state.sort.dir : key === "name" ? 1 : -1 };
  renderTable();
}));
["#q", "#cat", "#liq"].forEach((id) => $(id).addEventListener("input", renderTable));
$("#league").addEventListener("change", (e) => {
  state.league = e.target.value;
  history.replaceState(null, "", "?league=" + encodeURIComponent(state.league));
  load();
});
$("#detail-close").addEventListener("click", () => $("#detail").close());
$("#detail").addEventListener("close", () => {
  state.detail = null; $("#tip").hidden = true;
  history.replaceState(null, "", location.pathname + location.search);
});
window.addEventListener("resize", () => state.detail && drawChart());
setInterval(renderStatus, 1000);

load().then(() => {
  const m = location.hash.match(/^#item=(.+)$/);
  if (m && state.snap) openDetail(decodeURIComponent(m[1]));
});
connect();
