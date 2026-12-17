"use strict";
/* Playbook stage: plays the original upright on a canvas and draws the ball tracer, bounce rings and a mini
   bounce map live. Also: marking the table corners, the ball-tracking panel and the big bounce maps.
   Uses $, esc, fmt, api from app.js and PB / pbVid / nm from playbook.js. */

let TRK = null, TRK_FLAT = null;
const FX_COLORS = {lime: "#CFD661", sky: "#53A2C7", white: "#FFFFFF", orange: "#FF8A3D", pink: "#FF5FA2"};
const FX_LEN = {short: 0.18, medium: 0.35, long: 0.6};
const PCOL = {a: "#53A2C7", b: "#CFD661"};
const TABLE_L = 274, TABLE_W = 152.5;
const FX_KEY = "rallix.fx";
let FX = (() => { try { return {tracer: true, rings: true, map: true, color: "lime", len: "medium", ...JSON.parse(localStorage.getItem(FX_KEY) || "{}")}; }
                  catch { return {tracer: true, rings: true, map: true, color: "lime", len: "medium"}; } })();
const saveFx = () => { try { localStorage.setItem(FX_KEY, JSON.stringify(FX)); } catch {} };
let ST = {raf: 0, calib: null, bg: null, W: 16, H: 9, rot: 0, drag: -1, edit: false};

const ICON = {
  play: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 4.5v15l12-7.5z" fill="currentColor"/></svg>',
  pause: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4h4v16H6zM14 4h4v16h-4z" fill="currentColor"/></svg>',
  vol: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9h4l5-4v14l-5-4H4z" fill="currentColor"/><path d="M16 8.5a5 5 0 0 1 0 7M18.5 6a8.5 8.5 0 0 1 0 12" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round"/></svg>',
  mute: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9h4l5-4v14l-5-4H4z" fill="currentColor"/><path d="M17 9l5 6M22 9l-5 6" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
  full: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5" stroke="currentColor" stroke-width="2.2" fill="none" stroke-linecap="round"/></svg>',
};

function stageHtml(id) {
  return `<div class="pbstage" id="pb-stage">
      <canvas id="pb-canvas" role="img" aria-label="Match video"></canvas>
      <video id="pbv" preload="auto" playsinline src="/api/videos/${id}/original"></video>
      <div class="calib-bar" id="calib-bar" hidden></div>
      <p class="stage-msg" id="stage-msg" hidden></p>
      <div class="ctrls">
        <button class="cb" id="sc-play" aria-label="Play">${ICON.play}</button>
        <span class="time" id="sc-time">0:00 / 0:00</span>
        <input type="range" id="sc-seek" min="0" max="1000" value="0" step="1" aria-label="Seek">
        <select id="sc-speed" aria-label="Playback speed"><option value="1">1×</option><option value="0.5">0.5×</option><option value="0.25">0.25×</option></select>
        <button class="cb" id="sc-mute" aria-label="Mute">${ICON.vol}</button>
        <button class="cb" id="sc-full" aria-label="Full screen">${ICON.full}</button>
      </div>
    </div>
    <div class="fxbar" id="fxbar"></div>`;
}

/* ---------------------------------------------------------------- tracking data */

async function loadTracking() {
  TRK = null; TRK_FLAT = null;
  if (!PB || PB.tracking.state !== "ready") return;
  try { TRK = await api(`/api/videos/${pbVid}/files/tracking.json`); } catch { return; }
  const pts = [];
  TRK.rallies.forEach(r => r.pts.forEach(p => pts.push(p)));
  pts.sort((a, b) => a[0] - b[0]);
  TRK_FLAT = {t: pts.map(p => p[0]), x: pts.map(p => p[1]), y: pts.map(p => p[2])};
}
const lowerBound = (arr, v) => { let lo = 0, hi = arr.length; while (lo < hi) { const m = (lo + hi) >> 1; arr[m] < v ? lo = m + 1 : hi = m; } return lo; };

/* ---------------------------------------------------------------- stage */

