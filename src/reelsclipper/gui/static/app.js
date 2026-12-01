/* ReelsClipper: интерфейс окна (contracts/screens.md). Без сборки и зависимостей. */
"use strict";

const TOKEN = document.querySelector('meta[name="rc-token"]').content;
const main = document.getElementById("main");
const modal = document.getElementById("modal");

// --- утилиты -------------------------------------------------------------------------

function h(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: { "X-RC-Token": TOKEN } };
  if (opts.body !== undefined || init.method !== "GET") {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body ?? {});
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (e) {
    throw Object.assign(new Error("Приложение не отвечает"), { field: null });
  }
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw Object.assign(new Error(data.error || `Ошибка ${res.status}`), {
      field: data.field || null, status: res.status,
    });
  }
  return data;
}

function toast(text, bad = false) {
  const el = document.createElement("div");
  el.className = "toast" + (bad ? " bad" : "");
  el.textContent = text;
  document.getElementById("toasts").appendChild(el);
  setTimeout(() => el.remove(), bad ? 7000 : 3500);
}

function fail(e) { toast(e.message || String(e), true); }

function fmtDur(s) {
  if (s == null) return "";
  s = Math.round(s);
  const m = Math.floor(s / 60), r = s % 60;
  return `${m}:${String(r).padStart(2, "0")}`;
}

function fmtEta(s) {
  if (s == null) return "";
  if (s < 60) return "≈ меньше минуты";
  const m = Math.round(s / 60);
  if (m < 60) return `≈ ${m} мин`;
  return `≈ ${Math.floor(m / 60)} ч ${m % 60} мин`;
}

function badge(status, label) {
  return `<span class="badge ${h(status)}">${h(label || status)}</span>`;
}

function openModal(html, cls = "") {
  modal.innerHTML = `<div class="box ${cls}" role="dialog">${html}</div>`;
  modal.hidden = false;
  modal.onclick = (ev) => { if (ev.target === modal) closeModal(); };
}

function closeModal() {
  const v = modal.querySelector("video");
  if (v) v.pause();
  modal.hidden = true;
  modal.innerHTML = "";
}

document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && !modal.hidden) closeModal(); });

function playVideo(url, start, end) {
  const src = start != null ? `${url}#t=${start},${end}` : url;
  openModal(`<video src="${h(src)}" controls autoplay playsinline></video>`, "video");
}

function confirmBox(text, okLabel, onOk, danger = true) {
  openModal(`<p>${h(text)}</p><div class="row"><span class="spacer"></span>
    <button class="btn" data-act="cancel">Отмена</button>
    <button class="btn ${danger ? "danger" : "primary"}" data-act="ok">${h(okLabel)}</button></div>`);
  modal.querySelector('[data-act="cancel"]').onclick = closeModal;
  modal.querySelector('[data-act="ok"]').onclick = () => { closeModal(); onOk(); };
}

async function showLog(workerId) {
  try {
    const data = await api(`/api/workers/${encodeURIComponent(workerId)}/log`);
    openModal(`<h2 style="margin-top:0">Подробности</h2><pre>${h(data.lines.join("\n") || "Лог пуст")}</pre>
      <div class="row"><span class="spacer"></span><button class="btn" onclick="closeModal()">Закрыть</button></div>`);
  } catch (e) { fail(e); }
}

// --- состояние и опрос ---------------------------------------------------------------

let STATE = null;
let pollTimer = null;
let editing = false;   // пока открыт редактор, экран не перерисовывается

async function poll() {
  clearTimeout(pollTimer);
  try {
    STATE = await api("/api/state");
    document.getElementById("banner").hidden = true;
    onState();
  } catch (e) {
    const b = document.getElementById("banner");
    b.textContent = e.message;
    b.hidden = false;
  }
  schedule();
}

function schedule() {
  clearTimeout(pollTimer);
  if (document.visibilityState === "hidden") return;
  const delay = STATE && STATE.busy ? 1000 : 15000;
  pollTimer = setTimeout(poll, delay);
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") poll(); else clearTimeout(pollTimer);
});

function onState() {
  const foot = document.getElementById("side-foot");
  const active = (STATE.workers || []).filter((w) => w.status === "running" || w.status === "waiting");
  foot.innerHTML = active.length
    ? `<div>${h(active[0].label)}…</div>${active.length > 1 ? `<div>ещё ${active.length - 1} ждут</div>` : ""}`
    : "";
  if (!editing && current.onState) current.onState();
}

// --- роутинг -------------------------------------------------------------------------

let current = { name: null, onState: null };

function route() {
  const parts = (location.hash || "#/jobs").slice(2).split("/");
  const name = parts[0] || "jobs";
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === name));
  editing = false;
  closeModal();
  current = { name, onState: null };
  if (name === "jobs" && parts[1] && parts[2] === "pick") return viewPick(parts[1]);
  if (name === "jobs" && parts[1]) return viewJob(parts[1]);
  if (name === "queue") return viewQueue();
  if (name === "ig") return viewIg();
  if (name === "settings") return viewSettings();
  return viewJobs();
}
window.addEventListener("hashchange", route);

