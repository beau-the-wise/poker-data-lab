// Interactive charts for the stakes-ladder report (embedded by tools/ladder_sims.R; no libraries, works offline).
// Per game: scenario buttons, a running-total chart and a stake-mix chart that share one zoomable x axis.
//   hover: values at that point (+ the individual run under the cursor) · wheel: zoom · drag: pan · double-click: reset
// x axis in two zones, as in the static images: position 0-1 = your history to scale, 1-4 = the projections on a
// square-root scale (so +1k, +5k and +10k all get room).
(function () {
  "use strict";
  const DATA = window.LADDER_DATA;
  if (!DATA) return;
  // blue = winning, red = losing (colorblind-safe pair); uncertainty is neutral grey, stakes are violet (set in R)
  const C = { ink: "#0b0b0b", ink2: "#52514e", muted: "#898781", grid: "#e1e0d9", axis: "#c3c2b7", surface: "#fcfcfb",
              band90: "#ebeae5", band50: "#d3d2ca", line: "#6f6e69", path: "#a9a8a1",       // middle run: dashed
              win: "#2a78d6", loss: "#e34948", winText: "#1c5cab", lossText: "#c62f2f" };
  // The running-total data is drawn twice, clipped to each side of $0: everything above is blue, below is red.
  // Line style says what it is (thick solid = your real results, dashed = middle run, thin = one run).
  const SIDE = {
    win:  { b90: "#dde9f8", b50: "#a9c8ee", path: "#7ea8df", mid: "#2a78d6", hist: "#174f94", hot: "#0d366b" },
    loss: { b90: "#fadfde", b50: "#f1adac", path: "#e98f8e", mid: "#e34948", hist: "#a82a29", hot: "#6e1a1a" } };
  const MONEY = [-1e6, -250000, -100000, -25000, -10000, -2500, -1000, -250, -100, 0, 100, 250, 1000, 2500, 10000,
                 25000, 100000, 250000, 1e6];
  const NS = "http://www.w3.org/2000/svg";

  // ---- formatting -----------------------------------------------------------------------------------------------
  const money = (v, cents) => {
    const a = Math.abs(v), d = cents || a < 10 ? 2 : 0;
    return (v < 0 ? "−$" : "$") + a.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  };
  const signed = v => (v >= 0 ? "+" : "") + money(v);
  // a win/loss value: ▲ blue above zero, ▼ red below (the arrow carries the meaning without color)
  const wl = (v, text) => v > 0 ? `<span style="color:${C.winText};font-weight:600">▲ ${text}</span>`
                        : v < 0 ? `<span style="color:${C.lossText};font-weight:600">▼ ${text}</span>` : text;
  const tickMoney = v => (v < 0 ? "−$" : "$") + Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: Number.isInteger(v) ? 0 : 2 });
  const perUnit = v => (v >= 0 ? "+" : "−") + "$" + Math.abs(v).toFixed(Math.abs(v) < 0.1 ? 4 : 2);
  const num = v => Math.round(v).toLocaleString("en-US");
  const kfmt = v => v >= 1000 ? (+(v / 1000).toFixed(v % 1000 ? 1 : 0)) + "k" : String(Math.round(v));
  const pct = v => Math.round(v * 100) + "%";
  function niceStep(span, target) {
    const raw = span / target, p = Math.pow(10, Math.floor(Math.log10(raw))), m = raw / p;
    return (m < 1.5 ? 1 : m < 3.5 ? 2 : m < 7.5 ? 5 : 10) * p;
  }
  function el(tag, attrs, parent) {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function html(tag, cls, parent, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  }
  function nearest(arr, v) {                     // index of the closest value in a sorted array
    let lo = 0, hi = arr.length - 1;
    while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (arr[mid] < v) lo = mid; else hi = mid; }
    return Math.abs(arr[lo] - v) <= Math.abs(arr[hi] - v) ? lo : hi;
  }

  const tip = html("div", "tip", document.body);
  function showTip(e, content) {
    tip.innerHTML = content; tip.style.display = "block";
    const w = tip.offsetWidth, h = tip.offsetHeight, pad = 16;
    let x = e.clientX + pad, y = e.clientY + pad;
    if (x + w > window.innerWidth - 8) x = e.clientX - w - pad;
    if (y + h > window.innerHeight - 8) y = e.clientY - h - pad;
    tip.style.left = Math.max(8, x) + "px"; tip.style.top = Math.max(8, y) + "px";
  }
  const hideTip = () => { tip.style.display = "none"; };

  // ---- one game ---------------------------------------------------------------------------------------------------
  function Game(root, g) {
    const st = { scen: 0, v0: 0, v1: 4, hover: null };
    // the real history can differ by scenario ("without your 3 biggest scores" leaves them out of your line too)
    let H, now, histP, off;
    const posH = u => u / now, posP = s => 1 + 3 * Math.sqrt(s / g.cmax);
    const sAt = p => g.cmax * Math.pow(Math.max(0, p - 1) / 3, 2);
    const projP = g.scen[0].x.map(posP);
    function sync() {
      H = g.scen[st.scen].hist || g.hist;
      now = H.x[H.x.length - 1];
      histP = H.x.map(posH);
      off = H.total[H.total.length - 1] - g.start;
    }
    sync();
    const unitCap = g.units[0].toUpperCase() + g.units.slice(1);
    const weeks = s => {
      const h = s * g.hoursPerUnit, a = h / g.hoursPerWeek[1], b = h / g.hoursPerWeek[0];
      return b < 1 ? "under a week" : b < 10 ? `${a.toFixed(1)}–${b.toFixed(1)} weeks` : `${Math.round(a)}–${Math.round(b)} weeks`;
    };

    // controls
    const ctr = html("div", "controls", root);
    const scenBtns = g.scen.map((sc, i) => {
      const b = html("button", null, ctr, sc.name);
      b.onclick = () => { st.scen = i; st.hover = null; hideTip(); redraw(); };
      return b;
    });
    html("span", "sep", ctr);
    [["Your history", 0, 1.08], ["Next " + kfmt(g.checkpoints[0]), 0.9, posP(g.checkpoints[0]) + 0.05], ["Everything", 0, 4]]
      .forEach(([label, a, b]) => { const btn = html("button", null, ctr, label); btn.onclick = () => { st.v0 = a; st.v1 = b; st.hover = null; hideTip(); redraw(); }; });

    const bank = makeChart("Running total: your real results, then 1,000 simulated futures from today", 340, drawBank, tipBank);
    const legB = bank.legend;
    const two = (k, css) => `<i class="ln" style="${css(SIDE.win[k])};margin-right:2px"></i><i class="ln" style="${css(SIDE.loss[k])}"></i>`;
    const solid = c => `background:${c};height:4px`, dash = c => `background:repeating-linear-gradient(90deg,${c} 0 5px,transparent 5px 8px)`;
    legB.innerHTML = `<span><b style="color:${C.winText}">▲ blue = above $0</b> · <b style="color:${C.lossText}">▼ red = below $0</b></span>` +
      `<span>${two("hist", solid)}your real results</span><span>${two("mid", dash)}middle run</span>` +
      `<span><i style="background:${SIDE.win.b50};margin-right:2px"></i><i style="background:${SIDE.loss.b50}"></i>middle 50% of runs</span>` +
      `<span><i style="background:${SIDE.win.b90};margin-right:2px"></i><i style="background:${SIDE.loss.b90}"></i>90% of runs</span>` +
      `<span>${two("path", c => `background:${c}`)}individual runs (hover one)</span>`;
    const mix = makeChart(`Which stake: what you really played (last ${g.window}), then where the runs are`, 210, drawMix, tipMix);
    mix.legend.innerHTML = g.stakes.concat(["Busted"]).map(s => `<span><i style="background:${g.colors[s]}"></i>${s}</span>`).join("");
    html("div", "hint", root, "Hover for details · scroll on a chart to zoom · drag to pan · double-click to reset");

    function makeChart(title, height, draw, tipFn) {
      html("div", "chart-title", root, title);
      const legend = html("div", "legend", root);
      const box = html("div", "chart", root);
      const svg = el("svg", { height, role: "img", "aria-label": title }, box);
      const ch = { svg, box, legend, height, draw, tipFn, m: { l: 74, r: 16, t: 8, b: 40 } };
      ch.pAt = clientX => {
        const r = svg.getBoundingClientRect(), iw = r.width - ch.m.l - ch.m.r;
        return st.v0 + (clientX - r.left - ch.m.l) / iw * (st.v1 - st.v0);
      };
      let drag = null;
      svg.addEventListener("wheel", e => {
        e.preventDefault();
        const p = Math.min(Math.max(ch.pAt(e.clientX), st.v0), st.v1), f = e.deltaY > 0 ? 1.25 : 0.8;
        let a = p - (p - st.v0) * f, b = p + (st.v1 - p) * f;
        if (b - a < 0.02) return;
        if (b - a > 4) { a = 0; b = 4; }
        if (a < 0) { b -= a; a = 0; }
        if (b > 4) { a -= b - 4; b = 4; }
        st.v0 = Math.max(0, a); st.v1 = Math.min(4, b); redraw(); ch.move(e);
      }, { passive: false });
      svg.addEventListener("pointerdown", e => { drag = { x: e.clientX, v0: st.v0, v1: st.v1 }; svg.setPointerCapture(e.pointerId); });
      svg.addEventListener("pointerup", () => { drag = null; svg.classList.remove("dragging"); });
      svg.addEventListener("dblclick", () => { st.v0 = 0; st.v1 = 4; redraw(); });
      svg.addEventListener("pointerleave", () => { if (!drag) { st.hover = null; hideTip(); redraw(); } });
      ch.move = e => {
        const r = svg.getBoundingClientRect(), iw = r.width - ch.m.l - ch.m.r;
        if (drag) {
          svg.classList.add("dragging");
          const span = drag.v1 - drag.v0; let a = drag.v0 - (e.clientX - drag.x) / iw * span;
          a = Math.min(Math.max(0, a), 4 - span); st.v0 = a; st.v1 = a + span; hideTip(); redraw(); return;
        }
        const p = ch.pAt(e.clientX);
        if (p < st.v0 || p > st.v1) { hideTip(); return; }
        const content = tipFn(p, e.clientY - r.top, ch);
        redraw();
        if (content) showTip(e, content); else hideTip();
      };
      svg.addEventListener("pointermove", ch.move);
      return ch;
    }

    function frame(ch) {
      const svg = ch.svg; while (svg.firstChild) svg.removeChild(svg.firstChild);
      const W = ch.box.clientWidth || 900, Hpx = ch.height, m = ch.m;
      svg.setAttribute("viewBox", `0 0 ${W} ${Hpx}`); svg.setAttribute("width", W);
      const iw = W - m.l - m.r, ih = Hpx - m.t - m.b;
      ch.X = p => m.l + (p - st.v0) / (st.v1 - st.v0) * iw;
      ch.iw = iw; ch.ih = ih;
      const id = "clip-" + g.id + "-" + Hpx;
      el("rect", { x: m.l, y: m.t, width: iw, height: ih }, el("clipPath", { id }, el("defs", {}, svg)));
      const plot = el("g", { "clip-path": `url(#${id})` });
      return { svg, W, H: Hpx, m, iw, ih, plot };
    }

    function xAxis(ch, f) {
      const cands = [{ p: 1, label: "today", sub: num(now), prio: 0 }];
      if (st.v0 < 1) {
        const u0 = Math.max(0, st.v0 * now), u1 = Math.min(now, st.v1 * now), step = niceStep(Math.max(u1 - u0, 1), 4);
        for (let u = Math.ceil(u0 / step) * step; u <= u1; u += step)
          if (u > 0 && Math.abs(u - now) > step * 0.4) cands.push({ p: posH(u), label: num(u), prio: 2 });
      }
      if (st.v1 > 1) {
        const s0 = sAt(Math.max(1, st.v0)), s1 = sAt(st.v1), step = niceStep(Math.max(s1 - s0, 1), 4);
        g.checkpoints.forEach(c => { if (c >= s0 && c <= s1) cands.push({ p: posP(c), label: "+" + kfmt(c), prio: 1 }); });
        for (let s = Math.ceil(s0 / step) * step; s <= s1; s += step) if (s > 0) cands.push({ p: posP(s), label: "+" + kfmt(s), prio: 3 });
      }
      const placed = [];
      cands.filter(c => c.p >= st.v0 && c.p <= st.v1).sort((a, b) => a.prio - b.prio).forEach(c => {
        const x = ch.X(c.p);
        if (placed.every(q => Math.abs(q.x - x) > 58)) placed.push({ x, c });
      });
      placed.forEach(({ x, c }) => {
        el("line", { x1: x, x2: x, y1: f.m.t, y2: f.m.t + f.ih, stroke: C.grid, "stroke-width": 1 }, f.svg);
        const t = el("text", { x, y: f.H - f.m.b + 16, "text-anchor": "middle", fill: C.muted, "font-size": 11 }, f.svg);
        t.textContent = c.label;
        if (c.sub) { const t2 = el("text", { x, y: f.H - f.m.b + 29, "text-anchor": "middle", fill: C.muted, "font-size": 11 }, f.svg); t2.textContent = c.sub; }
      });
    }

    const line = (pts, attrs, parent) => el("polyline", Object.assign({ points: pts.map(q => q[0].toFixed(1) + "," + q[1].toFixed(1)).join(" "), fill: "none" }, attrs), parent);
    const area = (top, bottom, attrs, parent) => el("polygon", Object.assign({ points: top.concat(bottom.slice().reverse()).map(q => q[0].toFixed(1) + "," + q[1].toFixed(1)).join(" ") }, attrs), parent);
    const visible = p => p >= st.v0 - 0.05 && p <= st.v1 + 0.05;

    // ---- running total ----
    function drawBank(ch) {
      const f = frame(ch), sc = g.scen[st.scen];
      let lo = Infinity, hi = -Infinity;
      const see = (p, y) => { if (visible(p) && isFinite(y)) { if (y < lo) lo = y; if (y > hi) hi = y; } };
      histP.forEach((p, i) => see(p, H.total[i]));
      projP.forEach((p, i) => { see(p, sc.q05[i] + off); see(p, sc.q95[i] + off); sc.paths.forEach(r => see(p, r.y[i] + off)); });
      if (lo === Infinity) { lo = -1; hi = 1; }
      const T = y => Math.asinh(y / g.sigma);
      let t0 = T(lo), t1 = T(hi);
      if (t1 - t0 < 0.4) { const c = (t0 + t1) / 2; t0 = c - 0.2; t1 = c + 0.2; }
      const pad = (t1 - t0) * 0.06; t0 -= pad; t1 += pad;
      const Y = y => f.m.t + (1 - (T(y) - t0) / (t1 - t0)) * f.ih;
      ch.Y = Y;
      let ticks = MONEY.filter(v => T(v) >= t0 && T(v) <= t1);
      if (ticks.length < 4) {
        const a = g.sigma * Math.sinh(t0), b = g.sigma * Math.sinh(t1), step = niceStep(b - a, 4);
        for (let v = Math.ceil(a / step) * step; v <= b; v += step) ticks.push(+v.toFixed(2));
      }
      const yt = []; ticks.sort((a, b) => a - b).forEach(v => { const y = Y(v); if (yt.every(q => Math.abs(q - y) > 16)) { yt.push(y);
        el("line", { x1: f.m.l, x2: f.W - f.m.r, y1: y, y2: y, stroke: C.grid, "stroke-width": 1 }, f.svg);
        const t = el("text", { x: f.m.l - 8, y: y + 4, "text-anchor": "end", fill: C.muted, "font-size": 11 }, f.svg); t.textContent = tickMoney(v); } });
      xAxis(ch, f);
      f.svg.appendChild(f.plot);
      // every data mark is drawn twice, clipped to each side of $0: blue above (winning), red below (losing)
      const y0 = Math.min(Math.max(Y(0), f.m.t), f.m.t + f.ih);
      const defs = f.svg.querySelector("defs");
      const sideClip = (id, y, h) => { el("rect", { x: f.m.l, y, width: f.iw, height: Math.max(0, h) }, el("clipPath", { id }, defs)); return `url(#${id})`; };
      const layers = { win: el("g", { "clip-path": sideClip(`above-${g.id}`, f.m.t, y0 - f.m.t) }, f.plot),
                       loss: el("g", { "clip-path": sideClip(`below-${g.id}`, y0, f.m.t + f.ih - y0) }, f.plot) };
      const P = (p, y) => [ch.X(p), Y(y)];
      const idx = projP.map((p, i) => i).filter(i => visible(projP[i]) || (i > 0 && visible(projP[i - 1])) || (i < projP.length - 1 && visible(projP[i + 1])));
      const histPts = histP.map((p, i) => P(p, H.total[i]));
      for (const side of ["win", "loss"]) {
        const S = SIDE[side], L = layers[side];
        if (idx.length) {
          area(idx.map(i => P(projP[i], sc.q95[i] + off)), idx.map(i => P(projP[i], sc.q05[i] + off)), { fill: S.b90 }, L);
          area(idx.map(i => P(projP[i], sc.q75[i] + off)), idx.map(i => P(projP[i], sc.q25[i] + off)), { fill: S.b50 }, L);
          sc.paths.forEach(r => {
            const hot = st.hover && st.hover.run === r.run;
            line(idx.map(i => P(projP[i], r.y[i] + off)), { stroke: hot ? S.hot : S.path, "stroke-width": hot ? 2.2 : 0.8, opacity: hot ? 1 : 0.7 }, L);
          });
          line(idx.map(i => P(projP[i], sc.q50[i] + off)), { stroke: S.mid, "stroke-width": 2.4, "stroke-dasharray": "6 4" }, L);
        }
        line(histPts, { stroke: S.hist, "stroke-width": 2.2 }, L);
      }
      // the hovered run on top of everything, so it isn't hidden under the others
      const hotRun = st.hover && st.hover.run && sc.paths.find(r => r.run === st.hover.run);
      if (hotRun && idx.length) for (const side of ["win", "loss"])
        line(idx.map(i => P(projP[i], hotRun.y[i] + off)), { stroke: SIDE[side].hot, "stroke-width": 2.2 }, layers[side]);
      if (y0 > f.m.t && y0 < f.m.t + f.ih) {
        el("line", { x1: f.m.l, x2: f.m.l + f.iw, y1: y0, y2: y0, stroke: C.ink2, "stroke-width": 1 }, f.plot);
        [["▲ winning", y0 - 6, C.winText], ["▼ losing", y0 + 14, C.lossText]].forEach(([txt, y, col]) => {
          const t = el("text", { x: f.m.l + f.iw - 6, y, "text-anchor": "end", fill: col, "font-size": 11, "font-weight": 600,
                                 stroke: C.surface, "stroke-width": 3, "paint-order": "stroke" }, f.plot);
          t.textContent = txt;
        });
      }
      if (visible(1)) el("line", { x1: ch.X(1), x2: ch.X(1), y1: f.m.t, y2: f.m.t + f.ih, stroke: C.ink2, "stroke-dasharray": "4 3" }, f.plot);
      if (st.hover && st.hover.p != null) {
        const x = ch.X(st.hover.p);
        el("line", { x1: x, x2: x, y1: f.m.t, y2: f.m.t + f.ih, stroke: C.ink2, "stroke-width": 1, opacity: 0.6 }, f.plot);
        (st.hover.dots || []).forEach(([y, kind]) => el("circle", { cx: x, cy: Y(y), r: 4.5, fill: SIDE[y >= 0 ? "win" : "loss"][kind],
                                                                    stroke: C.surface, "stroke-width": 2 }, f.plot));
      }
    }

    function tipBank(p, py, ch) {
      const sc = g.scen[st.scen];
      if (p <= 1) {
        const i = nearest(histP, p), u = H.x[i], tot = H.total[i];
        st.hover = { p: histP[i], dots: [[tot, "hist"]] };
        let s = `<b>${g.unit[0].toUpperCase() + g.unit.slice(1)} ${num(u)} of ${num(now)}</b> <span class="mut">· your real results</span>` +
          `<div class="row"><span>Running total</span><b>${wl(tot, money(tot))}</b></div>` +
          `<div class="row"><span>Per ${g.unit} so far</span><span>${wl(tot, perUnit(tot / u))}</span></div>`;
        if (g.unit === "hand") s += `<div class="row"><span>Per 100 hands so far</span><span>${wl(tot, perUnit(100 * tot / u))}</span></div>`;
        if (H.buyin) s += `<div class="row"><span>This tournament</span><span>$${(+H.buyin[i]).toFixed(2)} buy-in · ${wl(H.net[i], signed(H.net[i]))}</span></div>`;
        return s;
      }
      const i = nearest(projP, p), sx = sc.x[i];
      // the individual run closest to the cursor
      let best = null, bd = Infinity;
      sc.paths.forEach(r => { const d = Math.abs(ch.Y(r.y[i] + off) - py); if (d < bd) { bd = d; best = r; } });
      const hot = best && bd < 26 ? best : null;
      st.hover = { p: projP[i], run: hot ? hot.run : null, dots: [[sc.q50[i] + off, "mid"]].concat(hot ? [[hot.y[i] + off, "hot"]] : []) };
      let s = `<b>+${num(sx)} ${g.units} from today</b> <span class="mut">(${g.unit} ${num(now + sx)} · ${weeks(sx)})</span>` +
        `<div class="mut">${sc.name}</div>` +
        `<div class="row"><span>Middle run</span><b>${wl(sc.q50[i] + off, money(sc.q50[i] + off))}</b></div>` +
        `<div class="row"><span>Middle 50%</span><span>${money(sc.q25[i] + off)} to ${money(sc.q75[i] + off)}</span></div>` +
        `<div class="row"><span>90% of runs</span><span>${money(sc.q05[i] + off)} to ${money(sc.q95[i] + off)}</span></div>`;
      if (hot) {
        const gain = hot.y[i] - g.start, lv = hot.lv[i];
        s += `<div style="margin-top:6px"><b>Run #${hot.run}</b> <span class="mut">(under your cursor)</span></div>` +
          `<div class="row"><span>Running total</span><b>${wl(hot.y[i] + off, money(hot.y[i] + off))}</b></div>` +
          `<div class="row"><span>Since today</span><span>${wl(gain, signed(gain))}</span></div>` +
          `<div class="row"><span>Per ${g.unit} since today</span><span>${wl(gain, perUnit(gain / sx))}</span></div>` +
          (g.unit === "hand" ? `<div class="row"><span>Per 100 hands</span><span>${wl(gain, perUnit(100 * gain / sx))}</span></div>` : "") +
          `<div class="row"><span>Bankroll / stake</span><span>${lv === 0 ? "busted" : money(hot.y[i]) + " · " + g.stakes[g.stakes.length - Object.keys(sc.mix).length + lv]}</span></div>`;
      } else s += `<div class="mut" style="margin-top:4px">Point at a grey line to see one run</div>`;
      return s;
    }

    // ---- stake mix ----
    function drawMix(ch) {
      const f = frame(ch), sc = g.scen[st.scen];
      const Y = v => f.m.t + (1 - v) * f.ih;
      [0, 0.25, 0.5, 0.75, 1].forEach(v => {
        el("line", { x1: f.m.l, x2: f.W - f.m.r, y1: Y(v), y2: Y(v), stroke: C.grid }, f.svg);
        const t = el("text", { x: f.m.l - 8, y: Y(v) + 4, "text-anchor": "end", fill: C.muted, "font-size": 11 }, f.svg); t.textContent = pct(v);
      });
      xAxis(ch, f);
      f.svg.appendChild(f.plot);
      const stack = (keys, xs, series) => {               // lowest stake at the bottom, busted on top
        let base = xs.map(() => 0);
        keys.forEach(k => {
          const v = series[k]; if (!v) return;
          const top = base.map((b, i) => b + v[i]);
          area(xs.map((p, i) => [ch.X(p), Y(top[i])]), xs.map((p, i) => [ch.X(p), Y(base[i])]), { fill: g.colors[k] }, f.plot);
          base = top;
        });
      };
      stack(g.stakes, histP, H.mix);
      stack(g.stakes.concat(["Busted"]), projP, sc.mix);
      if (visible(1)) el("line", { x1: ch.X(1), x2: ch.X(1), y1: f.m.t, y2: f.m.t + f.ih, stroke: C.ink2, "stroke-dasharray": "4 3" }, f.plot);
      if (st.hover && st.hover.p != null) {
        const x = ch.X(st.hover.p);
        el("line", { x1: x, x2: x, y1: f.m.t, y2: f.m.t + f.ih, stroke: C.ink, "stroke-width": 1, opacity: 0.6 }, f.plot);
      }
    }

    function tipMix(p) {
      const sc = g.scen[st.scen], hist = p <= 1;
      const i = hist ? nearest(histP, p) : nearest(projP, p);
      st.hover = { p: hist ? histP[i] : projP[i] };
      const series = hist ? H.mix : sc.mix;
      const keys = (hist ? g.stakes : g.stakes.concat(["Busted"])).slice().reverse().filter(k => series[k] && series[k][i] >= 0.005);
      const head = hist ? `<b>${g.unit[0].toUpperCase() + g.unit.slice(1)} ${num(H.x[i])} of ${num(now)}</b> <span class="mut">· you played (last ${g.window})</span>`
                        : `<b>+${num(sc.x[i])} ${g.units} from today</b> <span class="mut">· share of the 1,000 runs</span><div class="mut">${sc.name}</div>`;
      return head + keys.map(k => `<div class="row"><span><i style="background:${g.colors[k]}"></i>${k}</span><span>${pct(series[k][i])}</span></div>`).join("");
    }

    function redraw() {
      sync();
      scenBtns.forEach((b, i) => b.setAttribute("aria-pressed", i === st.scen));
      bank.draw(bank); mix.draw(mix);
    }
    window.addEventListener("resize", redraw);
    redraw();
  }

  // ---- timing: volume from today against calendar weeks, as a band from short to long playing days -------------------
  function TimingChart(root, t, spec) {
    const card = html("div", "game", root);
    html("div", "chart-title", card, t.title);
    const leg = html("div", "legend", card);
    const [hLo, hHi] = spec.hoursPerDay, dpw = spec.daysPerWeek;
    const fastW = t.perHour * hHi * dpw, slowW = t.perHour * hLo * dpw;      // volume per week
    leg.innerHTML = `<span><i class="ln" style="background:${C.line}"></i>${hHi}-hour days</span>` +
      `<span><i class="ln" style="background:repeating-linear-gradient(90deg,${C.line} 0 4px,transparent 4px 7px)"></i>${hLo}-hour days</span>` +
      `<span><i style="background:${C.band90}"></i>in between</span>`;
    const box = html("div", "chart", card);
    const svg = el("svg", { height: 260, role: "img", "aria-label": t.title + ": volume from today by week" }, box);
    const today = new Date(spec.today + "T00:00:00");
    const date = w => new Date(today.getTime() + w * 7 * 864e5).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
    const span = (a, b) => {
      if (b >= 1) return b < 10 ? `${a.toFixed(1)}–${b.toFixed(1)} weeks` : `${Math.round(a)}–${Math.round(b)} weeks`;
      const d0 = Math.ceil(a * dpw - 1e-9), d1 = Math.ceil(b * dpw - 1e-9);           // playing days, as in the table
      return d0 === d1 ? `${d0} playing day${d0 > 1 ? "s" : ""}` : `${d0}–${d1} playing days`;
    };
    const top = Math.max(...t.milestones), wMax = top / slowW * 1.04, yMax = top * 1.08;
    let hoverW = null, geo = null;

    function draw() {
      while (svg.firstChild) svg.removeChild(svg.firstChild);
      const W = box.clientWidth || 600, H = 260, m = { l: 58, r: 14, t: 10, b: 38 }, iw = W - m.l - m.r, ih = H - m.t - m.b;
      svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("width", W);
      const X = w => m.l + w / wMax * iw, Y = v => m.t + (1 - v / yMax) * ih;
      geo = { m, iw, X };
      const step = niceStep(wMax, 5);
      for (let w = 0; w <= wMax; w += step) {
        el("line", { x1: X(w), x2: X(w), y1: m.t, y2: m.t + ih, stroke: C.grid }, svg);
        const tx = el("text", { x: X(w), y: H - m.b + 16, "text-anchor": "middle", fill: C.muted, "font-size": 11 }, svg);
        tx.textContent = w === 0 ? "today" : num(w) + (w === step ? " wk" : "");
      }
      const xl = el("text", { x: m.l + iw / 2, y: H - 4, "text-anchor": "middle", fill: C.ink2, "font-size": 11 }, svg);
      xl.textContent = "weeks from today";
      el("line", { x1: m.l, x2: m.l + iw, y1: Y(0), y2: Y(0), stroke: C.axis }, svg);
      const ws = []; for (let i = 0; i <= 120; i++) ws.push(wMax * i / 120);
      const pts = arr => arr.map(q => q[0].toFixed(1) + "," + q[1].toFixed(1)).join(" ");
      const fast = ws.map(w => [X(Math.min(w, yMax / fastW)), Y(Math.min(w * fastW, yMax))]), slow = ws.map(w => [X(w), Y(w * slowW)]);
      el("polygon", { points: pts(fast.concat(slow.slice().reverse())), fill: C.band90 }, svg);
      el("polyline", { points: pts(fast), fill: "none", stroke: C.line, "stroke-width": 2 }, svg);
      el("polyline", { points: pts(slow), fill: "none", stroke: C.line, "stroke-width": 2, "stroke-dasharray": "5 4" }, svg);
      // milestones: a bracket from the 6-hour-day week to the 4-hour-day week, labelled with the range
      const labelled = [];                                  // biggest first; skip labels that would collide
      t.milestones.slice().sort((p, q) => q - p).forEach(v => {
        const a = v / fastW, b = v / slowW, y = Y(v);
        el("line", { x1: m.l, x2: m.l + iw, y1: y, y2: y, stroke: C.grid, "stroke-dasharray": "2 3" }, svg);
        el("line", { x1: X(a), x2: X(b), y1: y, y2: y, stroke: C.ink, "stroke-width": 2 }, svg);
        [a, b].forEach(w => el("circle", { cx: X(w), cy: y, r: 4, fill: C.ink, stroke: C.surface, "stroke-width": 1.5 }, svg));
        if (labelled.some(q => Math.abs(q - y) < 15)) return;
        labelled.push(y);
        const ly = el("text", { x: m.l - 8, y: y + 4, "text-anchor": "end", fill: C.muted, "font-size": 11 }, svg); ly.textContent = "+" + kfmt(v);
        const lab = span(a, b), right = X(b) + 8 + lab.length * 6.2 < m.l + iw;
        const tl = el("text", { x: right ? X(b) + 8 : X(a) - 8, y: y + 4, "text-anchor": right ? "start" : "end", fill: C.ink, "font-size": 11.5, "font-weight": 600 }, svg);
        tl.textContent = lab;
      });
      if (hoverW != null) el("line", { x1: X(hoverW), x2: X(hoverW), y1: m.t, y2: m.t + ih, stroke: C.ink2, opacity: 0.6 }, svg);
    }

    svg.addEventListener("pointermove", e => {
      const r = svg.getBoundingClientRect(), w = (e.clientX - r.left - geo.m.l) / geo.iw * wMax;
      if (w < 0 || w > wMax) { hoverW = null; hideTip(); draw(); return; }
      hoverW = w; draw();
      const nextUp = t.milestones.find(v => v > w * slowW);
      showTip(e, `<b>${w < 1 ? (w * dpw).toFixed(1) + " playing days" : w.toFixed(1) + " weeks"} from today</b> <span class="mut">(${date(w)})</span>` +
        `<div class="row"><span>Hours played</span><span>${num(w * hLo * dpw)}–${num(w * hHi * dpw)}</span></div>` +
        `<div class="row"><span>${hHi}-hour days</span><b>+${num(w * fastW)} ${t.units}</b></div>` +
        `<div class="row"><span>${hLo}-hour days</span><b>+${num(w * slowW)} ${t.units}</b></div>` +
        (nextUp ? `<div class="mut" style="margin-top:4px">+${kfmt(nextUp)} reached ${span(nextUp / fastW, nextUp / slowW)} from today (${date(nextUp / fastW)} – ${date(nextUp / slowW)})</div>` : ""));
    });
    svg.addEventListener("pointerleave", () => { hoverW = null; hideTip(); draw(); });
    window.addEventListener("resize", draw);
    draw();
  }

  const timingRoot = document.getElementById("timing");
  if (timingRoot && DATA.timing) DATA.timing.games.forEach(t => TimingChart(timingRoot, t, DATA.timing));
  DATA.games.forEach(g => { const root = document.getElementById("game-" + g.id); if (root) Game(root, g); });
})();