function stageInit() {
  const v = $("#pbv"), c = $("#pb-canvas");
  ST.rot = PB.tracking.rotate || 0;
  const sync = () => { sizeStage(); stageDraw(); };
  v.addEventListener("loadedmetadata", sync);
  v.addEventListener("seeked", stageDraw);
  v.addEventListener("loadeddata", stageDraw);
  v.addEventListener("play", () => { $("#sc-play").innerHTML = ICON.pause; $("#sc-play").setAttribute("aria-label", "Pause"); loop(); });
  v.addEventListener("pause", () => { $("#sc-play").innerHTML = ICON.play; $("#sc-play").setAttribute("aria-label", "Play"); stageDraw(); });
  v.addEventListener("timeupdate", updateTime);
  v.addEventListener("error", () => {
    const m = $("#stage-msg"); m.hidden = false;
    m.textContent = "Your browser can't play this file (for example HEVC from an iPhone). Tagging still works; the picture shows a still frame.";
    const img = new Image(); img.onload = () => { ST.bg = img; ST.rot = 0; sizeStage(); stageDraw(); };
    img.src = `/api/videos/${pbVid}/frame.jpg?t=5`;
  });
  $("#sc-play").onclick = () => v.paused ? v.play().catch(() => {}) : v.pause();
  $("#sc-seek").oninput = e => { if (v.duration) v.currentTime = e.target.value / 1000 * v.duration; };
  $("#sc-speed").onchange = e => { v.playbackRate = +e.target.value; };
  $("#sc-mute").onclick = () => { v.muted = !v.muted; $("#sc-mute").innerHTML = v.muted ? ICON.mute : ICON.vol; };
  $("#sc-full").onclick = () => { const s = $("#pb-stage"); document.fullscreenElement ? document.exitFullscreen() : s.requestFullscreen?.(); };
  c.addEventListener("click", e => {
    if (ST.calib) return;
    if (ST.edit) return editClick(e);
    v.paused ? v.play().catch(() => {}) : v.pause();
  });
  bindCalib(c);
  let lastW = 0;
  new ResizeObserver(() => { const w = $("#pb-stage")?.clientWidth; if (w && w !== lastW) { lastW = w; sync(); } }).observe($("#pb-stage"));
  document.addEventListener("fullscreenchange", sync);
  renderFxBar();
}

function sizeStage() {
  const v = $("#pbv"), c = $("#pb-canvas"); if (!c) return;
  let vw = v.videoWidth, vh = v.videoHeight;
  if (ST.bg) { vw = ST.bg.naturalWidth; vh = ST.bg.naturalHeight; }
  if (!vw) return;
  const swap = ST.rot % 180 !== 0;
  ST.W = swap ? vh : vw; ST.H = swap ? vw : vh;
  const box = $("#pb-stage"), full = document.fullscreenElement === box;
  const maxW = box.clientWidth, maxH = full ? innerHeight - 60 : Math.min(innerHeight * 0.72, 760);
  let w = maxW, h = w * ST.H / ST.W;
  if (h > maxH) { h = maxH; w = h * ST.W / ST.H; }
  const dpr = Math.min(2, devicePixelRatio || 1);
  c.style.width = w + "px"; c.style.height = h + "px";
  c.width = Math.round(w * dpr); c.height = Math.round(h * dpr);
}

function loop() {
  cancelAnimationFrame(ST.raf);
  const step = () => { stageDraw(); if (!$("#pbv")?.paused) ST.raf = requestAnimationFrame(step); };
  ST.raf = requestAnimationFrame(step);
}

function updateTime() {
  const v = $("#pbv"); if (!v || !$("#sc-time")) return;
  $("#sc-time").textContent = `${fmt(v.currentTime)} / ${fmt(v.duration || 0)}`;
  if (document.activeElement !== $("#sc-seek") && v.duration) $("#sc-seek").value = Math.round(1000 * v.currentTime / v.duration);
}

function stageDraw() {
  const v = $("#pbv"), c = $("#pb-canvas"); if (!c || !PB) return;
  if (!c.width || c.width === 300) sizeStage();
  const g = c.getContext("2d"), W = c.width, H = c.height;
  g.fillStyle = "#1B2A55"; g.fillRect(0, 0, W, H);
  if (ST.bg) g.drawImage(ST.bg, 0, 0, W, H);
  else if (v.readyState >= 2) {
    g.save(); g.translate(W / 2, H / 2); g.rotate(ST.rot * Math.PI / 180);
    const swap = ST.rot % 180 !== 0, dw = swap ? H : W, dh = swap ? W : H;
    g.drawImage(v, -dw / 2, -dh / 2, dw, dh); g.restore();
  }
  updateTime();
  if (ST.calib) return drawCalib(g, W, H);
  if (ST.edit && TRK_FLAT) { drawEdit(g, v.currentTime, W, H); return; }
  if (PB.tracking.state !== "ready" || !TRK_FLAT || ST.bg) return;
  const t = v.currentTime, k = W / 1000;
  if (FX.rings) drawRings(g, t, W, H, k);
  if (FX.tracer) drawTracer(g, t, W, H, k);
  if (FX.map) drawMiniMap(g, t, W, H);
}

