const $ = (id) => document.getElementById(id);

let appConfig = null;
let currentSport = "ufc";
let autopilotCount = 1;
let currentVideo = null;
const selectedRanks = new Set();
const activeJobs = new Map();

function fmtTime(sec) {
  sec = Math.max(0, Number(sec) || 0);
  const m = Math.floor(sec / 60);
  const s = (sec % 60).toFixed(1).padStart(4, "0");
  return `${m}:${s}`;
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

// ---------------------------------------------------------------- init & config
async function init() {
  applyConfig(await api("/api/config"));
  await loadHistory();
  await loadOutputs();
}

function applyConfig(cfg) {
  appConfig = cfg;
  // API key & cookies status
  const keySt = $("api-key-status");
  if (cfg.gemini_key_set) {
    keySt.textContent = `· Active (${cfg.gemini_key_hint})`;
    keySt.className = "status-note ok";
    $("gemini-api-key").placeholder = `Saved (${cfg.gemini_key_hint}) — paste to replace`;
  } else {
    keySt.textContent = "· Not set";
    keySt.className = "status-note warn";
    $("gemini-api-key").placeholder = "Paste Google Gemini API key…";
  }

  const ck = cfg.cookies || { path: "", valid: false, count: 0 };
  $("cookies-path").value = ck.path || "";
  const ckSt = $("cookies-status");
  if (ck.valid) {
    ckSt.textContent = `· Loaded (${ck.count} cookies)`;
    ckSt.className = "status-note ok";
  } else if (ck.path) {
    ckSt.textContent = "· File missing or invalid";
    ckSt.className = "status-note warn";
  } else {
    ckSt.textContent = "· Optional";
    ckSt.className = "status-note";
  }

  $("music-dir").value = cfg.music_dir || "";
  $("broll-dir").value = cfg.broll_dir || "";
  $("min-s").value = cfg.clip.min_seconds;
  $("max-s").value = cfg.clip.max_seconds;
  $("opt-caption").value = cfg.captions.style || "A";
  $("opt-wm-pos").value = cfg.watermark.enabled ? cfg.watermark.position : "off";
  $("opt-music-on").checked = cfg.audio.enabled !== false;
  $("opt-music-db").value = cfg.audio.music_volume_db;
  $("opt-broll-on").checked = cfg.broll.enabled !== false;
  $("opt-sharpen").value = cfg.video.sharpen ?? 0.65;
  $("sharp-val").textContent = Number($("opt-sharpen").value).toFixed(2);
  $("opt-trans-zoom").checked = !!cfg.effects.transition_zoom;
  $("opt-cam-switch").checked = !!cfg.effects.camera_switch;
  $("opt-punch-zoom").checked = !!cfg.effects.punch_zoom;
  $("opt-shake").checked = !!cfg.effects.intro_shake;
  $("cache-mb").textContent = `${cfg.cache_mb ?? 0} MB`;

  const ufcSum = cfg.broll_summary?.ufc || { total_clips: 0 };
  const fbSum = cfg.broll_summary?.football || { total_clips: 0 };
  $("sub-ufc").textContent = ufcSum.total_clips ? `${ufcSum.total_clips} B-roll clips ready` : "No UFC B-roll yet";
  $("sub-football").textContent = fbSum.total_clips ? `${fbSum.total_clips} B-roll clips ready` : "Smart face-crop mode";

  $("pill-music").textContent = cfg.music_count ? `🎵 ${cfg.music_count} Tracks` : "🎵 No Music";
  setSport(cfg.sport || "ufc");
}

function setSport(sport) {
  currentSport = sport === "football" ? "football" : "ufc";
  document.documentElement.dataset.sport = currentSport;
  document.querySelectorAll(".sport-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.sport === currentSport);
  });

  const sum = appConfig?.broll_summary?.[currentSport] || { total_clips: 0, entities: {}, generics: {} };
  $("pill-broll").textContent = `🎬 ${currentSport.toUpperCase()}: ${sum.total_clips} Clips`;

  const entStr = Object.entries(sum.entities || {}).map(([k, v]) => `${k} (${v})`).join(", ");
  const genStr = Object.entries(sum.generics || {}).map(([k, v]) => `${k} (${v})`).join(", ");
  if (sum.total_clips > 0) {
    $("broll-tags-info").textContent =
      `Active folder: ${sum.resolved_dir}` +
      (entStr ? ` · Entities: ${entStr}` : "") +
      (genStr ? ` · Fallback: ${genStr}` : "");
  } else {
    $("broll-tags-info").textContent =
      `No B-roll folder found for ${currentSport.toUpperCase()} (create a '${currentSport === "ufc" ? "UFC" : "Football"}' subfolder inside your B-roll folder).`;
  }
}

