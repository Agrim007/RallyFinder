"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = sec => { sec = Math.max(0, Math.round(sec || 0)); const h = Math.floor(sec/3600), m = Math.floor(sec%3600/60), s = sec%60;
  return (h ? h + ":" + String(m).padStart(2,"0") : m) + ":" + String(s).padStart(2,"0"); };
const api = async (url, opt) => { const r = await fetch(url, opt); if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText); return r.status === 204 ? null : r.json(); };
let defaults = {}, pollTimer = null;

const GROUPS = [
  {title: "Rally cut", open: true, hint: "0 = no filter. Longest/shortest counts of 0 mean all.", fields: [
    ["pad_before", "Seconds to add before serve"], ["pad_after", "Seconds to add after rally end"],
    ["keep_longer_than", "Keep rallies longer than (sec)"], ["keep_shorter_than", "Keep rallies shorter than (sec)"],
    ["longest_n", "# of longest rallies (0 = all)"], ["shortest_n", "# of shortest rallies (0 = all)"]]},
  {title: "Collect highlights", hint: "Rallies followed by a long break are usually game/set points.", fields: [
    ["highlight_from", "From (hh:mm:ss)"], ["highlight_to", "To (hh:mm:ss)"],
    ["highlight_break_gap", "Pick rallies before breaks longer than (sec)"], ["highlight_last_pad", "Seconds to add after last rally"],
    ["highlight_count", "Fallback: # longest rallies"]]},
  {title: "Formats", open: true, hint: "Long-form is 16:9 for YouTube; Shorts are 9:16 for Reels/Shorts, cut from the highlights.", fields: [
    ["make_longform", "Long-form YouTube (16:9)"], ["make_shorts", "Reels / Shorts (9:16)"],
    ["shorts_max", "Max seconds per short (0 = one file)"],
    ["shorts_fit", "Vertical framing (blur = whole frame, crop = fills but cuts edges)", ["blur", "crop"]]]},
  {title: "Output", fields: [
    ["max_clip_duration", "Maximal clip duration (sec, 0 = one file)"], ["separate_clips", "Keep rallies in separate clips (zip)"],
    ["keep_4k", "Keep 4K resolution (else max 1080p)"],
    ["rotate", "Rotate output (° clockwise; sideways phone video)", [0, 90, 180, 270]],
    ["logo_position", "User logo position", ["left-top", "right-top", "left-bottom", "right-bottom"]]]},
  {title: "Detection (advanced)", adv: true, fields: [
    ["hit_sensitivity", "Hit sensitivity (lower = more hits)"], ["min_hits", "Min ball contacts per rally"],
    ["max_hit_gap", "Max gap between contacts (sec)"], ["min_hit_spacing", "Min contact spacing (sec)"],
    ["merge_gap", "Merge rallies closer than (sec)"], ["min_rally", "Ignore detections shorter than (sec)"],
    ["motion_validate", "Reject sound from other tables"], ["motion_min_ratio", "Static-scene ratio"],
    ["motion_fps", "Motion sample fps"], ["crf", "Quality CRF (lower = better)"], ["preset", "x264 preset"]]},
];
const STORE = "rallix.settings";
const saved = () => { try { return JSON.parse(localStorage.getItem(STORE) || localStorage.getItem("rallycut.settings") || "{}"); } catch { return {}; } };

function field([k, label, opts], v) {
  const d = defaults[k];
  if (!(k in defaults)) return "";
  if (opts) return `<label>${esc(label)}<select data-k="${k}">${opts.map(o => `<option ${String(o) === String(v) ? "selected" : ""}>${o}</option>`).join("")}</select></label>`;
  if (typeof d === "boolean") return `<label class="chk"><input type="checkbox" data-k="${k}" ${v ? "checked" : ""}>${esc(label)}</label>`;
  return `<label>${esc(label)}<input ${typeof d === "number" ? 'type="number" step="any"' : 'type="text"'} data-k="${k}" value="${esc(v)}"></label>`;
}
function settingsForm(el, values) {
  el.innerHTML = GROUPS.map(g => {
    const body = `<div class="settings">${g.fields.map(f => field(f, values[f[0]] ?? defaults[f[0]])).join("")}</div>`;
    return `<details class="group" ${g.open ? "open" : ""}><summary>${g.title}</summary>${g.hint ? `<p class="hint">${g.hint}</p>` : ""}${body}</details>`;
  }).join("");
}
function readSettings(el) {
  const o = {};
  el.querySelectorAll("[data-k]").forEach(i => {
    const k = i.dataset.k, d = defaults[k];
    o[k] = typeof d === "boolean" ? i.checked : typeof d === "number" ? Number(i.value) : i.value;
  });
  return o;
}

