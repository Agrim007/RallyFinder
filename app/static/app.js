"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = sec => { sec = Math.max(0, Math.round(sec || 0)); const h = Math.floor(sec/3600), m = Math.floor(sec%3600/60), s = sec%60;
  return (h ? h + ":" + String(m).padStart(2,"0") : m) + ":" + String(s).padStart(2,"0"); };
const api = async (url, opt) => { const r = await fetch(url, opt); if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText); return r.status === 204 ? null : r.json(); };
let defaults = {}, pollTimer = null;

const GROUPS = [
  {title: "Rally cut", hint: "0 = no filter. Longest/shortest counts of 0 mean all.", fields: [
    ["pad_before", "Seconds to add before serve"], ["pad_after", "Seconds to add after rally end"],
    ["keep_longer_than", "Keep rallies longer than (sec)"], ["keep_shorter_than", "Keep rallies shorter than (sec)"],
    ["longest_n", "# of longest rallies (0 = all)"], ["shortest_n", "# of shortest rallies (0 = all)"]]},
  {title: "Collect highlights", hint: "Rallies followed by a long break are usually game/set points.", fields: [
    ["highlight_from", "From (hh:mm:ss)"], ["highlight_to", "To (hh:mm:ss)"],
    ["highlight_break_gap", "Pick rallies before breaks longer than (sec)"], ["highlight_last_pad", "Seconds to add after last rally"],
    ["highlight_count", "Fallback: # longest rallies"]]},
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
const STORE = "rallycut.settings";
const saved = () => { try { return JSON.parse(localStorage.getItem(STORE) || "{}"); } catch { return {}; } };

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
    return g.adv ? `<details class="group adv"><summary>${g.title}</summary>${body}</details>`
                 : `<div class="group"><h4>${g.title}</h4>${g.hint ? `<p class="hint">${g.hint}</p>` : ""}${body}</div>`;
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
  try { const r = await api("/api/health"); h.textContent = r.ok ? "engine ready" : "ffmpeg missing"; h.className = "pill " + (r.ok ? "ok" : "bad"); h.title = r.error || ""; }
  catch { h.textContent = "server offline"; h.className = "pill bad"; }
}

