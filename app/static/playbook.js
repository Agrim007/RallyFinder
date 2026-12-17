"use strict";
/* Playbook: tag points, coach both players, cut reels. Uses $, esc, fmt, api from app.js. */

let PB = null, pbVid = null, pbCur = 0, pbStopAt = null, pbSaveT = null, pbTimer = null, pbAuto = true, pbStopEnd = true;
const PHASES = [["serve", "Serve", "1", "q"], ["return", "Return", "2", "w"], ["third", "3rd ball", "3", "e"], ["rally", "Rally", "4", "r"]];
const KEYMAP = {}; PHASES.forEach(([p, , w, e]) => { KEYMAP[w] = p + "_win"; KEYMAP[e] = p + "_err"; });
const nm = k => PB.state.players[k];
const other = k => k === "a" ? "b" : "a";

async function playbookIndex() {
  const v = $("#view");
  const list = (await api("/api/videos")).filter(x => x.status === "done");
  v.innerHTML = `<div class="page"><div class="page-head"><h1>Playbook</h1>
    <p class="sub">Tag who won each point. Rallix keeps the score, coaches both players and cuts reels of the moments that matter.</p></div>` +
    (list.length ? `<div class="grid">${list.map(x => card(x).replace(`href="#/video/${x.id}"`, `href="#/playbook/${x.id}"`)).join("")}</div>`
      : `<div class="empty"><div class="drop-ball"></div><h2>Nothing to analyse yet</h2><p>Playbook works on videos Rallix has already cut. Add a match first.</p><a class="btn primary lg" href="#/new">Add a video</a></div>`) + `</div>`;
}

async function playbookPage(id) {
  const v = $("#view");
  pbVid = id; PB = null; pbCur = 0;
  let x;
  try { x = await api("/api/videos/" + id); PB = await api(`/api/videos/${id}/playbook`); }
  catch (e) {
    v.innerHTML = `<div class="page"><div class="empty"><h2>Playbook isn't ready for this video</h2><p>${esc(e.message)}</p><a class="btn primary" href="#/playbook">Back to Playbook</a></div></div>`;
    return;
  }
  const first = PB.points.findIndex(p => !p.tag || (!p.tag.w && !p.tag.skip));
  pbCur = Math.max(0, first);
  v.innerHTML = `<div class="page pb">
    <div class="vhead"><div class="titles"><a class="back" href="#/video/${id}">← ${esc(x.description || x.filename)}</a>
      <h1>Playbook</h1><p class="file">Tag the points as you watch. Advice and reels update as you go.</p></div>
      <div class="actions"><a class="btn sm" href="#/video/${id}">Rally cut</a></div></div>
    <section class="panel pb-setup" aria-label="Players and match setup">
      <div class="pb-names">
        <label class="pname a"><i aria-hidden="true"></i><input id="pn-a" maxlength="24" aria-label="Player A name" value="${esc(nm("a"))}"></label>
        <span class="vs">vs</span>
        <label class="pname b"><i aria-hidden="true"></i><input id="pn-b" maxlength="24" aria-label="Player B name" value="${esc(nm("b"))}"></label>
      </div>
      <div class="pb-opts">
        <div class="opt"><span>Footage is</span><div class="seg-ctl" id="pb-mode"><button data-m="match">A match</button><button data-m="practice">Practice</button></div></div>
        <div class="opt" id="pb-first-wrap"><span>First to serve</span><div class="seg-ctl" id="pb-first"><button data-f="a"></button><button data-f="b"></button></div></div>
        <label class="opt tg" id="pb-switch-wrap"><input type="checkbox" id="pb-switch">Players change ends each game</label>
      </div>
      <div class="pb-games" id="pb-games" aria-live="polite"></div>
    </section>
    <section class="panel pb-track" id="pb-track" aria-label="Ball tracking"></section>
    <div class="pb-main">
      <div class="pb-left">
        ${stageHtml(id)}
        <div class="pb-strip" id="pb-strip" aria-label="Points, coloured by who won"></div>
        <div class="pb-now" id="pb-now"></div>
        <div class="panel pb-pad" id="pb-pad"></div>
      </div>
      <div class="list pb-list" id="pb-list"></div>
    </div>
    <section class="pb-coach" aria-labelledby="coach-h">
      <div class="pb-sec-head"><h2 id="coach-h">Coach's corner</h2><p>Built from your tags and the rally timings, with ideas from Table Tennis Daily and other coaches (sources below).</p></div>
      <div class="pb-coach-grid" id="pb-coach"></div>
    </section>
    <section class="pb-maps" id="pb-maps" hidden></section>
    <section class="panel pb-reels" aria-labelledby="reels-h"><div class="pb-sec-head"><h2 id="reels-h">Make a reel</h2>
      <p>Cut tagged points into a 16:9 YouTube video, 9:16 Shorts, or both. Your rally cut stays as it is.</p></div>
      <div id="pb-reelmaker"></div><div id="pb-reellist"></div></section>
    <footer class="pb-sources" id="pb-sources"></footer>
  </div>`;
  bindSetup(); renderAll(); stageInit(); bindVideo(); pollJob();
  loadTracking().then(stageDraw);
}