document.querySelectorAll(".sport-btn").forEach((btn) => {
  btn.addEventListener("click", () => setSport(btn.dataset.sport));
});

document.querySelectorAll(".pill-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    autopilotCount = Number(btn.dataset.count) || 1;
    document.querySelectorAll(".pill-btn").forEach((b) => b.classList.toggle("active", b === btn));
  });
});

// ---------------------------------------------------------------- settings drawer
function openDrawer() {
  $("drawer-backdrop").classList.remove("hidden");
  $("settings-drawer").classList.remove("hidden");
}
function closeDrawer() {
  $("drawer-backdrop").classList.add("hidden");
  $("settings-drawer").classList.add("hidden");
}
$("btn-open-settings").addEventListener("click", openDrawer);
$("btn-close-settings").addEventListener("click", closeDrawer);
$("drawer-backdrop").addEventListener("click", closeDrawer);

$("opt-sharpen").addEventListener("input", () => {
  $("sharp-val").textContent = Number($("opt-sharpen").value).toFixed(2);
});

async function pickFolder(target) {
  try {
    const res = await api("/api/pick-folder", { method: "POST", body: JSON.stringify({ target }) });
    if (res.config) applyConfig(res.config);
  } catch (e) {
    alert(e.message);
  }
}
$("btn-pick-music").addEventListener("click", () => pickFolder("music"));
$("btn-pick-broll").addEventListener("click", () => pickFolder("broll"));

$("btn-toggle-key").addEventListener("click", () => {
  const inp = $("gemini-api-key");
  inp.type = inp.type === "password" ? "text" : "password";
});

$("btn-save-key").addEventListener("click", async () => {
  const val = $("gemini-api-key").value.trim();
  if (!val) return alert("Paste a Google Gemini API key first.");
  try {
    const cfg = await api("/api/api-key", { method: "POST", body: JSON.stringify({ api_key: val }) });
    $("gemini-api-key").value = "";
    applyConfig(cfg);
    const btn = $("btn-save-key");
    btn.textContent = "Saved ✓";
    setTimeout(() => (btn.textContent = "Save"), 1800);
  } catch (e) { alert(e.message); }
});

$("btn-pick-cookies").addEventListener("click", async () => {
  try {
    const res = await api("/api/pick-cookies", { method: "POST" });
    if (res.config) applyConfig(res.config);
  } catch (e) { alert(e.message); }
});

$("cookies-path").addEventListener("change", async () => {
  try {
    const cfg = await api("/api/cookies-path", {
      method: "POST",
      body: JSON.stringify({ path: $("cookies-path").value.trim() }),
    });
    applyConfig(cfg);
  } catch (e) { alert(e.message); }
});

$("music-dir").addEventListener("change", async () => {
  try {
    applyConfig(await api("/api/folder", { method: "POST", body: JSON.stringify({ target: "music", path: $("music-dir").value.trim() }) }));
  } catch (e) { alert(e.message); }
});
$("broll-dir").addEventListener("change", async () => {
  try {
    applyConfig(await api("/api/folder", { method: "POST", body: JSON.stringify({ target: "broll", path: $("broll-dir").value.trim() }) }));
  } catch (e) { alert(e.message); }
});

$("btn-clean-cache").addEventListener("click", async () => {
  try {
    const res = await api("/api/cache/clean", { method: "POST" });
    $("cache-mb").textContent = `${res.cache_mb} MB`;
    const btn = $("btn-clean-cache");
    btn.textContent = `Freed ${res.freed_mb} MB ✓`;
    setTimeout(() => (btn.textContent = "Clean Cache"), 2200);
  } catch (e) { alert(e.message); }
});