function render(html) {
  main.innerHTML = `<div class="page">${html}</div>`;
}

// --- Задачи --------------------------------------------------------------------------

function viewJobs() {
  render(`<h1>Задачи</h1>
    <form class="card new-job" id="new-job" autocomplete="off">
      <input type="url" id="url" placeholder="Ссылка на ролик (YouTube и др.)" required>
      <button class="btn primary" type="submit">Нарезать</button>
      <div class="opts row">
        <label class="switch"><input type="checkbox" id="pick"><span>Выбрать моменты вручную</span></label>
        <span class="muted small" id="url-error"></span>
      </div>
    </form>
    <div class="list" id="jobs"></div>`);
  const form = document.getElementById("new-job");
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const input = document.getElementById("url");
    const btn = form.querySelector("button");
    input.classList.remove("invalid");
    document.getElementById("url-error").textContent = "";
    btn.disabled = true;
    try {
      await api("/api/jobs", { method: "POST", body: { url: input.value.trim(), pick: document.getElementById("pick").checked } });
      input.value = "";
      toast("Задача запущена");
      poll();
    } catch (e) {
      if (e.field === "url") {
        input.classList.add("invalid");
        document.getElementById("url-error").textContent = e.message;
      } else fail(e);
    } finally { btn.disabled = false; }
  };
  current.onState = renderJobList;
  if (STATE) renderJobList();
}

function jobLine(j) {
  const parts = [j.created_local];
  if (j.clips) parts.push(`${j.clips} клипов`);
  if (j.published) parts.push(`опубликовано ${j.published}`);
  else if (j.queued) parts.push(`в очереди ${j.queued}`);
  if (j.status === "running" && j.current_label) parts.push(j.current_label.toLowerCase());
  return parts.filter(Boolean).join(" · ");
}

function renderJobList() {
  const box = document.getElementById("jobs");
  if (!box) return;
  const waiting = (STATE.workers || []).filter((w) => w.op === "run" && !w.job_id && (w.status === "waiting" || w.status === "running"));
  const pending = waiting.map((w) => `<div class="item"><div><div class="title">Новая задача</div>
      <div class="meta">${w.status === "waiting" ? "ждёт, пока закончится другая работа" : "проверяю ссылку и загружаю…"}</div></div>
      ${badge(w.status === "waiting" ? "waiting" : "running", w.status === "waiting" ? "ждёт очереди" : "идёт")}</div>`).join("");
  if (!STATE.jobs.length && !waiting.length) {
    box.innerHTML = `<div class="empty"><b>Задач пока нет</b>Вставь ссылку на длинный ролик, и приложение нарежет 5–10 Reels.</div>`;
    return;
  }
  box.innerHTML = pending + STATE.jobs.map((j) => `
    <div class="item" data-id="${h(j.id)}">
      <div style="min-width:0"><div class="title">${h(j.title)}</div><div class="meta">${h(jobLine(j))}</div></div>
      <div>${badge(j.status, j.status_label)}</div>
      ${j.progress ? `<div style="grid-column:1/-1">${progressBar(j.progress)}</div>` : ""}
    </div>`).join("");
  box.querySelectorAll(".item[data-id]").forEach((el) => {
    el.onclick = () => { location.hash = `#/jobs/${el.dataset.id}`; };
  });
}

function progressBar(p) {
  const pct = p.fraction != null ? Math.round(p.fraction * 100) : null;
  return `<div class="row small muted" style="margin:4px 0 5px"><span>Этап ${p.index} из ${p.total}: ${h(p.label)}${pct != null ? ` · ${pct}%` : ""}</span>
    <span class="spacer"></span><span>${h(fmtEta(p.eta_s))}</span></div>
    <div class="bar ${pct == null ? "indeterminate" : ""}"><i style="width:${pct ?? 30}%"></i></div>`;
}

// --- Карточка задачи -----------------------------------------------------------------

let JOB = null;

async function viewJob(id) {
  render(`<div class="muted">Загрузка…</div>`);
  current.onState = () => refreshJob(id);
  await refreshJob(id, true);
}

let wasBusy = false;

async function refreshJob(id, first = false) {
  if (current.name !== "jobs") return;
  const busy = !!(STATE && STATE.busy);
  const live = first || busy || wasBusy;
  wasBusy = busy;
  if (!live) return;
  try {
    const job = await api(`/api/jobs/${encodeURIComponent(id)}`);
    const key = JSON.stringify(job);
    if (!first && JOB && JSON.stringify(JOB) === key) return;
    JOB = job;
    if (!editing) renderJob(job);
  } catch (e) {
    if (first) render(`<div class="alert bad"><span class="msg">${h(e.message)}</span></div><a href="#/jobs">← К задачам</a>`);
  }
}

function stepsHtml(job) {
  return `<div class="steps">${job.stages.map((s) => {
    const cls = s.status === "done" ? "done" : s.status === "running" ? "running" : s.status === "failed" ? "failed" : "";
    return `<div class="step ${cls}"><i></i>${h(s.label)}</div>`;
  }).join("")}</div>`;
}