function drawTracer(g, t, W, H, k) {
  const L = FX_LEN[FX.len] || 0.35, T = TRK_FLAT.t;
  let i1 = lowerBound(T, t + 1e-4), i0 = lowerBound(T, t - L);
  if (i1 - i0 < 2 || t - T[i1 - 1] > 0.06) return;
  let s = i1 - 1; while (s > i0 && T[s] - T[s - 1] < 0.09) s--;
  if (i1 - s < 2) return;
  const col = FX_COLORS[FX.color] || FX_COLORS.lime, w = Math.max(2.5, 11 * k);
  g.save(); g.lineCap = "round"; g.lineJoin = "round"; g.strokeStyle = col; g.shadowColor = col; g.shadowBlur = w * 1.6;
  for (let j = s; j < i1 - 1; j++) {
    const age = (t - T[j + 1]) / L;
    g.globalAlpha = Math.max(0, Math.pow(1 - age, 1.3));
    g.lineWidth = w * (0.35 + 0.65 * (1 - age));
    g.beginPath(); g.moveTo(TRK_FLAT.x[j] * W, TRK_FLAT.y[j] * H); g.lineTo(TRK_FLAT.x[j + 1] * W, TRK_FLAT.y[j + 1] * H); g.stroke();
  }
  g.globalAlpha = 1; g.shadowBlur = w; g.shadowColor = "#fff"; g.fillStyle = "#fff";
  g.beginPath(); g.arc(TRK_FLAT.x[i1 - 1] * W, TRK_FLAT.y[i1 - 1] * H, w * 0.55, 0, 2 * Math.PI); g.fill();
  g.restore();
}

function drawRings(g, t, W, H, k) {
  g.save();
  for (const b of PB.bounces) {
    const age = (t - b.t) / 0.6; if (age < 0 || age > 1) continue;
    const r = 18 * k * (1 + 2.2 * age);
    g.globalAlpha = 1 - age; g.strokeStyle = PCOL[b.who] || "#fff"; g.lineWidth = b.est ? 1.5 : Math.max(1.5, 6 * k * (1 - age));
    if (b.est) g.setLineDash([4, 4]); else g.setLineDash([]);
    g.beginPath(); g.ellipse(b.x * W, b.y * H, r, r * 0.45, 0, 0, 2 * Math.PI); g.stroke();
  }
  g.restore();
}

function currentRally(t) { return PB.points.find(p => t >= p.start && t <= p.end); }

function tableGeom(x, y, w) {  // landscape mini table: returns mapper u,v -> px
  const h = w * TABLE_W / TABLE_L;
  return {x, y, w, h, px: u => x + u / TABLE_L * w, py: v => y + v / TABLE_W * h};
}

function drawMiniMap(g, t, W, H) {
  const p = currentRally(t); if (!p) return;
  const mw = W * (W >= H ? 0.24 : 0.44), pad = mw * 0.06, m = Math.min(W, H) * 0.03;
  const tg = tableGeom(W - mw - m + pad, m + pad, mw - 2 * pad);
  const mh = tg.h + 2 * pad;
  g.save();
  g.globalAlpha = 0.93; g.fillStyle = "#324E90"; roundRect(g, W - mw - m, m, mw, mh, pad); g.fill(); g.globalAlpha = 1;
  g.strokeStyle = "#FBFDD8"; g.lineWidth = Math.max(1, mw / 160); g.strokeRect(tg.x, tg.y, tg.w, tg.h);
  g.lineWidth = Math.max(1.5, mw / 110); g.beginPath(); g.moveTo(tg.px(137), tg.y - pad / 2); g.lineTo(tg.px(137), tg.y + tg.h + pad / 2); g.stroke();
  g.lineWidth = 1; g.beginPath(); g.moveTo(tg.x, tg.py(76.25)); g.lineTo(tg.x + tg.w, tg.py(76.25)); g.stroke();
  const rad = Math.max(3, tg.w / 34);
  for (const b of PB.bounces) {
    if (b.rid !== p.id || b.t > t) continue;
    dot(g, tg.px(b.u), tg.py(b.v), rad, PCOL[b.who] || "#fff", b.est);
  }
  g.restore();
}