function home() {
  const v = $("#view"); v.innerHTML = $("#tpl-home").innerHTML;
  settingsForm($("#settings-new"), saved());
  $("#reset").onclick = () => { try { localStorage.removeItem(STORE); } catch {} settingsForm($("#settings-new"), {}); };
  const drop = $("#drop"), input = $("#file");
  ["dragenter","dragover"].forEach(e => drop.addEventListener(e, ev => { ev.preventDefault(); drop.classList.add("over"); }));
  ["dragleave","drop"].forEach(e => drop.addEventListener(e, ev => { ev.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", ev => uploadAll(ev.dataTransfer.files));
  input.addEventListener("change", () => uploadAll(input.files));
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
  v.innerHTML = `<div class="head"><h2>My Videos</h2><a class="btn acc" href="#/">Upload video</a></div>` +
    (list.length ? `<div class="grid">${list.map(card).join("")}</div>` : `<p class="empty">No videos yet. Upload one to get started.</p>`);
  if (list.some(x => x.status === "queued" || x.status === "processing")) pollTimer = setTimeout(videos, 2000);
}
function card(x) {
  const thumb = x.has_thumb ? `style="background-image:url('/api/videos/${x.id}/files/thumb.jpg')"` : "";
  const st = x.status === "processing" ? `${Math.round(x.progress * 100)}%` : x.status;
  const info = x.stats ? `${x.stats.rally_count} rallies · ${fmt(x.stats.play_seconds)} of ${fmt(x.duration)}` : esc(x.stage || "");
  return `<a class="card" href="#/video/${x.id}"><div class="thumb" ${thumb}>${x.has_thumb ? "" : "processing…"}</div>
    <div class="meta"><div class="t" title="${esc(x.filename)}">${esc(x.description || x.filename)}</div><div class="s"><span>${info}</span><span class="st ${x.status}">${esc(st)}</span></div></div></a>`;
}

async function detail(id) {
  const v = $("#view");
  let x;
  try { x = await api("/api/videos/" + id); } catch (e) { v.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  const head = `<div class="head"><h2>${esc(x.description || x.filename)}</h2>
    <a class="btn" href="/api/videos/${x.id}/original">Original</a>
    ${x.status !== "processing" && x.status !== "queued" ? `<button class="btn danger" id="del">Delete</button>` : ""}</div>`;

  if (x.status === "queued" || x.status === "processing") {
    v.innerHTML = head + `<div class="prog"><div>${esc(x.stage || "Queued")}</div><div class="bar"><i style="width:${x.progress * 100}%"></i></div>
      <small style="color:var(--mute)">${Math.round(x.progress * 100)}% · runs one video at a time</small></div>`;
    pollTimer = setTimeout(() => detail(id), 1500); return;
  }
  if (x.status === "failed") {
    v.innerHTML = head + `<div class="prog"><p class="err">${esc(x.error)}</p>${settingsPanel(x)}</div>`;
    bindDetail(x); return;
  }

  const r = x.result, s = r.stats;
  const notes = (r.notes || []).map(n => `<div class="note">${esc(n)}</div>`).join("");
  const rows = r.rallies.map(a => `<div class="row ${a.selected ? "" : "off"}" data-i="${a.id - 1}"><span class="n">#${a.id}</span>
      <span>${fmt(a.start)} – ${fmt(a.end)}${a.highlight ? '<span class="star">★ highlight</span>' : ""}${a.selected ? "" : ' <small>(filtered)</small>'}</span>
      <span class="d">${a.duration.toFixed(1)}s ${a.clip ? `<a href="/api/videos/${x.id}/files/${a.clip}?download=true" title="Download clip" onclick="event.stopPropagation()">⬇</a>` : ""}</span></div>`).join("");
  const segs = r.rallies.filter(a => a.selected || a.highlight).map(a => `<i class="${a.highlight ? "hl" : ""}" style="left:${100 * a.start / r.source.duration}%;width:${Math.max(0.15, 100 * a.duration / r.source.duration)}%"></i>`).join("");
  const out = r.outputs || {};
  const f = n => `/api/videos/${x.id}/files/${n}`;
  const label = (kind, n, all) => (kind === "rallies" ? "Rallies" : "Highlights") + (all.length > 1 ? ` ${all.indexOf(n) + 1}` : "");
  const tabBtns = ["rallies", "highlights"].flatMap(k => (out[k] || []).map(n => `<button data-src="${f(n)}">${label(k, n, out[k])}</button>`)).join("");
  const dlBtns = ["rallies", "highlights", "clips_zip"].flatMap(k => (out[k] || []).map(n =>
    `<a class="btn" href="${f(n)}?download=true">⬇ ${k === "clips_zip" ? "All clips (zip)" : label(k, n, out[k])}</a>`)).join("");
  v.innerHTML = head + (x.description ? `<p class="desc">${esc(x.filename)}</p>` : "") + notes + `
    <div class="stats">
      <div class="stat"><b>${s.rally_count}</b><span>rallies kept${s.detected_count !== s.rally_count ? ` of ${s.detected_count}` : ""}</span></div>
      <div class="stat"><b>${fmt(s.play_seconds)}</b><span>play time</span></div>
      <div class="stat"><b>${fmt(s.removed_seconds)}</b><span>dead time removed</span></div>
      <div class="stat"><b>${s.highlight_count}</b><span>highlights</span></div>
      <div class="stat"><b>${s.longest_rally}s</b><span>longest rally</span></div>
    </div>
    <div class="layout"><div>
      <div class="tabs">${tabBtns}<button data-src="/api/videos/${x.id}/original" data-orig="1">Original</button></div>
      <div class="player"><video id="vid" controls preload="metadata"></video></div>
      <div class="timeline" id="tl" title="Kept rallies on the original timeline (blue = highlight)">${segs}</div>
      <p style="color:var(--mute);font-size:12px">Method: ${esc(r.method)} · confidence ${esc(r.confidence)} · ${r.debug.total_hits ?? 0} ball contacts heard · highlights: ${esc(r.highlight_rule || "")}</p>
      <div class="tabs" style="flex-wrap:wrap">${dlBtns}</div>
      ${settingsPanel(x)}
    </div>
    <div class="list" id="list">${rows || '<p class="empty" style="padding:16px">No rallies detected. Try lowering hit sensitivity or min contacts.</p>'}</div></div>`;
  bindDetail(x);
}

function settingsPanel(x) {
  return `<details class="adv" style="margin-top:14px"><summary>Tune detection & reprocess</summary>
    <div id="settings-edit"></div><p><button class="btn acc" id="reproc">Reprocess</button></p></details>`;
}

function bindDetail(x) {
  const del = $("#del");
  if (del) del.onclick = async () => { if (confirm("Delete this video and all its outputs? This cannot be undone.")) { await api("/api/videos/" + x.id, {method: "DELETE"}); location.hash = "#/videos"; } };
  const se = $("#settings-edit");
  if (se) { settingsForm(se, x.settings); $("#reproc").onclick = async () => {
    await api(`/api/videos/${x.id}/reprocess`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(readSettings(se))}); detail(x.id); }; }
  const vid = $("#vid"); if (!vid || !x.result) return;
  const rallies = x.result.rallies;
  let mode = "orig";
  const tabs = [...document.querySelectorAll(".tabs button[data-src]")];
  const select = b => { tabs.forEach(t => t.classList.toggle("on", t === b)); vid.src = b.dataset.src; mode = b.dataset.orig ? "orig" : "cut"; };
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
  const h = location.hash || "#/";
  document.querySelectorAll("nav a").forEach(a => a.classList.toggle("on", a.getAttribute("href") === h));
  if (h.startsWith("#/video/")) return detail(h.slice(8));
  if (h === "#/videos") return videos();
  home();
}

(async () => {
  defaults = await api("/api/settings/defaults").catch(() => ({}));
  health(); window.addEventListener("hashchange", route); route();
})();