function renderJob(job) {
  const w = job.worker;
  const running = job.status === "running" || (w && (w.status === "running" || w.status === "waiting"));
  let status = "";
  if (w && w.status === "waiting") {
    status = `<div class="alert warn"><span class="msg">${h(w.label)}: ждёт, пока закончится другая работа. Так Мак не перегружается.</span></div>`;
  } else if (job.progress) {
    status = `<div class="card">${progressBar(job.progress)}</div>`;
  } else if (w && w.status === "running") {
    status = `<div class="card"><div class="small muted" style="margin-bottom:6px">${h(w.label)}…</div><div class="bar indeterminate"><i></i></div></div>`;
  }
  if (!running && (job.status === "failed" || job.status === "interrupted")) {
    const lw = job.last_worker;
    status = `<div class="alert bad"><span class="msg">${h(job.error || "Задача прервана")}</span>
      ${lw ? `<button class="btn small link" data-act="log" data-worker="${h(lw.id)}">Подробнее</button>` : ""}
      <button class="btn small primary" data-act="resume">Продолжить</button></div>`;
  } else if (!running && job.last_worker && job.last_worker.status === "failed") {
    status += `<div class="alert bad"><span class="msg">${h(job.last_worker.label)}: ${h(job.last_worker.message || "ошибка")}</span>
      <button class="btn small link" data-act="log" data-worker="${h(job.last_worker.id)}">Подробнее</button></div>`;
  }
  if (job.status === "waiting_selection" && !running) {
    status += `<div class="alert info"><span class="msg">Кандидаты готовы. Выбери от 5 до 10 моментов.</span>
      <a class="btn small primary" href="#/jobs/${h(job.id)}/pick">Выбрать моменты</a></div>`;
  }

  const clips = job.clips.length
    ? `<div class="grid">${job.clips.map((c) => `
        <div class="tile">
          <div class="thumb" style="background-image:url('${h(c.thumb)}')" data-play="${h(c.url)}">
            <span class="num">${h(c.index)}</span><span class="dur">${h(fmtDur(c.duration_s))}</span><span class="play"></span>
          </div>
          <div class="body"><div><span class="score">${h(c.score ?? "—")}</span> <span class="muted">оценка</span></div>
          <div class="clamp muted">${h(c.reason || "")}</div></div>
        </div>`).join("")}</div>`
    : `<div class="muted">${running ? "Клипы появятся после нарезки." : "Клипов нет."}</div>`;

  render(`
    <div class="row"><a href="#/jobs" class="btn link">← Задачи</a></div>
    <div class="row" style="margin:6px 0 2px"><h1 style="margin:0;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${h(job.title)}</h1>${badge(job.status, job.status_label)}</div>
    <div class="muted small"><a href="${h(job.url)}" target="_blank" rel="noreferrer">${h(job.url)}</a>${job.duration_s ? ` · ${h(fmtDur(job.duration_s))}` : ""} · ${h(job.created_local)}</div>
    ${stepsHtml(job)}
    ${status}
    <div class="row"><h2 style="flex:1">Клипы</h2>${job.clips.length ? `<button class="btn small" data-act="reveal">Открыть папку</button>` : ""}</div>
    ${clips}
    ${publishBlock(job, running)}`);
  bindJob(job);
}

function publishBlock(job, running) {
  if (!job.clips.length) return "";
  let body;
  if (job.reels === null || !job.prepared) {
    body = `<div class="card row"><div class="msg" style="flex:1">Субтитры, заголовок на обложке и описание для каждого клипа.</div>
      <button class="btn primary" data-act="prepare" ${running ? "disabled" : ""}>Подготовить к публикации</button></div>`;
  } else {
    const reels = job.reels.map((r) => {
      const src = { llm: "текст LLM", template: "шаблон", owner: "твой текст" }[r.source] || r.source;
      const pub = r.publication;
      return `<div class="reel">
        <div class="thumb" style="background-image:url('${h(r.cover)}')" data-play="${h(r.url)}"><span class="num">${h(r.index)}</span><span class="play"></span></div>
        <div style="min-width:0;display:flex;flex-direction:column;gap:4px">
          <div class="hook">${h(r.hook)}</div>
          <div class="small clamp">${h(r.text)}</div>
          <div class="tags">${r.hashtags.map((t) => "#" + h(t)).join(" ")}</div>
          <div class="row small muted"><span>${h(src)}${r.has_subtitles ? " · субтитры" : ""}</span><span class="spacer"></span>
            ${pub ? badge(pub.status, pub.status_label) : ""}
            ${!pub || pub.status !== "published" ? `<button class="btn small" data-act="edit" data-index="${h(r.index)}" ${running ? "disabled" : ""}>Изменить</button>` : (pub.permalink ? `<a href="${h(pub.permalink)}" target="_blank" rel="noreferrer">Reel</a>` : "")}
          </div>
        </div></div>`;
    }).join("");
    const queueBtn = job.in_queue
      ? `<a class="btn small" href="#/queue">Открыть план</a>`
      : `<button class="btn primary" data-act="queue" ${running ? "disabled" : ""}>В очередь</button>`;
    body = `<div class="reels">${reels}</div><div class="row" style="margin-top:12px"><span class="spacer"></span>${queueBtn}</div>`;
  }
  return `<h2>Публикация</h2>${body}`;
}