function dot(g, x, y, r, col, hollow) {
  g.beginPath(); g.arc(x, y, r, 0, 2 * Math.PI);
  if (hollow) { g.strokeStyle = col; g.lineWidth = Math.max(1.5, r / 2.6); g.stroke(); }
  else { g.fillStyle = col; g.fill(); g.strokeStyle = "#324E90"; g.lineWidth = 1; g.stroke(); }
}
function roundRect(g, x, y, w, h, r) { g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r); g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath(); }

/* ---------------------------------------------------------------- effects toolbar */

function renderFxBar() {
  const bar = $("#fxbar"); if (!bar || !PB) return;
  const ready = PB.tracking.state === "ready";
  const sw = Object.keys(FX_COLORS).map(c => `<button class="sw ${FX.color === c ? "on" : ""}" data-c="${c}" style="--c:${FX_COLORS[c]}" aria-label="${c} tracer" title="${c[0].toUpperCase() + c.slice(1)}"></button>`).join("");
  bar.innerHTML = ready ? `
    <label class="tg"><input type="checkbox" data-fx="tracer" ${FX.tracer ? "checked" : ""}>Ball tracer</label>
    <label class="tg"><input type="checkbox" data-fx="rings" ${FX.rings ? "checked" : ""}>Bounce marks</label>
    <label class="tg"><input type="checkbox" data-fx="map" ${FX.map ? "checked" : ""}>Bounce map</label>
    <span class="sws" role="group" aria-label="Tracer colour">${sw}</span>
    <span class="seg-ctl mini" role="group" aria-label="Tracer length">${["short", "medium", "long"].map(l => `<button data-len="${l}" class="${FX.len === l ? "on" : ""}">${l[0].toUpperCase() + l.slice(1)}</button>`).join("")}</span>
    <button class="btn sm ${ST.edit ? "primary" : ""}" id="fx-edit" aria-pressed="${ST.edit}">${ST.edit ? "Done fixing" : "Fix bounces"}</button>`
    : `<span class="fx-off">Ball tracer and bounce map appear here once the ball is tracked (see Ball tracking above).</span>`;
  bar.querySelectorAll("[data-fx]").forEach(i => i.onchange = () => { FX[i.dataset.fx] = i.checked; saveFx(); stageDraw(); });
  bar.querySelectorAll("[data-c]").forEach(b => b.onclick = () => { FX.color = b.dataset.c; saveFx(); renderFxBar(); stageDraw(); });
  bar.querySelectorAll("[data-len]").forEach(b => b.onclick = () => { FX.len = b.dataset.len; saveFx(); renderFxBar(); stageDraw(); });
  if ($("#fx-edit")) $("#fx-edit").onclick = () => { ST.edit = !ST.edit; if (ST.edit) $("#pbv").pause(); renderFxBar(); renderEditBar(); stageDraw(); };
}

/* ---------------------------------------------------------------- table corners */

function startCalib() {
  const v = $("#pbv"); v.pause();
  const t = PB.state.table, rotOk = t && (t.rotate || 0) === (PB.tracking.rotate || 0);
  ST.calib = {pts: rotOk ? [...t.a, ...t.b].map(p => [...p]) : []};
  if (v.currentTime < 1 && PB.points[pbCur]) v.currentTime = PB.points[pbCur].start + 1;
  $("#pb-stage").scrollIntoView({block: "center", behavior: "smooth"});
  renderCalibBar(); stageDraw();
}