/* ---------------------------------------------------------------- render */

function renderAll() { renderSetup(); renderTrackPanel(); renderStrip(); renderNow(); renderPad(); renderList(); renderCoach(); renderBounceMaps(); renderReels(); renderSources(); }

function renderSetup() {
  document.querySelectorAll("#pb-mode button").forEach(b => b.classList.toggle("on", b.dataset.m === PB.state.mode));
  document.querySelectorAll("#pb-first button").forEach(b => { b.textContent = nm(b.dataset.f); b.classList.toggle("on", b.dataset.f === PB.state.first_server); });
  $("#pb-first-wrap").hidden = $("#pb-switch-wrap").hidden = PB.state.mode !== "match";
  $("#pb-switch").checked = PB.state.switch_ends !== false;
  const g = PB.games, pr = PB.progress;
  const games = PB.state.mode === "match" && g.length
    ? g.map((x, i) => `<span class="game ${x.done ? "" : "live"}"><small>Game ${i + 1}</small><b class="${x.winner === "a" ? "w" : ""}">${x.a}</b><b class="${x.winner === "b" ? "w" : ""}">${x.b}</b></span>`).join("")
    : "";
  const pct = pr.counted ? Math.round(100 * pr.tagged / pr.counted) : 0;
  const warn = PB.state.mode === "match" && pr.server_mismatch ? `<p class="warn">${pr.server_mismatch} serve or return tag${pr.server_mismatch > 1 ? "s don't" : " doesn't"} match the serve order. Check who served first, or mark warm-up rallies as not a point.</p>` : "";
  $("#pb-games").innerHTML = `<div class="tagged"><div class="ring" style="--p:${pct}"><span>${pct}%</span></div><div><b>${pr.tagged} of ${pr.counted}</b><small>points tagged</small></div></div>${games}${warn}`;
}

function bindSetup() {
  ["a", "b"].forEach(k => $("#pn-" + k).addEventListener("input", e => { PB.state.players[k] = e.target.value; renderSetup(); renderPad(); queueSave(); }));
  document.querySelectorAll("#pb-mode button").forEach(b => b.onclick = () => { PB.state.mode = b.dataset.m; renderSetup(); queueSave(0); });
  document.querySelectorAll("#pb-first button").forEach(b => b.onclick = () => { PB.state.first_server = b.dataset.f; renderSetup(); queueSave(0); });
  $("#pb-switch").onchange = e => { PB.state.switch_ends = e.target.checked; queueSave(0); };
}

const winClass = p => p.tag?.skip ? "skip" : p.tag?.w || "";
function renderStrip() {
  const dur = PB.source.duration;
  $("#pb-strip").innerHTML = PB.points.map((p, i) => `<button class="${winClass(p)} ${i === pbCur ? "cur" : ""} ${p.tag?.star ? "star" : ""}" data-i="${i}"
    style="left:${100 * p.start / dur}%;width:${Math.max(0.35, 100 * p.duration / dur)}%" title="Point ${p.id}" aria-label="Point ${p.id}"></button>`).join("");
  $("#pb-strip").querySelectorAll("button").forEach(b => b.onclick = () => go(+b.dataset.i, true));
}