function gatherRenderOpts() {
  const wmPos = $("opt-wm-pos").value;
  return {
    sport: currentSport,
    music_enabled: $("opt-music-on").checked,
    music_dir: $("music-dir").value.trim(),
    music_volume_db: Number($("opt-music-db").value) || -17,
    broll_enabled: $("opt-broll-on").checked,
    broll_dir: $("broll-dir").value.trim(),
    sharpen: Number($("opt-sharpen").value),
    layout_mode: $("opt-layout").value,
    caption_style: $("opt-caption").value,
    transition_zoom: $("opt-trans-zoom").checked,
    camera_switch: $("opt-cam-switch").checked,
    punch_zoom: $("opt-punch-zoom").checked,
    intro_shake: $("opt-shake").checked,
    watermark: wmPos !== "off",
    watermark_position: wmPos === "off" ? "top-right" : wmPos,
  };
}

// ---------------------------------------------------------------- history
async function loadHistory() {
  const hist = await api("/api/history");
  const sel = $("history-select");
  sel.innerHTML = `<option value="">Recent Videos (${hist.length})</option>`;
  for (const h of hist) {
    const opt = document.createElement("option");
    opt.value = h.video_id;
    opt.textContent = `[${(h.sport || "ufc").toUpperCase()}] ${h.info.title?.slice(0, 40) || h.video_id}`;
    opt.dataset.payload = JSON.stringify(h);
    sel.appendChild(opt);
  }
}

$("history-select").addEventListener("change", (e) => {
  const opt = e.target.selectedOptions[0];
  if (!opt || !opt.dataset.payload) return;
  const data = JSON.parse(opt.dataset.payload);
  $("yt-url").value = `https://www.youtube.com/watch?v=${data.video_id}`;
  if (data.sport) setSport(data.sport);
  showCandidates(data);
});

// ---------------------------------------------------------------- autopilot & analyze
function setBusy(busy) {
  $("btn-autopilot").disabled = busy;
  $("btn-analyze").disabled = busy;
}

function showLiveProgress(msg, pct, ok = false) {
  $("live-progress").classList.remove("hidden");
  $("live-msg").textContent = msg;
  $("live-pct").textContent = `${pct}%`;
  const fill = $("live-fill");
  fill.style.width = `${pct}%`;
  fill.classList.toggle("ok", ok);
}

$("btn-autopilot").addEventListener("click", async () => {
  const url = $("yt-url").value.trim();
  if (!url) return alert("Please paste a YouTube URL first.");
  setBusy(true);
  showLiveProgress("Launching 1-click Short generation…", 3);

  try {
    const job = await api("/api/autopilot", {
      method: "POST",
      body: JSON.stringify({
        url,
        count: autopilotCount,
        min_s: Number($("min-s").value) || 18,
        max_s: Number($("max-s").value) || 32,
        force: $("opt-force").checked,
        ...gatherRenderOpts(),
      }),
    });
    watchJob(job.id, async (snap) => {
      const pct = Math.round((snap.progress || 0) * 100);
      showLiveProgress(snap.message, pct, snap.status === "done");
      if (snap.status === "done") {
        setBusy(false);
        if (snap.result?.clips) showCandidates(snap.result, true);
        await loadHistory();
        await loadOutputs(snap.result?.outputs?.map((o) => o.output_rel) || []);
        applyConfig(await api("/api/config"));
        $("sec-outputs").scrollIntoView({ behavior: "smooth" });
      } else if (snap.status === "error") {
        setBusy(false);
        alert(snap.error || snap.message);
      }
    });
  } catch (e) {
    setBusy(false);
    alert(e.message);
  }
});