function bindJob(job) {
  main.querySelectorAll("[data-play]").forEach((el) => { el.onclick = () => playVideo(el.dataset.play); });
  main.querySelectorAll('[data-act="log"]').forEach((el) => { el.onclick = () => showLog(el.dataset.worker); });
  const act = (name, fn) => main.querySelectorAll(`[data-act="${name}"]`).forEach((el) => { el.onclick = fn; });
  act("resume", () => action(`/api/jobs/${job.id}/resume`, "Продолжаю задачу"));
  act("reveal", () => api(`/api/jobs/${job.id}/reveal`, { method: "POST" }).catch(fail));
  act("prepare", () => action(`/api/jobs/${job.id}/prepare`, "Готовлю к публикации"));
  act("queue", async () => {
    try {
      const res = await api(`/api/jobs/${job.id}/queue`, { method: "POST" });
      toast(`В очереди: ${res.added.length}. Первая публикация ${res.added[0]?.when_local || ""}`);
      refreshJob(job.id, true);
    } catch (e) { fail(e); }
  });
  main.querySelectorAll('[data-act="edit"]').forEach((el) => {
    el.onclick = () => editCaption(job, Number(el.dataset.index));
  });
}

async function action(path, okText, body = {}) {
  try {
    await api(path, { method: "POST", body });
    toast(okText);
    await poll();
    if (JOB) refreshJob(JOB.id, true);
  } catch (e) { fail(e); }
}

function wordCount(s) { return s.trim().split(/\s+/).filter(Boolean).length; }