function renderNow() {
  const p = PB.points[pbCur]; if (!p) { $("#pb-now").innerHTML = ""; return; }
  const sc = p.score;
  const score = PB.state.mode === "match" && sc ? `<span class="sc">Game ${sc.game}, ${sc.a}-${sc.b} <em>${esc(nm(sc.server))} serving</em></span>` : "";
  $("#pb-now").innerHTML = `<div class="where"><b>Point ${p.id}</b><span>of ${PB.points.length}</span><span>${fmt(p.start)} to ${fmt(p.end)}</span>${score}</div>
    <div class="nav"><button class="btn sm" id="pb-prev" aria-label="Previous point">← Prev <kbd>J</kbd></button>
      <button class="btn sm sky" id="pb-replay">Replay <kbd>P</kbd></button>
      <button class="btn sm" id="pb-next" aria-label="Next point">Next <kbd>K</kbd> →</button></div>
    <div class="toggles"><label><input type="checkbox" id="pb-stopend" ${pbStopEnd ? "checked" : ""}>Pause at end of point</label>
      <label><input type="checkbox" id="pb-auto" ${pbAuto ? "checked" : ""}>Jump to next point after tagging</label></div>`;
  $("#pb-prev").onclick = () => go(pbCur - 1, true);
  $("#pb-next").onclick = () => go(pbCur + 1, true);
  $("#pb-replay").onclick = () => playPoint();
  $("#pb-stopend").onchange = e => { pbStopEnd = e.target.checked; if (!pbStopEnd) pbStopAt = null; };
  $("#pb-auto").onchange = e => { pbAuto = e.target.checked; };
}

function renderPad() {
  const p = PB.points[pbCur]; if (!p) { $("#pb-pad").innerHTML = ""; return; }
  const t = p.tag || {};
  const cell = (k, label, key) => `<button class="how ${t.how === k ? "on" : ""}" data-how="${k}">${label}<kbd>${key.toUpperCase()}</kbd></button>`;
  const errLabel = {serve: "Serve fault", return: "Missed return", third: "Missed 3rd ball", rally: "Rally error"};
  $("#pb-pad").innerHTML = `
    <div class="pad-q"><h3>Who won point ${p.id}?</h3>
      <div class="who">${["a", "b"].map(k => `<button class="w ${k} ${t.w === k ? "on" : ""}" data-w="${k}"><i></i>${esc(nm(k))}<kbd>${k.toUpperCase()}</kbd></button>`).join("")}</div></div>
    <div class="pad-q"><h3>How did it end? <small>${t.w ? "" : "optional, but it sharpens the advice"}</small></h3>
      <div class="how-grid" role="group" aria-label="How the point ended">
        <span></span><span class="colh">${t.w ? esc(nm(t.w)) + " hit a winner" : "Winner"}</span><span class="colh">${t.w ? esc(nm(other(t.w))) + " made an error" : "Error"}</span>
        ${PHASES.map(([ph, label, wk, ek]) => `<span class="rowh">${label}</span>${cell(ph + "_win", label + " winner", wk)}${cell(ph + "_err", errLabel[ph], ek)}`).join("")}
      </div></div>
    <div class="pad-foot">
      <button class="btn sm ${t.star ? "lime" : ""}" id="pb-star" aria-pressed="${!!t.star}">${t.star ? "★ Starred" : "☆ Star"} <kbd>S</kbd></button>
      <button class="btn sm ${t.skip ? "sky" : ""}" id="pb-skip" aria-pressed="${!!t.skip}">Not a point <kbd>X</kbd></button>
      <button class="btn ghost sm" id="pb-clear">Clear tag</button>
      <input id="pb-note" maxlength="200" placeholder="Note for this point (optional)" value="${esc(t.note || "")}" aria-label="Note for this point">
    </div>`;
  $("#pb-pad").querySelectorAll("[data-w]").forEach(b => b.onclick = () => setTag({w: b.dataset.w, skip: false}));
  $("#pb-pad").querySelectorAll("[data-how]").forEach(b => b.onclick = () => setTag({how: (p.tag?.how === b.dataset.how) ? null : b.dataset.how, skip: false}));
  $("#pb-star").onclick = () => setTag({star: !t.star}, false);
  $("#pb-skip").onclick = () => setTag({skip: !t.skip, w: null, how: null});
  $("#pb-clear").onclick = () => { p.tag = null; refreshLocal(); queueSave(); };
  $("#pb-note").oninput = e => { p.tag = {...(p.tag || {}), note: e.target.value}; queueSave(); };
}