$("btn-analyze").addEventListener("click", async () => {
  const url = $("yt-url").value.trim();
  if (!url) return alert("Please paste a YouTube URL first.");
  setBusy(true);
  showLiveProgress("Analyzing video transcript…", 5);

  try {
    const job = await api("/api/analyze", {
      method: "POST",
      body: JSON.stringify({
        url,
        sport: currentSport,
        min_s: Number($("min-s").value) || 18,
        max_s: Number($("max-s").value) || 32,
        force: $("opt-force").checked,
      }),
    });
    watchJob(job.id, async (snap) => {
      const pct = Math.round((snap.progress || 0) * 100);
      showLiveProgress(snap.message, pct, snap.status === "done");
      if (snap.status === "done") {
        setBusy(false);
        showCandidates(snap.result, false);
        await loadHistory();
        $("sec-candidates").scrollIntoView({ behavior: "smooth" });
      } else if (snap.status === "error") {
        setBusy(false);
        alert(snap.error || snap.message);
      }
    });
  } catch (e) {
    setBusy(false);
    alert(e.message);
  }
});

// ---------------------------------------------------------------- candidates UI
function showCandidates(data, collapsed = false) {
  currentVideo = data;
  selectedRanks.clear();
  $("sec-candidates").classList.remove("hidden");

  const info = data.info || {};
  $("video-meta").innerHTML = `
    ${info.thumbnail ? `<img src="${info.thumbnail}" alt="" />` : ""}
    <div>
      <h3>${escapeHtml(info.title || data.video_id)}</h3>
      <p>${escapeHtml(info.channel || "")} · ${fmtTime(info.duration)} · ${data.clips.length} viral moments</p>
    </div>
  `;

  const list = $("candidates-list");
  list.innerHTML = "";
  for (const c of data.clips) {
    list.appendChild(buildCandidateCard(c, data.video_id));
  }
  list.classList.toggle("hidden", collapsed);
  $("btn-toggle-cands").textContent = collapsed ? `Expand (${data.clips.length})` : "Collapse";
  updateRenderBtn();
}

$("btn-toggle-cands").addEventListener("click", () => {
  const list = $("candidates-list");
  const hide = !list.classList.contains("hidden");
  list.classList.toggle("hidden", hide);
  $("btn-toggle-cands").textContent = hide ? `Expand (${currentVideo?.clips?.length || 0})` : "Collapse";
});

function buildCandidateCard(c, videoId) {
  const card = document.createElement("div");
  card.className = "cand-card";
  card.dataset.rank = c.rank;

  const updateTimes = () => {
    c.duration = Math.max(2, +(c.end - c.start).toFixed(1));
    card.querySelector(".t-start").textContent = fmtTime(c.start);
    card.querySelector(".t-end").textContent = fmtTime(c.end);
    card.querySelector(".dur-pill").textContent = `${c.duration.toFixed(1)}s`;
  };

  card.innerHTML = `
    <div class="cand-top">
      <label class="check">
        <input type="checkbox" class="cand-check" />
        <strong>#${c.rank}</strong>
      </label>
      <span class="score-pill ${c.viral_score >= 8 ? "high" : ""}">${c.viral_score}/10</span>
      <span class="dur-pill">${(c.end - c.start).toFixed(1)}s</span>
    </div>
    <input type="text" class="cand-title" value="${escapeAttr(c.title || "")}" />
    <div class="cand-hook">“${escapeHtml(c.hook || "")}”</div>
    <p class="cand-reason">${escapeHtml(c.reason || "")}</p>
    <div class="cand-words">
      ${(c.emphasis_words || []).map((w) => `<span class="word-tag">${escapeHtml(w)}</span>`).join("")}
    </div>
    <div class="time-row">
      <div class="time-box">
        <span>Start</span>
        <button type="button" data-adj="s-">-</button>
        <strong class="t-start">${fmtTime(c.start)}</strong>
        <button type="button" data-adj="s+">+</button>
      </div>
      <div class="time-box">
        <span>End</span>
        <button type="button" data-adj="e-">-</button>
        <strong class="t-end">${fmtTime(c.end)}</strong>
        <button type="button" data-adj="e+">+</button>
      </div>
    </div>
    <div class="embed-slot hidden"></div>
    <div class="cand-foot">
      <button type="button" class="btn glass-btn sm btn-preview">▶ Preview Clip</button>
      <button type="button" class="btn primary sm btn-render-one">Render Short</button>
    </div>
  `;

  card.querySelector(".cand-title").addEventListener("input", (e) => { c.title = e.target.value; });
  card.querySelector(".cand-check").addEventListener("change", (e) => {
    if (e.target.checked) selectedRanks.add(c.rank);
    else selectedRanks.delete(c.rank);
    card.classList.toggle("selected", e.target.checked);
    updateRenderBtn();
  });

  card.querySelectorAll("[data-adj]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const k = btn.dataset.adj;
      if (k === "s-") c.start = Math.max(0, +(c.start - 0.5).toFixed(1));
      if (k === "s+") c.start = Math.min(c.end - 5, +(c.start + 0.5).toFixed(1));
      if (k === "e-") c.end = Math.max(c.start + 5, +(c.end - 0.5).toFixed(1));
      if (k === "e+") c.end = +(c.end + 0.5).toFixed(1);
      updateTimes();
    });
  });

  card.querySelector(".btn-preview").addEventListener("click", () => {
    const slot = card.querySelector(".embed-slot");
    if (!slot.classList.contains("hidden")) {
      slot.innerHTML = "";
      slot.classList.add("hidden");
      return;
    }
    const s = Math.floor(c.start);
    const e = Math.ceil(c.end);
    slot.classList.remove("hidden");
    slot.innerHTML = `
      <div class="embed-wrap">
        <iframe src="https://www.youtube.com/embed/${videoId}?start=${s}&end=${e}&autoplay=1"
          allow="autoplay; encrypted-media" allowfullscreen></iframe>
      </div>
    `;
  });

  card.querySelector(".btn-render-one").addEventListener("click", () => submitRender([c]));
  return card;
}