function editCaption(job, index) {
  const r = job.reels.find((x) => x.index === index);
  editing = true;
  openModal(`<h2 style="margin-top:0">Клип ${index}</h2>
    <form id="cap" autocomplete="off">
      <label class="field"><span>Заголовок на обложке (до 6 слов)</span><input type="text" name="hook" value="${h(r.hook)}"><div class="field-error" data-for="hook"></div></label>
      <label class="field"><span>Описание</span><textarea name="text" rows="4">${h(r.text)}</textarea><div class="field-error" data-for="text"></div></label>
      <label class="field"><span>Хэштеги через пробел или запятую</span><input type="text" name="tags" value="${h(r.hashtags.map((t) => "#" + t).join(" "))}"><div class="field-error" data-for="tags"></div></label>
      <div class="row"><span class="muted small">Пересоберётся только этот клип.</span><span class="spacer"></span>
        <button class="btn" type="button" data-act="cancel">Отмена</button><button class="btn primary" type="submit">Сохранить</button></div>
    </form>`);
  const form = modal.querySelector("#cap");
  const setErr = (field, msg) => {
    form.querySelectorAll(".field-error").forEach((el) => { el.textContent = el.dataset.for === field ? msg : ""; });
    form.querySelectorAll("input,textarea").forEach((el) => el.classList.toggle("invalid", el.name === field));
  };
  const hook = form.elements.hook;
  hook.oninput = () => setErr(wordCount(hook.value) > 6 ? "hook" : null, wordCount(hook.value) > 6 ? `Слов: ${wordCount(hook.value)}, можно до 6` : "");
  form.querySelector('[data-act="cancel"]').onclick = () => { editing = false; closeModal(); };
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    if (wordCount(hook.value) > 6) return;
    const tags = form.elements.tags.value.split(/[\s,]+/).map((t) => t.replace(/^#/, "")).filter(Boolean);
    try {
      await api(`/api/jobs/${job.id}/clips/${index}/caption`, {
        method: "PUT", body: { hook: hook.value.trim(), text: form.elements.text.value.trim(), tags },
      });
      editing = false;
      closeModal();
      toast("Сохранено, клип пересобирается");
      await poll();
      refreshJob(job.id, true);
    } catch (e) {
      if (e.field) setErr(e.field === "hashtags" ? "tags" : e.field, e.message); else fail(e);
    }
  };
}

// --- Ручной выбор (US3) --------------------------------------------------------------

async function viewPick(id) {
  render(`<div class="muted">Загрузка кандидатов…</div>`);
  let data;
  try { data = await api(`/api/jobs/${encodeURIComponent(id)}/candidates`); } catch (e) {
    render(`<div class="alert bad"><span class="msg">${h(e.message)}</span></div><a href="#/jobs/${h(id)}">← К задаче</a>`);
    return;
  }
  const chosen = new Set(data.candidates.filter((c) => c.selected).map((c) => c.rank));
  if (!chosen.size) data.candidates.slice(0, data.n_clips).forEach((c) => chosen.add(c.rank));
  render(`<div class="row"><a href="#/jobs/${h(id)}" class="btn link">← К задаче</a></div>
    <h1>Выбор моментов</h1>
    <p class="muted">Отметь от ${data.min} до ${data.max} моментов. Сверху лучшие по оценке, клик по времени покажет фрагмент.</p>
    <div class="list" id="cands">${data.candidates.map((c) => `
      <label class="cand" data-rank="${c.rank}">
        <input type="checkbox" value="${c.rank}">
        <span class="score">${h(c.score)}</span>
        <a href="#" data-preview="${c.rank}">${h(fmtDur(c.start_s))}–${h(fmtDur(c.end_s))}</a>
        <span style="min-width:0"><div class="small">${h(c.reason)}</div><div class="small muted clamp">${h(c.text)}</div></span>
        <span class="muted small">${h(Math.round(c.end_s - c.start_s))} с</span>
      </label>`).join("")}</div>
    <div class="sticky row"><span id="count" class="muted"></span><span class="spacer"></span>
      <button class="btn" id="auto">Лучшие автоматически</button>
      <button class="btn primary" id="go">Нарезать выбранные</button></div>`);
  const update = () => {
    main.querySelectorAll(".cand").forEach((el) => {
      const on = chosen.has(Number(el.dataset.rank));
      el.classList.toggle("on", on);
      el.querySelector("input").checked = on;
    });
    const n = chosen.size, ok = n >= data.min && n <= data.max;
    const cnt = document.getElementById("count");
    cnt.textContent = `Выбрано ${n} из ${data.min}–${data.max}`;
    cnt.style.color = ok ? "" : "var(--bad)";
    document.getElementById("go").disabled = !ok;
  };
  main.querySelectorAll(".cand input").forEach((el) => {
    el.onchange = () => { const r = Number(el.value); if (el.checked) chosen.add(r); else chosen.delete(r); update(); };
  });
  main.querySelectorAll("[data-preview]").forEach((el) => {
    el.onclick = (ev) => {
      ev.preventDefault();
      const c = data.candidates.find((x) => x.rank === Number(el.dataset.preview));
      playVideo(data.source, c.start_s, c.end_s);
    };
  });
  const send = async (body) => {
    try {
      await api(`/api/jobs/${id}/pick`, { method: "POST", body });
      toast("Нарезаю выбранные моменты");
      location.hash = `#/jobs/${id}`;
    } catch (e) { fail(e); }
  };
  document.getElementById("go").onclick = () => send({ select: [...chosen] });
  document.getElementById("auto").onclick = () => send({ default: true });
  update();
}

// --- Публикации (US2) ----------------------------------------------------------------

let showAll = false;

async function viewQueue() {
  render(`<h1>Публикации</h1><div id="sched" class="card"></div>
    <div class="row" style="margin-top:20px"><h2 style="flex:1;margin:0">План</h2>
      <label class="switch small"><input type="checkbox" id="all" ${showAll ? "checked" : ""}><span>Показать опубликованные и снятые</span></label></div>
    <div id="plan" style="margin-top:12px"></div>`);
  document.getElementById("all").onchange = (ev) => { showAll = ev.target.checked; loadPlan(); };
  current.onState = () => {
    renderSched();
    // Перерисовываем и в момент, когда воркер публикации завершился: иначе строка
    // остаётся с кнопками, заблокированными на время его работы.
    const key = busyPubKey();
    if (STATE.busy || planInflight || key !== lastBusyPubKey) loadPlan();
    lastBusyPubKey = key;
  };
  renderSched();
  await loadPlan();
}

function renderSched() {
  const box = document.getElementById("sched");
  if (!box || !STATE) return;
  const s = STATE.scheduler || {}, acc = STATE.account;
  const warn = (STATE.warnings || []).map((w) => `<div class="alert warn"><span class="msg">${h(w)}</span><a class="btn small" href="#/ig">Instagram</a></div>`).join("");
  box.innerHTML = `${warn}<div class="row">
    <label class="switch"><input type="checkbox" id="auto-pub" ${s.installed ? "checked" : ""}><span><b>Публиковать автоматически</b></span></label>
    <span class="spacer"></span>
    <span class="muted small">${acc ? `@${h(acc.username)}` : `<a href="#/ig">Подключи Instagram</a>`}</span></div>
    <div class="muted small" style="margin-top:8px">${s.installed
      ? `Проверка каждые 5 минут, даже когда окно закрыто. Последний проход: ${h(s.last_pass || "ещё не было")}. Следующая публикация: ${h(s.next_publication || "очередь пуста")}.`
      : "Выключено: Reels выходят только по кнопке «Опубликовать сейчас»."}${s.error ? ` <span style="color:var(--bad)">${h(s.error)}</span>` : ""}</div>`;
  document.getElementById("auto-pub").onchange = async (ev) => {
    const enabled = ev.target.checked;
    ev.target.disabled = true;
    try {
      STATE.scheduler = await api("/api/scheduler", { method: "POST", body: { enabled } });
      toast(enabled ? "Автопубликация включена" : "Автопубликация выключена");
    } catch (e) { fail(e); ev.target.checked = !enabled; }
    renderSched();
  };
}

let planInflight = false;
let lastBusyPubKey = "";

function busyPubKey() {
  return (STATE?.workers || [])
    .filter((w) => w.op === "publish_now" && (w.status === "running" || w.status === "waiting"))
    .map((w) => w.id + "")
    .sort()
    .join(",");
}

function pubProgress(r) {
  const p = r.progress;
  if (!p) return "";
  const pct = p.percent;
  const since = p.since ? new Date(p.since).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" }) : "";
  return `<div class="pub-step"><div class="small"><b>${h(p.label)}</b>${pct != null ? ` · ${pct}%` : ""}${since ? ` <span class="muted">с ${since}</span>` : ""}</div>
    <div class="bar ${pct == null ? "indeterminate" : ""}"><i style="width:${pct ?? 30}%"></i></div></div>`;
}

function pubError(r) {
  if (!r.error) return "";
  const tries = r.attempts ? `Попытка ${r.attempts} из ${r.max_attempts}` : "";
  const retry = r.retry_local ? `${tries ? ", " : ""}повтор в ${h(r.retry_local)}` : "";
  return `<div class="pub-error small"><b>${h(r.error_text || r.error)}</b>${tries || retry ? `<div class="muted">${tries}${retry}</div>` : ""}
    ${r.error_text && r.error_text !== r.error ? `<details><summary class="muted">Подробнее</summary><code>${h(r.error)}</code></details>` : ""}</div>`;
}

async function loadPlan() {
  const box = document.getElementById("plan");
  if (!box || editing) return;
  let rows;
  try { rows = await api(`/api/queue?all=${showAll ? 1 : 0}`); } catch (e) { return fail(e); }
  if (!rows.length) {
    box.innerHTML = `<div class="empty"><b>Очередь пуста</b>Открой готовую задачу, подготовь её к публикации и нажми «В очередь».</div>`;
    return;
  }
  planInflight = rows.some((r) => ["uploading", "processing", "publishing"].includes(r.status));
  const busyPubs = new Set((STATE?.workers || []).filter((w) => w.op === "publish_now" && (w.status === "running" || w.status === "waiting")).map((w) => w.job_id + ""));
  box.innerHTML = `<table class="plan"><thead><tr><th></th><th>Когда</th><th>Reel</th><th>Статус</th><th></th></tr></thead><tbody>
    ${rows.map((r) => `<tr data-id="${r.id}">
      <td><div class="cover" style="background-image:url('${h(r.cover || "")}')"></div></td>
      <td style="white-space:nowrap">${h(r.when_local || "—")}</td>
      <td class="what"><div><b>${h(r.hook || "Клип " + r.clip)}</b></div><div class="small muted clamp">${h(r.caption_start)}</div>
        <div class="small muted">${h(r.job_title)} · клип ${h(r.clip)}</div>
        ${pubProgress(r)}${pubError(r)}</td>
      <td>${badge(r.status, r.status_label)}${r.permalink ? `<div class="small"><a href="${h(r.permalink)}" target="_blank" rel="noreferrer">Открыть Reel</a></div>` : ""}</td>
      <td class="actions">${planActions(r, busyPubs.has(r.job_id))}</td></tr>`).join("")}
    </tbody></table>`;
  box.querySelectorAll("[data-pact]").forEach((el) => {
    el.onclick = () => pubAction(Number(el.closest("tr").dataset.id), el.dataset.pact, rows);
  });
}

function planActions(r, busy) {
  const b = (act, label, cls = "") => `<button class="btn small ${cls}" data-pact="${act}" ${busy ? "disabled" : ""}>${label}</button>`;
  if (r.status === "published") return "";
  if (r.status === "removed") return b("restore", "Вернуть");
  const inflight = ["uploading", "processing", "publishing"].includes(r.status);
  const cancel = `<button class="btn small danger" data-pact="cancel">Отменить</button>`;
  if (r.status === "publishing") return `<span class="muted small">публикуется…</span>`;
  if (inflight && (busy || !r.retry_local)) return cancel;
  if (inflight) return `${b("now", "Опубликовать повторно", "primary")} ${cancel}`;
  if (r.status === "failed") {
    // После любой ошибки повтор доступен всегда; занятость проверит сервер.
    const free = (act, label, cls = "") => `<button class="btn small ${cls}" data-pact="${act}">${label}</button>`;
    return [free("move", "Перенести"), free("now", "Опубликовать повторно", "primary"), free("remove", "Снять", "link")].join(" ");
  }
  const out = [b("move", "Перенести")];
  out.push(b("now", "Опубликовать сейчас", "primary"));
  out.push(b("remove", "Снять", "link"));
  return out.join(" ");
}

function pubAction(id, act, rows) {
  const r = rows.find((x) => x.id === id);
  const go = async (path, body, okText) => {
    try {
      await api(`/api/queue/${id}/${path}`, { method: "POST", body });
      toast(okText);
      await poll();
      loadPlan();
    } catch (e) { fail(e); }
  };
  if (act === "remove") return confirmBox(`Снять «${r.hook || "клип " + r.clip}» с очереди? Вернуть можно позже.`, "Снять", () => go("remove", {}, "Снято с очереди"));
  if (act === "restore") return go("restore", {}, "Вернулось в очередь");
  if (act === "retry") return go("retry", {}, "Повторю при следующем проходе");
  if (act === "cancel") return confirmBox(`Отменить загрузку «${r.hook || "клип " + r.clip}»? Reel вернётся в план на ближайший свободный слот.`, "Отменить загрузку", () => go("cancel", {}, "Загрузка отменена, Reel снова в плане"));
  if (act === "now") return confirmBox(`Опубликовать «${r.hook || "клип " + r.clip}» в Instagram прямо сейчас?`, "Опубликовать", () => go("now", {}, "Публикую…"), false);
  if (act === "move") {
    editing = true;
    openModal(`<h2 style="margin-top:0">Перенести публикацию</h2>
      <form id="mv"><label class="field"><span>Дата и время, например 01.12 18:00 или +2d</span>
      <input type="text" name="when" value="${h(r.when_local || "")}"><div class="field-error"></div></label>
      <div class="row"><span class="spacer"></span><button type="button" class="btn" data-act="cancel">Отмена</button><button class="btn primary">Перенести</button></div></form>`);
    const form = modal.querySelector("#mv");
    form.querySelector('[data-act="cancel"]').onclick = () => { editing = false; closeModal(); };
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        const res = await api(`/api/queue/${id}/move`, { method: "POST", body: { when: form.elements.when.value } });
        editing = false;
        closeModal();
        toast(`Перенесено на ${res.when_local}`);
        loadPlan();
      } catch (e) {
        form.elements.when.classList.add("invalid");
        form.querySelector(".field-error").textContent = e.message;
      }
    };
  }
}