async function health() {
  const h = $("#health");
  try { const r = await api("/api/health"); h.textContent = r.ok ? "Engine ready" : "ffmpeg missing"; h.className = "health " + (r.ok ? "ok" : "bad"); h.title = r.error || ""; }
  catch { h.textContent = "Server offline"; h.className = "health bad"; }
}

function rotPreview(canvas, src, msgEl) {
  const v = document.createElement("video");
  v.muted = true; v.preload = "auto"; v.playsInline = true; v.src = src;
  let rot = 0, ready = false;
  const draw = () => {
    if (!ready || !v.videoWidth) return;
    const k = Math.min(1, 480 / Math.max(v.videoWidth, v.videoHeight));
    const w = Math.round(v.videoWidth * k), h = Math.round(v.videoHeight * k), swap = rot % 180 !== 0;
    canvas.width = swap ? h : w; canvas.height = swap ? w : h;
    const c = canvas.getContext("2d");
    c.save(); c.translate(canvas.width / 2, canvas.height / 2); c.rotate(rot * Math.PI / 180);
    c.drawImage(v, -w / 2, -h / 2, w, h); c.restore();
  };
  v.addEventListener("loadedmetadata", () => { v.currentTime = Math.min(5, (v.duration || 2) / 2); });
  v.addEventListener("seeked", () => { ready = true; draw(); });
  v.addEventListener("error", () => { if (msgEl) msgEl.textContent = "Your browser can't preview this file (e.g. HEVC). The rotation you pick still applies."; });
  return { set(r) { rot = ((r % 360) + 360) % 360; draw(); }, dispose() { v.removeAttribute("src"); v.load(); } };
}

function bindRotation(root, settingsEl, src) {
  const sel = settingsEl.querySelector('[data-k="rotate"]');
  const label = root.querySelector(".rotv, #rotv");
  const pv = rotPreview(root.querySelector("canvas"), src, root.querySelector("small"));
  const apply = r => { sel.value = String(r); if (label) label.textContent = r + "°"; pv.set(r); };
  root.querySelector(".rl, #rotl").onclick = e => { e.preventDefault(); apply((Number(sel.value) + 270) % 360); };
  root.querySelector(".rr, #rotr").onclick = e => { e.preventDefault(); apply((Number(sel.value) + 90) % 360); };
  sel.onchange = () => apply(Number(sel.value));
  apply(Number(sel.value) || 0);
  return pv;
}

let staged = [], stagedPv = null, stagedUrl = null;
function stageFiles(files) {
  staged = [...files].filter(f => f.type.startsWith("video/") || /\.(mkv|mts|m2ts|mov|avi|3gp)$/i.test(f.name));
  if (stagedPv) stagedPv.dispose(); if (stagedUrl) URL.revokeObjectURL(stagedUrl);
  $("#stage").hidden = !staged.length; $("#uploads").innerHTML = "";
  $("#drop").classList.toggle("compact", staged.length > 0);
  $("#drop strong").textContent = staged.length ? "Add or replace videos" : "Drop videos here";
  if (!staged.length) return;
  $("#staged").innerHTML = staged.map(f => `<div class="file">${esc(f.name)}<span>${(f.size / 1048576).toFixed(0)} MB</span></div>`).join("") +
    (staged.length > 1 ? `<small>The preview shows the first video. The rotation you pick applies to all of them.</small>` : "");
  stagedUrl = URL.createObjectURL(staged[0]);
  stagedPv = bindRotation($("#stage"), $("#settings-new"), stagedUrl);
}

const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;