function updateRenderBtn() {
  const n = selectedRanks.size;
  const btn = $("btn-render-selected");
  btn.textContent = `Render Selected (${n})`;
  btn.disabled = n === 0;
}

$("btn-select-top").addEventListener("click", () => {
  if (!currentVideo) return;
  selectedRanks.clear();
  document.querySelectorAll(".cand-card").forEach((card, idx) => {
    const checked = idx < 3;
    card.querySelector(".cand-check").checked = checked;
    card.classList.toggle("selected", checked);
    if (checked) selectedRanks.add(Number(card.dataset.rank));
  });
  updateRenderBtn();
});

$("btn-render-selected").addEventListener("click", () => {
  if (!currentVideo) return;
  const chosen = currentVideo.clips.filter((c) => selectedRanks.has(c.rank));
  if (chosen.length) submitRender(chosen);
});

async function submitRender(clips) {
  try {
    const res = await api("/api/render", {
      method: "POST",
      body: JSON.stringify({
        video_id: currentVideo.video_id,
        clips: clips.map((c) => ({
          start: c.start,
          end: c.end,
          title: c.title,
          description: c.description || "",
          hashtags: c.hashtags || [],
          emphasis_words: c.emphasis_words || [],
        })),
        ...gatherRenderOpts(),
      }),
    });
    for (const j of res.jobs) {
      addJobRow(j);
      watchJob(j.id, async (snap) => {
        updateJobRow(snap);
        if (snap.status === "done") {
          await loadOutputs([snap.result?.output_rel]);
          applyConfig(await api("/api/config"));
        }
      });
    }
    $("sec-outputs").scrollIntoView({ behavior: "smooth" });
  } catch (e) {
    alert(e.message);
  }
}

// ---------------------------------------------------------------- SSE + jobs + outputs
function watchJob(jobId, onUpdate) {
  const es = new EventSource(`/api/jobs/${jobId}/events`);
  es.onmessage = (ev) => {
    const snap = JSON.parse(ev.data);
    onUpdate(snap);
    if (snap.status === "done" || snap.status === "error") es.close();
  };
  es.onerror = () => es.close();
}