function renderList() {
  const rows = PB.points.map((p, i) => {
    const t = p.tag || {}, how = PB.hows[t.how];
    const who = t.skip ? `<span class="chip skip">Not a point</span>` : t.w ? `<span class="chip ${t.w}">${esc(nm(t.w))}</span>` : `<span class="chip none">Untagged</span>`;
    return `<div class="prow ${i === pbCur ? "on" : ""} ${t.skip ? "off" : ""}" data-i="${i}" role="button" tabindex="0">
      <span class="n">${p.id}${t.star ? "<b class='st' title='Starred'>★</b>" : ""}</span>
      <span class="when">${fmt(p.start)}<small>${p.play.toFixed(0)} s${p.shots ? `, ${p.shots} shots` : ""}</small></span>
      <span class="res">${who}${how ? `<small>${esc(how.label)}</small>` : ""}</span>
      <span class="lesson">${esc(p.lesson)}</span></div>`;
  }).join("");
  $("#pb-list").innerHTML = `<div class="list-head"><h2>Points</h2><span>${PB.progress.tagged} tagged</span></div>
    <div class="phead"><span>#</span><span>Time</span><span>Result</span><span>What to take from it</span></div>${rows}`;
  $("#pb-list").querySelectorAll(".prow").forEach(r => {
    r.onclick = () => go(+r.dataset.i, true);
    r.onkeydown = e => { if (e.key === "Enter") go(+r.dataset.i, true); };
  });
  const row = $("#pb-list .prow.on"), box = $("#pb-list");  // scroll only the list, never the page
  if (row && box.scrollHeight > box.clientHeight) {
    const top = row.offsetTop - 90, bottom = row.offsetTop + row.offsetHeight - box.clientHeight;
    if (box.scrollTop > top) box.scrollTop = top; else if (box.scrollTop < bottom) box.scrollTop = bottom + 8;
  }
}

const srcLink = k => PB.sources[k] ? ` <a href="${PB.sources[k].url}" target="_blank" rel="noopener" class="src">Source</a>` : "";
const cardHtml = c => `<article class="cc"><h4>${esc(c.title)}</h4><p>${esc(c.body)}</p>
  ${c.drill ? `<p class="drill"><b>Try this:</b> ${esc(c.drill)}</p>` : ""}
  <p class="ev">${esc(c.evidence || "")}${srcLink(c.source)}</p></article>`;

function playerCol(k) {
  const d = PB.players[k], c = PB.coach[k], o = other(k), match = PB.state.mode === "match";
  const stats = [[d.won, "points won"], [d.total_winners, "winners"], [d.total_errors, "errors"]]
    .concat(match ? [[d.serve_pct == null ? "–" : d.serve_pct + "%", "won on serve"], [d.recv_pct == null ? "–" : d.recv_pct + "%", "won receiving"], [d.games_won, "games"]] : [[d.best_run, "best run"]]);
  const sec = (title, cards, empty) => `<div class="csec"><h3>${title}</h3>${cards.length ? cards.map(cardHtml).join("") : `<p class="none">${empty}</p>`}</div>`;
  const body = (c.ready || c.work_on.length || c.strengths.length || c.beat.length)
    ? sec("Keep doing", c.strengths, "No standout strength yet. Tag how points ended to find one.") +
      sec("Work on", c.work_on, "") +
      sec(`How ${esc(nm(o))} can beat ${esc(nm(k))}`, c.beat, "No clear pattern to exploit yet.")
    : `<p class="none">Tag at least 4 points to get advice for ${esc(nm(k))}. Pressing <kbd>A</kbd> or <kbd>B</kbd> while watching is enough to start.</p>`;
  return `<div class="pcol ${k}"><div class="phd"><i></i><h3>${esc(nm(k))}</h3></div>
    <dl class="pstats">${stats.map(([v, l]) => `<div><dd>${v}</dd><dt>${l}</dt></div>`).join("")}</dl>${body}</div>`;
}