function renderCalibBar() {
  const bar = $("#calib-bar"), c = ST.calib;
  if (!c) { bar.hidden = true; return; }
  bar.hidden = false;
  const n = c.pts.length;
  const msg = c.busy ? "Looking for the table…"
            : n < 2 ? `Click the <b>2 table corners at ${esc(nm("a"))}'s end</b> (where ${esc(nm("a"))} stands in game 1).`
            : n < 4 ? `Now the <b>2 corners at ${esc(nm("b"))}'s end</b>. If one is hidden behind the net or a player, click where it would be.`
            : c.note ? esc(c.note) + " Drag any corner to fine-tune."
            : `Check the outline sits on the table edges. Drag a corner to fine-tune.`;
  bar.innerHTML = `<span>${msg} <small>${n}/4</small></span>
    <span class="cbtns"><button class="btn sm ghost" id="cal-cancel">Cancel</button>
    ${n === 0 ? `<button class="btn sm sky" id="cal-find">Find the table for me</button>` : ""}
    ${n ? `<button class="btn sm" id="cal-redo">Start over</button>` : ""}
    ${c.unsnapped ? `<button class="btn sm" id="cal-unsnap">Undo snap</button>` : ""}
    ${n === 4 ? `<button class="btn sm" id="cal-swap" title="Swap which end is ${esc(nm("a"))}'s">Swap ends</button><button class="btn sm primary" id="cal-save">Save corners</button>` : ""}</span>`;
  if ($("#cal-find")) $("#cal-find").onclick = async () => {
    c.busy = true; renderCalibBar();
    try {
      const r = await api(`/api/videos/${pbVid}/table/find`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({t: $("#pbv").currentTime})});
      c.busy = false;
      if (r.pts) { c.pts = r.pts; c.note = `Found the table. The blue dots should be ${nm("a")}'s end; if not, press Swap ends.`; }
      else c.note = "";
      if (!r.pts) alert("Couldn't find the table in this frame. Click the corners instead.");
    } catch (e) { c.busy = false; alert(e.message); }
    renderCalibBar(); stageDraw();
  };
  if ($("#cal-unsnap")) $("#cal-unsnap").onclick = () => { c.pts = c.unsnapped; c.unsnapped = null; c.note = ""; renderCalibBar(); stageDraw(); };
  if ($("#cal-swap")) $("#cal-swap").onclick = () => { c.pts = [c.pts[2], c.pts[3], c.pts[0], c.pts[1]]; renderCalibBar(); stageDraw(); };
  $("#cal-cancel").onclick = () => { ST.calib = null; renderCalibBar(); stageDraw(); };
  if ($("#cal-redo")) $("#cal-redo").onclick = () => { ST.calib.pts = []; renderCalibBar(); stageDraw(); };
  if ($("#cal-save")) $("#cal-save").onclick = async () => {
    const p = ST.calib.pts;
    PB.state.table = {a: [p[0], p[1]], b: [p[2], p[3]], rotate: PB.tracking.rotate || 0};
    ST.calib = null; renderCalibBar();
    await saveNow({table: PB.state.table});
    stageDraw();
  };
}

function bindCalib(c) {
  const at = e => { const r = c.getBoundingClientRect(); return [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height]; };
  c.addEventListener("pointerdown", e => {
    if (!ST.calib) return;
    e.preventDefault();
    const p = at(e), r = c.getBoundingClientRect();
    const near = ST.calib.pts.findIndex(q => Math.hypot((q[0] - p[0]) * r.width, (q[1] - p[1]) * r.height) < 16);
    if (near >= 0) { ST.drag = near; c.setPointerCapture(e.pointerId); return; }
    if (ST.calib.pts.length < 4) {
      ST.calib.pts.push(p.map(v => Math.min(1, Math.max(0, v)))); renderCalibBar(); stageDraw();
      if (ST.calib.pts.length === 4) snapCorners();
    }
  });
  c.addEventListener("pointermove", e => {
    if (!ST.calib || ST.drag < 0) return;
    ST.calib.pts[ST.drag] = at(e).map(v => Math.min(1, Math.max(0, v))); stageDraw();
  });
  c.addEventListener("pointerup", () => { ST.drag = -1; });
}

async function snapCorners() {
  const c = ST.calib; if (!c) return;
  const before = c.pts.map(p => [...p]);
  try {
    const r = await api(`/api/videos/${pbVid}/table/find`, {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({t: $("#pbv").currentTime, pts: before})});
    if (ST.calib !== c || !r.pts) return;
    const moved = r.pts.some((p, i) => Math.hypot(p[0] - before[i][0], p[1] - before[i][1]) > 0.002);
    if (moved) { c.pts = r.pts; c.unsnapped = before; c.note = "Snapped your corners onto the table edges."; renderCalibBar(); stageDraw(); }
  } catch {}
}

/* ---------------------------------------------------------------- fixing bounces by hand */

function renderEditBar() {
  const bar = $("#calib-bar");
  if (!ST.edit) { if (!ST.calib) bar.hidden = true; return; }
  bar.hidden = false;
  bar.innerHTML = `<span><b>Fixing bounces.</b> Click a marker to remove a wrong bounce. To add one, pause on the frame where the ball touches the table and click the ball.</span>
    <span class="cbtns"><button class="btn sm primary" id="ed-done">Done</button></span>`;
  $("#ed-done").onclick = () => { ST.edit = false; renderFxBar(); renderEditBar(); stageDraw(); };
}