function addJobRow(job) {
  const el = document.createElement("div");
  el.className = "job-row";
  el.id = `job-${job.id}`;
  el.innerHTML = `
    <div class="progress-text">
      <strong>${escapeHtml(job.label)}</strong>
      <span class="j-msg">${escapeHtml(job.message)}</span>
    </div>
    <div class="bar"><div class="fill" style="width:2%"></div></div>
  `;
  $("jobs-list").prepend(el);
  activeJobs.set(job.id, el);
}

function updateJobRow(snap) {
  const el = activeJobs.get(snap.id);
  if (!el) return;
  const pct = Math.round((snap.progress || 0) * 100);
  el.querySelector(".j-msg").textContent = `${snap.message} (${pct}%)`;
  const fill = el.querySelector(".fill");
  fill.style.width = `${pct}%`;
  if (snap.status === "done") fill.classList.add("ok");
  if (snap.status === "error") el.classList.add("error");
}

async function loadOutputs(freshRelPaths = []) {
  const freshSet = new Set(freshRelPaths.filter(Boolean));
  const items = await api("/api/outputs");
  const grid = $("outputs-grid");
  if (!items.length) {
    grid.innerHTML = `<p class="muted">No Shorts rendered yet. Paste a YouTube URL above and click <strong>Generate Shorts</strong>.</p>`;
    return;
  }
  grid.innerHTML = "";
  for (const it of items) {
    const card = document.createElement("div");
    card.className = "out-card" + (freshSet.has(it.rel_path) ? " fresh" : "");
    card.innerHTML = `
      <video class="out-video" controls preload="metadata" src="${it.url}?t=${Math.floor(it.mtime)}"></video>
      <div class="out-body">
        <div class="out-name">${escapeHtml(it.name)} <span class="muted">(${it.size_mb} MB)</span></div>
        ${it.meta_text ? `<pre class="out-meta">${escapeHtml(it.meta_text.trim())}</pre>` : ""}
        <div class="out-btns">
          <a class="btn primary sm" href="${it.url}" download="${escapeAttr(it.name)}">⬇ Download</a>
          <button type="button" class="btn glass-btn sm btn-trim">✂ Trim</button>
          <button type="button" class="btn glass-btn sm btn-copy">📋 Copy Meta</button>
          <button type="button" class="btn glass-btn sm btn-reveal">📂 Folder</button>
        </div>
      </div>
    `;
    card.querySelector(".btn-trim").addEventListener("click", () => openTrimModal(it));
    card.querySelector(".btn-copy").addEventListener("click", async () => {
      await navigator.clipboard.writeText(it.meta_text || it.name);
      const b = card.querySelector(".btn-copy");
      b.textContent = "Copied ✓";
      setTimeout(() => (b.textContent = "📋 Copy Meta"), 1500);
    });
    card.querySelector(".btn-reveal").addEventListener("click", () => {
      api("/api/reveal", { method: "POST", body: JSON.stringify({ rel_path: it.rel_path }) });
    });
    grid.appendChild(card);
  }
}

$("btn-refresh-outputs").addEventListener("click", () => loadOutputs());

// ---------------------------------------------------------------- trim modal
const trimState = {
  item: null,
  duration: 0,
  start: 0,
  end: 0,
  replace: false,
  previewing: false,
  busy: false,
};

function openTrimModal(item) {
  trimState.item = item;
  trimState.duration = 0;
  trimState.start = 0;
  trimState.end = 0;
  trimState.previewing = false;
  trimState.busy = false;

  $("trim-filename").textContent = `${item.name} (${item.size_mb} MB)`;
  $("trim-status").textContent = "";
  $("btn-trim-save").disabled = true;
  $("btn-trim-save").textContent = "✂ Trim & Save";

  const vid = $("trim-video");
  vid.pause();
  vid.src = `${item.url}?t=${Math.floor(item.mtime)}_${Date.now()}`;
  vid.load();

  $("trim-backdrop").classList.remove("hidden");
  $("trim-modal").classList.remove("hidden");
}

function closeTrimModal() {
  if (trimState.busy) return;
  const vid = $("trim-video");
  vid.pause();
  vid.removeAttribute("src");
  vid.load();
  trimState.item = null;
  trimState.previewing = false;
  $("trim-backdrop").classList.add("hidden");
  $("trim-modal").classList.add("hidden");
}