function butterfly() {
  const A = PB.players.a, B = PB.players.b;
  const rows = PHASES.map(([ph, label]) => [label, A.winners[ph] + A.gifted[ph], B.winners[ph] + B.gifted[ph]]);
  const max = Math.max(1, ...rows.flatMap(r => [r[1], r[2]]));
  const bucket = ["quick", "medium", "long"].map(b => [{quick: "Quick points", medium: "Medium", long: "Long rallies"}[b], A.bucket[b][0], B.bucket[b][0]]);
  const bar = ([label, a, b]) => `<div class="bf-row"><span class="bf-a"><i style="width:${100 * a / max}%"></i><b>${a || ""}</b></span>
      <span class="bf-l">${label}</span><span class="bf-b"><i style="width:${100 * b / max}%"></i><b>${b || ""}</b></span></div>`;
  const split = ([label, a, b]) => { const t = a + b; return `<div class="sp-row"><span class="bf-l">${label}</span>
      <span class="sp">${t ? `<i class="a" style="flex:${a}">${a || ""}</i><i class="b" style="flex:${b}">${b || ""}</i>` : `<em>none tagged</em>`}</span></div>`; };
  return `<figure class="chart"><figcaption>Where points were won</figcaption>
      <div class="bf-key"><span class="a">${esc(nm("a"))}</span><span class="b">${esc(nm("b"))}</span></div>
      ${rows.map(bar).join("")}<p class="cap">Counts the shot that ended each point: a winner, or the other player's error.</p></figure>
    <figure class="chart"><figcaption>Who won by rally length</figcaption>${bucket.map(split).join("")}</figure>`;
}

function momentum() {
  if (PB.state.mode !== "match") return "";
  const pts = PB.points.filter(p => p.score && p.tag?.w);
  if (pts.length < 3) return "";
  const W = 320, H = 120, n = pts.length, xs = i => 10 + (W - 20) * i / Math.max(1, n - 1);
  const diffs = pts.map(p => p.score.after[0] - p.score.after[1]);
  const m = Math.max(3, ...diffs.map(Math.abs)), ys = d => H / 2 - (H / 2 - 10) * d / m;
  let path = "", sep = "";
  pts.forEach((p, i) => {
    const newGame = i > 0 && p.score.game !== pts[i - 1].score.game;
    if (newGame) sep += `<line x1="${(xs(i) + xs(i - 1)) / 2}" x2="${(xs(i) + xs(i - 1)) / 2}" y1="4" y2="${H - 4}" class="gsep"/>`;
    path += `${i === 0 || newGame ? "M" : "L"}${xs(i).toFixed(1)},${ys(diffs[i]).toFixed(1)} `;
  });
  const dots = pts.map((p, i) => `<circle cx="${xs(i).toFixed(1)}" cy="${ys(diffs[i]).toFixed(1)}" r="3.2" class="${p.tag.w}"/>`).join("");
  return `<figure class="chart"><figcaption>Momentum</figcaption>
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Score difference after each point">
      <text x="4" y="12" class="lab">${esc(nm("a"))} ahead</text><text x="4" y="${H - 4}" class="lab">${esc(nm("b"))} ahead</text>
      <line x1="0" x2="${W}" y1="${H / 2}" y2="${H / 2}" class="zero"/>${sep}<path d="${path}" class="mline"/>${dots}</svg>
    <p class="cap">Lead within each game after every tagged point. Lines mark new games.</p></figure>`;
}

function renderCoach() {
  const read = PB.match_read.length ? PB.match_read.map(cardHtml).join("") : `<p class="none">No rallies to read.</p>`;
  $("#pb-coach").innerHTML = playerCol("a") +
    `<div class="pcol mid"><div class="phd"><h3>Match read</h3></div><p class="sub">From rally timings alone, before any tagging.</p>
      ${read}${PB.progress.tagged ? butterfly() + momentum() : ""}</div>` + playerCol("b");
}