function landing() {
  $("#view").innerHTML = $("#tpl-landing").innerHTML;
  // illustrative match: 30:00 of footage, 10:00 of it rallies (bars are proportional: rallies 1 : dead time 2)
  const rallies = [22, 14, 30, 10, 18, 26, 12, 34, 16, 20, 28, 15], gaps = [44, 30, 52, 26, 48, 38, 60, 34, 42, 56, 40];
  const total = 1800, play = 600;
  $("#sq-bar").innerHTML = rallies.map((r, i) => `<span class="seg r" style="--g:${r}"></span>` +
    (i < gaps.length ? `<span class="seg d" style="--g:${gaps[i]}"></span>` : "")).join("");
  const squeeze = () => {
    $("#sq-bar")?.classList.add("done");
    const num = $("#sq-num"), t0 = performance.now(), dur = REDUCED ? 0 : 1100;
    const tick = now => { if (!num.isConnected) return;
      const k = dur ? Math.min(1, (now - t0) / dur) : 1, e = k < .5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2;
      num.textContent = fmt(total - (total - play) * e); if (k < 1) requestAnimationFrame(tick); else $("#sq-label").textContent = "of rallies kept"; };
    requestAnimationFrame(tick);
  };
  if (REDUCED) return squeeze();
  const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) { io.disconnect(); setTimeout(squeeze, 700); } }, {threshold: .6});
  io.observe($("#squeeze"));
}