function updateTrimUI() {
  const dur = trimState.duration || 0;
  const s = trimState.start;
  const e = trimState.end;
  const len = Math.max(0, e - s);

  $("trim-start-lbl").textContent = fmtTime(s);
  $("trim-end-lbl").textContent = fmtTime(e);
  $("trim-dur-lbl").textContent = `${len.toFixed(1)}s`;
  $("trim-total-lbl").textContent = fmtTime(dur);

  const sPct = dur > 0 ? (s / dur) * 100 : 0;
  const ePct = dur > 0 ? (e / dur) * 100 : 100;
  $("trim-dim-left").style.width = `${sPct}%`;
  $("trim-dim-right").style.width = `${Math.max(0, 100 - ePct)}%`;
  $("trim-range").style.left = `${sPct}%`;
  $("trim-range").style.width = `${Math.max(0, ePct - sPct)}%`;
  $("trim-handle-start").style.left = `${sPct}%`;
  $("trim-handle-end").style.left = `${ePct}%`;

  const vid = $("trim-video");
  const cur = vid.currentTime || 0;
  const cPct = dur > 0 ? Math.min(100, Math.max(0, (cur / dur) * 100)) : 0;
  $("trim-playhead").style.left = `${cPct}%`;
  $("trim-cur-lbl").textContent = `Playhead: ${fmtTime(cur)}`;

  $("btn-trim-save").disabled = trimState.busy || dur <= 0 || len < 0.5;
}

function setTrimBounds(newStart, newEnd, seekTo = null) {
  const dur = trimState.duration;
  if (dur <= 0) return;
  let s = Math.max(0, Math.min(dur - 0.5, Number(newStart) || 0));
  let e = Math.max(0.5, Math.min(dur, Number(newEnd) || dur));
  if (e - s < 0.5) {
    if (seekTo === "start") s = Math.max(0, e - 0.5);
    else e = Math.min(dur, s + 0.5);
  }
  trimState.start = +s.toFixed(2);
  trimState.end = +e.toFixed(2);
  const vid = $("trim-video");
  if (seekTo === "start") vid.currentTime = trimState.start;
  else if (seekTo === "end") vid.currentTime = trimState.end;
  updateTrimUI();
}

$("trim-video").addEventListener("loadedmetadata", () => {
  const vid = $("trim-video");
  trimState.duration = vid.duration || 0;
  trimState.start = 0;
  trimState.end = +trimState.duration.toFixed(2);
  updateTrimUI();
});

$("trim-video").addEventListener("timeupdate", () => {
  const vid = $("trim-video");
  if (trimState.previewing && vid.currentTime >= trimState.end - 0.03) {
    vid.pause();
    vid.currentTime = trimState.end;
    trimState.previewing = false;
    $("btn-trim-preview").textContent = "▶ Preview Cut";
  }
  updateTrimUI();
});

$("trim-video").addEventListener("pause", () => {
  if (trimState.previewing) {
    trimState.previewing = false;
    $("btn-trim-preview").textContent = "▶ Preview Cut";
  }
});

function bindTrimHandle(handleEl, which) {
  handleEl.addEventListener("pointerdown", (ev) => {
    ev.stopPropagation();
    ev.preventDefault();
    handleEl.setPointerCapture(ev.pointerId);
    const track = $("trim-track");
    const onMove = (m) => {
      const rect = track.getBoundingClientRect();
      const frac = Math.min(1, Math.max(0, (m.clientX - rect.left) / rect.width));
      const t = frac * trimState.duration;
      if (which === "start") setTrimBounds(t, trimState.end, "start");
      else setTrimBounds(trimState.start, t, "end");
    };
    const onUp = () => {
      handleEl.removeEventListener("pointermove", onMove);
      handleEl.removeEventListener("pointerup", onUp);
      handleEl.removeEventListener("pointercancel", onUp);
    };
    handleEl.addEventListener("pointermove", onMove);
    handleEl.addEventListener("pointerup", onUp);
    handleEl.addEventListener("pointercancel", onUp);
  });
}
bindTrimHandle($("trim-handle-start"), "start");
bindTrimHandle($("trim-handle-end"), "end");