// --- Instagram (US2) -----------------------------------------------------------------

async function viewIg() {
  render(`<h1>Instagram</h1><div id="ig" class="card muted">Проверяю аккаунт…</div>`);
  let data;
  try { data = await api("/api/ig"); } catch (e) { return fail(e); }
  const box = document.getElementById("ig");
  box.classList.remove("muted");
  if (data.account && data.account.status === "active" && !data.account.expired) {
    const q = data.quota;
    // Сеть недоступна: ключ менять незачем. Иначе (нет ключа, нет прав) предлагаем новый.
    const relogin = !q && data.problem && !data.problem.startsWith("Instagram не ответил");
    box.innerHTML = `<dl class="kv">
      <dt>Аккаунт</dt><dd><b>@${h(data.account.username)}</b> (${h(data.account.type)})</dd>
      <dt>Доступ до</dt><dd>${h(data.account.expires_local)}</dd>
      <dt>Публикации</dt><dd>${q ? `разрешены, сегодня ${q.used} из ${q.total}` : `<span style="color:var(--warn)">${h(data.problem || "не проверить")}</span>`}</dd></dl>
      <div class="row" style="margin-top:14px"><span class="spacer"></span><button class="btn danger" id="logout">Отключить</button></div>
      ${relogin ? `<hr class="sep">${loginForm(data)}` : ""}`;
    document.getElementById("logout").onclick = () => confirmBox("Отключить аккаунт? Ключ удалится из Keychain, очередь встанет на паузу.", "Отключить", async () => {
      try { const r = await api("/api/ig/logout", { method: "POST" }); toast(`Отключено. На паузе: ${r.paused}`); poll(); viewIg(); } catch (e) { fail(e); }
    });
    if (relogin) bindLogin();
    return;
  }
  const lost = data.account ? `<div class="alert warn"><span class="msg">Доступ к @${h(data.account.username)} истёк или отключён. Вставь новый ключ, очередь продолжится.</span></div>` : "";
  box.innerHTML = `${lost}<ol class="steps-guide">
      <li>Аккаунт Instagram профессиональный: Business или Creator.</li>
      <li>В <a href="https://developers.facebook.com/apps" target="_blank" rel="noreferrer">панели Meta</a> приложение типа Business с продуктом Instagram API.</li>
      <li>Ключ через «Instagram login» (начинается с IGAA) живёт 60 дней и продлевается сам. Ключ через «Facebook Login for Business» (EAA…, например системного пользователя бизнес-портфеля) нужен с правами instagram_basic и instagram_content_publish.</li>
      <li>Скопируй ключ. Для ключа EAA… укажи ещё ID аккаунта Instagram, если окно попросит.</li>
    </ol>${loginForm(data)}`;
  bindLogin();
}