function studio() {
  const v = $("#view"); v.innerHTML = `<div class="page">${$("#tpl-studio").innerHTML}</div>`;
  staged = [];
  settingsForm($("#settings-new"), saved());
  $("#reset").onclick = () => { try { localStorage.removeItem(STORE); } catch {} settingsForm($("#settings-new"), {}); stageFiles(staged); };
  const drop = $("#drop"), input = $("#file");
  ["dragenter","dragover"].forEach(e => drop.addEventListener(e, ev => { ev.preventDefault(); drop.classList.add("over"); }));
  ["dragleave","drop"].forEach(e => drop.addEventListener(e, ev => { ev.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", ev => stageFiles(ev.dataTransfer.files));
  input.addEventListener("change", () => stageFiles(input.files));
  $("#clear").onclick = () => { input.value = ""; stageFiles([]); };
  $("#go").onclick = () => { $("#go").disabled = true; uploadAll(staged); };
}

function uploadAll(files) {
  const s = readSettings($("#settings-new"));
  try { localStorage.setItem(STORE, JSON.stringify(s)); } catch {}
  const extra = {settings: JSON.stringify(s), description: $("#desc").value, logo: $("#logo").files[0]};
  const results = [...files].map(f => uploadOne(f, extra));
  Promise.allSettled(results).then(rs => {
    const ok = rs.filter(r => r.status === "fulfilled").map(r => r.value);
    if (ok.length === 1 && rs.length === 1) location.hash = "#/video/" + ok[0].id;
    else if (ok.length) setTimeout(() => location.hash = "#/videos", 600);
  });
}

function uploadOne(file, extra) {
  const row = document.createElement("div"); row.className = "up";
  row.innerHTML = `<span class="name">${esc(file.name)}</span><div class="bar"><i></i></div><span class="pct">0%</span>`;
  $("#uploads").appendChild(row);
  return new Promise((resolve, reject) => {
    const fd = new FormData(); fd.append("file", file); fd.append("settings", extra.settings); fd.append("description", extra.description);
    if (extra.logo) fd.append("logo", extra.logo);
    const x = new XMLHttpRequest(); x.open("POST", "/api/videos");
    x.upload.onprogress = e => { if (e.lengthComputable) { const p = Math.round(100 * e.loaded / e.total); $("i", row).style.width = p + "%"; $(".pct", row).textContent = p + "%"; } };
    x.onload = () => { if (x.status < 300) { $(".pct", row).textContent = "queued"; resolve(JSON.parse(x.responseText)); }
      else { $(".pct", row).textContent = "failed"; row.title = x.responseText; reject(new Error(x.responseText)); } };
    x.onerror = () => { $(".pct", row).textContent = "error"; reject(new Error("network")); };
    x.send(fd);
  });
}

async function videos() {
  const v = $("#view");
  const list = await api("/api/videos");
  v.innerHTML = `<div class="page"><div class="page-head"><h1>My videos</h1><a class="btn primary" href="#/new">New video</a></div>` +
    (list.length ? `<div class="grid">${list.map(card).join("")}</div>`
                 : `<div class="empty"><div class="drop-ball"></div><h2>No videos yet</h2><p>Add your first match or training session and Rallix will find the rallies.</p><a class="btn primary lg" href="#/new">Let's start</a></div>`) + `</div>`;
  v.querySelectorAll("[data-stop]").forEach(b => b.onclick = async e => {
    e.preventDefault(); e.stopPropagation(); b.disabled = true; b.textContent = "Stopping…";
    try { await stopVideo(b.dataset.stop); } catch (err) { alert(err.message); }
    clearTimeout(pollTimer); videos();
  });
  if (list.some(busy)) pollTimer = setTimeout(videos, 2000);
}
const stopVideo = id => api(`/api/videos/${id}/stop`, {method: "POST"});
const busy = x => x.status === "queued" || x.status === "processing";

const METHOD = {
  "audio hit chains + motion validation": "Found by sound, checked against movement",
  "audio hit chains": "Found by sound",
  "motion only": "Found by movement only: no usable sound",
};
const STATUS = {done: "Ready", queued: "Queued", stopped: "Stopped", failed: "Failed"};
const badge = x => `<span class="badge ${x.status}">${x.status === "processing" ? Math.round(x.progress * 100) + "%" : STATUS[x.status] || esc(x.status)}</span>`;

function card(x) {
  const thumb = x.has_thumb ? `style="background-image:url('/api/videos/${x.id}/files/thumb.jpg')"` : "";
  const stopBtn = busy(x) ? `<button class="btn danger sm stopx" data-stop="${x.id}" title="Stop processing">Stop</button>` : "";
  const info = x.stats ? `<span>${x.stats.rally_count} rallies</span><span>${fmt(x.stats.play_seconds)} of ${fmt(x.duration)}</span>`
                       : `<span>${esc(x.stage || "")}</span>`;
  return `<a class="card" href="#/video/${x.id}"><div class="thumb" ${thumb}>${badge(x)}${stopBtn}</div>
    <div class="meta"><div class="t" title="${esc(x.filename)}">${esc(x.description || x.filename)}</div><div class="s">${info}</div></div></a>`;
}

async function detail(id) {
  const v = $("#view");
  let x;
  try { x = await api("/api/videos/" + id); }
  catch (e) { v.innerHTML = `<div class="page"><div class="empty"><h2>Video not found</h2><p>${esc(e.message)}</p><a class="btn primary" href="#/videos">My videos</a></div></div>`; return; }
  const head = `<div class="vhead"><div class="titles"><a class="back" href="#/videos">← My videos</a>
      <h1>${esc(x.description || x.filename)}</h1>${x.description ? `<p class="file">${esc(x.filename)}</p>` : ""}</div>
    <div class="actions">${x.status === "done" ? `<a class="btn lime sm" href="#/playbook/${x.id}">Open Playbook</a>` : ""}<a class="btn sm" href="/api/videos/${x.id}/original">Original file</a>
    ${busy(x) ? "" : `<button class="btn danger sm" id="del">Delete</button>`}</div></div>`;
  const page = html => { v.innerHTML = `<div class="page">${head}${html}</div>`; };

  if (busy(x)) {
    const pct = Math.round(x.progress * 100);
    page(`<div class="panel prog"><div class="big">${x.status === "queued" ? "Queued" : pct + "%"}</div>
      <p class="stage-name">${esc(x.stage || "Waiting for the video ahead of it")}</p>
      <div class="bar"><i style="width:${x.progress * 100}%"></i></div>
      <p class="meta">Rallix processes one video at a time. You can leave this page; it keeps going.</p>
      <button class="btn danger" id="stop">Stop</button></div>`);
    $("#stop").onclick = async () => { $("#stop").disabled = true; $("#stop").textContent = "Stopping…";
      try { await stopVideo(x.id); } catch (err) { alert(err.message); } clearTimeout(pollTimer); detail(id); };
    pollTimer = setTimeout(() => detail(id), 1500); return;
  }
  if (x.status === "failed" || x.status === "stopped") {
    const msg = x.status === "stopped"
      ? `<h2>Stopped</h2><p class="meta">Your original video is kept. Reprocess to run it again, or delete it.</p>`
      : `<h2>Processing failed</h2><p class="err">${esc(x.error)}</p><p class="meta">Check the settings below and reprocess.</p>`;
    page(`<div class="panel prog">${msg}</div>${settingsPanel(x, true)}`);
    bindDetail(x); return;
  }

  const r = x.result, s = r.stats;
  const notes = (r.notes || []).map(n => `<div class="note">${esc(n)}</div>`).join("");
  const rows = r.rallies.map(a => `<div class="row ${a.selected ? "" : "off"}" data-i="${a.id - 1}"><span class="n">${a.id}</span>
      <span>${fmt(a.start)} to ${fmt(a.end)}${a.highlight ? '<span class="tag">Highlight</span>' : ""}${a.selected ? "" : "<small>filtered out</small>"}</span>
      <span class="d">${a.duration.toFixed(1)}s${a.clip ? `<a href="/api/videos/${x.id}/files/${a.clip}?download=true" title="Download this rally" aria-label="Download rally ${a.id}" onclick="event.stopPropagation()">↓</a>` : ""}</span></div>`).join("");
  const segs = r.rallies.filter(a => a.selected || a.highlight).map(a => `<i class="${a.highlight ? "hl" : ""}" style="left:${100 * a.start / r.source.duration}%;width:${Math.max(0.2, 100 * a.duration / r.source.duration)}%"></i>`).join("");
  const out = r.outputs || {};
  const f = n => `/api/videos/${x.id}/files/${n}`;
  const NAMES = {rallies: "Rallies", highlights: "Highlights", shorts: "Short"};
  const label = (kind, n, all) => NAMES[kind] + (all.length > 1 ? ` ${all.indexOf(n) + 1}` : "");
  const tabBtns = ["rallies", "highlights", "shorts"].flatMap(k => (out[k] || []).map(n => `<button data-src="${f(n)}">${label(k, n, out[k])}</button>`)).join("");
  const dlBtns = ["rallies", "highlights", "shorts", "clips_zip"].flatMap(k => (out[k] || []).map(n =>
    `<a class="btn ${k === "shorts" ? "lime" : ""} sm" href="${f(n)}?download=true">Download ${k === "clips_zip" ? "all clips (zip)" : label(k, n, out[k]).toLowerCase()}</a>`)).join("");
  page(notes + `
    <section class="panel summary" aria-label="Summary">
      <div class="play"><b>${fmt(s.play_seconds)}</b><span>of rallies from ${fmt(r.source.duration)} of footage</span>
        <div class="ratio" title="${Math.round(s.play_ratio * 100)}% of the footage is play"><i style="width:${s.play_ratio * 100}%"></i></div>
        <small>${fmt(s.removed_seconds)} of dead time set aside</small></div>
      <dl>
        <div><dt>rallies kept${s.detected_count !== s.rally_count ? ` of ${s.detected_count}` : ""}</dt><dd>${s.rally_count}</dd></div>
        <div><dt>highlights</dt><dd>${s.highlight_count}</dd></div>
        <div><dt>longest rally</dt><dd>${s.longest_rally}s</dd></div>
      </dl>
    </section>
    <div class="layout"><div>
      <div class="seg-ctl" role="tablist">${tabBtns}<button data-src="/api/videos/${x.id}/original" data-orig="1">Original</button></div>
      <div class="player"><video id="vid" controls preload="metadata"></video></div>
      <div class="timeline" id="tl" title="Click to jump to that moment in the original">${segs}</div>
      <div class="tl-legend"><span><i></i>Rally</span><span><i class="hl"></i>Highlight</span><span>Click the strip or a rally to jump to it in the original.</span></div>
      <div class="downloads">${dlBtns}</div>
      <p class="how"><span>${esc(METHOD[r.method] || "Found by " + r.method)}</span><span>${r.debug.total_hits ?? 0} ball contacts heard</span><span>Highlights: ${esc(r.highlight_rule || "")}</span></p>
      ${settingsPanel(x)}
    </div>
    <div class="list" id="list"><div class="list-head"><h2>Rallies</h2><span>${r.rallies.length} found</span></div>
      ${rows || '<p class="empty-row">No rallies found. Open the settings below and lower hit sensitivity or min ball contacts.</p>'}</div></div>`);
  bindDetail(x);
}

function settingsPanel(x, open = false) {
  return `<details class="tune" id="tune" ${open ? "open" : ""}><summary>Rotate, change formats or tune detection</summary><div class="tune-body">
    <div class="rotbox" id="rotedit"><div class="canvas-wrap"><canvas></canvas></div>
      <div class="rotctl"><button class="btn icon rl" title="Rotate left" aria-label="Rotate left">⟲</button><b class="rotv">0°</b><button class="btn icon rr" title="Rotate right" aria-label="Rotate right">⟳</button></div>
      <small>Preview of the original. Turn it until the players stand upright, then reprocess.</small></div>
    <div id="settings-edit"></div><div class="tune-actions"><button class="btn primary" id="reproc">Reprocess</button></div></div></details>`;
}

function bindDetail(x) {
  const del = $("#del");
  if (del) del.onclick = async () => { if (confirm("Delete this video and all its outputs? This cannot be undone.")) { await api("/api/videos/" + x.id, {method: "DELETE"}); location.hash = "#/videos"; } };
  const se = $("#settings-edit");
  if (se) { settingsForm(se, x.settings);
    let pv = null;
    const bindPv = () => { if ($("#tune").open && !pv) pv = bindRotation($("#rotedit"), se, `/api/videos/${x.id}/original`); };
    $("#tune").addEventListener("toggle", bindPv); bindPv(); $("#reproc").onclick = async () => {
    await api(`/api/videos/${x.id}/reprocess`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(readSettings(se))}); detail(x.id); }; }
  const vid = $("#vid"); if (!vid || !x.result) return;
  const rallies = x.result.rallies;
  let mode = "orig";
  const tabs = [...document.querySelectorAll(".seg-ctl button[data-src]")];
  const select = b => { tabs.forEach(t => { t.classList.toggle("on", t === b); t.setAttribute("aria-selected", t === b); }); vid.src = b.dataset.src; mode = b.dataset.orig ? "orig" : "cut"; };
  tabs.forEach(b => b.onclick = () => select(b));
  select(tabs.find(t => t.classList.contains("on")) || tabs[0]);

  const playOriginalAt = t => { const ob = tabs.find(b => b.dataset.orig); if (mode !== "orig") select(ob);
    const go = () => { vid.currentTime = t; vid.play().catch(() => {}); };
    vid.readyState >= 1 ? go() : vid.addEventListener("loadedmetadata", go, {once: true}); };
  document.querySelectorAll("#list .row").forEach(row => row.onclick = () => {
    document.querySelectorAll("#list .row").forEach(r => r.classList.remove("on")); row.classList.add("on");
    playOriginalAt(rallies[+row.dataset.i].start);
  });
  $("#tl").onclick = e => { const rect = e.currentTarget.getBoundingClientRect(); playOriginalAt((e.clientX - rect.left) / rect.width * x.result.source.duration); };
}

async function route() {
  clearTimeout(pollTimer);
  if (typeof leavePlaybook === "function" && PB) leavePlaybook();
  const h = location.hash || "#/";
  const isLanding = h === "#/" || h === "#" || h === "";
  document.body.classList.toggle("landing", isLanding);
  const section = h.startsWith("#/video") ? "videos" : h.startsWith("#/playbook") ? "playbook" : h.replace("#/", "");
  document.querySelectorAll("nav a").forEach(a => a.classList.toggle("on", a.dataset.nav === section));
  window.scrollTo(0, 0);
  if (h.startsWith("#/video/")) return detail(h.slice(8));
  if (h.startsWith("#/playbook/")) return playbookPage(h.slice(11));
  if (h === "#/playbook") return playbookIndex();
  if (h === "#/videos") return videos();
  if (h === "#/new") return studio();
  landing();
}

(async () => {
  defaults = await api("/api/settings/defaults").catch(() => ({}));
  health(); window.addEventListener("hashchange", route); route();
})();