function renderReels() {
  const anyBusy = PB.job && (PB.job.status === "queued" || PB.job.status === "processing");
  const job = PB.job && PB.job.kind !== "track" ? PB.job : null, busyJob = job && anyBusy;
  const chosen = $("#pb-reelmaker [name=coll]:checked")?.value || "all";
  const opts = PB.collections.map(c => `<label class="coll ${c.count ? "" : "zero"}"><input type="radio" name="coll" value="${c.key}" ${c.key === chosen ? "checked" : ""} ${c.count ? "" : "disabled"}>
      <span>${esc(c.label)}<b>${c.count}</b></span></label>`).join("");
  const keep = id => $("#pb-reelmaker #" + id) ? $("#pb-reelmaker #" + id).checked : null;
  const title = $("#rf-title")?.value || "";
  const lf = keep("rf-long") ?? true, sf = keep("rf-short") ?? true, ov = keep("rf-ov") ?? true;
  const tracked = PB.tracking.state === "ready";
  const fxv = id => tracked ? (keep(id) ?? true) : false;
  const tc = $("#rf-color")?.value || FX.color, tl = $("#rf-len")?.value || FX.len, mc = $("#rf-corner")?.value || "right-top";
  const sel = (id, opts, v) => `<select id="${id}" ${tracked ? "" : "disabled"}>${opts.map(([k, l]) => `<option value="${k}" ${k === v ? "selected" : ""}>${l}</option>`).join("")}</select>`;
  const fxBlock = `<fieldset class="fmts fxs"><legend>Ball tracking on the video</legend>
      ${tracked ? "" : `<p class="hint2">Track the ball (Ball tracking, above) to switch these on.</p>`}
      <label><input type="checkbox" id="rf-tracer" ${fxv("rf-tracer") ? "checked" : ""} ${tracked ? "" : "disabled"}>Ball tracer</label>
      <span class="fxo">Colour ${sel("rf-color", Object.keys(FX_COLORS).map(c => [c, c[0].toUpperCase() + c.slice(1)]), tc)}
        Length ${sel("rf-len", [["short", "Short"], ["medium", "Medium"], ["long", "Long"]], tl)}</span>
      <label><input type="checkbox" id="rf-marks" ${fxv("rf-marks") ? "checked" : ""} ${tracked ? "" : "disabled"}>Bounce marks</label>
      <label><input type="checkbox" id="rf-map" ${fxv("rf-map") ? "checked" : ""} ${tracked ? "" : "disabled"}>Bounce map in the corner</label>
      <span class="fxo">Corner ${sel("rf-corner", [["right-top", "Top right"], ["left-top", "Top left"], ["right-bottom", "Bottom right"], ["left-bottom", "Bottom left"]], mc)}</span></fieldset>`;
  const status = job && job.status !== "done" ? `<div class="rjob ${job.status}">
      ${busyJob ? `<div class="bar"><i style="width:${(job.progress || 0) * 100}%"></i></div><span>${esc(job.stage)}</span><button class="btn danger sm" id="rf-stop">Stop</button>`
        : job.status === "failed" ? `<span class="err">Reel failed: ${esc(job.error || "")}</span>` : `<span>Reel stopped.</span>`}</div>` : "";
  $("#pb-reelmaker").innerHTML = `<fieldset class="colls"><legend>Which points</legend>${opts}</fieldset>
    <div class="rf-row"><fieldset class="fmts"><legend>Formats</legend>
      <label><input type="checkbox" id="rf-long" ${lf ? "checked" : ""}>Long-form YouTube (16:9)</label>
      <label><input type="checkbox" id="rf-short" ${sf ? "checked" : ""}>Reels / Shorts (9:16)</label>
      <label><input type="checkbox" id="rf-ov" ${ov ? "checked" : ""}>Show names and score on the video</label></fieldset>
      ${fxBlock}
      <label class="rf-title">Reel name<input id="rf-title" maxlength="60" placeholder="Optional, e.g. Sunday league final" value="${esc(title)}"></label>
      <button class="btn primary lg" id="rf-go" ${anyBusy ? "disabled" : ""}>${busyJob ? "Making reel…" : anyBusy ? "Waiting for tracking…" : "Make reel"}</button></div>${status}`;
  $("#rf-go").onclick = makeReel;
  if ($("#rf-stop")) $("#rf-stop").onclick = async () => { $("#rf-stop").disabled = true; await api(`/api/videos/${pbVid}/playbook/reels/stop`, {method: "POST"}).catch(() => {}); };
  const f = n => `/api/videos/${pbVid}/files/${n}`;
  $("#pb-reellist").innerHTML = PB.reels.length ? `<h3 class="rl-h">Your reels</h3><div class="reels">${PB.reels.map(r => {
    const all = [...(r.files.long || []).map((n, i, a) => [n, "Long-form" + (a.length > 1 ? " " + (i + 1) : "")]), ...(r.files.short || []).map((n, i, a) => [n, "Short" + (a.length > 1 ? " " + (i + 1) : "")])];
    return `<article class="reel"><div class="rv ${r.files.long ? "" : "tall"}"><video controls preload="metadata" src="${f(all[0][0])}"></video></div>
      <div class="rm"><h4>${esc(r.label)}</h4>${r.title ? `<small class="rk">${esc(PB.collections.find(c => c.key === r.collection)?.label || "")}</small>` : ""}<p>${r.count} points, ${fmt(r.seconds)}${r.overlay ? ", with score" : ""}${(r.effects || []).length ? ", with " + r.effects.map(e => ({tracer: "tracer", bounce_marks: "bounce marks", mini_map: "bounce map"})[e]).join(" and ") : ""}</p>
      <div class="rd">${all.map(([n, l]) => `<a class="btn sm ${l.startsWith("Short") ? "lime" : ""}" href="${f(n)}?download=true">Download ${l.toLowerCase()}</a>`).join("")}
      <button class="btn ghost sm" data-del="${r.id}">Delete</button></div></div></article>`; }).join("")}</div>` : "";
  $("#pb-reellist").querySelectorAll("[data-del]").forEach(b => b.onclick = async () => {
    if (!confirm("Delete this reel? The points and tags stay.")) return;
    await api(`/api/videos/${pbVid}/playbook/reels/${b.dataset.del}`, {method: "DELETE"}); await refresh();
  });
}