function loginForm(data) {
  return `<form id="login" autocomplete="off"><label class="field"><span>Ключ доступа (хранится только в Keychain)</span>
      <input type="password" name="token" placeholder="IGAA… или EAA…" autocomplete="off" spellcheck="false"><div class="field-error"></div></label>
      <label class="field"><span>ID аккаунта Instagram (только для ключа EAA…, можно оставить пустым)</span>
      <input type="text" name="ig_user_id" inputmode="numeric" placeholder="17841…" autocomplete="off" spellcheck="false"><div class="field-error"></div></label>
      <div class="row"><span class="muted small">${data.can_store_secret ? "" : "Системного хранилища секретов нет: ключ нужно положить в .env."}</span><span class="spacer"></span>
      <button class="btn primary">Подключить</button></div></form>`;
}

function bindLogin() {
  const form = document.getElementById("login");
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const btn = form.querySelector("button");
    btn.disabled = true;
    try {
      form.querySelectorAll(".field-error").forEach((el) => { el.textContent = ""; });
      form.querySelectorAll("input").forEach((el) => el.classList.remove("invalid"));
      const r = await api("/api/ig/login", { method: "POST", body: { token: form.elements.token.value, ig_user_id: form.elements.ig_user_id.value } });
      form.elements.token.value = "";
      toast(`Подключён @${r.username}` + (r.resumed ? `, очередь продолжена (${r.resumed})` : ""));
      poll();
      viewIg();
    } catch (e) {
      const input = form.elements[e.field === "ig_user_id" ? "ig_user_id" : "token"];
      input.classList.add("invalid");
      input.closest("label").querySelector(".field-error").textContent = e.message;
    } finally { btn.disabled = false; }
  };
}