$("trim-track").addEventListener("pointerdown", (ev) => {
  if (ev.target.classList.contains("trim-handle") || trimState.duration <= 0) return;
  const rect = $("trim-track").getBoundingClientRect();
  const frac = Math.min(1, Math.max(0, (ev.clientX - rect.left) / rect.width));
  $("trim-video").currentTime = frac * trimState.duration;
  updateTrimUI();
});

$("btn-trim-set-start").addEventListener("click", () => {
  const t = $("trim-video").currentTime;
  setTrimBounds(t, Math.max(trimState.end, t + 0.5));
});
$("btn-trim-set-end").addEventListener("click", () => {
  const t = $("trim-video").currentTime;
  setTrimBounds(Math.min(trimState.start, t - 0.5), t);
});
$("btn-trim-reset").addEventListener("click", () => {
  setTrimBounds(0, trimState.duration, "start");
});
$("btn-trim-preview").addEventListener("click", () => {
  const vid = $("trim-video");
  if (trimState.previewing) {
    vid.pause();
    trimState.previewing = false;
    $("btn-trim-preview").textContent = "▶ Preview Cut";
    return;
  }
  trimState.previewing = true;
  $("btn-trim-preview").textContent = "⏸ Stop Preview";
  vid.currentTime = trimState.start;
  vid.play().catch(() => {});
});

document.querySelectorAll("[data-trim-adj]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const spec = btn.dataset.trimAdj;
    const target = spec[0];
    const delta = parseFloat(spec.slice(1));
    if (target === "s") setTrimBounds(trimState.start + delta, trimState.end, "start");
    else setTrimBounds(trimState.start, trimState.end + delta, "end");
  });
});

document.querySelectorAll("#trim-mode-pills .pill-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    trimState.replace = btn.dataset.replace === "true";
    document.querySelectorAll("#trim-mode-pills .pill-btn").forEach((b) => b.classList.toggle("active", b === btn));
  });
});

$("btn-close-trim").addEventListener("click", closeTrimModal);
$("btn-trim-cancel").addEventListener("click", closeTrimModal);
$("trim-backdrop").addEventListener("click", closeTrimModal);

document.addEventListener("keydown", (ev) => {
  if ($("trim-modal").classList.contains("hidden")) return;
  if (ev.target && ["INPUT", "TEXTAREA", "SELECT"].includes(ev.target.tagName)) return;
  if (ev.key === "Escape") {
    closeTrimModal();
  } else if (ev.code === "Space") {
    ev.preventDefault();
    const vid = $("trim-video");
    if (vid.paused) vid.play().catch(() => {});
    else vid.pause();
  } else if (ev.key === "i" || ev.key === "I") {
    ev.preventDefault();
    $("btn-trim-set-start").click();
  } else if (ev.key === "o" || ev.key === "O") {
    ev.preventDefault();
    $("btn-trim-set-end").click();
  }
});

$("btn-trim-save").addEventListener("click", async () => {
  if (!trimState.item || trimState.busy) return;
  trimState.busy = true;
  $("btn-trim-save").disabled = true;
  $("btn-trim-save").textContent = "⏳ Trimming…";
  $("trim-status").textContent = "Encoding trimmed clip…";

  try {
    const res = await api("/api/trim", {
      method: "POST",
      body: JSON.stringify({
        rel_path: trimState.item.rel_path,
        start: trimState.start,
        end: trimState.end,
        replace: trimState.replace,
        fade_out_s: $("trim-fade").checked ? 0.35 : 0.0,
      }),
    });
    trimState.busy = false;
    closeTrimModal();
    await loadOutputs([res.output_rel]);
    $("sec-outputs").scrollIntoView({ behavior: "smooth" });
  } catch (e) {
    trimState.busy = false;
    $("btn-trim-save").disabled = false;
    $("btn-trim-save").textContent = "✂ Trim & Save";
    $("trim-status").textContent = e.message;
  }
});

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function escapeAttr(s) { return escapeHtml(s); }

init();