function renderSources() {
  $("#pb-sources").innerHTML = `<h3>Where the coaching comes from</h3><p>Advice is written for Rallix from principles taught by these coaches and communities. Read the originals for depth.</p>
    <ul>${Object.values(PB.sources).map(s => `<li><a href="${s.url}" target="_blank" rel="noopener">${esc(s.title)}</a></li>`).join("")}</ul>
    <p>Keys: <kbd>A</kbd>/<kbd>B</kbd> who won, <kbd>1</kbd>–<kbd>4</kbd> winners, <kbd>Q</kbd>–<kbd>R</kbd> errors, <kbd>S</kbd> star, <kbd>X</kbd> not a point, <kbd>J</kbd>/<kbd>K</kbd> previous/next, <kbd>P</kbd> replay, <kbd>Space</kbd> play/pause.</p>`;
}

/* ---------------------------------------------------------------- actions */

function refreshLocal() { renderStrip(); renderPad(); renderList(); }

function setTag(patch, advance = true) {
  const p = PB.points[pbCur]; if (!p) return;
  p.tag = {...(p.tag || {}), ...patch};
  refreshLocal(); queueSave();
  const t = p.tag;
  if (advance && pbAuto && ((t.w && t.how) || t.skip)) {
    const nxt = PB.points.findIndex((q, i) => i > pbCur && !(q.tag && (q.tag.w || q.tag.skip)));
    setTimeout(() => go(nxt >= 0 ? nxt : Math.min(pbCur + 1, PB.points.length - 1), true), 280);
  }
}

function go(i, play) {
  if (!PB || i < 0 || i >= PB.points.length) return;
  pbCur = i; renderStrip(); renderNow(); renderPad(); renderList();
  if (play) playPoint();
}

function playPoint() {
  const p = PB.points[pbCur], v = $("#pbv"); if (!p || !v) return;
  pbStopAt = pbStopEnd ? p.end : null;
  const start = () => { v.currentTime = p.start; v.play().catch(() => {}); };
  v.readyState >= 1 ? start() : v.addEventListener("loadedmetadata", start, {once: true});
}

function bindVideo() {
  const v = $("#pbv");
  v.addEventListener("timeupdate", () => { if (pbStopAt != null && v.currentTime >= pbStopAt) { v.pause(); pbStopAt = null; } });
  v.addEventListener("seeking", () => { const p = PB.points[pbCur]; if (p && (v.currentTime < p.start - 1 || v.currentTime > p.end + 1)) pbStopAt = null; });
}

function payload() {
  const points = {};
  PB.points.forEach(p => { if (p.tag) points[p.id] = p.tag; });
  return {mode: PB.state.mode, first_server: PB.state.first_server, switch_ends: PB.state.switch_ends !== false,
          players: {a: $("#pn-a").value, b: $("#pn-b").value}, points};
}