// --- Настройки (US4) -----------------------------------------------------------------

async function viewSettings() {
  render(`<h1>Настройки</h1><div class="muted">Загрузка…</div>`);
  let data;
  try { data = await api("/api/settings"); } catch (e) { return fail(e); }
  const v = data.values;
  const times = [...v.publish_times];
  render(`<h1>Настройки</h1>
    <form id="settings" class="card" autocomplete="off">
      <h2 style="margin-top:0">Публикация</h2>
      <label class="field"><span>Время публикаций (1–3 в день)</span><div class="row" id="times"></div><div class="field-error" data-for="publish_times"></div></label>
      <label class="field"><span>Часовой пояс</span><input type="text" name="timezone" value="${h(v.timezone)}"><div class="field-error" data-for="timezone"></div></label>
      <label class="field"><span>Постоянные хэштеги</span><input type="text" name="hashtags" value="${h(v.hashtags.map((t) => "#" + t).join(" "))}"><div class="field-error" data-for="hashtags"></div></label>
      <label class="switch" style="margin-bottom:10px"><input type="checkbox" name="auto_queue" ${v.auto_queue ? "checked" : ""}><span>Сразу ставить готовые задачи в очередь</span></label>
      <h2>Нарезка</h2>
      <label class="field"><span>Папка задач</span><input type="text" name="jobs_dir" value="${h(v.jobs_dir)}"><div class="field-error" data-for="jobs_dir"></div></label>
      <label class="field"><span>Модель распознавания речи (больше = точнее и медленнее)</span><select name="whisper_model">${data.whisper_models.map((m) => `<option ${m === v.whisper_model ? "selected" : ""}>${m}</option>`).join("")}</select></label>
      <label class="switch"><input type="checkbox" name="notify" ${v.notify ? "checked" : ""}><span>Уведомления на Маке</span></label>
      <div class="row" style="margin-top:16px"><span class="muted small">Хранится в ${h(data.env_path)}</span><span class="spacer"></span><button class="btn primary">Сохранить</button></div>
    </form>
    <h2>Проверка окружения</h2><div class="card" id="doctor"><span class="muted">Проверяю…</span></div>`);
  const form = document.getElementById("settings");
  const renderTimes = () => {
    const box = document.getElementById("times");
    box.innerHTML = times.map((t, i) => `<input type="text" data-i="${i}" value="${h(t)}" style="width:90px" placeholder="18:00">
      ${times.length > 1 ? `<button type="button" class="btn small link" data-del="${i}">✕</button>` : ""}`).join("")
      + (times.length < 3 ? `<button type="button" class="btn small" id="add-time">+ время</button>` : "");
    box.querySelectorAll("[data-i]").forEach((el) => { el.oninput = () => { times[Number(el.dataset.i)] = el.value.trim(); }; });
    box.querySelectorAll("[data-del]").forEach((el) => { el.onclick = () => { times.splice(Number(el.dataset.del), 1); renderTimes(); }; });
    const add = document.getElementById("add-time");
    if (add) add.onclick = () => { times.push("12:00"); renderTimes(); };
  };
  renderTimes();
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    form.querySelectorAll(".field-error").forEach((el) => { el.textContent = ""; });
    form.querySelectorAll(".invalid").forEach((el) => el.classList.remove("invalid"));
    const body = {
      publish_times: times.filter(Boolean),
      timezone: form.elements.timezone.value.trim(),
      hashtags: form.elements.hashtags.value.split(/[\s,]+/).map((t) => t.replace(/^#/, "")).filter(Boolean),
      auto_queue: form.elements.auto_queue.checked,
      jobs_dir: form.elements.jobs_dir.value.trim(),
      whisper_model: form.elements.whisper_model.value,
      notify: form.elements.notify.checked,
    };
    try {
      await api("/api/settings", { method: "PUT", body });
      toast("Сохранено");
    } catch (e) {
      const el = form.querySelector(`.field-error[data-for="${e.field}"]`);
      if (el) { el.textContent = e.message; const input = form.elements[e.field]; if (input && input.classList) input.classList.add("invalid"); } else fail(e);
    }
  };
  try {
    const checks = await api("/api/doctor");
    document.getElementById("doctor").innerHTML = `<ul class="checks">${checks.map((c) => `<li><span class="dot ${h(c.status)}"></span><span>${h(c.text)}</span></li>`).join("")}</ul>`;
  } catch (e) {
    document.getElementById("doctor").innerHTML = `<span style="color:var(--bad)">${h(e.message)}</span>`;
  }
}

// --- старт ---------------------------------------------------------------------------

window.closeModal = closeModal;
route();
poll();