function editMarkers(t) {
  const p = currentRally(t); if (!p) return [];
  const near = b => Math.abs(b.t - t) < 1.5;              // only bounces around this moment, so markers don't pile up
  const live = PB.bounces.filter(b => b.rid === p.id && near(b)).map(b => ({...b, deleted: false}));
  const dels = (PB.state.bounce_edits?.del || []).filter(d => d[0] === p.id);
  const raw = (TRK?.rallies.find(r => r.id === p.id)?.bounces || []);
  const gone = raw.filter(b => near(b) && dels.some(d => Math.abs(d[1] - b.t) < 0.03)).map(b => ({...b, rid: p.id, deleted: true}));
  return live.concat(gone);
}

function drawEdit(g, t, W, H) {
  g.save();
  editMarkers(t).forEach((b, i) => {
    const x = b.x * W, y = b.y * H, r = 11;
    if (b.deleted) {
      g.strokeStyle = "#A8412F"; g.lineWidth = 3;
      g.beginPath(); g.moveTo(x - r, y - r); g.lineTo(x + r, y + r); g.moveTo(x + r, y - r); g.lineTo(x - r, y + r); g.stroke();
      return;
    }
    const near = Math.abs(b.t - t) < 0.15;
    dot(g, x, y, near ? r + 3 : r, PCOL[b.who] || "#fff", !!b.est);
    g.fillStyle = "#1B2A55"; g.font = "700 11px Bricolage, sans-serif"; g.textAlign = "center"; g.textBaseline = "middle";
    if (!b.est) g.fillText(String(i + 1), x, y + 0.5);
  });
  const p = currentRally(t);
  g.fillStyle = "rgba(27,42,85,.85)"; g.fillRect(0, H - 30, W, 30);
  g.fillStyle = "#FBFDD8"; g.font = "600 13px Bricolage, sans-serif"; g.textAlign = "left"; g.textBaseline = "middle";
  g.fillText(p ? `Point ${p.id} at ${fmt(t)}: ${editMarkers(t).filter(b => !b.deleted).length} bounces within 1.5 s of this frame` : "Not inside a point: move to a point to fix its bounces", 12, H - 15);
  g.restore();
}

async function editClick(e) {
  const c = $("#pb-canvas"), r = c.getBoundingClientRect(), t = $("#pbv").currentTime;
  const x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
  const p = currentRally(t); if (!p) return;
  const hit = editMarkers(t).find(b => Math.hypot((b.x - x) * r.width, (b.y - y) * r.height) < 16);
  const op = hit ? (hit.deleted ? "undel" : "del") : "add";
  const be = hit ? {op, rid: p.id, t: hit.t} : {op, rid: p.id, t, x, y};
  await saveNow({bounce_edit: be});
}

function drawCalib(g, W, H) {
  const p = ST.calib.pts.map(q => [q[0] * W, q[1] * H]);
  g.save();
  if (p.length === 4) {
    // order A1, A2, then the B pair that doesn't cross
    const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const inter = (p1, p2, p3, p4) => cross(p1, p2, p3) * cross(p1, p2, p4) < 0 && cross(p3, p4, p1) * cross(p3, p4, p2) < 0;
    let [a1, a2, b1, b2] = p; if (inter(a1, b1, a2, b2)) [b1, b2] = [b2, b1];
    g.fillStyle = "rgba(207,214,97,.22)"; g.strokeStyle = "#CFD661"; g.lineWidth = 3;
    g.beginPath(); g.moveTo(...a1); g.lineTo(...a2); g.lineTo(...b2); g.lineTo(...b1); g.closePath(); g.fill(); g.stroke();
    // net line between the long-side midpoints
    g.setLineDash([6, 5]); g.strokeStyle = "#FBFDD8"; g.lineWidth = 2;
    g.beginPath(); g.moveTo((a1[0] + b1[0]) / 2, (a1[1] + b1[1]) / 2); g.lineTo((a2[0] + b2[0]) / 2, (a2[1] + b2[1]) / 2); g.stroke();
    g.setLineDash([]);
  } else if (p.length >= 2) {
    g.strokeStyle = PCOL.a; g.lineWidth = 3; g.beginPath(); g.moveTo(...p[0]); g.lineTo(...p[1]); g.stroke();
  }
  p.forEach((q, i) => {
    g.fillStyle = i < 2 ? PCOL.a : PCOL.b; g.strokeStyle = "#1B2A55"; g.lineWidth = 2.5;
    g.beginPath(); g.arc(q[0], q[1], 9, 0, 2 * Math.PI); g.fill(); g.stroke();
    g.fillStyle = "#1B2A55"; g.font = "700 11px Bricolage, sans-serif"; g.textAlign = "center"; g.textBaseline = "middle";
    g.fillText(i < 2 ? "A" : "B", q[0], q[1] + 0.5);
  });
  g.restore();
}