function applyPayload(r) {
  const typing = document.activeElement && ["pn-a", "pn-b", "pb-note"].includes(document.activeElement.id);
  const before = PB ? JSON.stringify([PB.tracking.state, PB.tracking.stats]) : "";
  PB = {...r, state: {...r.state, players: typing && PB ? PB.state.players : r.state.players}};
  renderSetup(); renderTrackPanel(); renderStrip(); renderNow(); renderList(); renderCoach(); renderBounceMaps(); renderReels(); renderFxBar();
  if (!typing) renderPad();
  if (JSON.stringify([PB.tracking.state, PB.tracking.stats]) !== before) loadTracking().then(stageDraw); else stageDraw();
}

async function saveNow(extra = {}) {
  clearTimeout(pbSaveT); pbSaveT = null;
  const r = await api(`/api/videos/${pbVid}/playbook`, {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify({...payload(), ...extra})});
  if (r && pbVid) applyPayload(r);
}
async function flushSave() { if (pbSaveT) await saveNow(); }

function queueSave(delay = 450) {
  clearTimeout(pbSaveT);
  pbSaveT = setTimeout(async () => {
    pbSaveT = null;
    const vid = pbVid;
    try {
      const r = await api(`/api/videos/${vid}/playbook`, {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload())});
      if (vid !== pbVid || pbSaveT) return;  // left the page, or more edits are waiting
      applyPayload(r);
    } catch (e) { console.error(e); }
  }, delay);
}

async function refresh() {
  if (pbSaveT) return;
  const r = await api(`/api/videos/${pbVid}/playbook`);
  if (pbSaveT) return;
  applyPayload(r);
}

async function makeReel() {
  const coll = $("#pb-reelmaker [name=coll]:checked")?.value;
  if (!coll) return;
  const spec = {collection: coll, long: $("#rf-long").checked, short: $("#rf-short").checked, overlay: $("#rf-ov").checked, title: $("#rf-title").value,
                tracer: $("#rf-tracer").checked, tracer_color: $("#rf-color").value, tracer_length: $("#rf-len").value,
                bounce_marks: $("#rf-marks").checked, mini_map: $("#rf-map").checked, map_corner: $("#rf-corner").value};
  if (!spec.long && !spec.short) { alert("Pick at least one format."); return; }
  $("#rf-go").disabled = true;
  try {
    if (pbSaveT) { clearTimeout(pbSaveT); pbSaveT = null;
      await api(`/api/videos/${pbVid}/playbook`, {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload())}); }
    const r = await api(`/api/videos/${pbVid}/playbook/reels`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(spec)});
    applyPayload(r); pollJob();
  } catch (e) { alert(e.message); renderReels(); }
}

function pollJob() {
  clearTimeout(pbTimer);
  const j = PB && PB.job;
  if (!j || (j.status !== "queued" && j.status !== "processing")) return;
  const vid = pbVid;
  pbTimer = setTimeout(async () => { if (vid !== pbVid) return; try { await refresh(); } catch {} pollJob(); }, 1500);
  renderTrackPanel();
}

document.addEventListener("keydown", e => {
  if (!PB || !$("#pb-pad") || e.ctrlKey || e.metaKey || e.altKey) return;
  const tg = e.target.tagName;
  if (tg === "INPUT" || tg === "TEXTAREA" || tg === "SELECT") return;
  const k = e.key.toLowerCase(), v = $("#pbv");
  if (k === "a" || k === "b") setTag({w: k, skip: false});
  else if (KEYMAP[k]) setTag({how: KEYMAP[k], skip: false});
  else if (k === "s") setTag({star: !(PB.points[pbCur].tag?.star)}, false);
  else if (k === "x") setTag({skip: !(PB.points[pbCur].tag?.skip), w: null, how: null});
  else if (k === "j" || k === "arrowleft" && tg !== "VIDEO") go(pbCur - 1, true);
  else if (k === "k" || k === "arrowright" && tg !== "VIDEO") go(pbCur + 1, true);
  else if (k === "p") playPoint();
  else if (k === " " && tg !== "VIDEO" && tg !== "BUTTON") { v.paused ? v.play().catch(() => {}) : v.pause(); }
  else return;
  e.preventDefault();
});

function leavePlaybook() {
  clearTimeout(pbTimer);
  if (pbSaveT) { clearTimeout(pbSaveT); pbSaveT = null;  // flush pending edits before leaving
    if ($("#pn-a")) fetch(`/api/videos/${pbVid}/playbook`, {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload()), keepalive: true}); }
  PB = null; pbVid = null;
}