/* ---------------------------------------------------------------- ball tracking panel */

function renderTrackPanel() {
  const el = $("#pb-track"); if (!el || !PB) return;
  const tr = PB.tracking, job = PB.job, busy = job && job.kind === "track" && (job.status === "queued" || job.status === "processing");
  const otherBusy = job && job.kind !== "track" && (job.status === "queued" || job.status === "processing");
  const ballSel = `<label class="ballsel">Ball colour<select id="trk-ball">${[["auto", "Auto"], ["white", "White"], ["orange", "Orange"]].map(([v, l]) => `<option value="${v}" ${PB.state.ball === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>`;
  let body;
  if (busy) {
    body = `<div class="rjob"><div class="bar"><i style="width:${(job.progress || 0) * 100}%"></i></div><span>${esc(job.stage)}</span><button class="btn danger sm" id="trk-stop">Stop</button></div>
      <p class="hint2">Tracking reads every frame of every point, so it takes a few minutes. You can keep tagging meanwhile.</p>`;
  } else if (tr.state === "no_table" || tr.state === "table_outdated") {
    body = `<p>${tr.state === "table_outdated" ? "The video's rotation changed since you marked the table. " : ""}Mark the four table corners once and Rallix can follow the ball, draw a tracer behind it and map where every ball bounced.</p>
      <div class="trk-act"><button class="btn primary" id="trk-mark">Mark table corners</button>${ballSel}</div>`;
  } else if (tr.state === "not_tracked" || tr.state === "outdated") {
    body = `<p>${tr.state === "outdated" ? "The corners or the video changed since the last run. " : "Corners are set. "}Track the ball to get the tracer and the bounce map.</p>
      <div class="trk-act"><button class="btn primary" id="trk-go" ${otherBusy ? "disabled" : ""}>Track the ball</button><button class="btn sm" id="trk-mark">Adjust corners</button>${ballSel}</div>
      ${job && job.kind === "track" && job.status === "failed" ? `<p class="err">Tracking failed: ${esc(job.error || "")}</p>` : ""}`;
  } else {
    const s = tr.stats || {};
    const acc = tr.accuracy;
    body = `<p class="trk-ok"><b>Ball tracked.</b> Followed in ${Math.round((s.coverage || 0) * 100)}% of frames inside points, ${s.bounces || 0} bounces mapped (${(s.bounces || 0) - (s.estimated || 0)} seen, ${s.estimated || 0} estimated from the ball's path).${s.audio_offset_ms != null ? ` Sound lined up with the picture (${s.audio_offset_ms} ms apart).` : ""}</p>
      ${acc ? `<p class="trk-acc">From your fixes on ${acc.points_checked} point${acc.points_checked === 1 ? "" : "s"}: <b>${Math.round(acc.precision * 100)}%</b> of tracked bounces were right and <b>${Math.round(acc.recall * 100)}%</b> of real bounces were found.</p>` : `<p class="hint2">Spot a wrong bounce? Use <b>Fix bounces</b> under the video. Your fixes also measure how accurate tracking is.</p>`}
      <div class="trk-act"><button class="btn sm" id="trk-mark">Adjust corners</button><button class="btn sm" id="trk-go" ${otherBusy ? "disabled" : ""}>Track again</button>${ballSel}</div>`;
  }
  el.innerHTML = `<div class="trk-h"><h3>Ball tracking</h3><span class="beta">Approximate</span></div>${body}`;
  if ($("#trk-mark")) $("#trk-mark").onclick = startCalib;
  if ($("#trk-go")) $("#trk-go").onclick = async () => {
    $("#trk-go").disabled = true;
    try { await flushSave(); const r = await api(`/api/videos/${pbVid}/playbook/track`, {method: "POST"}); applyPayload(r); pollJob(); }
    catch (e) { alert(e.message); renderTrackPanel(); }
  };
  if ($("#trk-stop")) $("#trk-stop").onclick = async () => { $("#trk-stop").disabled = true; await api(`/api/videos/${pbVid}/playbook/reels/stop`, {method: "POST"}).catch(() => {}); };
  if ($("#trk-ball")) $("#trk-ball").onchange = e => { PB.state.ball = e.target.value; saveNow({ball: e.target.value}); };
}

/* ---------------------------------------------------------------- bounce maps */

let MAPF = {kind: "all", seen: false};
function renderBounceMaps() {
  const el = $("#pb-maps"); if (!el || !PB) return;
  if (PB.tracking.state !== "ready") { el.hidden = true; return; }
  el.hidden = false;
  const pick = b => b.kind !== "serve_own" && (MAPF.kind === "all" || (MAPF.kind === "serve") === (b.kind === "serve")) && (!MAPF.seen || !b.est);
  const one = k => {
    const bs = PB.bounces.filter(b => b.who === k && pick(b));
    // every landing drawn as if the hitter stood on the left: landings on the left half are turned 180°
    const pts = bs.map(b => b.u < TABLE_L / 2 ? {u: TABLE_L - b.u, v: TABLE_W - b.v, est: b.est} : {u: b.u, v: b.v, est: b.est});
    const zones = Array.from({length: 3}, () => [0, 0, 0]);
    pts.forEach(p => { const d = p.u - 137, col = d < 46 ? 0 : d < 92 ? 1 : 2, row = p.v < TABLE_W / 3 ? 0 : p.v < 2 * TABLE_W / 3 ? 1 : 2; zones[row][col]++; });
    const n = pts.length, S = 2.2, pad = 14, W = TABLE_L * S + 2 * pad, H = TABLE_W * S + 2 * pad;
    const X = u => pad + u * S, Y = v => pad + v * S;
    const zt = zones.flatMap((row, r) => row.map((c, ci) => {
      const x0 = X(137 + [0, 46, 92][ci]), x1 = X(137 + [46, 92, 137][ci]), y0 = Y(r * TABLE_W / 3), y1 = Y((r + 1) * TABLE_W / 3);
      const pct = n ? Math.round(100 * c / n) : 0;
      return `<rect x="${x0}" y="${y0}" width="${x1 - x0}" height="${y1 - y0}" class="zone" style="--a:${n ? (c / n) * 1.6 : 0}"/>
        ${c ? `<text x="${(x0 + x1) / 2}" y="${(y0 + y1) / 2}" class="zt">${pct}%</text>` : ""}`;
    })).join("");
    const dots = pts.map(p => p.est ? `<circle cx="${X(p.u)}" cy="${Y(p.v)}" r="5" class="d est ${k}"/>` : `<circle cx="${X(p.u)}" cy="${Y(p.v)}" r="5" class="d ${k}"/>`).join("");
    return `<figure class="bmap ${k}"><figcaption><i></i>${esc(nm(k))}'s shots land here <small>${n} ball${n === 1 ? "" : "s"}</small></figcaption>
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Where ${esc(nm(k))}'s shots landed">
        <rect x="${pad}" y="${pad}" width="${TABLE_L * S}" height="${TABLE_W * S}" class="tbl" rx="3"/>
        <rect x="${pad}" y="${pad}" width="${137 * S}" height="${TABLE_W * S}" class="own"/>
        ${zt}
        <line x1="${X(0)}" y1="${Y(76.25)}" x2="${X(274)}" y2="${Y(76.25)}" class="cl"/>
        <line x1="${X(137)}" y1="${pad - 6}" x2="${X(137)}" y2="${H - pad + 6}" class="net"/>
        <text x="${X(68.5)}" y="${Y(76.25)}" class="own-l">${esc(nm(k))}</text>
        ${dots}
      </svg>
      <div class="zl"><span>Short</span><span>Mid</span><span>Deep</span></div></figure>`;
  };
  const seg = [["all", "All shots"], ["serve", "Serves"], ["rally", "Rally shots"]];
  el.innerHTML = `<div class="pb-sec-head"><h2>Where the ball landed</h2>
      <p>Every bounce Rallix tracked, shown as if the hitter stood on the left. Filled dots were seen, hollow rings were estimated from the ball's path. One phone camera, so positions are approximate.</p></div>
    <div class="map-ctl"><div class="seg-ctl" id="map-kind">${seg.map(([v, l]) => `<button data-k="${v}" class="${MAPF.kind === v ? "on" : ""}">${l}</button>`).join("")}</div>
      <label class="tg"><input type="checkbox" id="map-seen" ${MAPF.seen ? "checked" : ""}>Seen bounces only</label></div>
    <div class="bmaps">${one("a")}${one("b")}</div>`;
  el.querySelectorAll("#map-kind button").forEach(b => b.onclick = () => { MAPF.kind = b.dataset.k; renderBounceMaps(); });
  $("#map-seen").onchange = e => { MAPF.seen = e.target.checked; renderBounceMaps(); };
}
