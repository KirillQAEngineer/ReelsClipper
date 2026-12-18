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

// Фича 005, US1: готовый Reel или сырой клип в «Загрузки», плашка с «Показать в Finder».
async function downloadReel(job, index, variant) {
  try {
    const res = await api(`/api/jobs/${job.id}/clips/${index}/export`, { method: "POST", body: { variant } });
    const el = document.createElement("div");
    el.className = "toast";
    el.innerHTML = `<div>Сохранено: ${h(res.name)}</div><button class="btn small">Показать в Finder</button>`;
    el.querySelector("button").onclick = () => api("/api/reveal", { method: "POST", body: { path: res.path } }).catch(fail);
    document.getElementById("toasts").appendChild(el);
    setTimeout(() => el.remove(), 9000);
  } catch (e) { fail(e); }
}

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
  if (typeof folderRun !== "undefined" && folderRun) { folderRun.stop = true; if (folderRun.xhr) folderRun.xhr.abort(); folderRun = null; }
  modal.querySelectorAll("video").forEach((v) => v.pause());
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
  if (name === "ig" && parts[1]) return viewAccount(Number(parts[1]));
  if (name === "ig") return viewIg();
  if (name === "posts") return viewPosts();
  if (name === "telegram") return viewTelegram();
  if (name === "youtube") return viewYoutube();
  if (name === "tiktok") return viewTiktok();
  if (name === "dm") return viewDm();
  if (name === "chat") return viewChat();
  if (name === "dashboard") return viewDashboard();
  if (name === "concept") return viewConcept(parts[1]);
  if (name === "analytics") return viewAnalytics(Number(parts[1]) || null);
  if (name === "templates") return viewTemplates(parts[1]);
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
      <div class="row" style="gap:8px"><button class="btn primary" type="submit">Нарезать</button>
        <button class="btn" type="button" id="upload-btn" title="Готовый ролик с этого Mac: один Reel 9:16">Загрузить свой ролик</button>
        <button class="btn" type="button" id="folder-btn" title="Все готовые ролики из папки: по задаче на файл">Загрузить папку</button></div>
      <input type="file" id="upload-file" accept="video/*,.mp4,.mov,.m4v,.mkv,.webm" hidden>
      <input type="file" id="upload-folder" webkitdirectory multiple hidden>
      <div class="opts row">
        <label class="switch"><input type="checkbox" id="pick"><span>Выбрать моменты вручную</span></label>
        <span class="small muted" style="display:flex;align-items:center;gap:6px">Контент <span class="seg" id="content"><button type="button" class="on" data-v="other">Другое</button><button type="button" data-v="film">Фильм</button></span></span>
        <label class="small muted" style="display:flex;flex-direction:row;align-items:center;gap:6px;margin:0">Шаблон <select id="tpl" class="small-select"></select></label>
        <span class="muted small" id="url-error"></span>
      </div>
    </form>
    <div class="list" id="jobs"></div>`);
  const form = document.getElementById("new-job");
  api("/api/templates").then((lst) => {
    const mine = (lst.accounts.find((a) => a.key === lst.account_key) || { templates: [] }).templates.filter((t) => !t.broken);
    document.getElementById("tpl").innerHTML = mine.map((t) =>
      `<option value="${t.id}" ${t.is_default ? "selected" : ""}>${h(t.name)}${t.is_default ? " (основной)" : ""}</option>`).join("");
  }).catch(() => {});
  let content = "other";
  document.querySelectorAll("#content button").forEach((b) => {
    b.onclick = () => {
      content = b.dataset.v;
      document.querySelectorAll("#content button").forEach((x) => x.classList.toggle("on", x === b));
    };
  });
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const input = document.getElementById("url");
    const btn = form.querySelector('button[type="submit"]');
    input.classList.remove("invalid");
    document.getElementById("url-error").textContent = "";
    btn.disabled = true;
    try {
      const tpl = document.getElementById("tpl").value;
      await api("/api/jobs", { method: "POST", body: { url: input.value.trim(), pick: document.getElementById("pick").checked, template_id: tpl ? Number(tpl) : null, content_type: content } });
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
  const fileInput = document.getElementById("upload-file");
  document.getElementById("upload-btn").onclick = () => fileInput.click();
  fileInput.onchange = () => {
    const file = fileInput.files && fileInput.files[0];
    fileInput.value = "";
    if (file) uploadOwnVideo(file);
  };
  const folderInput = document.getElementById("upload-folder");
  document.getElementById("folder-btn").onclick = () => folderInput.click();
  folderInput.onchange = () => {
    const files = Array.from(folderInput.files || []);
    folderInput.value = "";
    if (files.length) uploadFolder(files);
  };
  current.onState = renderJobList;
  if (STATE) renderJobList();
}

// --- Папка с готовыми роликами (#135): по задаче на файл, общие настройки ---------------

const FOLDER_VIDEO = /\.(mp4|mov|m4v|mkv|webm|avi)$/i;
const FOLDER_MAX = 100;

let folderRun = null;  // идущая загрузка папки: {stop, xhr}

function uploadOne(file) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    if (folderRun) folderRun.xhr = xhr;
    xhr.open("POST", "/api/uploads");
    xhr.setRequestHeader("X-RC-Token", TOKEN);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch (e) { data = {}; }
      if (xhr.status === 201) resolve(data); else reject(new Error(data.error || `Ошибка ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error("Приложение не отвечает"));
    xhr.onabort = () => reject(new Error("Отменено"));
    xhr.send(file);
  });
}

async function uploadFolder(all) {
  // Как в CLI: только файлы самой папки, без вложенных (путь вида «папка/файл»).
  const top = all.filter((f) => !f.webkitRelativePath || f.webkitRelativePath.split("/").length <= 2);
  const files = top.filter((f) => !f.name.startsWith(".") && FOLDER_VIDEO.test(f.name));
  const skipped = top.filter((f) => !files.includes(f) && !f.name.startsWith(".")).map((f) => ({ name: f.name, reason: "Это не видео" }));
  if (!files.length) { toast("В папке нет видеофайлов (mp4, mov, m4v, mkv, webm, avi)", true); return; }
  if (files.length > FOLDER_MAX) { toast(`В папке больше ${FOLDER_MAX} видео: раздели её на части`, true); return; }
  const accounts = (STATE && STATE.accounts) || [];
  let tplList = { accounts: [] };
  try { tplList = await api("/api/templates"); } catch (e) { /* без шаблонов: основной */ }
  const accOpts = accounts.map((a) => `<option value="${a.id}" ${a.is_default ? "selected" : ""}>@${h(a.username)}${a.is_default ? " (основной)" : ""}</option>`).join("");
  const total = files.reduce((s, f) => s + f.size, 0);
  openModal(`<h2 style="margin-top:0">Папка с роликами</h2>
    <div class="small muted">Видео: ${files.length} · ${h(fmtBytes(total))}${skipped.length ? ` · не видео пропущено: ${skipped.length}` : ""}. Каждый файл станет отдельной задачей «Свой ролик» (один Reel), обрабатываются по одной.</div>
    <form id="fo-form" class="stack" style="margin-top:12px">
      <div class="row" style="gap:16px;flex-wrap:wrap">
        <label class="switch"><input type="checkbox" name="subtitles"><span>Субтитры</span></label>
        <label class="switch"><input type="checkbox" name="hook"><span>Заголовок</span></label>
        <span class="small muted" style="display:flex;align-items:center;gap:6px">Контент <span class="seg" id="fo-content"><button type="button" class="on" data-v="other">Другое</button><button type="button" data-v="film">Фильм</button></span></span>
      </div>
      ${accounts.length ? `<label>Аккаунт <select name="account">${accOpts}</select></label>` : ""}
      <label>Шаблон <select name="template"></select></label>
      <fieldset class="stack small" style="border:0;padding:0;margin:0">
        <label class="radio"><input type="radio" name="publish" value="queue" checked> Готовые Reels в очередь по расписанию</label>
        <label class="radio"><input type="radio" name="publish" value="none"> Только подготовить, не публиковать</label>
      </fieldset>
      <div id="fo-progress" class="small muted"></div>
      <div class="row"><span class="spacer"></span><button type="button" class="btn" id="fo-cancel">Отмена</button>
        <button type="submit" class="btn primary">Поставить ${files.length} задач</button></div>
    </form>`);
  const form = document.getElementById("fo-form");
  let content = "other";
  form.querySelectorAll("#fo-content button").forEach((b) => {
    b.onclick = () => { content = b.dataset.v; form.querySelectorAll("#fo-content button").forEach((x) => x.classList.toggle("on", x === b)); };
  });
  const fillTemplates = () => {
    const accId = form.elements.account ? Number(form.elements.account.value) : null;
    const acc = accounts.find((a) => a.id === accId);
    const key = acc && acc.account_key ? acc.account_key : tplList.account_key;
    const group = (tplList.accounts || []).find((g) => g.key === key);
    const items = group ? group.templates.filter((t) => !t.broken) : [];
    form.elements.template.innerHTML = `<option value="">Основной шаблон аккаунта</option>` + items.map((t) => `<option value="${t.id}">${h(t.name)}${t.is_default ? " (основной)" : ""}</option>`).join("");
  };
  fillTemplates();
  if (form.elements.account) form.elements.account.onchange = fillTemplates;
  const run = { stop: false, xhr: null };
  const cancel = () => {
    run.stop = true;
    if (run.xhr) run.xhr.abort();
    folderRun = null;
    closeModal();
    poll();
  };
  document.getElementById("fo-cancel").onclick = cancel;
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const opts = {
      subtitles: form.elements.subtitles.checked, hook: form.elements.hook.checked, content_type: content,
      account_id: form.elements.account ? Number(form.elements.account.value) : null,
      template_id: form.elements.template.value ? Number(form.elements.template.value) : null,
      publish: form.elements.publish.value,
    };
    form.querySelectorAll("button[type=submit], input, select").forEach((x) => { x.disabled = true; });
    modal.onclick = null;  // пока идёт загрузка, клик мимо окна его не закрывает
    const prog = document.getElementById("fo-progress");
    let made = 0;
    folderRun = run;
    for (let i = 0; i < files.length && !run.stop; i++) {
      prog.textContent = `${i + 1} из ${files.length}: ${files[i].name}…`;
      try {
        const up = await uploadOne(files[i]);
        await api("/api/jobs/upload", { method: "POST", body: { ...opts, upload_id: up.upload_id } });
        made++;
      } catch (e) { if (!run.stop) skipped.push({ name: files[i].name, reason: e.message }); }
    }
    folderRun = null;
    if (run.stop) { toast(made ? `Отменено, уже создано задач: ${made}` : "Отменено"); return; }
    const rows = skipped.map((s) => `<div class="small"><b>${h(s.name)}</b>: ${h(s.reason)}</div>`).join("");
    openModal(`<h2 style="margin-top:0">Готово</h2><div>Задач создано: <b>${made}</b>${skipped.length ? `, пропущено: ${skipped.length}` : ""}.</div>
      <div class="small muted" style="margin:6px 0">Они обрабатываются по одной, ход виден в списке задач.</div>${rows}
      <div class="row" style="margin-top:12px"><span class="spacer"></span><button class="btn primary" id="fo-done">Ок</button></div>`);
    document.getElementById("fo-done").onclick = () => { closeModal(); poll(); };
  };
}

// --- Свой ролик (фича 005, US5, contracts/screens.md › «Загрузить свой ролик») ---------

const UPLOAD_MAX = 4 * 1024 ** 3;

function fmtBytes(n) {
  return n >= 1024 ** 3 ? `${(n / 1024 ** 3).toFixed(1)} ГБ` : `${Math.max(1, Math.round(n / 1024 ** 2))} МБ`;
}

function fmtClock(s) {
  const t = Math.round(s);
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
}

function uploadOwnVideo(file) {
  if (file.size > UPLOAD_MAX) { toast("Файл больше 4 ГБ: сожми ролик или обрежь его", true); return; }
  openModal(`<h2 style="margin-top:0">Свой ролик</h2>
    <div class="small muted clamp">${h(file.name)} · ${h(fmtBytes(file.size))}</div>
    <div class="bar" style="margin:12px 0 6px"><i id="up-bar" style="width:0%"></i></div>
    <div class="row small muted"><span id="up-text">Загрузка…</span><span class="spacer"></span>
      <button class="btn small" id="up-cancel">Отмена</button></div>`);
  // fetch не показывает ход отправки: для полосы загрузки нужен XMLHttpRequest.
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/uploads");
  xhr.setRequestHeader("X-RC-Token", TOKEN);
  xhr.setRequestHeader("Content-Type", "application/octet-stream");
  xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));
  xhr.upload.onprogress = (ev) => {
    if (!ev.lengthComputable) return;
    const pct = Math.round((ev.loaded / ev.total) * 100);
    const bar = document.getElementById("up-bar");
    if (bar) bar.style.width = `${pct}%`;
    const text = document.getElementById("up-text");
    if (text) text.textContent = pct < 100 ? `Загрузка ${pct}%` : "Проверяю файл…";
  };
  xhr.onload = () => {
    let data = {};
    try { data = JSON.parse(xhr.responseText); } catch (e) { data = {}; }
    if (xhr.status !== 201) { closeModal(); toast(data.error || `Ошибка ${xhr.status}`, true); return; }
    uploadOptions(data);
  };
  xhr.onerror = () => { closeModal(); toast("Приложение не отвечает", true); };
  xhr.onabort = () => { closeModal(); toast("Загрузка отменена"); };
  document.getElementById("up-cancel").onclick = () => xhr.abort();
  xhr.send(file);
}

async function uploadOptions(up) {
  const accounts = (STATE && STATE.accounts) || [];
  let tplList = { accounts: [] };
  try { tplList = await api("/api/templates"); } catch (e) { /* без шаблонов: основной аккаунта */ }
  const accOpts = accounts.map((a) => `<option value="${a.id}" ${a.is_default ? "selected" : ""}>@${h(a.username)}${a.is_default ? " (основной)" : ""}</option>`).join("");
  const facts = [fmtClock(up.duration_s), `${up.width}×${up.height}`, up.has_audio ? "" : "без звука"].filter(Boolean).join(" · ");
  const warn = (up.warnings || []).map((w) => `<div class="small warn">${h(w)}</div>`).join("");
  openModal(`<h2 style="margin-top:0">Свой ролик</h2>
    <div class="small muted clamp">${h(up.name)} · ${h(facts)}</div>${warn}
    <form id="up-form" class="stack" style="margin-top:12px">
      <div class="row" style="gap:16px;flex-wrap:wrap">
        <label class="switch"><input type="checkbox" name="subtitles"><span>Субтитры</span></label>
        <label class="switch"><input type="checkbox" name="hook"><span>Заголовок</span></label>
        <span class="small muted" style="display:flex;align-items:center;gap:6px">Контент <span class="seg" id="up-content"><button type="button" class="on" data-v="other">Другое</button><button type="button" data-v="film">Фильм</button></span></span>
      </div>
      ${accounts.length ? `<label>Аккаунт <select name="account">${accOpts}</select></label>` : ""}
      <label>Шаблон <select name="template"></select></label>
      <fieldset class="stack small" style="border:0;padding:0;margin:0">
        <label class="radio"><input type="radio" name="publish" value="none" checked> Не публиковать</label>
        <label class="radio"><input type="radio" name="publish" value="now"> Опубликовать сразу после обработки</label>
        <label class="radio"><input type="radio" name="publish" value="queue"> В очередь по расписанию</label>
        <label class="radio"><input type="radio" name="publish" value="at"> В точное время
          <input type="datetime-local" name="when" disabled></label>
        <div class="field-error" id="up-error"></div>
      </fieldset>
      <div class="row"><span class="spacer"></span><button type="button" class="btn" id="up-drop">Отмена</button>
        <button type="submit" class="btn primary">Создать задачу</button></div>
    </form>`);
  const form = document.getElementById("up-form");
  let content = "other";
  form.querySelectorAll("#up-content button").forEach((b) => {
    b.onclick = () => {
      content = b.dataset.v;
      form.querySelectorAll("#up-content button").forEach((x) => x.classList.toggle("on", x === b));
    };
  });
  const fillTemplates = () => {
    const accId = form.elements.account ? Number(form.elements.account.value) : null;
    const acc = accounts.find((a) => a.id === accId);
    const key = acc && acc.account_key ? acc.account_key : tplList.account_key;
    const group = (tplList.accounts || []).find((g) => g.key === key);
    const items = group ? group.templates.filter((t) => !t.broken) : [];
    form.elements.template.innerHTML = `<option value="">Основной шаблон аккаунта</option>` +
      items.map((t) => `<option value="${t.id}">${h(t.name)}${t.is_default ? " (основной)" : ""}</option>`).join("");
  };
  fillTemplates();
  if (form.elements.account) form.elements.account.onchange = fillTemplates;
  form.querySelectorAll('input[name="publish"]').forEach((r) => {
    r.onchange = () => { form.elements.when.disabled = form.elements.publish.value !== "at"; };
  });
  const drop = () => { api(`/api/uploads/${up.upload_id}`, { method: "DELETE" }).catch(() => {}); closeModal(); };
  document.getElementById("up-drop").onclick = drop;
  modal.onclick = (ev) => { if (ev.target === modal) drop(); };
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const mode = form.elements.publish.value;
    const err = document.getElementById("up-error");
    err.textContent = "";
    if (mode === "at" && !form.elements.when.value) { err.textContent = "Укажи дату и время"; return; }
    const body = {
      upload_id: up.upload_id,
      subtitles: form.elements.subtitles.checked,
      hook: form.elements.hook.checked,
      content_type: content,
      account_id: form.elements.account ? Number(form.elements.account.value) : null,
      template_id: form.elements.template.value ? Number(form.elements.template.value) : null,
      publish: mode === "at" ? { at: form.elements.when.value } : mode,
    };
    const btn = form.querySelector('button[type="submit"]');
    btn.disabled = true;
    try {
      const res = await api("/api/jobs/upload", { method: "POST", body });
      closeModal();
      toast("Свой ролик: задача запущена");
      await poll();
      location.hash = `#/jobs/${res.job_id}`;
    } catch (e) {
      if (e.field === "at") err.textContent = e.message; else fail(e);
    } finally { btn.disabled = false; }
  };
}

function jobLine(j) {
  const parts = [j.kind_label, j.created_local];
  if (j.clips && j.kind !== "upload") parts.push(`${j.clips} клипов`);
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
  // Запуск, упавший до создания задачи (ссылка не подошла, ролик короткий), не должен исчезать молча.
  const failed = (STATE.workers || []).filter((w) => w.op === "run" && !w.job_id && (w.status === "failed" || w.status === "interrupted"));
  const failedHtml = failed.map((w) => `<div class="item run-failed"><div style="min-width:0"><div class="title">Не запустилось</div>
      <div class="meta bad-text">${h(w.message || "Ошибка запуска")}</div>${w.url ? `<div class="meta clamp">${h(w.url)}</div>` : ""}</div>
      <div class="row" style="gap:6px"><button class="btn small link" data-log="${h(w.id)}">Подробнее</button>
      <button class="btn small" data-forget="${h(w.id)}">Убрать</button></div></div>`).join("");
  if (!STATE.jobs.length && !waiting.length && !failed.length) {
    box.innerHTML = `<div class="empty"><b>Задач пока нет</b>Вставь ссылку на длинный ролик, и приложение нарежет 5–10 Reels.</div>`;
    return;
  }
  box.innerHTML = failedHtml + pending + STATE.jobs.map((j) => `
    <div class="item" data-id="${h(j.id)}">
      <div style="min-width:0"><div class="title">${h(j.title)}</div><div class="meta">${h(jobLine(j))}</div></div>
      <div class="row" style="gap:8px">${badge(j.status, j.status_label)}<button class="btn small link icon-del" title="Удалить задачу" data-del="${h(j.id)}">Удалить</button></div>
      ${j.progress ? `<div style="grid-column:1/-1">${progressBar(j.progress)}</div>` : ""}
    </div>`).join("");
  box.querySelectorAll(".item[data-id]").forEach((el) => {
    el.onclick = () => { location.hash = `#/jobs/${el.dataset.id}`; };
  });
  box.querySelectorAll("[data-del]").forEach((el) => {
    el.onclick = (ev) => {
      ev.stopPropagation();
      const j = STATE.jobs.find((x) => x.id === el.dataset.del);
      if (j) deleteJob(j);
    };
  });
  box.querySelectorAll("[data-log]").forEach((el) => { el.onclick = () => showLog(el.dataset.log); });
  box.querySelectorAll("[data-forget]").forEach((el) => {
    el.onclick = async () => {
      try { await api(`/api/workers/${encodeURIComponent(el.dataset.forget)}`, { method: "DELETE" }); await poll(); } catch (e) { fail(e); }
    };
  });
}

function deleteJob(j, after) {
  const live = j.status === "running";
  const pub = j.published ? ` Выложенные Reels (${j.published}) останутся в Instagram.` : "";
  const text = `${live ? "Задача сейчас идёт: работа будет остановлена. " : ""}Удалить «${j.title}» вместе с клипами и Reels из плана?${pub}`;
  confirmBox(text, "Удалить", async () => {
    try {
      await api(`/api/jobs/${encodeURIComponent(j.id)}`, { method: "DELETE" });
      toast("Задача удалена");
      await poll();
      if (after) after();
    } catch (e) { fail(e); }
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
          <div class="body"><div class="row"><span><span class="score">${h(c.score ?? "—")}</span> <span class="muted">оценка</span></span><span class="spacer"></span>
            <button class="btn small link" data-meta="${h(c.index)}">Метаданные</button></div>
          <div class="clamp muted">${h(c.reason || "")}</div></div>
        </div>`).join("")}</div>`
    : `<div class="muted">${running ? "Клипы появятся после нарезки." : "Клипов нет."}</div>`;

  render(`
    <div class="row"><a href="#/jobs" class="btn link">← Задачи</a></div>
    <div class="row" style="margin:6px 0 2px"><h1 style="margin:0;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${h(job.title)}</h1>${badge(job.status, job.status_label)}<button class="btn small link danger" data-act="delete-job">Удалить</button></div>
    <div class="muted small"><a href="${h(job.url)}" target="_blank" rel="noreferrer">${h(job.url)}</a>${job.duration_s ? ` · ${h(fmtDur(job.duration_s))}` : ""} · ${h(job.created_local)}</div>
    ${stepsHtml(job)}
    ${status}
    <div class="row"><h2 style="flex:1">Клипы</h2>${job.clips.length ? `<button class="btn small" data-act="reveal">Открыть папку</button>` : ""}</div>
    ${clips}
    ${publishBlock(job, running)}`);
  bindJob(job);
}

// --- аккаунты (фича 005, US3) ----------------------------------------------------------

function accList() { return STATE?.accounts || []; }
function defaultAcc() { return accList().find((a) => a.is_default) || accList()[0]; }
function accSelect(attr, value, disabled) {
  const def = defaultAcc();
  const cur = value || def?.id;
  return `<select class="acc-select" ${attr} ${disabled ? "disabled" : ""} title="Аккаунт Instagram">
    ${accList().map((a) => `<option value="${a.id}" ${a.id === cur ? "selected" : ""}>@${h(a.username)}${a.is_default ? " (основной)" : ""}</option>`).join("")}</select>`;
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
      const pick = pub ? "" : `<label class="pub-pick" title="Публиковать"><input type="checkbox" data-pub="${h(r.index)}" ${r.publish ? "checked" : ""} ${running ? "disabled" : ""}><span>Публиковать</span></label>`;
      return `<div class="reel ${!pub && !r.publish ? "off" : ""}">
        <div class="thumb reel-cover" style="background-image:url('${h(r.cover)}')" data-play="${h(r.url)}" title="Обложка Reel, нажми чтобы посмотреть"><span class="num">${h(r.index)}</span><span class="play"></span></div>
        <div style="min-width:0;display:flex;flex-direction:column;gap:4px">
          ${pick}
          ${!pub && accList().length > 1 ? `<label class="small muted acc-pick">Аккаунт ${accSelect(`data-acc="${h(r.index)}"`, r.account_id, running)}</label>` : ""}
          ${pub && pub.account && accList().length > 1 ? `<div class="small muted">в @${h(pub.account.username)}</div>` : ""}
          <div class="hook">${r.hook ? h(r.hook) : `<span class="muted">без заголовка</span>`}</div>
          <div class="small clamp">${h(r.text)}</div>
          <div class="tags">${(r.final_hashtags || r.hashtags).map((t) => "#" + h(t)).join(" ")}</div>
          <div class="row small muted"><span>${h(src)}${r.has_subtitles ? " · субтитры" : ""}${r.edited ? ` · <span class="edited-mark" title="Длину Reel меняли вручную">изменено</span>` : ""}</span><span class="spacer"></span>
            ${pub ? badge(pub.status, pub.status_label) : ""}
            <details class="dl"><summary class="btn small">Скачать</summary><div class="menu">
              <button class="btn small link" data-dl="reel" data-index="${h(r.index)}">Готовый Reel</button>
              <button class="btn small link" data-dl="raw" data-index="${h(r.index)}">Сырой клип</button></div></details>
            ${!pub || pub.status !== "published" ? `<button class="btn small" data-act="edit" data-index="${h(r.index)}" ${running ? "disabled" : ""}>Редактировать</button>` : (pub.permalink ? `<a href="${h(pub.permalink)}" target="_blank" rel="noreferrer">Reel</a>` : "")}
          </div>
        </div></div>`;
    }).join("");
    const free = job.reels.filter((r) => !r.publication);
    const count = free.filter((r) => r.publish).length;
    const queueBtn = count
      ? `<button class="btn primary" data-act="queue" ${running ? "disabled" : ""}>В очередь: ${count}</button>`
      : job.in_queue ? `<a class="btn small" href="#/queue">Открыть план</a>`
      : `<button class="btn primary" disabled>Отметь Reels для очереди</button>`;
    const bulk = free.length > 1
      ? `<button class="btn small link" data-act="pick-all" data-on="1">Выбрать все</button><button class="btn small link" data-act="pick-all" data-on="0">Снять все</button>`
      : "";
    body = `<div class="reels">${reels}</div><div class="row" style="margin-top:12px">${bulk}<span class="spacer"></span>${queueBtn}</div>`;
  }
  return `<h2>Публикация</h2>${filmLine(job, running)}${templateLine(job, running)}${body}`;
}

function filmLine(job, running) {
  if (job.content_type !== "film") {
    return `<div class="row small muted" style="margin:-4px 0 8px"><span class="spacer"></span><button class="btn small link" data-act="content" data-v="film" ${running ? "disabled" : ""}>Это фильм</button></div>`;
  }
  const f = job.film;
  const meta = f ? [f.genres.slice(0, 2).join(" / "), f.year].filter(Boolean).join(" · ") : "";
  return `<div class="card row tpl-line">
    <span>Фильм: ${f ? `<b>${h(f.title)}</b> <span class="muted">${h(meta)}</span>` : `<span class="muted">не выбран</span>`}</span>
    ${f && f.poster === null ? `<span class="badge waiting">постер не выбран</span>` : ""}
    <span class="spacer"></span>
    <button class="btn small link" data-act="content" data-v="other" ${running ? "disabled" : ""}>Не фильм</button>
    <button class="btn small" data-act="film" ${running ? "disabled" : ""}>${f ? "Сменить" : "Найти фильм"}</button>
    ${f ? `<button class="btn small primary" data-act="posters" ${running ? "disabled" : ""}>Постер</button>` : ""}</div>`;
}

function templateLine(job, running) {
  const t = job.template;
  if (!t) return "";
  const note = t.deleted
    ? `<span class="badge waiting">шаблон удалён</span>`
    : t.outdated ? `<span class="badge waiting">есть версия ${h(t.current_version)}</span>` : "";
  const options = t.choices.map((c) => `<option value="${c.id}" ${c.id === t.id ? "selected" : ""}>${h(c.name)}</option>`).join("");
  const canApply = job.prepared && !running;
  return `<div class="card row tpl-line">
    <span>Шаблон: <b>${h(t.name)}</b> <span class="muted">v${h(t.version)}</span></span>${note}
    <span class="spacer"></span>
    <select id="job-tpl" class="small-select" ${running ? "disabled" : ""}>${options}</select>
    <button class="btn small" data-act="tpl-apply" ${running ? "disabled" : ""}>${canApply ? "Применить" : "Выбрать"}</button></div>`;
}

function bindJob(job) {
  main.querySelectorAll("[data-play]").forEach((el) => { el.onclick = () => playVideo(el.dataset.play); });
  main.querySelectorAll('[data-act="log"]').forEach((el) => { el.onclick = () => showLog(el.dataset.worker); });
  main.querySelectorAll("[data-meta]").forEach((el) => { el.onclick = () => showMetadata(job, Number(el.dataset.meta)); });
  const act = (name, fn) => main.querySelectorAll(`[data-act="${name}"]`).forEach((el) => { el.onclick = fn; });
  act("resume", () => action(`/api/jobs/${job.id}/resume`, "Продолжаю задачу"));
  act("delete-job", () => deleteJob({ ...job, status: running ? "running" : job.status }, () => { location.hash = "#/jobs"; }));
  act("reveal", () => api(`/api/jobs/${job.id}/reveal`, { method: "POST" }).catch(fail));
  act("prepare", () => action(`/api/jobs/${job.id}/prepare`, "Готовлю к публикации"));
  const setPublish = (index, on) => api(`/api/jobs/${job.id}/clips/${index}/caption`, { method: "PUT", body: { publish: on } });
  main.querySelectorAll("[data-pub]").forEach((el) => {
    el.onchange = async () => {
      try { await setPublish(Number(el.dataset.pub), el.checked); } catch (e) { el.checked = !el.checked; fail(e); }
      refreshJob(job.id, true);
    };
  });
  main.querySelectorAll("[data-acc]").forEach((el) => {
    el.onchange = async () => {
      const index = Number(el.dataset.acc);
      let res;
      try {
        res = await api(`/api/jobs/${job.id}/clips/${index}/account`, { method: "PUT", body: { account_id: Number(el.value) } });
      } catch (e) { fail(e); return refreshJob(job.id, true); }
      const hint = res.template_hint;
      if (hint && hint.template_id) {
        // Шаблон задачи от другого аккаунта: предлагаем, но не пересобираем молча.
        confirmBox(`Собрать описание по шаблону @${hint.username} («${hint.template}»)? Это поменяет шаблон всей задачи.`, "Собрать", async () => {
          try {
            await api(`/api/jobs/${job.id}/template`, { method: "POST", body: { template_id: hint.template_id, apply: Boolean(job.prepared), switch_account: true } });
            toast(job.prepared ? "Пересобираю описания по шаблону" : "Шаблон выбран");
            if (job.prepared) await poll(); else refreshJob(job.id, true);
          } catch (e) { fail(e); }
        }, false);
        const cancel = modal.querySelector('[data-act="cancel"]');
        if (cancel) cancel.textContent = "Оставить";
      } else {
        toast("Аккаунт выбран");
      }
      refreshJob(job.id, true);
    };
  });
  act("pick-all", async (ev) => {
    const on = ev.currentTarget.dataset.on === "1";
    try {
      for (const r of job.reels.filter((x) => !x.publication && x.publish !== on)) await setPublish(r.index, on);
    } catch (e) { fail(e); }
    refreshJob(job.id, true);
  });
  act("queue", async () => {
    const clips = job.reels.filter((r) => !r.publication && r.publish).map((r) => r.index);
    try {
      const res = await api(`/api/jobs/${job.id}/queue`, { method: "POST", body: { clips } });
      toast(`В очереди: ${res.added.length}. Первая публикация ${res.added[0]?.when_local || ""}`);
      refreshJob(job.id, true);
    } catch (e) { fail(e); }
  });
  main.querySelectorAll('[data-act="edit"]').forEach((el) => {
    el.onclick = () => editReel(job, Number(el.dataset.index));
  });
  main.querySelectorAll("[data-dl]").forEach((el) => {
    el.onclick = () => {
      el.closest("details").open = false;
      downloadReel(job, Number(el.dataset.index), el.dataset.dl);
    };
  });
  act("content", async (ev) => {
    try {
      await api(`/api/jobs/${job.id}/content`, { method: "PUT", body: { content_type: ev.currentTarget.dataset.v } });
      refreshJob(job.id, true);
    } catch (e) { fail(e); }
  });
  act("film", () => chooseFilm(job));
  act("posters", () => choosePoster(job));
  act("tpl-apply", async () => {
    const tid = Number(document.getElementById("job-tpl").value);
    const apply = Boolean(job.prepared);
    try {
      await api(`/api/jobs/${job.id}/template`, { method: "POST", body: { template_id: tid, apply } });
      toast(apply ? "Пересобираю Reels по шаблону. Твои правки и выложенные Reels не трогаю" : "Шаблон выбран");
      if (apply) await poll(); else refreshJob(job.id, true);
    } catch (e) { fail(e); }
  });
}

async function showMetadata(job, index) {
  let m;
  try { m = await api(`/api/jobs/${job.id}/clips/${index}/metadata`); } catch (e) { return fail(e); }
  const cell = (v) => (v == null || v === "" ? `<span class="muted">—</span>` : h(v));
  const changed = m.rows.filter((r) => r.state !== "same");
  const same = m.rows.filter((r) => r.state === "same");
  const row = (r) => `<tr class="st-${r.state}"><td>${h(r.label)}</td><td>${cell(r.before)}</td><td>${cell(r.after)}</td><td><span class="mstate ${r.state}">${h(r.state_label)}</span></td></tr>`;
  const src = m.source.map((r) => `<tr><td>${h(r.label)}</td><td colspan="2">${h(r.value)}</td><td><span class="mstate ${r.in_clip ? "leak" : "removed"}">${r.in_clip ? "найдено в клипе" : "нет в клипе"}</span></td></tr>`).join("");
  const verdict = m.passed
    ? `<div class="alert ok"><span class="msg">Исходных данных в клипе нет. Убрано: ${m.counts.removed}, заменено: ${m.counts.replaced}, добавлено: ${m.counts.added}. Проверено: ${h(m.tools.join(", ") || "ffprobe")}.</span></div>`
    : `<div class="alert bad"><span class="msg">В клипе остались исходные данные: ${h(m.leaked.join(", "))}</span></div>`;
  openModal(`<h2 style="margin-top:0">Метаданные клипа ${index}</h2>${verdict}
    <div class="meta-scroll"><table class="meta-table">
      <thead><tr><th>Поле</th><th>Было в ролике</th><th>Стало в клипе</th><th></th></tr></thead>
      <tbody>${changed.map(row).join("") || `<tr><td colspan="4" class="muted">Теги файла не менялись</td></tr>`}
      ${m.cover_art.before ? `<tr><td>Картинка в файле</td><td>есть</td><td>${m.cover_art.after ? "есть" : "нет"}</td><td><span class="mstate ${m.cover_art.after ? "leak" : "removed"}">${m.cover_art.after ? "осталась" : "убрано"}</span></td></tr>` : ""}
      ${m.chapters.before ? `<tr><td>Главы</td><td>${m.chapters.before}</td><td>${m.chapters.after}</td><td><span class="mstate ${m.chapters.after ? "leak" : "removed"}">${m.chapters.after ? "остались" : "убрано"}</span></td></tr>` : ""}
      </tbody>
      ${src ? `<tbody><tr><th colspan="4">Данные ролика с площадки</th></tr>${src}</tbody>` : ""}
      ${same.length ? `<tbody class="same" hidden><tr><th colspan="4">Без изменений</th></tr>${same.map(row).join("")}</tbody>` : ""}
    </table></div>
    <div class="row" style="margin-top:12px">${same.length ? `<button class="btn small link" data-act="same">Показать без изменений (${same.length})</button>` : ""}<span class="spacer"></span><button class="btn" data-act="close">Закрыть</button></div>`, "wide");
  modal.querySelector('[data-act="close"]').onclick = closeModal;
  const sameBtn = modal.querySelector('[data-act="same"]');
  if (sameBtn) sameBtn.onclick = () => { const b = modal.querySelector("tbody.same"); b.hidden = !b.hidden; };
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


// --- Редактор Reel: обложка, заголовок, описание, хэштеги, публикация (фича 004) ------

async function editReel(job, index) {
  const r = job.reels.find((x) => x.index === index);
  let covers = { options: [], selected_at_s: null, duration_s: r.duration_s };
  try { covers = await api(`/api/jobs/${job.id}/clips/${index}/covers`); } catch (e) { /* без вариантов */ }
  const dur = covers.duration_s || r.duration_s || 30;
  const sel = covers.selected_at_s;
  const isSel = (o) => (o.source === "template" ? sel === null : sel !== null && Math.abs(o.at_s - sel) < 0.05);
  const manual = sel !== null && !covers.options.some(isSel);
  const film = job.content_type === "film" && job.film && job.film.poster !== null;
  editing = true;
  openModal(`<h2 style="margin-top:0">Reel ${index}</h2>
    <div class="reel-editor">
      <div class="re-side">
        <div class="phone re-phone"><img id="re-cover" src="${h(r.cover)}" alt="Обложка"><div class="pv-wait" id="re-wait" hidden>…</div></div>
        <button class="btn small" type="button" data-act="play" style="margin-top:8px;width:100%">Смотреть Reel</button>
        ${film ? `<div class="muted small" style="margin-top:8px">Обложка из постера фильма. Сменить постер можно кнопкой «Постер» над списком.</div>` : ""}
      </div>
      <div class="re-main">
      <div class="re-tabs" role="tablist"><button type="button" class="on" data-tab="text">Текст и обложка</button><button type="button" data-tab="len">Длина</button><button type="button" data-tab="ban">Баннеры</button></div>
      <form id="re-form" autocomplete="off">
        <label class="pub-pick"><input type="checkbox" name="publish" ${r.publish ? "checked" : ""}><span>Публиковать (в очередь попадут только отмеченные)</span></label>
        <label class="field"><span>Заголовок на обложке (необязательно, до 6 слов)</span><input type="text" name="hook" value="${h(r.hook)}"><div class="field-error" data-for="hook"></div></label>
        <label class="field"><span>Текст клипа (подставляется в {text})</span><textarea name="text" rows="4">${h(r.text)}</textarea><div class="field-error" data-for="text"></div></label>
        <label class="field"><span>Свои хэштеги этого Reel (добавятся к хэштегам шаблона и фильма)</span><input type="text" name="tags" value="${h(r.hashtags.map((t) => "#" + t).join(" "))}"><div class="field-error" data-for="tags"></div></label>
        <div class="card pv-caption re-caption"><div class="small muted" style="margin-bottom:4px">Так будет в Instagram</div>
          <div class="small" id="re-text"></div><div class="row small muted" style="margin-top:6px"><span id="re-count"></span></div><div id="re-problems"></div></div>
        ${film ? "" : `<h3>Обложка</h3>
        ${covers.options.length ? `<div class="cover-grid re-covers">${covers.options.map((o) => `
          <button type="button" class="cover-opt ${isSel(o) && !manual ? "on" : ""}" data-k="${o.k}" data-at="${o.at_s}">
            <img src="${h(o.preview)}" alt=""><span>${o.source === "template" ? "Из шаблона" : "Вариант " + o.k} · ${o.at_s.toFixed(1)} с</span>
          </button>`).join("")}</div>` : `<div class="muted small">Вариантов пока нет: подготовь задачу ещё раз.</div>`}
        <div class="row small" style="gap:10px;margin-top:10px"><span>Свой момент</span>
          <input type="range" id="re-at" min="0" max="${Math.max(0, dur - 0.1).toFixed(1)}" step="0.1" value="${manual ? sel : 0}" style="flex:1">
          <b id="re-at-val">${(manual ? sel : 0).toFixed(1)} с</b></div>
        <div class="muted small">Кадр позже заголовка встанет стоп-кадром на 0,5 с в начало Reel.</div>`}
        <div class="row" style="margin-top:14px"><span class="muted small">Пересоберётся только этот Reel.</span><span class="spacer"></span>
          <button class="btn" type="button" data-act="cancel">Отмена</button><button class="btn primary" type="submit">Сохранить</button></div>
      </form>
      <div id="re-len" hidden></div>
      <div id="re-ban" hidden></div>
      </div>
    </div>`, "wide re-box");
  const ready = { len: false, ban: false };
  modal.querySelectorAll(".re-tabs [data-tab]").forEach((b) => {
    b.onclick = () => {
      modal.querySelectorAll(".re-tabs [data-tab]").forEach((x) => x.classList.toggle("on", x === b));
      const tab = b.dataset.tab;
      modal.querySelector("#re-form").hidden = tab !== "text";
      modal.querySelector("#re-len").hidden = tab !== "len";
      modal.querySelector("#re-ban").hidden = tab !== "ban";
      if (tab === "len" && !ready.len) { ready.len = true; trimPanel(job, index, modal.querySelector("#re-len")); }
      if (tab === "ban" && !ready.ban) { ready.ban = true; bannersPanel(job, index, modal.querySelector("#re-ban")); }
    };
  });
  const form = modal.querySelector("#re-form");
  const img = modal.querySelector("#re-cover");
  let cover = null; // {cover_option} или {cover_at_s}, если обложку меняли
  const setErr = (field, msg) => {
    form.querySelectorAll(".field-error").forEach((el) => { el.textContent = el.dataset.for === field ? msg : ""; });
    form.querySelectorAll("input,textarea").forEach((el) => el.classList.toggle("invalid", el.name === field));
  };
  const tagsOf = () => form.elements.tags.value.split(/[\s,]+/).map((t) => t.replace(/^#/, "")).filter(Boolean);
  let ptimer = null;
  let pseq = 0;
  const preview = async () => {
    const seq = ++pseq;
    try {
      const res = await api(`/api/jobs/${job.id}/clips/${index}/caption/preview`, { method: "POST", body: { hook: form.elements.hook.value.trim(), text: form.elements.text.value.trim(), tags: tagsOf() } });
      if (seq !== pseq) return;
      modal.querySelector("#re-text").innerHTML = h(res.caption).replace(/(^|\s)(#[\wа-яё]+)/giu, '$1<span class="tag">$2</span>').replace(/\n/g, "<br>");
      const over = res.counts.chars > 2200 || res.counts.hashtags > 30;
      modal.querySelector("#re-count").innerHTML = `<span style="${over ? "color:var(--bad)" : ""}">${res.counts.chars} / 2200 · ${res.counts.hashtags} / 30 #</span>`;
      modal.querySelector("#re-problems").innerHTML = res.problems.map((p) => `<div class="field-error">${h(p.message)}</div>`).join("");
    } catch (e) { /* предпросмотр не обязателен */ }
  };
  const schedule = () => { clearTimeout(ptimer); ptimer = setTimeout(preview, 300); };
  form.querySelectorAll('input[type="text"],textarea').forEach((el) => { el.oninput = () => {
    if (el.name === "hook") setErr(wordCount(el.value) > 6 ? "hook" : null, wordCount(el.value) > 6 ? `Слов: ${wordCount(el.value)}, можно до 6` : "");
    schedule();
  }; });
  preview();
  modal.querySelectorAll(".cover-opt").forEach((el) => {
    el.onclick = () => {
      modal.querySelectorAll(".cover-opt").forEach((x) => x.classList.toggle("on", x === el));
      cover = { cover_option: Number(el.dataset.k) };
      img.src = el.querySelector("img").src;
    };
  });
  const range = modal.querySelector("#re-at");
  if (range) {
    let timer = null;
    range.oninput = () => {
      modal.querySelector("#re-at-val").textContent = `${Number(range.value).toFixed(1)} с`;
      modal.querySelectorAll(".cover-opt").forEach((x) => x.classList.remove("on"));
      cover = { cover_at_s: Number(range.value) };
      clearTimeout(timer);
      timer = setTimeout(async () => {
        modal.querySelector("#re-wait").hidden = false;
        try {
          const res = await api(`/api/jobs/${job.id}/clips/${index}/cover/preview`, { method: "POST", body: { at_s: Number(range.value) } });
          img.src = res.cover;
        } catch (e) { /* кадр не обязателен */ }
        modal.querySelector("#re-wait").hidden = true;
      }, 250);
    };
  }
  modal.querySelector('[data-act="play"]').onclick = (ev) => {
    const box = modal.querySelector(".re-phone");
    const v = box.querySelector("video");
    if (v) { v.remove(); img.hidden = false; ev.currentTarget.textContent = "Смотреть Reel"; return; }
    img.hidden = true;
    box.insertAdjacentHTML("afterbegin", `<video src="${h(r.url)}" controls autoplay playsinline style="width:100%;height:100%;object-fit:cover"></video>`);
    ev.currentTarget.textContent = "Показать обложку";
  };
  form.querySelector('[data-act="cancel"]').onclick = () => { editing = false; closeModal(); };
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    if (wordCount(form.elements.hook.value) > 6) return;
    const tags = tagsOf();
    const hook = form.elements.hook.value.trim();
    const text = form.elements.text.value.trim();
    const textChanged = hook !== (r.hook || "") || text !== (r.text || "") || tags.join(" ") !== r.hashtags.join(" ");
    const body = { publish: form.elements.publish.checked };
    if (textChanged) Object.assign(body, { hook, text, tags });
    if (cover) Object.assign(body, cover);
    try {
      const res = await api(`/api/jobs/${job.id}/clips/${index}/caption`, { method: "PUT", body });
      editing = false;
      closeModal();
      toast(res.worker ? "Сохранено, Reel пересобирается" : "Сохранено");
      await poll();
      refreshJob(job.id, true);
    } catch (e) {
      if (e.field) setErr(e.field === "hashtags" ? "tags" : e.field, e.message); else fail(e);
    }
  };
}

// --- Длина Reel: обрезка с начала и конца (фича 005, US2) -----------------------------

function fmtClock(t) {
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  return `${m}:${s.toFixed(1).padStart(4, "0")}`;
}

async function trimPanel(job, index, box) {
  box.innerHTML = `<div class="muted">Загружаю отрезок…</div>`;
  let e;
  try { e = await api(`/api/jobs/${job.id}/clips/${index}/edit`); } catch (err) { box.innerHTML = `<div class="alert bad"><span class="msg">${h(err.message)}</span></div>`; return; }
  if (e.locked) {
    box.innerHTML = `<div class="alert warn"><span class="msg">${h(e.locked_reason || "Длину этого Reel менять нельзя")}</span></div>
      <div class="muted small">Сейчас: ${fmtClock(e.start_s)}–${fmtClock(e.end_s)}, ${e.duration_s.toFixed(1)} с.</div>`;
    return;
  }
  const lo = Math.max(0, Math.min(e.start_s, e.auto.start_s) - 30);
  const hi = Math.min(e.source_s, Math.max(e.end_s, e.auto.end_s) + 30);
  const pct = (t) => (((t - lo) / (hi - lo)) * 100).toFixed(2);
  const ticks = [...e.phrases.starts, ...e.phrases.ends].filter((t) => t >= lo && t <= hi)
    .map((t) => `<i style="left:${pct(t)}%"></i>`).join("");
  let cur = { start_s: e.start_s, end_s: e.end_s };
  box.innerHTML = `
    <div class="muted small">Ролик ${fmtClock(0)}–${fmtClock(e.source_s)}. Сдвигай начало и конец в любую сторону: укоротить или захватить соседние секунды.</div>
    <div class="trim-bar" title="Серые засечки: границы фраз">
      <div class="trim-ticks">${ticks}</div>
      <div class="trim-auto" style="left:${pct(e.auto.start_s)}%;width:${(pct(e.auto.end_s) - pct(e.auto.start_s)).toFixed(2)}%"></div>
      <div class="trim-sel" id="tr-sel"></div>
    </div>
    <div class="row small muted" style="justify-content:space-between"><span>${fmtClock(lo)}</span><span>отрезок системы пунктиром</span><span>${fmtClock(hi)}</span></div>
    <div class="trim-edges">
      ${["start", "end"].map((k) => `
      <div class="trim-edge">
        <div class="small"><b>${k === "start" ? "Начало" : "Конец"}</b> <span id="tr-${k}-val"></span></div>
        <input type="range" id="tr-${k}" min="${lo.toFixed(2)}" max="${hi.toFixed(2)}" step="0.1">
        <div class="row" style="gap:6px">
          <button type="button" class="btn small" data-nudge="${k}" data-d="-1">−1 с</button>
          <input type="number" id="tr-${k}-num" step="0.1" min="0" max="${e.source_s.toFixed(1)}" style="width:90px">
          <button type="button" class="btn small" data-nudge="${k}" data-d="1">+1 с</button>
        </div>
        <img class="trim-frame" id="tr-${k}-img" alt="">
      </div>`).join("")}
    </div>
    <label class="pub-pick"><input type="checkbox" id="tr-snap" ${e.snap ? "checked" : ""}><span>Прилипать к фразам (граница не режет слово)</span></label>
    <div class="row small" style="margin-top:6px"><span>Длина: <b id="tr-len"></b></span></div>
    ${e.preview ? `
    <div class="trim-preview">
      <div class="trim-player" id="tr-player"><video id="tr-video" preload="metadata" playsinline src="${h(e.preview.url)}"></video><div class="trim-out" id="tr-out" hidden>не войдёт в Reel</div></div>
      <div class="trim-preview-ctl">
        <div class="small"><b>Предпросмотр</b></div>
        <div class="muted small">Исходник в окне 9:16 без субтитров, хука и баннеров. Ничего не пересобирается.</div>
        <div class="row" style="gap:6px;flex-wrap:wrap">
          <button type="button" class="btn small" data-play="all">Просмотр</button>
          <button type="button" class="btn small" data-play="start">Начало</button>
          <button type="button" class="btn small" data-play="end">Конец</button>
          <button type="button" class="btn small" data-play="stop">Стоп</button>
        </div>
        <div class="muted small" id="tr-pos"></div>
      </div>
    </div>` : ""}
    <div id="tr-warn"></div>
    <div class="row" style="margin-top:14px">
      <span class="muted small">Пересоберётся только этот Reel. Описание и «Публиковать» сохранятся.</span><span class="spacer"></span>
      ${e.edited ? `<button class="btn" type="button" data-act="tr-reset">Вернуть как было</button>` : ""}
      <button class="btn primary" type="button" data-act="tr-save">Сохранить длину</button></div>`;
  const q = (sel) => box.querySelector(sel);
  const show = (res) => {
    for (const k of ["start", "end"]) {
      q(`#tr-${k}`).value = res[`${k}_s`];
      q(`#tr-${k}-num`).value = res[`${k}_s`].toFixed(1);
      q(`#tr-${k}-val`).textContent = fmtClock(res[`${k}_s`]);
      if (res.frames) q(`#tr-${k}-img`).src = res.frames[k];
    }
    const sel = q("#tr-sel");
    sel.style.left = `${pct(res.start_s)}%`;
    sel.style.width = `${Math.max(0.5, pct(res.end_s) - pct(res.start_s))}%`;
    q("#tr-len").textContent = `${(res.end_s - res.start_s).toFixed(1)} с`;
    q("#tr-warn").innerHTML = (res.warnings || []).map((w) => `<div class="field-error">${h(w)}</div>`).join("");
  };
  show({ ...cur, warnings: e.warnings });
  const replace = e.preview ? trimPlayer(box, e.preview, () => cur) : () => {};
  let timer = null;
  let seq = 0;
  let valid = true;
  const ask = (want) => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const my = ++seq;
      try {
        const res = await api(`/api/jobs/${job.id}/clips/${index}/trim/preview`, { method: "POST", body: { ...want, snap: q("#tr-snap").checked } });
        if (my !== seq) return;
        cur = { start_s: res.start_s, end_s: res.end_s };
        valid = true;
        show(res);
        replace(); // затемнение «не войдёт в Reel» по новым границам и на паузе
      } catch (err) {
        if (my !== seq) return;
        valid = false;
        q("#tr-warn").innerHTML = `<div class="field-error">${h(err.message)}</div>`;
      }
    }, 250);
  };
  // Сдвигается только тронутый край: другой берётся из cur, а не со слайдера (сетка 0,1 с).
  for (const k of ["start", "end"]) {
    q(`#tr-${k}`).oninput = () => {
      q(`#tr-${k}-val`).textContent = fmtClock(Number(q(`#tr-${k}`).value));
      q(`#tr-${k}-num`).value = Number(q(`#tr-${k}`).value).toFixed(1);
    };
    q(`#tr-${k}`).onchange = () => ask({ ...cur, [`${k}_s`]: Number(q(`#tr-${k}`).value) });
    q(`#tr-${k}-num`).onchange = () => ask({ ...cur, [`${k}_s`]: Number(q(`#tr-${k}-num`).value) });
  }
  box.querySelectorAll("[data-nudge]").forEach((b) => {
    b.onclick = () => {
      const k = b.dataset.nudge;
      ask({ ...cur, [`${k}_s`]: cur[`${k}_s`] + Number(b.dataset.d) });
    };
  });
  q("#tr-snap").onchange = () => ask(cur);
  ask(cur); // кадры на границах
  q('[data-act="tr-save"]').onclick = async () => {
    if (!valid) return;
    try {
      await api(`/api/jobs/${job.id}/clips/${index}/edit`, { method: "PUT", body: { ...cur, snap: q("#tr-snap").checked } });
      editing = false;
      closeModal();
      toast("Длина сохранена, Reel пересобирается");
      await poll();
      refreshJob(job.id, true);
    } catch (err) { q("#tr-warn").innerHTML = `<div class="field-error">${h(err.message)}</div>`; }
  };
  const reset = q('[data-act="tr-reset"]');
  if (reset) reset.onclick = async () => {
    try {
      await api(`/api/jobs/${job.id}/clips/${index}/edit`, { method: "DELETE" });
      editing = false;
      closeModal();
      toast("Возвращаю отрезок системы, Reel пересобирается");
      await poll();
      refreshJob(job.id, true);
    } catch (err) { q("#tr-warn").innerHTML = `<div class="field-error">${h(err.message)}</div>`; }
  };
}

// Левый край окна 9:16 в момент t исходника: линейно между точками, за краями на месте.
function trackX(track, t, fallback) {
  if (!track.length) return fallback;
  if (t <= track[0][0]) return track[0][1];
  const last = track[track.length - 1];
  if (t >= last[0]) return last[1];
  let lo = 0, hi = track.length - 1;
  while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (track[mid][0] <= t) lo = mid; else hi = mid; }
  const [t0, x0] = track[lo], [t1, x1] = track[hi];
  return t1 > t0 ? x0 + ((t - t0) / (t1 - t0)) * (x1 - x0) : x0;
}

// Предпросмотр обрезки (#108): исходник в окне 9:16 по кадрированию сборки, без кодирования.
function trimPlayer(box, pv, getCur) {
  const v = box.querySelector("#tr-video");
  const frame = box.querySelector("#tr-player");
  const out = box.querySelector("#tr-out");
  const pos = box.querySelector("#tr-pos");
  const center = (pv.frame_w - pv.crop_w) / 2;
  let stopAt = null;
  let raf = 0;
  const place = () => {
    const t = v.currentTime;
    const cw = frame.clientWidth;
    if (pv.mode === "letterbox" || !pv.crop_w || !cw) {
      Object.assign(v.style, { left: "0", top: "0", width: "100%", height: "100%", objectFit: "contain", transform: "" });
    } else {
      const k = cw / pv.crop_w;
      const x = Math.max(0, Math.min(trackX(pv.track, t, center), pv.frame_w - pv.crop_w));
      Object.assign(v.style, {
        width: `${pv.frame_w * k}px`, height: `${pv.frame_h * k}px`,
        left: "0", top: `${(frame.clientHeight - pv.frame_h * k) / 2}px`,
        objectFit: "fill", transform: `translateX(${-x * k}px)`,
      });
    }
    const cur = getCur();
    out.hidden = t >= cur.start_s - 0.05 && t <= cur.end_s + 0.05;
    pos.textContent = fmtClock(t);
  };
  const tick = () => {
    place();
    if (stopAt !== null && v.currentTime >= stopAt) { v.pause(); stopAt = null; }
    if (!v.paused) raf = requestAnimationFrame(tick);
  };
  v.addEventListener("loadedmetadata", place);
  v.addEventListener("seeked", place);
  v.addEventListener("play", () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(tick); });
  const play = (from, to) => {
    stopAt = to;
    v.currentTime = Math.max(0, from);
    v.play().catch(() => {});
  };
  box.querySelectorAll("[data-play]").forEach((b) => {
    b.onclick = () => {
      const cur = getCur();
      const k = b.dataset.play;
      if (k === "stop") { v.pause(); stopAt = null; return; }
      if (k === "all") play(cur.start_s, cur.end_s);
      else play(cur[`${k}_s`] - 1.5, cur[`${k}_s`] + 1.5);
    };
  });
  place();
  return place;
}

// --- Баннеры на Reel (фича 005, US6) -------------------------------------------------

const BANNER_SIZES = { S: 44, M: 60, L: 80 };

function readFileBase64(file) {
  return new Promise((resolve) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(",")[1] || "");
    r.readAsDataURL(file);
  });
}

// Высота плашки в долях кадра: та же оценка, что в core/banners.py (кегль, перенос по словам).
function textBoxShare(p) {
  const size = BANNER_SIZES[(p.style && p.style.size) || "M"];
  const inner = Math.max(p.width * 1080 - 32, size);
  const chars = Math.max(4, Math.floor(inner / (size * 0.55)));
  const lines = [];
  for (const word of String(p.text || "").split(/\s+/).filter(Boolean)) {
    const last = lines[lines.length - 1];
    if (last && (last + " " + word).length <= chars) lines[lines.length - 1] = last + " " + word;
    else lines.push(word);
  }
  const longest = Math.max(1, ...lines.map((l) => l.length));
  const w = Math.min(p.width * 1080, longest * size * 0.55 + 32);
  const hgt = Math.max(1, lines.length) * size * 1.25 + 32;
  return { w: w / 1080, h: hgt / 1920 };
}

async function bannersPanel(job, index, box) {
  box.innerHTML = `<div class="muted">Загружаю баннеры…</div>`;
  let e;
  let lib;
  try {
    [e, lib] = await Promise.all([api(`/api/jobs/${job.id}/clips/${index}/edit`), api("/api/banners")]);
  } catch (err) { box.innerHTML = `<div class="alert bad"><span class="msg">${h(err.message)}</span></div>`; return; }
  const dur = e.duration_s;
  let placed = e.banners.map((p) => ({ ...p }));
  if (e.locked) {
    box.innerHTML = `<div class="alert warn"><span class="msg">${h(e.locked_reason || "Баннеры этого Reel менять нельзя")}</span></div>
      <div class="muted small">Баннеров на Reel: ${placed.length}.</div>`;
    return;
  }
  const ratios = {}; // картинка → высота/ширина
  let selected = placed.length ? 0 : -1;
  let atS = Math.min(1, dur / 2);
  const nameOf = (p) => {
    const b = lib.find((x) => x.id === p.banner_id);
    return b ? b.name : p.kind === "image" ? "Картинка" : `«${p.text}»`;
  };
  const imgUrl = (p, k) => {
    const b = lib.find((x) => x.id === p.banner_id && x.image === p.image);
    return b ? b.image_url : `/banner-placed/${job.id}/${index}/${k + 1}?t=${TOKEN}`;
  };
  box.innerHTML = `
    <div class="ban-grid">
      <div class="ban-lib">
        <div class="small"><b>Библиотека</b></div>
        <div id="bn-tiles" class="ban-tiles"></div>
        <label class="btn small ban-file">Добавить картинку<input type="file" id="bn-png" accept="image/png" hidden></label>
        <details id="bn-text-box"><summary class="btn small">Добавить текст</summary>
          <form id="bn-text" class="ban-text-form" autocomplete="off">
            <input type="text" name="name" placeholder="Имя в библиотеке" maxlength="60" required>
            <input type="text" name="text" placeholder="Текст плашки" maxlength="80" required>
            <div class="row small" style="gap:6px"><span>Текст</span><input type="color" name="color" value="#ffffff">
              <span>Фон</span><input type="color" name="bg" value="#000000"></div>
            <div class="row small" style="gap:6px"><span>Фон</span><input type="range" name="op" min="0" max="100" value="60" style="flex:1"></div>
            <div class="row small" style="gap:6px"><span>Размер</span><select name="size"><option>S</option><option selected>M</option><option>L</option></select>
              <span class="spacer"></span><button class="btn small primary" type="submit">В библиотеку</button></div>
          </form>
        </details>
        <div id="bn-lib-err"></div>
      </div>
      <div class="ban-center">
        <div class="ban-stage" id="bn-stage"><img id="bn-frame" alt=""><div id="bn-boxes"></div></div>
        <div class="row small" style="gap:8px;margin-top:6px"><span>Кадр</span>
          <input type="range" id="bn-at" min="0" max="${Math.max(0, dur - 0.1).toFixed(1)}" step="0.1" value="${atS}" style="flex:1"><b id="bn-at-val"></b></div>
        <div class="muted small">Тяни баннер мышью, размер меняй за правый нижний угол.</div>
      </div>
    </div>
    <div id="bn-list" class="ban-list"></div>
    <div id="bn-warn"></div>
    <div class="row" style="margin-top:14px">
      <span class="muted small">Пересоберётся только этот Reel.</span><span class="spacer"></span>
      <button class="btn primary" type="button" data-act="bn-save">Сохранить баннеры</button></div>`;
  const q = (sel) => box.querySelector(sel);
  const stage = q("#bn-stage");
  const warn = (list, bad = false) => {
    q("#bn-warn").innerHTML = list.map((w) => `<div class="${bad ? "field-error" : "ban-warn"}">${h(w)}</div>`).join("");
  };
  const tiles = () => {
    q("#bn-tiles").innerHTML = lib.length ? lib.map((b) => `
      <div class="ban-tile" data-id="${b.id}" title="Поставить на Reel">
        ${b.image_url ? `<img src="${h(b.image_url)}" alt="">` : `<span class="ban-chip" style="color:${h(b.style.text_color)};background:${h(b.style.backdrop_color)}">${h(b.text)}</span>`}
        <span class="small">${h(b.name)}</span>
        <button type="button" class="ban-del" data-del="${b.id}" title="Удалить из библиотеки">×</button>
      </div>`).join("") : `<div class="muted small">Пока пусто</div>`;
    box.querySelectorAll(".ban-tile").forEach((t) => {
      t.onclick = (ev) => {
        if (ev.target.closest("[data-del]")) return;
        if (placed.length >= 5) { warn(["На Reel не больше 5 баннеров"], true); return; }
        const b = lib.find((x) => x.id === Number(t.dataset.id));
        placed.push({ banner_id: b.id, kind: b.kind, image: b.image, text: b.text, style: b.style, x: 0.5, y: 0.85, width: b.kind === "image" ? 0.3 : 0.6, start_s: null, end_s: null });
        selected = placed.length - 1;
        loadRatio(placed[selected], b.image_url);
        render();
      };
    });
    box.querySelectorAll("[data-del]").forEach((d) => {
      d.onclick = async () => {
        try {
          await api(`/api/banners/${d.dataset.del}`, { method: "DELETE" });
          lib = lib.filter((x) => x.id !== Number(d.dataset.del));
          tiles();
          render();
          toast("Баннер удалён из библиотеки. Reels, где он стоит, не меняются");
        } catch (err) { q("#bn-lib-err").innerHTML = `<div class="field-error">${h(err.message)}</div>`; }
      };
    });
  };
  const addToLib = async (body) => {
    try {
      const b = await api("/api/banners", { method: "POST", body });
      lib = [...lib, b].sort((a, c) => a.name.localeCompare(c.name));
      q("#bn-lib-err").innerHTML = "";
      tiles();
      return b;
    } catch (err) { q("#bn-lib-err").innerHTML = `<div class="field-error">${h(err.message)}</div>`; return null; }
  };
  q("#bn-png").onchange = async (ev) => {
    const file = ev.target.files[0];
    if (!file) return;
    const name = file.name.replace(/\.png$/i, "").slice(0, 60) || "Картинка";
    await addToLib({ name, kind: "image", file: { name: file.name, data: await readFileBase64(file) } });
    ev.target.value = "";
  };
  q("#bn-text").onsubmit = async (ev) => {
    ev.preventDefault();
    const f = ev.target.elements;
    const b = await addToLib({ name: f.name.value.trim(), kind: "text", text: f.text.value.trim(), style: {
      text_color: f.color.value.toUpperCase(), backdrop_color: f.bg.value.toUpperCase(),
      backdrop_opacity: Number(f.op.value), size: f.size.value } });
    if (b) { ev.target.reset(); q("#bn-text-box").open = false; }
  };
  const boxShare = (p) => {
    if (p.kind === "text") return textBoxShare(p);
    const r = ratios[p.image] || 1;
    return { w: p.width, h: (p.width * 1080 * r) / 1920 };
  };
  const drawBoxes = () => {
    q("#bn-boxes").innerHTML = placed.map((p, k) => {
      const s = boxShare(p);
      const left = Math.min(Math.max(p.x - s.w / 2, 0), 1 - s.w);
      const top = Math.min(Math.max(p.y - s.h / 2, 0), 1 - s.h);
      const live = p.start_s === null || (atS >= p.start_s && atS <= p.end_s);
      return `<div class="ban-box ${k === selected ? "on" : ""} ${live ? "" : "off"}" data-k="${k}"
        style="left:${(left * 100).toFixed(2)}%;top:${(top * 100).toFixed(2)}%;width:${(s.w * 100).toFixed(2)}%;height:${(s.h * 100).toFixed(2)}%">
        <span class="ban-n">${k + 1}</span><i class="ban-resize" data-k="${k}"></i></div>`;
    }).join("");
    box.querySelectorAll(".ban-box").forEach((el) => {
      el.onpointerdown = (ev) => {
        const k = Number(el.dataset.k);
        const p = placed[k];
        selected = k;
        const rect = stage.getBoundingClientRect();
        const resize = ev.target.classList.contains("ban-resize");
        const start = { x: ev.clientX, y: ev.clientY, px: p.x, py: p.y, w: p.width };
        el.setPointerCapture(ev.pointerId);
        ev.preventDefault();
        el.onpointermove = (mv) => {
          const dx = (mv.clientX - start.x) / rect.width;
          const dy = (mv.clientY - start.y) / rect.height;
          if (resize) p.width = Math.min(1, Math.max(0.05, start.w + dx * 2));
          else { p.x = Math.min(1, Math.max(0, start.px + dx)); p.y = Math.min(1, Math.max(0, start.py + dy)); }
          drawBoxes();
        };
        el.onpointerup = () => {
          el.onpointermove = null;
          p.x = Math.round(p.x * 1000) / 1000; p.y = Math.round(p.y * 1000) / 1000; p.width = Math.round(p.width * 1000) / 1000;
          render();
        };
      };
    });
  };
  const list = () => {
    q("#bn-list").innerHTML = placed.length ? placed.map((p, k) => `
      <div class="ban-row ${k === selected ? "on" : ""}" data-k="${k}">
        <b>${k + 1}.</b><span>${h(nameOf(p))}</span>
        <label class="small"><input type="checkbox" data-whole="${k}" ${p.start_s === null ? "checked" : ""}> весь ролик</label>
        ${p.start_s === null ? "" : `<span class="small">с <input type="number" step="0.1" min="0" max="${dur.toFixed(1)}" data-from="${k}" value="${p.start_s}"> по
          <input type="number" step="0.1" min="0" max="${dur.toFixed(1)}" data-to="${k}" value="${p.end_s}"> с</span>`}
        <span class="spacer"></span><button type="button" class="btn small" data-rm="${k}">Убрать</button>
      </div>`).join("") : `<div class="muted small">На Reel баннеров нет. Выбери баннер в библиотеке слева.</div>`;
    box.querySelectorAll("[data-whole]").forEach((c) => {
      c.onchange = () => {
        const p = placed[Number(c.dataset.whole)];
        if (c.checked) { p.start_s = null; p.end_s = null; } else { p.start_s = 0; p.end_s = Math.round(Math.min(dur, 5) * 10) / 10; }
        render();
      };
    });
    box.querySelectorAll("[data-from],[data-to]").forEach((i) => {
      i.onchange = () => {
        const p = placed[Number(i.dataset.from ?? i.dataset.to)];
        p[i.dataset.from !== undefined ? "start_s" : "end_s"] = Number(i.value);
        render();
      };
    });
    box.querySelectorAll("[data-rm]").forEach((b) => {
      b.onclick = () => { placed.splice(Number(b.dataset.rm), 1); selected = Math.min(selected, placed.length - 1); render(); };
    });
  };
  let timer = null;
  let seq = 0;
  let valid = true;
  const preview = () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const my = ++seq;
      try {
        const res = await api(`/api/jobs/${job.id}/clips/${index}/banners/preview`, { method: "POST", body: { at_s: atS, banners: placed } });
        if (my !== seq) return;
        q("#bn-frame").src = res.frame;
        valid = true;
        warn(res.warnings);
      } catch (err) { if (my === seq) { valid = false; warn([err.message], true); } }
    }, 300);
  };
  const render = () => { drawBoxes(); list(); preview(); };
  // Пропорции картинок для рамок: грузим каждую один раз.
  function loadRatio(p, url) {
    if (p.kind !== "image" || ratios[p.image] || !url) return;
    const im = new Image();
    im.onload = () => { ratios[p.image] = im.naturalHeight / im.naturalWidth; drawBoxes(); };
    im.src = url;
  }
  placed.forEach((p, k) => loadRatio(p, imgUrl(p, k)));
  q("#bn-at").oninput = () => { atS = Number(q("#bn-at").value); q("#bn-at-val").textContent = `${atS.toFixed(1)} с`; drawBoxes(); };
  q("#bn-at").onchange = () => preview();
  q("#bn-at-val").textContent = `${atS.toFixed(1)} с`;
  tiles();
  render();
  q('[data-act="bn-save"]').onclick = async () => {
    if (!valid) return;
    try {
      const res = await api(`/api/jobs/${job.id}/clips/${index}/edit`, { method: "PUT", body: { banners: placed } });
      editing = false;
      closeModal();
      toast(res.warnings && res.warnings.length ? `Сохранено. ${res.warnings.join(". ")}` : "Баннеры сохранены, Reel пересобирается");
      await poll();
      refreshJob(job.id, true);
    } catch (err) { warn([err.message], true); }
  };
}

// --- Фильм и постер (фича 004, US8) --------------------------------------------------

function chooseFilm(job) {
  editing = true;
  openModal(`<h2 style="margin-top:0">Какой это фильм?</h2>
    <form class="row" id="film-q" autocomplete="off" style="gap:8px">
      <input type="text" name="q" placeholder="Название фильма" style="flex:1"><button class="btn">Найти</button></form>
    <div id="film-hits" style="margin-top:12px"><span class="muted">Ищу по названию ролика…</span></div>
    <details style="margin-top:14px"><summary>Ввести вручную</summary>
      <form id="film-manual" autocomplete="off" style="margin-top:10px">
        <label class="field"><span>Название</span><input type="text" name="title" value="${h(job.film ? job.film.title : "")}"><div class="field-error" data-for="title"></div></label>
        <div class="row" style="gap:10px">
          <label class="field" style="width:120px"><span>Год</span><input type="number" name="year" min="1888" max="2100" value="${h(job.film && job.film.year ? job.film.year : "")}"><div class="field-error" data-for="year"></div></label>
          <label class="field" style="flex:1"><span>Жанры через запятую</span><input type="text" name="genres" value="${h(job.film ? job.film.genres.join(", ") : "")}"></label>
        </div>
        <label class="field"><span>Описание фильма (для {plot})</span><textarea name="overview" rows="3">${h(job.film ? job.film.overview || "" : "")}</textarea></label>
        <div class="row"><span class="spacer"></span><button class="btn primary">Сохранить</button></div>
      </form></details>
    <div class="row" style="margin-top:12px"><span class="spacer"></span><button class="btn" data-act="close">Закрыть</button></div>`, "wide");
  const done = () => { editing = false; closeModal(); refreshJob(job.id, true); };
  modal.querySelector('[data-act="close"]').onclick = () => { editing = false; closeModal(); };
  const hits = modal.querySelector("#film-hits");
  const search = async (q) => {
    hits.innerHTML = `<span class="muted">Ищу…</span>`;
    try {
      const res = await api(`/api/jobs/${job.id}/film/search?q=${encodeURIComponent(q || "")}`);
      if (!q && res.query) modal.querySelector('#film-q [name="q"]').value = res.query;
      hits.innerHTML = res.results.length ? `<div class="film-hits">${res.results.map((r) => `
        <div class="film-hit">${r.thumb ? `<img src="${h(r.thumb)}" alt="">` : `<div class="noimg"></div>`}
          <div style="min-width:0;flex:1"><b>${h(r.title)}</b>${r.original_title && r.original_title !== r.title ? `<div class="muted small">${h(r.original_title)}</div>` : ""}<div class="muted small">${h(r.year || "")}</div></div>
          <button class="btn small primary" data-id="${r.tmdb_id}">Это он</button></div>`).join("")}</div>`
        : `<span class="muted">Ничего не нашлось. Уточни название или введи вручную.</span>`;
      hits.querySelectorAll("[data-id]").forEach((b) => {
        b.onclick = async () => {
          try { await api(`/api/jobs/${job.id}/film`, { method: "PUT", body: { tmdb_id: Number(b.dataset.id) } }); toast("Фильм выбран"); done(); } catch (e) { fail(e); }
        };
      });
    } catch (e) {
      hits.innerHTML = e.field === "tmdb"
        ? `<div class="alert warn"><span class="msg">${h(e.message)}</span><a class="btn small" href="#/settings">Настройки</a></div>`
        : `<span style="color:var(--bad)">${h(e.message)}</span>`;
      if (e.field === "tmdb") modal.querySelector("details").open = true;
    }
  };
  modal.querySelector("#film-q").onsubmit = (ev) => { ev.preventDefault(); search(ev.target.elements.q.value.trim()); };
  const manual = modal.querySelector("#film-manual");
  manual.onsubmit = async (ev) => {
    ev.preventDefault();
    manual.querySelectorAll(".field-error").forEach((el) => { el.textContent = ""; });
    const year = manual.elements.year.value.trim();
    try {
      await api(`/api/jobs/${job.id}/film`, { method: "PUT", body: {
        title: manual.elements.title.value.trim(), year: year ? Number(year) : null,
        genres: manual.elements.genres.value.split(",").map((g) => g.trim()).filter(Boolean),
        overview: manual.elements.overview.value.trim() } });
      toast("Фильм сохранён");
      done();
    } catch (e) {
      const el = manual.querySelector(`.field-error[data-for="${e.field}"]`);
      if (el) el.textContent = e.message; else fail(e);
    }
  };
  search("");
}

async function choosePoster(job) {
  editing = true;
  openModal(`<h2 style="margin-top:0">Постер для обложки</h2><div id="posters"><span class="muted">Загружаю постеры без надписей…</span></div>
    <div class="row" style="margin-top:14px"><label class="btn small">Свой файл<input type="file" id="own-file" accept="image/jpeg,image/png,image/webp" hidden></label>
      <span class="muted small">Постер встанет первым кадром (0,5 с) всех Reels задачи.</span><span class="spacer"></span><button class="btn" data-act="close">Закрыть</button></div>`, "wide");
  modal.querySelector('[data-act="close"]').onclick = () => { editing = false; closeModal(); };
  const box = modal.querySelector("#posters");
  const show = (data) => {
    box.innerHTML = data.posters.length ? `<div class="cover-grid">${data.posters.map((p) => `
      <button type="button" class="cover-opt ${data.selected === p.k ? "on" : ""}" data-k="${p.k}">
        <img src="${h(p.cover || p.url)}" alt=""><span>${p.source === "tmdb" ? "TMDB" : "Свой файл"}</span></button>`).join("")}</div>`
      : `<span class="muted">Постеров без надписей не нашлось. Добавь свой файл.</span>`;
    box.querySelectorAll("[data-k]").forEach((b) => {
      b.onclick = async () => {
        try {
          const res = await api(`/api/jobs/${job.id}/poster`, { method: "POST", body: { k: Number(b.dataset.k) } });
          editing = false;
          closeModal();
          toast(res.worker ? "Постер выбран, Reels пересобираются" : "Постер выбран");
          await poll();
          refreshJob(job.id, true);
        } catch (e) { fail(e); }
      };
    });
  };
  const load = async () => {
    try { show(await api(`/api/jobs/${job.id}/posters`)); } catch (e) {
      box.innerHTML = `<div class="alert warn"><span class="msg">${h(e.message)}</span>${e.field === "tmdb" ? `<a class="btn small" href="#/settings">Настройки</a>` : ""}</div>`;
    }
  };
  modal.querySelector("#own-file").onchange = async (ev) => {
    const file = ev.target.files[0];
    if (!file) return;
    const data = await new Promise((resolve) => {
      const r = new FileReader();
      r.onload = () => resolve(String(r.result).split(",")[1] || "");
      r.readAsDataURL(file);
    });
    try {
      await api(`/api/jobs/${job.id}/posters/file`, { method: "POST", body: { name: file.name, data } });
      await load();
    } catch (e) { fail(e); }
  };
  load();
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
    <div class="small muted" id="plan-tz" style="margin-top:6px">${tzLine(STATE?.tz)}</div>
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
  const since = p.since ? new Date(p.since).toLocaleTimeString(RC_LOCALE, { hour: "2-digit", minute: "2-digit" }) : "";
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

function tzLine(tz) {
  return tz ? `Часовой пояс: ${h(tz.name)} (${h(tz.offset)}), по часам этого компьютера` : "";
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
  box.innerHTML = `<table class="plan"><thead><tr><th></th><th>Когда</th><th>Reel</th><th>Аккаунт</th><th>Статус</th><th></th></tr></thead><tbody>
    ${rows.map((r) => `<tr data-id="${r.id}">
      <td><div class="cover" style="background-image:url('${h(r.cover || "")}')"></div></td>
      <td style="white-space:nowrap">${h(r.when_local || "—")}${r.fixed ? `<div class="small"><span class="tag-fixed" title="Не сдвигается вместе со слотами">точно</span></div>` : ""}</td>
      <td class="what"><div><b>${h(r.hook || "Клип " + r.clip)}</b></div><div class="small muted clamp">${h(r.caption_start)}</div>
        <div class="small muted">${h(r.job_title)} · клип ${h(r.clip)}</div>
        ${pubProgress(r)}${pubError(r)}</td>
      <td class="small">${["queued", "paused", "failed"].includes(r.status) && accList().length > 1 ? accSelect(`data-pacc="${r.id}"`, r.account?.id, busyPubs.has(r.job_id)) : r.account ? "@" + h(r.account.username) : "—"}</td>
      <td>${badge(r.status, r.status_label)}${tgMark(r)}${ytMark(r)}${ttMark(r)}${r.permalink ? `<div class="small"><a href="${h(r.permalink)}" target="_blank" rel="noreferrer">Открыть Reel</a></div>` : ""}</td>
      <td class="actions">${planActions(r, busyPubs.has(r.job_id))}</td></tr>`).join("")}
    </tbody></table>`;
  box.querySelectorAll("[data-pact]").forEach((el) => {
    el.onclick = () => pubAction(Number(el.closest("tr").dataset.id), el.dataset.pact, rows);
  });
  box.querySelectorAll("[data-pacc]").forEach((el) => {
    el.onchange = async () => {
      try {
        const r = await api(`/api/queue/${el.dataset.pacc}/account`, { method: "POST", body: { account_id: Number(el.value) } });
        toast(`Уйдёт в @${r.account?.username || ""}, ${r.when_local}`);
      } catch (e) { fail(e); }
      loadPlan();
    };
  });
}

function localInput(iso) {
  // slot_at в UTC -> значение для <input type=datetime-local> в поясе этого компьютера.
  if (!iso) return "";
  const d = new Date(iso);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

function tgMark(r) {
  const t = r.telegram;
  if (!t) return "";
  const bad = t.status === "failed";
  return `<div class="small ${bad ? "" : "muted"}" ${t.error ? `title="${h(t.error)}"` : ""}>Telegram: ${bad ? `<b>${h(t.label)}</b>` : h(t.label)}${bad && t.error ? `<div class="muted">${h(t.error)}</div>` : ""}</div>`;
}

function ytMark(r) {
  const y = r.youtube;
  if (!y) return "";
  const bad = y.status === "failed";
  const link = y.url ? ` <a href="${h(y.url)}" target="_blank" rel="noreferrer">открыть</a>` : "";
  return `<div class="small ${bad ? "" : "muted"}" ${y.error ? `title="${h(y.error)}"` : ""}>YouTube: ${bad ? `<b>${h(y.label)}</b>` : h(y.label)}${link}${(bad || y.status === "skipped") && y.error ? `<div class="muted">${h(y.error)}</div>` : ""}</div>`;
}

function ttMark(r) {
  const t = r.tiktok;
  if (!t) return "";
  const bad = t.status === "failed";
  const where = t.status === "sent" && t.mode === "draft" ? " (в черновиках: опубликуй в приложении)" : "";
  return `<div class="small ${bad ? "" : "muted"}" ${t.error ? `title="${h(t.error)}"` : ""}>TikTok: ${bad ? `<b>${h(t.label)}</b>` : h(t.label)}${where}${(bad || t.status === "skipped") && t.error ? `<div class="muted">${h(t.error)}</div>` : ""}</div>`;
}

function planActions(r, busy) {
  const b = (act, label, cls = "") => `<button class="btn small ${cls}" data-pact="${act}" ${busy ? "disabled" : ""}>${label}</button>`;
  if (r.status === "published") {
    return [
      accList().length > 1 ? b("also", "Ещё и в другой аккаунт…") : "",
      r.telegram?.status === "failed" ? b("tg", "Отправить в Telegram ещё раз", "primary") : "",
      r.youtube?.status === "failed" ? b("yt", "Отправить на YouTube ещё раз", "primary") : "",
      r.tiktok?.status === "failed" ? b("tt", "Отправить в TikTok ещё раз", "primary") : "",
    ].filter(Boolean).join(" ");
  }
  if (r.status === "removed") return b("restore", "Вернуть");
  const inflight = ["uploading", "processing", "publishing"].includes(r.status);
  const cancel = `<button class="btn small danger" data-pact="cancel">Отменить</button>`;
  if (r.status === "publishing") return `<span class="muted small">публикуется…</span>`;
  if (inflight && (busy || !r.retry_local)) return cancel;
  if (inflight) return `${b("now", "Опубликовать повторно", "primary")} ${cancel}`;
  if (r.status === "failed") {
    // После любой ошибки повтор доступен всегда; занятость проверит сервер.
    const free = (act, label, cls = "") => `<button class="btn small ${cls}" data-pact="${act}">${label}</button>`;
    return [free("move", "Точное время…"), free("now", "Опубликовать повторно", "primary"), free("remove", "Снять", "link")].join(" ");
  }
  const out = [b("move", "Точное время…")];
  if (accList().length > 1) out.push(b("also", "Ещё и в другой аккаунт…"));
  if (r.fixed) out.push(b("slot", "Вернуть в слоты"));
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
  if (act === "slot") return go("at", { slot: true }, "Вернулось в слоты расписания");
  if (act === "retry") return go("retry", {}, "Повторю при следующем проходе");
  if (act === "tg") return go("telegram", {}, "Отправляю в Telegram…");
  if (act === "yt") return go("youtube", {}, "Отправляю на YouTube…");
  if (act === "tt") return go("tiktok", {}, "Отправляю в TikTok…");
  if (act === "cancel") return confirmBox(`Отменить загрузку «${r.hook || "клип " + r.clip}»? Reel вернётся в план на ближайший свободный слот.`, "Отменить загрузку", () => go("cancel", {}, "Загрузка отменена, Reel снова в плане"));
  if (act === "now") return confirmBox(`Опубликовать «${r.hook || "клип " + r.clip}» в Instagram прямо сейчас?`, "Опубликовать", () => go("now", {}, "Публикую…"), false);
  if (act === "also") {
    const others = accList().filter((a) => !r.account || a.id !== r.account.id);
    if (!others.length) return toast("Других аккаунтов нет");
    openModal(`<h2 style="margin-top:0">Выложить клип ещё и в другой аккаунт</h2>
      <form id="al"><label class="field"><span>Аккаунт</span><select name="account">${others.map((a) => `<option value="${a.id}">@${h(a.username)}</option>`).join("")}</select></label>
      <div class="small muted" style="margin-bottom:12px">Приложение соберёт Reel заново по шаблону этого аккаунта (свои субтитры, заголовок, описание) и поставит его в очередь аккаунта. Видео не меняется, исходник не качается заново. Сборка идёт в фоне.</div>
      <div class="row"><span class="spacer"></span><button type="button" class="btn" data-act="cancel">Отмена</button><button class="btn primary">Собрать и поставить</button></div></form>`);
    const form = modal.querySelector("#al");
    form.querySelector('[data-act="cancel"]').onclick = closeModal;
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        await api(`/api/queue/${id}/also`, { method: "POST", body: { account_id: Number(form.elements.account.value) } });
        closeModal();
        toast("Собираю Reel для другого аккаунта, он появится в очереди");
        await poll();
        loadPlan();
      } catch (e) { form.querySelector(".field").insertAdjacentHTML("beforeend", `<div class="field-error">${h(e.message)}</div>`); }
    };
    return;
  }
  if (act === "move") {
    editing = true;
    openModal(`<h2 style="margin-top:0">Точное время публикации</h2>
      <form id="mv"><label class="field"><span>Дата и время по часам этого компьютера${STATE?.tz ? ` (${h(STATE.tz.name)})` : ""}</span>
      <input type="datetime-local" name="when" value="${h(localInput(r.slot_at))}"><div class="field-error"></div></label>
      <div class="small muted" style="margin-bottom:12px">Публикация выйдет ровно в это время и не сдвинется, если поменяются слоты расписания.</div>
      <div class="row"><span class="spacer"></span><button type="button" class="btn" data-act="cancel">Отмена</button><button class="btn primary">Сохранить</button></div></form>`);
    const form = modal.querySelector("#mv");
    form.querySelector('[data-act="cancel"]').onclick = () => { editing = false; closeModal(); };
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        const res = await api(`/api/queue/${id}/at`, { method: "POST", body: { at: form.elements.when.value } });
        editing = false;
        closeModal();
        toast(`Выйдет точно ${res.when_local}`);
        loadPlan();
      } catch (e) {
        form.elements.when.classList.add("invalid");
        form.querySelector(".field-error").textContent = e.message;
      }
    };
  }
}

// --- YouTube Shorts (#143) ---------------------------------------------------------------

const YT_PRIVACY = { public: "Открытое", unlisted: "По ссылке", private: "Личное" };

function ytHint(msg) {
  const m = String(msg || "").toLowerCase();
  if (m.includes("отозван") || m.includes("войди заново")) return "Нажми «Войти» у аккаунта и подтверди доступ в браузере. Если не помогает: myaccount.google.com, Безопасность, Сторонние приложения, удали доступ и войди снова.";
  if (m.includes("ключи приложения")) return "Проверь client_id и client_secret: они в Google Cloud, раздел «Учётные данные», тип «Приложение для компьютера».";
  if (m.includes("нет канала")) return "У этого аккаунта Google ещё нет канала: открой youtube.com, нажми на аватар и создай канал.";
  if (m.includes("лимит")) return "Google даёт 100 загрузок в сутки на проект. Попробуй завтра.";
  return "";
}

async function viewYoutube() {
  render(`<h1>YouTube</h1><div class="card muted">Проверяю…</div>`);
  let st;
  try { st = await api("/api/yt"); } catch (e) { return fail(e); }
  const linked = st.accounts.filter((a) => a.channel_id);
  const waiting = st.accounts.some((a) => a.login && a.login.status === "waiting");
  const summary = linked.length
    ? `Работает: Reels ${linked.map((a) => "@" + h(a.username)).join(", ")} после выхода в Instagram уходят на YouTube как Shorts. Загрузок за сутки: ${st.quota.used} из ${st.quota.total}.`
    : "Пока не настроено: пройди шаги ниже сверху вниз.";
  const s1 = st.keys ? "done" : "todo";
  const s2 = st.keys ? "done" : "todo";
  const s3 = !st.keys ? "wait" : linked.length ? "done" : "todo";
  const rows = st.accounts.map((a) => {
    const err = a.problem || (a.login && a.login.status === "error" ? a.login.message : "");
    const state = a.login && a.login.status === "waiting" ? `<span class="muted">${h(a.login.message)}</span>` : a.channel_id ? `<span class="acc-dot ok"></span>${h(a.title || a.channel_id)}` : `<span class="muted">не привязан</span>`;
    const priv = a.channel_id ? `<select data-yt="privacy" data-aid="${a.id}">${Object.entries(YT_PRIVACY).map(([k, v]) => `<option value="${k}" ${a.privacy === k ? "selected" : ""}>${v}</option>`).join("")}</select>` : "";
    const btns = a.channel_id ? `<button class="btn small" data-yt="login" data-aid="${a.id}" ${waiting ? "disabled" : ""}>Войти заново</button> <button class="btn small link danger" data-yt="unlink" data-aid="${a.id}">Отвязать</button>` : `<button class="btn small primary" data-yt="login" data-aid="${a.id}" ${waiting ? "disabled" : ""}>Войти</button>`;
    const hint = ytHint(err);
    return `<tr><td>@${h(a.username)}</td><td>${state}${err ? `<div class="small field-error">${h(err)}${hint ? `<div class="muted">${h(hint)}</div>` : ""}</div>` : ""}</td><td>${priv}</td><td>${btns}</td></tr>`;
  }).join("");
  render(`<h1>YouTube</h1>
    <div class="card">
      <p style="margin-top:0"><b>Что делает этот раздел.</b> Когда Reel выходит в Instagram, приложение само выкладывает тот же ролик на YouTube-канал аккаунта как Short (заголовок: хук и #Shorts, описание: описание Reel). Reel длиннее 3 минут на YouTube не идёт.</p>
      <p class="small muted" style="margin-bottom:0">Нужен твой проект в Google Cloud (бесплатно), он даёт приложению право загружать на твой канал. Пароль приложение не видит, вход идёт в браузере.</p>
      <p class="small" style="margin-bottom:0"><b>${summary}</b></p>
    </div>
    ${tgStep(1, s1, "Создай проект Google Cloud", `<ol class="small tg-list"><li>Открой console.cloud.google.com, создай проект, включи «YouTube Data API v3».</li><li>Экран согласия OAuth: тип «Внешний», добавь себя в тестовые пользователи и переведи приложение в статус «В работе» (иначе вход слетает через 7 дней; предупреждение «приложение не проверено» для личного приложения принимается).</li><li>Учётные данные, Создать, Идентификатор клиента OAuth, тип «Приложение для компьютера». Скопируй client_id и client_secret.</li></ol>`)}
    ${tgStep(2, s2, "Вставь ключи приложения", st.keys
      ? `<div class="row"><span class="small">Ключи сохранены в Связке ключей, на экране не показываются.</span><span class="spacer"></span><button class="btn small link danger" id="yt-del">Удалить ключи</button></div>`
      : `<form id="yt-form" autocomplete="off"><label class="field"><span>client_id</span><input name="client_id" placeholder="123-abc.apps.googleusercontent.com"><div class="field-error"></div></label><label class="field"><span>client_secret</span><input type="password" name="client_secret"><div class="field-error"></div></label><div class="row"><span class="spacer"></span><button class="btn primary">Сохранить</button></div></form>`)}
    ${tgStep(3, s3, "Войди на канал для каждого аккаунта", st.keys
      ? `<table class="tbl"><thead><tr><th>Аккаунт</th><th>Канал</th><th>Показ новых Shorts</th><th></th></tr></thead><tbody>${rows}</tbody></table><div class="small muted">Кнопка «Войти» открывает браузер: выбери аккаунт Google и канал, подтверди доступ. Выходившие раньше привязки Reels на YouTube не попадают.</div>`
      : `<div class="small muted">Станет доступно после шага 2.</div>`)}`);
  const form = document.getElementById("yt-form");
  if (form) form.onsubmit = async (ev) => {
    ev.preventDefault();
    const fd = new FormData(form);
    try { await api("/api/yt/keys", { method: "PUT", body: { client_id: fd.get("client_id"), client_secret: fd.get("client_secret") } }); toast("Ключи сохранены"); viewYoutube(); } catch (e) { fail(e); }
  };
  const del = document.getElementById("yt-del");
  if (del) del.onclick = () => confirmBox("Удалить ключи приложения Google? Новые Shorts перестанут уходить.", "Удалить", async () => {
    try { await api("/api/yt/keys", { method: "DELETE" }); viewYoutube(); } catch (e) { fail(e); }
  });
  document.querySelectorAll("[data-yt]").forEach((el) => {
    const aid = el.dataset.aid;
    if (el.dataset.yt === "login") el.onclick = async () => {
      try { await api(`/api/ig/${aid}/youtube`, { method: "POST", body: { privacy: "public" } }); toast("Открой окно браузера и подтверди вход"); viewYoutube(); } catch (e) { fail(e); }
    };
    if (el.dataset.yt === "unlink") el.onclick = () => confirmBox("Отвязать канал? Reels аккаунта перестанут уходить на YouTube.", "Отвязать", async () => {
      try { await api(`/api/ig/${aid}/youtube`, { method: "DELETE" }); viewYoutube(); } catch (e) { fail(e); }
    });
    if (el.dataset.yt === "privacy") el.onchange = async () => {
      try { await api(`/api/ig/${aid}/youtube/privacy`, { method: "PUT", body: { privacy: el.value } }); toast("Сохранено"); } catch (e) { fail(e); }
    };
  });
  if (waiting && current.name === "youtube") setTimeout(() => { if (current.name === "youtube") viewYoutube(); }, 2000);
}

// --- Telegram (#109, #129: пошаговый мастер) -------------------------------------------

function tgHint(msg) {
  const m = String(msg || "").toLowerCase();
  if (m.includes("токен")) return "Скопируй токен целиком из ответа @BotFather на /newbot (вид 123456789:AAH…). Если потерял, в @BotFather отправь /mybots, выбери бота, API Token.";
  if (m.includes("не найден")) return "Проверь @имя канала. У приватного канала @имени нет: нажми «Найти каналы» в шаге 3 или укажи id вида -100…";
  if (m.includes("не админ") || m.includes("нет доступа") || m.includes("нет права")) return "В Telegram: канал, Управление каналом, Администраторы, Добавить, выбери бота и включи «Публикация сообщений».";
  if (m.includes("не канал")) return "Нужен именно канал, не группа и не личный чат.";
  return "";
}

function tgErr(msg) {
  const hint = tgHint(msg);
  return `${h(msg)}${hint ? `<div class="muted">${h(hint)}</div>` : ""}`;
}

// --- TikTok (#166) ------------------------------------------------------------------------

const TT_MODE = { draft: "Черновик (публикую сам в приложении)", direct: "Прямая публикация (до аудита только приватно)" };
const TT_PRIVACY = { SELF_ONLY: "Только я", MUTUAL_FOLLOW_FRIENDS: "Друзья", FOLLOWER_OF_CREATOR: "Подписчики", PUBLIC_TO_EVERYONE: "Все" };

function ttHint(msg) {
  const m = String(msg || "").toLowerCase();
  if (m.includes("отозван") || m.includes("войди заново")) return "Нажми «Войти заново» у аккаунта и подтверди доступ в браузере.";
  if (m.includes("ключи приложения")) return "Проверь client_key и client_secret в кабинете developers.tiktok.com, раздел приложения.";
  if (m.includes("аудит")) return "Пока приложение не прошло аудит TikTok, прямые посты только приватные. Для публичных используй режим «Черновик».";
  if (m.includes("порт")) return "Закрой программу, которая занимает порт входа, или смени REELSCLIPPER_TT_PORT и адрес возврата в приложении TikTok.";
  if (m.includes("черновик")) return "Открой приложение TikTok на телефоне, опубликуй или удали старые черновики.";
  return "";
}

async function viewTiktok() {
  render(`<h1>TikTok</h1><div class="card muted">Проверяю…</div>`);
  let st;
  try { st = await api("/api/tt"); } catch (e) { return fail(e); }
  const linked = st.accounts.filter((a) => a.open_id);
  const waiting = st.accounts.some((a) => a.login && a.login.status === "waiting");
  const summary = linked.length
    ? `Работает: Reels ${linked.map((a) => "@" + h(a.username)).join(", ")} после выхода в Instagram уходят в TikTok.`
    : "Пока не настроено: пройди шаги ниже сверху вниз.";
  const s1 = st.keys ? "done" : "todo";
  const s2 = st.keys ? "done" : "todo";
  const s3 = !st.keys ? "wait" : linked.length ? "done" : "todo";
  const rows = st.accounts.map((a) => {
    const err = a.problem || (a.login && a.login.status === "error" ? a.login.message : "");
    const state = a.login && a.login.status === "waiting" ? `<span class="muted">${h(a.login.message)}</span>` : a.open_id ? `<span class="acc-dot ok"></span>${h(a.name || a.open_id)} <span class="muted">(за сутки ${a.used} из ${a.total})</span>` : `<span class="muted">не привязан</span>`;
    const mode = a.open_id ? `<select data-tt="mode" data-aid="${a.id}">${Object.entries(TT_MODE).map(([k, v]) => `<option value="${k}" ${a.mode === k ? "selected" : ""}>${v}</option>`).join("")}</select> ${a.mode === "direct" ? `<select data-tt="privacy" data-aid="${a.id}">${Object.entries(TT_PRIVACY).map(([k, v]) => `<option value="${k}" ${a.privacy === k ? "selected" : ""}>${v}</option>`).join("")}</select>` : ""}` : `<select data-tt="newmode" data-aid="${a.id}"><option value="draft">Черновик</option><option value="direct">Прямая публикация</option></select>`;
    const btns = a.open_id ? `<button class="btn small" data-tt="login" data-aid="${a.id}" ${waiting ? "disabled" : ""}>Войти заново</button> <button class="btn small link danger" data-tt="unlink" data-aid="${a.id}">Отвязать</button>` : `<button class="btn small primary" data-tt="login" data-aid="${a.id}" ${waiting ? "disabled" : ""}>Войти</button>`;
    const hint = ttHint(err);
    return `<tr><td>@${h(a.username)}</td><td>${state}${err ? `<div class="small field-error">${h(err)}${hint ? `<div class="muted">${h(hint)}</div>` : ""}</div>` : ""}</td><td>${mode}</td><td>${btns}</td></tr>`;
  }).join("");
  render(`<h1>TikTok</h1>
    <div class="card">
      <p style="margin-top:0"><b>Что делает этот раздел.</b> Когда Reel выходит в Instagram, приложение отправляет тот же ролик в TikTok аккаунта. Режим «Черновик»: файл приходит в приложение TikTok, ты правишь подпись и жмёшь «Опубликовать» (подпись придёт тебе в Telegram). Режим «Прямая публикация»: приложение публикует само, но пока приложение TikTok не прошло аудит, посты приватные.</p>
      <p class="small muted" style="margin-bottom:0">Аудит для личного инструмента на свои аккаунты TikTok по своим правилам не даёт, поэтому для публичных постов выбирай «Черновик». Пароль приложение не видит.</p>
      <p class="small" style="margin-bottom:0"><b>${summary}</b></p>
    </div>
    ${tgStep(1, s1, "Создай приложение TikTok", `<ol class="small tg-list"><li>Открой developers.tiktok.com, войди, создай приложение (Manage apps, Connect an app).</li><li>Добавь продукты Login Kit и Content Posting API, права user.info.basic, video.upload, video.publish.</li><li>В Login Kit для рабочего стола внеси адрес возврата: <b>${h(st.redirect_uri)}</b></li><li>Скопируй client_key и client_secret.</li></ol>`)}
    ${tgStep(2, s2, "Вставь ключи приложения", st.keys
      ? `<div class="row"><span class="small">Ключи сохранены в Связке ключей, на экране не показываются.</span><span class="spacer"></span><button class="btn small link danger" id="tt-del">Удалить ключи</button></div>`
      : `<form id="tt-form" autocomplete="off"><label class="field"><span>client_key</span><input type="text" name="client_key" placeholder="awxxxxxxxxxxxxxxxx"><div class="field-error"></div></label><label class="field"><span>client_secret</span><input type="password" name="client_secret"><div class="field-error"></div></label><div class="row"><span class="spacer"></span><button class="btn primary">Сохранить</button></div></form>`)}
    ${tgStep(3, s3, "Войди в TikTok и выбери режим", st.accounts.length
      ? `<table class="tbl"><thead><tr><th>Аккаунт</th><th>TikTok</th><th>Режим</th><th></th></tr></thead><tbody>${rows}</tbody></table><div class="small muted">Кнопка «Войти» открывает браузер: войди в TikTok и подтверди доступ. Режим выбирается до входа (у каждого свои права); смена режима у привязанного аккаунта требует войти заново. Вышедшие раньше привязки Reels в TikTok не попадают.</div>`
      : `<div class="small muted">Сначала подключи аккаунт Instagram.</div>`)}`);
  const form = document.getElementById("tt-form");
  if (form) form.onsubmit = async (ev) => {
    ev.preventDefault();
    const fd = new FormData(form);
    try { await api("/api/tt/keys", { method: "PUT", body: { client_key: fd.get("client_key"), client_secret: fd.get("client_secret") } }); toast("Ключи сохранены"); viewTiktok(); } catch (e) { fail(e); }
  };
  const del = document.getElementById("tt-del");
  if (del) del.onclick = () => confirmBox("Удалить ключи приложения TikTok?", "Удалить", async () => {
    try { await api("/api/tt/keys", { method: "DELETE" }); viewTiktok(); } catch (e) { fail(e); }
  });
  document.querySelectorAll("[data-tt]").forEach((el) => {
    const aid = el.dataset.aid;
    const pick = (name) => document.querySelector(`[data-tt="${name}"][data-aid="${aid}"]`);
    if (el.dataset.tt === "login") el.onclick = async () => {
      const chosen = pick("newmode")?.value || pick("mode")?.value || "draft";
      try { await api(`/api/ig/${aid}/tiktok`, { method: "POST", body: { mode: chosen, privacy: pick("privacy")?.value || "SELF_ONLY" } }); toast("Открой окно браузера и подтверди вход"); viewTiktok(); } catch (e) { fail(e); }
    };
    if (el.dataset.tt === "unlink") el.onclick = () => confirmBox("Отвязать TikTok? Reels аккаунта перестанут уходить в TikTok.", "Отвязать", async () => {
      try { await api(`/api/ig/${aid}/tiktok`, { method: "DELETE" }); viewTiktok(); } catch (e) { fail(e); }
    });
    if (el.dataset.tt === "mode" || el.dataset.tt === "privacy") el.onchange = async () => {
      try { await api(`/api/ig/${aid}/tiktok/mode`, { method: "PUT", body: { mode: pick("mode")?.value, privacy: pick("privacy")?.value } }); toast("Сохранено. Если режим сменился, войди заново"); viewTiktok(); } catch (e) { fail(e); }
    };
  });
  if (waiting && current.name === "tiktok") setTimeout(() => { if (current.name === "tiktok") viewTiktok(); }, 2000);
}

function tgStep(n, state, title, body) {
  const mark = { done: "Готово", todo: "Сделай сейчас", wait: "Ждёт предыдущий шаг" }[state];
  return `<div class="card tg-step ${state}"><div class="row"><span class="tg-num">${n}</span><b>${h(title)}</b><span class="spacer"></span><span class="badge ${state === "done" ? "done" : state === "todo" ? "waiting" : ""}">${mark}</span></div><div class="tg-body">${body}</div></div>`;
}

async function viewTelegram() {
  render(`<h1>Telegram</h1><div class="card muted">Проверяю…</div>`);
  let st;
  try { st = await api("/api/tg"); } catch (e) { return fail(e); }
  const linked = st.accounts.filter((a) => a.chat_id);
  const s1 = st.configured ? "done" : "todo";
  const s2 = st.configured ? "done" : "todo";
  const s3 = !st.configured ? "wait" : linked.length ? "done" : "todo";
  const s4 = !st.configured ? "wait" : !st.accounts.length ? "wait" : linked.length ? "done" : "todo";
  const summary = linked.length
    ? `Работает: Reels ${linked.map((a) => "@" + h(a.username)).join(", ")} после выхода в Instagram уходят в Telegram-канал.`
    : "Пока не настроено: пройди четыре шага ниже сверху вниз.";
  render(`<h1>Telegram</h1>
    <div class="card">
      <p style="margin-top:0"><b>Что делает этот раздел.</b> Когда Reel выходит в Instagram, приложение само выкладывает его и в твой Telegram-канал: видео, подпись, ссылка на Reel.</p>
      <p class="small muted" style="margin-bottom:0">Зачем бот. Telegram не даёт программам писать в канал от твоего личного аккаунта, поэтому нужен бот: это просто технический «ключ» для публикации. Подписчики бота не увидят: пост выглядит как обычный пост канала. Бот ничего не читает в твоих чатах. В канал уходят только Reels, вышедшие после привязки.</p>
      <p class="small" style="margin-bottom:0"><b>${summary}</b></p>
    </div>
    ${tgStep(1, s1, "Создай бота у @BotFather", `<ol class="small tg-list"><li>В Telegram найди @BotFather (с синей галочкой) и нажми Start.</li><li>Отправь команду <code>/newbot</code>.</li><li>Придумай имя бота (любое) и username, который заканчивается на <code>bot</code>.</li><li>BotFather пришлёт токен вида <code>123456789:AAH…</code>. Скопируй его.</li></ol>`)}
    ${tgStep(2, s2, "Вставь токен бота", st.configured
      ? `<div class="row"><span class="small">Бот подключён, токен хранится в Связке ключей, на экране не показывается.</span><span class="spacer"></span><button class="btn small link danger" id="tg-del">Удалить токен</button></div>`
      : `<form id="tg-form" autocomplete="off"><label class="field"><span>Токен бота (от @BotFather)</span><input type="password" name="token" placeholder="123456789:AAH…"><div class="field-error"></div></label><div class="row"><span class="spacer"></span><button class="btn primary">Проверить и сохранить</button></div></form>`)}
    ${tgStep(3, s3, "Добавь бота администратором канала", `<ol class="small tg-list"><li>Открой свой канал в Telegram, Управление каналом, Администраторы, Добавить администратора.</li><li>Найди бота по username из шага 1 и выбери его.</li><li>Оставь включённой «Публикация сообщений», остальное можно выключить, и сохрани.</li></ol>
      ${st.configured ? `<div class="row"><button class="btn small" id="tg-find">Проверить: найти каналы бота</button><span class="small muted" id="tg-found">Покажет каналы, где бота назначили админом за последние 24 часа. Если пусто, на шаге 4 можно ввести @имя канала вручную.</span></div>` : `<div class="small muted">Станет доступно после шага 2.</div>`}`)}
    ${tgStep(4, s4, "Привяжи канал к аккаунту Instagram", st.configured
      ? `<div id="tg-acc"></div>` : `<div class="small muted">Станет доступно после шага 2.</div>`)}`);
  if (!st.configured) {
    const form = document.getElementById("tg-form");
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const err = form.querySelector(".field-error");
      err.textContent = "";
      try {
        const r = await api("/api/tg", { method: "PUT", body: { token: form.elements.token.value.trim() } });
        toast(`Бот @${r.bot} подключён. Теперь шаг 3: добавь его админом канала`);
        viewTelegram();
      } catch (e) { err.innerHTML = tgErr(e.message); }
    };
    return;
  }
  let found = [];
  document.getElementById("tg-del").onclick = () => confirmBox("Удалить токен бота? Reels перестанут уходить в Telegram.", "Удалить", async () => {
    try { await api("/api/tg", { method: "DELETE" }); toast("Токен удалён"); viewTelegram(); } catch (e) { fail(e); }
  });
  const accBox = document.getElementById("tg-acc");
  const drawAccounts = () => {
    if (!st.accounts.length) { accBox.innerHTML = `<div class="small muted">Сначала подключи аккаунт Instagram: <a href="#/ig">раздел Instagram</a>.</div>`; return; }
    accBox.innerHTML = `<p class="small muted" style="margin-top:0">Для каждого аккаунта Instagram укажи канал, куда отправлять его Reels. Выбери из найденных в шаге 3 или введи @имя публичного канала (у приватного нет @имени: используй id вида -100…). Один канал можно привязать к нескольким аккаунтам. «Тест» отправит в канал короткое сообщение.</p>
      <table class="plan"><thead><tr><th>Аккаунт Instagram</th><th>Telegram-канал</th><th></th></tr></thead><tbody>
      ${st.accounts.map((a) => `<tr data-aid="${a.id}"><td><b>@${h(a.username)}</b></td>
        <td class="small">${a.chat_id ? `<span class="acc-dot ok"></span>${h(a.title || a.chat_id)}` : `<span class="muted">не привязан</span>`}</td>
        <td class="actions">${a.chat_id
          ? `<button class="btn small" data-tg="test">Тест</button> <button class="btn small link danger" data-tg="unlink">Отвязать</button>`
          : `<input list="tg-ch" data-tg="chan" placeholder="@канал или id" size="22"> <button class="btn small primary" data-tg="link">Привязать</button>`}</td></tr>`).join("")}
      </tbody></table><datalist id="tg-ch">${found.map((c) => `<option value="${h(c.chat_id)}">${h(c.title)}</option>`).join("")}</datalist><div class="small field-error" id="tg-err"></div>`;
    const errBox = document.getElementById("tg-err");
    const fix = (e) => { errBox.innerHTML = tgErr(e.message); };
    accBox.querySelectorAll("[data-tg]").forEach((el) => {
      const aid = Number(el.closest("tr")?.dataset.aid);
      if (el.dataset.tg === "link") el.onclick = async () => {
        errBox.textContent = "";
        const v = el.closest("tr").querySelector("[data-tg=chan]").value.trim();
        if (!v) return fix({ message: "Укажи канал: выбери из списка или впиши @имя канала" });
        try { await api(`/api/ig/${aid}/telegram`, { method: "POST", body: { channel: v } }); toast("Канал привязан, Reels пойдут и в Telegram"); viewTelegram(); } catch (e) { fix(e); }
      };
      if (el.dataset.tg === "unlink") el.onclick = async () => {
        try { await api(`/api/ig/${aid}/telegram`, { method: "DELETE" }); toast("Канал отвязан"); viewTelegram(); } catch (e) { fail(e); }
      };
      if (el.dataset.tg === "test") el.onclick = async () => {
        errBox.textContent = "";
        try { await api(`/api/ig/${aid}/telegram/test`, { method: "POST", body: {} }); toast("Тестовое сообщение отправлено, загляни в канал"); } catch (e) { fix(e); }
      };
    });
  };
  document.getElementById("tg-find").onclick = async () => {
    const box = document.getElementById("tg-found");
    try {
      const r = await api("/api/tg/channels");
      found = r.channels;
      box.innerHTML = found.length
        ? `<b>Найдено: ${found.map((c) => h(c.title)).join(", ")}.</b> Выбери канал в шаге 4.`
        : `Бот @${h(r.bot)} пока не админ ни одного канала (или это было больше 24 часов назад). Добавь его админом и нажми снова, либо введи @имя канала в шаге 4.`;
      drawAccounts();
    } catch (e) { box.innerHTML = tgErr(e.message); }
  };
  drawAccounts();
  if (st.configured) drawOwner();
}

// Уведомления себе в личный чат (#133)
async function drawOwner() {
  const view = main.querySelector(".page");
  let box = document.getElementById("tg-owner");
  if (!box) { box = document.createElement("div"); box.id = "tg-owner"; view.appendChild(box); }
  let o;
  try { o = await api("/api/tg/owner"); } catch (e) { return fail(e); }
  const events = o.events.map((ev) => `<label class="row small" style="gap:8px"><input type="checkbox" data-ev="${h(ev.id)}" ${ev.enabled ? "checked" : ""}> ${h(ev.label)}</label>`).join("");
  box.innerHTML = `<h2>Уведомления тебе в Telegram</h2><div class="card">${o.linked
    ? `<div class="row"><span class="small"><span class="acc-dot ok"></span>Чат: <b>${h(o.chat_title || "")}</b></span><span class="spacer"></span><button class="btn small" id="own-test">Тест</button> <button class="btn small link danger" id="own-unbind">Отвязать</button></div><div style="margin-top:8px">${events}</div>`
    : `<ol class="small tg-list"><li>Открой своего бота в Telegram и нажми Start (или отправь /start).</li><li>Нажми «Найти мой чат» и выбери его в списке.</li></ol><div class="row"><button class="btn small" id="own-find">Найти мой чат</button><span class="small muted" id="own-found"></span></div>`}<div class="small field-error" id="own-err"></div></div>`;
  const err = document.getElementById("own-err");
  const fix = (e) => { err.innerHTML = tgErr(e.message); };
  const find = document.getElementById("own-find");
  if (find) find.onclick = async () => {
    err.textContent = "";
    try {
      const r = await api("/api/tg/owner/chats", { method: "POST", body: {} });
      const out = document.getElementById("own-found");
      out.innerHTML = r.chats.length
        ? r.chats.map((c) => `<button class="btn small primary" data-chat="${h(c.chat_id)}">Это я: ${h(c.title)}</button>`).join(" ")
        : "Чатов нет: отправь боту /start и нажми снова.";
      out.querySelectorAll("[data-chat]").forEach((b) => { b.onclick = async () => {
        try { await api("/api/tg/owner", { method: "PUT", body: { chat_id: b.dataset.chat } }); toast("Чат привязан, проверь Telegram"); drawOwner(); } catch (e) { fix(e); }
      }; });
    } catch (e) { fix(e); }
  };
  const test = document.getElementById("own-test");
  if (test) test.onclick = async () => { err.textContent = ""; try { await api("/api/tg/owner/test", { method: "POST", body: {} }); toast("Тест отправлен"); } catch (e) { fix(e); } };
  const unbind = document.getElementById("own-unbind");
  if (unbind) unbind.onclick = async () => { try { await api("/api/tg/owner", { method: "DELETE" }); drawOwner(); } catch (e) { fail(e); } };
  box.querySelectorAll("[data-ev]").forEach((c) => { c.onchange = async () => {
    try { await api("/api/tg/owner/events", { method: "PUT", body: { event: c.dataset.ev, enabled: c.checked } }); } catch (e) { fail(e); drawOwner(); }
  }; });
}

// --- Instagram (US2) -----------------------------------------------------------------

function tgCell(a) {
  const t = a.telegram;
  return t ? `<span class="acc-dot ok"></span>${h(t.title || t.chat_id)}` : `<span class="muted">не привязан</span> <a href="#/telegram">подключить</a>`;
}

// Здоровье аккаунтов (#134): сводка из базы, без запросов к API
function ago(iso) {
  if (!iso) return "—";
  const m = Math.max(0, Math.round((Date.now() - new Date(iso)) / 60000));
  return m < 60 ? `${m} мин назад` : m < 1440 ? `${Math.round(m / 60)} ч назад` : `${Math.round(m / 1440)} дн. назад`;
}

function healthRows(hl) {
  const dot = (lvl) => `<span class="acc-dot ${lvl === "ok" ? "ok" : lvl === "warn" ? "warn" : "bad"}"></span>`;
  const err = hl.last_error;
  return `<div class="acc-info small">
    <div><span class="muted">Токен:</span> ${dot(hl.token.level)}${h(hl.token.text)}${hl.token.checked_at ? ` <span class="muted">(проверен ${ago(hl.token.checked_at)})</span>` : ""}</div>
    <div><span class="muted">Публикации за 24 ч:</span> ${dot(hl.quota.level)}${hl.quota.used} из ${hl.quota.total}</div>
    ${hl.tiktok ? `<div><span class="muted">TikTok:</span> ${dot(hl.tiktok.level)}${h(hl.tiktok.name)} (${hl.tiktok.mode === "draft" ? "черновик" : "прямая"}), за сутки ${hl.tiktok.quota.used} из ${hl.tiktok.quota.total}${hl.tiktok.problem ? ` <span class="field-error">${h(hl.tiktok.problem)}</span>` : ""}</div>` : ""}
    <div><span class="muted">Последняя успешная:</span> ${hl.last_success_at ? ago(hl.last_success_at) : "ещё не было"}</div>
    <div><span class="muted">Последняя ошибка:</span> ${err ? `${h(err.text)} <span class="muted">(${ago(err.at)})</span>` : "нет"}</div>
    <div><span class="muted">В очереди:</span> ${hl.queued}</div></div>`;
}

function healthPanel(list) {
  const order = { bad: 0, warn: 1, ok: 2 };
  const sorted = [...list].sort((x, y) => order[x.health.level] - order[y.health.level]);
  const verdict = { ok: "всё в порядке", warn: "обрати внимание", bad: "нужно действие" };
  return `<h2>Здоровье аккаунтов</h2><div class="stats">${sorted.map((a) => `<a href="#/ig/${a.id}" class="card acc-link" style="display:block">
    <div class="row"><b>@${h(a.username)}</b><span class="spacer"></span><span class="small"><span class="acc-dot ${a.health.level === "ok" ? "ok" : a.health.level === "warn" ? "warn" : "bad"}"></span>${verdict[a.health.level]}</span></div>
    ${healthRows(a.health)}</a>`).join("")}</div>`;
}

async function viewIg() {
  render(`<h1>Instagram</h1><div id="ig" class="card muted">Проверяю аккаунты…</div>`);
  let data;
  try { data = await api("/api/ig"); } catch (e) { return fail(e); }
  const box = document.getElementById("ig");
  box.classList.remove("muted");
  const list = data.accounts || [];
  if (!list.length) {
    box.innerHTML = `${guide()}${loginForm(data, "Подключить")}`;
    bindLogin();
    return;
  }
  const q = data.quota;
  const soon = (a) => a.status === "active" && !a.expired && a.expires_at && (new Date(a.expires_at) - Date.now()) < 7 * 86400e3;
  const dot = (a) => a.status !== "active" || a.expired
    ? `<span class="acc-dot bad"></span>войдите заново`
    : soon(a) ? `<span class="acc-dot warn"></span>скоро истечёт` : `<span class="acc-dot ok"></span>активен`;
  box.innerHTML = `${healthPanel(list)}<h2>Аккаунты</h2><table class="plan accounts"><thead><tr><th>Аккаунт</th><th>Статус</th><th>Telegram-канал</th><th>Доступ до</th><th>В плане</th><th></th></tr></thead><tbody>
    ${list.map((a) => `<tr data-aid="${a.id}">
      <td><a href="#/ig/${a.id}" class="acc-link"><b>@${h(a.username)}</b></a> <span class="small muted">${h(a.type)}</span>${a.is_default ? ` <span class="tag-fixed">основной</span>` : ""}</td>
      <td class="small" style="white-space:nowrap">${dot(a)}</td>
      <td class="small">${tgCell(a)}</td>
      <td class="small">${h(a.access_until)}</td>
      <td class="small">${a.queued}</td>
      <td class="actions">
        ${a.is_default ? "" : `<button class="btn small" data-iact="default">Сделать основным</button>`}
        <button class="btn small" data-iact="relogin">Войти заново</button>
        <button class="btn small link danger" data-iact="delete">Удалить</button></td></tr>`).join("")}
    </tbody></table>
    <div class="small muted" style="margin-top:8px">Основной: ${q ? `публикации разрешены, сегодня ${q.used} из ${q.total}` : h(data.problem || "не проверить")}. Новые Reels идут в основной, если в карточке не выбран другой.</div>
    <div class="row" style="margin-top:14px"><span class="spacer"></span><button class="btn primary" id="add-acc">Добавить аккаунт</button></div>
    <div id="acc-login"></div>`;
  const showLogin = (title) => {
    const slot = document.getElementById("acc-login");
    slot.innerHTML = `<hr class="sep"><h2>${h(title)}</h2>${guide()}${loginForm(data, "Войти")}`;
    bindLogin();
    slot.querySelector("input[name=token]").focus();
  };
  document.getElementById("add-acc").onclick = () => showLogin("Добавить аккаунт");
  box.querySelectorAll("[data-iact]").forEach((el) => {
    const a = list.find((x) => x.id === Number(el.closest("tr").dataset.aid));
    el.onclick = () => {
      if (el.dataset.iact === "relogin") return showLogin(`Войти заново: @${a.username}`);
      if (el.dataset.iact === "default") {
        return api(`/api/ig/${a.id}/default`, { method: "POST" })
          .then(() => { toast(`Основной: @${a.username}`); poll(); viewIg(); }).catch(fail);
      }
      return deleteAccount(a, list);
    };
  });
}

// --- Окно аккаунта (#114) -------------------------------------------------------------

function fmtNum(n) {
  if (n == null) return "нет данных";
  return Number(n).toLocaleString(RC_LOCALE);
}

function fmtWhen(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString(RC_LOCALE, { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

async function viewAccount(id, refresh = false) {
  if (!refresh) render(`<div class="row"><a href="#/ig" class="btn link">← Instagram</a></div><div class="card muted">Загружаю статистику…</div>`);
  let d;
  try { d = await api(`/api/ig/${id}/detail${refresh ? "?refresh=1" : ""}`); } catch (e) {
    return render(`<div class="row"><a href="#/ig" class="btn link">← Instagram</a></div><div class="alert bad"><span class="msg">${h(e.message)}</span></div>`);
  }
  if (location.hash !== `#/ig/${id}`) return;  // успели уйти на другой экран или аккаунт
  const a = d.account, t = d.totals;
  const tile = (label, value, hint = "") => `<div class="stat"><div class="stat-v">${h(value)}</div><div class="stat-l">${h(label)}</div>${hint ? `<div class="stat-h">${h(hint)}</div>` : ""}</div>`;
  render(`<div class="row"><a href="#/ig" class="btn link">← Instagram</a></div>
    <div class="row"><h1 style="margin:0">@${h(a.username)}</h1><span class="small muted">${h(a.type)}</span>${a.is_default ? `<span class="tag-fixed">основной</span>` : ""}<span class="spacer"></span>
      <button class="btn" id="acc-refresh">Обновить</button></div>
    ${d.problem ? `<div class="alert bad"><span class="msg">${h(d.problem)}</span></div>` : ""}
    <div class="card"><div class="acc-info small">
      <div><span class="muted">Вход:</span> ${h(d.login || "ключа нет")}</div>
      <div><span class="muted">Доступ до:</span> ${h(a.access_until)}</div>
      <div><span class="muted">Telegram-канал:</span> ${tgCell(a)}</div>
      <div><span class="muted">Здоровье токена:</span> ${h(a.health.token.text)}${a.health.token.checked_at ? ` (проверен ${ago(a.health.token.checked_at)})` : ""}</div>
      <div><span class="muted">Последняя успешная:</span> ${a.health.last_success_at ? ago(a.health.last_success_at) : "ещё не было"}</div>
      <div><span class="muted">Последняя ошибка:</span> ${a.health.last_error ? `${h(a.health.last_error.text)} (${ago(a.health.last_error.at)})` : "нет"}</div>
      <div><span class="muted">Публикации за сутки:</span> ${d.quota ? `${d.quota.used} из ${d.quota.total}` : "не проверить"}</div>
      <div><span class="muted">В плане:</span> ${a.queued}</div></div>
      <label class="row small" style="margin-top:10px"><input type="checkbox" id="acc-stories" ${a.stories_enabled ? "checked" : ""}>
        <span>Автосторис: к каждому новому Reel выкладывать сторис с тем же роликом${a.stories_enabled ? "" : " (выключено)"}</span></label>
      <div class="small muted">Сторис выходит вместе с Reel. Длиннее 60 с обрезается до первой минуты. Ссылку на Reel API в сторис не ставит.</div></div>
    <h2>Активность аккаунта</h2>
    <div class="stats">
      ${tile("Reels опубликовано", fmtNum(t.reels))}
      ${tile("Лайки", fmtNum(t.likes))}
      ${tile("Комментарии", fmtNum(t.comments))}
      ${tile("Просмотры", fmtNum(t.views), t.views == null && t.reels ? "нужно право instagram_manage_insights" : "")}
      ${tile("Сторис", fmtNum(t.stories), "опубликованные приложением")}
    </div>
    <div class="small muted" style="margin:6px 0 12px">${d.stats_updated_at ? `Статистика от ${h(fmtWhen(d.stats_updated_at))}, обновляется раз в сутки.` : "Статистики ещё нет."}${d.stats_problem ? ` <span class="bad-text">${h(d.stats_problem)}</span>` : ""}</div>
    <h2>Reels, опубликованные приложением</h2>
    ${d.reels.length ? `<table class="plan"><thead><tr><th>Дата</th><th>Reel</th><th>Лайки</th><th>Комментарии</th><th>Просмотры</th><th></th></tr></thead><tbody>
      ${d.reels.map((r) => `<tr><td class="small" style="white-space:nowrap">${h(fmtWhen(r.published_at))}</td>
        <td><div><b>${h(r.hook || `Reel ${r.clip}`)}</b></div><div class="small muted">${h(r.caption)}</div></td>
        <td>${fmtNum(r.likes)}</td><td>${fmtNum(r.comments)}</td><td>${fmtNum(r.views)}</td>
        <td class="actions">${/^https:\/\//.test(r.permalink || "") ? `<a class="btn small" href="${h(r.permalink)}" target="_blank" rel="noreferrer">Открыть</a>` : ""}</td></tr>`).join("")}
      </tbody></table>` : `<div class="card muted">Приложение ещё не публиковало Reels в этот аккаунт.</div>`}`);
  const stories = document.getElementById("acc-stories");
  stories.onchange = async () => {
    stories.disabled = true;
    try { await api(`/api/ig/${id}/stories`, { method: "POST", body: { enabled: stories.checked } }); viewAccount(id); }
    catch (e) { stories.checked = !stories.checked; stories.disabled = false; toast(e.message, true); }
  };
  const btn = document.getElementById("acc-refresh");
  btn.onclick = () => { btn.disabled = true; btn.textContent = "Обновляю…"; viewAccount(id, true); };
}

// --- «Концепт»: статичные макеты экранов (#189). Фейковые данные, без запросов и логики ----

const CONCEPT_TABS = [["profiles", "Профили"], ["proxies", "Прокси"], ["outreach", "Рассылки"]];

const CONCEPT_TAB_NOTES = {
  profiles: "Макет списка браузерных профилей: у каждого свой браузер, размер экрана и часовой пояс.",
  proxies: "Макет списка прокси: страна, доступность, отклик и к скольким аккаунтам привязан.",
  outreach: "Макет списка кампаний подписок и сообщений: вид, прогресс и состояние.",
};

const CONCEPT_PROFILES = [
  ["Профиль 1", "Chrome 126, Windows", "1920x1080", "Europe/Berlin", "профиль готов"],
  ["Профиль 2", "Safari 17, macOS", "1512x982", "America/New_York", "профиль готов"],
  ["Профиль 3", "Chrome 125, Windows", "1366x768", "Europe/Madrid", "профиль-черновик"],
];

const CONCEPT_PROXIES = [
  ["Прокси 1", "Германия", "ok", "42 мс", "2 аккаунта"],
  ["Прокси 2", "США", "ok", "118 мс", "1 аккаунт"],
  ["Прокси 3", "Испания", "bad", "нет ответа", "не привязан"],
];

const CONCEPT_CAMPAIGNS = [
  ["Кампания 1", "серия подписок", 120, 480, "кампания на паузе"],
  ["Кампания 2", "серия сообщений в Директ", 35, 200, "кампания идёт"],
  ["Кампания 3", "серия подписок", 0, 300, "кампания-черновик"],
];

function conceptTable(head, rows) {
  return `<table class="plan"><thead><tr>${head.map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table>`;
}

function conceptBody(tab) {
  const off = `disabled aria-disabled="true"`;
  if (tab === "proxies") {
    return conceptTable(["Название", "Страна", "Состояние", "Отклик", "Привязка", ""], CONCEPT_PROXIES.map((r) =>
      `<tr><td><b>${h(r[0])}</b></td><td>${h(r[1])}</td><td><span class="acc-dot ${r[2]}"></span>${r[2] === "ok" ? "прокси работает" : "прокси недоступен"}</td><td>${h(r[3])}</td><td>${h(r[4])}</td><td class="actions"><button class="btn small" ${off}>Проверить</button></td></tr>`))
      + `<div class="row" style="margin-top:12px"><span class="spacer"></span><button class="btn primary" ${off}>Добавить прокси</button></div>`;
  }
  if (tab === "outreach") {
    return conceptTable(["Название", "Вид", "Выполнено", "Состояние", ""], CONCEPT_CAMPAIGNS.map((r) =>
      `<tr><td><b>${h(r[0])}</b></td><td>${h(r[1])}</td><td>${r[2]} из ${r[3]}</td><td>${h(r[4])}</td><td class="actions"><button class="btn small" ${off}>Запустить</button> <button class="btn small link" ${off}>Остановить</button></td></tr>`))
      + `<div class="row" style="margin-top:12px"><span class="spacer"></span><button class="btn primary" ${off}>Новая кампания</button></div>`;
  }
  return conceptTable(["Название", "Браузер и система", "Экран", "Часовой пояс", "Состояние", ""], CONCEPT_PROFILES.map((r) =>
    `<tr><td><b>${h(r[0])}</b></td><td>${h(r[1])}</td><td>${h(r[2])}</td><td>${h(r[3])}</td><td>${h(r[4])}</td><td class="actions"><button class="btn small" ${off}>Открыть</button></td></tr>`))
    + `<div class="row" style="margin-top:12px"><span class="spacer"></span><button class="btn primary" ${off}>Новый профиль</button></div>`;
}

function viewConcept(tab) {
  const cur = CONCEPT_TABS.some((t) => t[0] === tab) ? tab : "profiles";
  render(`<h1>Концепт</h1>
    <div class="alert warn concept-banner"><span class="msg"><b>Демонстрационный концепт, функция не реализована.</b> Экраны статичные, данные вымышленные, кнопки не работают.</span></div>
    <div class="card concept-intro">
      <p><b>Что это.</b> Витрина идей: так могли бы выглядеть экраны профилей, прокси и рассылок. Раздел нужен только чтобы посмотреть и обсудить внешний вид.</p>
      <p><b>Как пользоваться.</b> Переключай вкладки «Профили», «Прокси» и «Рассылки» ниже и смотри макеты. Ничего вводить и настраивать не нужно: данные зашиты в окно, ничего не сохраняется и никуда не отправляется.</p>
      <p><b>Почему кнопки не работают.</b> Эти функции не реализованы и не будут: подмена браузера, прокси под аккаунты и массовые подписки или рассылки обходят защиту Instagram и нарушают его правила. ReelsClipper работает только через официальные API. На твои аккаунты раздел никак не влияет.</p>
    </div>
    <div class="row" style="gap:6px;margin:12px 0">${CONCEPT_TABS.map((t) => `<a class="btn small ${t[0] === cur ? "primary" : ""}" href="#/concept/${t[0]}">${t[1]}</a>`).join("")}</div>
    <p class="muted concept-note">${CONCEPT_TAB_NOTES[cur]}</p>
    <div class="card concept-card">${conceptBody(cur)}</div>`);
}

// --- Дашборд аккаунтов и прогрев (#184, #185) ---------------------------------------------

function dashDot(lvl) { return `<span class="acc-dot ${lvl === "ok" ? "ok" : lvl === "warn" ? "warn" : "bad"}"></span>`; }

function dashWarmup(a) {
  const w = a.warmup;
  if (!w) {
    return `<div class="small muted">Прогрев не запущен.</div>
      <form class="row dash-warm" data-aid="${a.id}" style="gap:6px;margin-top:6px;flex-wrap:wrap">
        <label class="small">С <input type="number" name="start" min="1" max="25" value="1" style="width:52px"></label>
        <label class="small">до <input type="number" name="target" min="1" max="25" value="3" style="width:52px"></label>
        <span class="small muted">Reels в сутки за</span>
        <label class="small"><input type="number" name="days" min="1" max="90" value="14" style="width:56px"> дн.</label>
        <button class="btn small" type="submit">Запустить прогрев</button></form>`;
  }
  const days = w.next_days.map((d) => `<span class="tag-fixed" title="${h(d.date)}">${d.cap}</span>`).join(" ");
  return `<div class="small"><span class="muted">Прогрев:</span> ${w.day} из ${w.days} дн.${w.finished ? " (план пройден, норма на цели)" : ""}, сегодня ${w.used_today} из ${w.cap_today}</div>
    <div class="small"><span class="muted">Норма на неделю:</span> ${days}</div>
    <div style="margin-top:6px"><button class="btn small link danger" data-warm-stop="${a.id}">Остановить прогрев</button></div>`;
}

function dashCard(a) {
  const m = a.meta_limit, q = a.queue, an = a.analytics, hl = a.health;
  const verdict = { ok: "всё в порядке", warn: "обрати внимание", bad: "нужно действие" };
  const err = hl.last_error;
  return `<div class="card" data-aid="${a.id}">
    <div class="row"><a href="#/ig/${a.id}" class="acc-link"><b>@${h(a.username)}</b></a>${a.is_default ? ` <span class="tag-fixed">основной</span>` : ""}
      <span class="spacer"></span><span class="small">${dashDot(a.level)}${verdict[a.level]}</span></div>
    <div class="dash-grid">
      <div><h3>Здоровье</h3><div class="small">
        <div><span class="muted">Токен:</span> ${dashDot(hl.token.level)}${h(hl.token.text)}</div>
        ${hl.youtube ? `<div><span class="muted">YouTube:</span> ${dashDot(hl.youtube.level)}${h(hl.youtube.channel)}, за сутки ${hl.youtube.quota.used} из ${hl.youtube.quota.total}${hl.youtube.problem ? ` <span class="field-error">${h(hl.youtube.problem)}</span>` : ""}</div>` : ""}
        ${hl.tiktok ? `<div><span class="muted">TikTok:</span> ${dashDot(hl.tiktok.level)}${h(hl.tiktok.name)}, за сутки ${hl.tiktok.quota.used} из ${hl.tiktok.quota.total}${hl.tiktok.problem ? ` <span class="field-error">${h(hl.tiktok.problem)}</span>` : ""}</div>` : ""}
        <div><span class="muted">Последняя ошибка:</span> ${err ? `${h(err.text)} <span class="muted">(${ago(err.at)})</span>` : "нет"}</div></div></div>
      <div><h3>Лимит Meta</h3><div class="small">
        <div>${dashDot(m.level)}За 24 ч вышло ${m.used} из ${m.total}</div>
        <div><span class="muted">В плане на ближайшие 24 ч:</span> ${m.planned}</div>
        ${m.level !== "ok" ? `<div class="field-error">Вместе ${m.used + m.planned} из ${m.total}: лишнее Instagram не примет, оно перенесётся.</div>` : ""}</div></div>
      <div><h3>Очередь</h3><div class="small">
        <div><span class="muted">Ждёт:</span> ${q.queued}${q.paused ? `, на паузе ${q.paused}` : ""}</div>
        <div><span class="muted">Ближайший слот:</span> ${q.next_slot_at ? h(fmtWhen(q.next_slot_at)) : "нет"}</div>
        <div><span class="muted">Последняя успешная:</span> ${hl.last_success_at ? ago(hl.last_success_at) : "ещё не было"}</div></div></div>
      <div><h3>Аналитика за ${an.days} дн.</h3><div class="small">
        <div><span class="muted">Reels:</span> ${an.reels}</div>
        <div><span class="muted">Просмотры:</span> ${fmtNum(an.views)}${an.avg_views != null ? ` <span class="muted">(в среднем ${fmtNum(an.avg_views)})</span>` : ""}</div>
        <div><span class="muted">Лайки:</span> ${fmtNum(an.likes)}, <span class="muted">комментарии:</span> ${fmtNum(an.comments)}</div>
        ${an.updated_at ? `<div class="muted">Статистика обновлена ${ago(an.updated_at)}</div>` : ""}</div></div>
      <div class="dash-warm-box"><h3>Прогрев</h3>${dashWarmup(a)}</div>
    </div></div>`;
}

async function viewDashboard() {
  render(`<h1>Дашборд</h1><div class="card muted">Собираю данные…</div>`);
  let d;
  try { d = await api("/api/dashboard"); } catch (e) { return fail(e); }
  if (current.name !== "dashboard") return;
  if (!d.accounts.length) return render(`<h1>Дашборд</h1><div class="card muted">Сначала подключи аккаунт в разделе <a href="#/ig">Instagram</a>.</div>`);
  const t = d.totals;
  render(`<h1>Дашборд</h1>
    <div class="stats">
      <div class="card"><div class="muted small">Аккаунтов</div><b>${t.accounts}</b></div>
      <div class="card"><div class="muted small">Требуют внимания</div><b>${t.attention}</b></div>
      <div class="card"><div class="muted small">В очереди</div><b>${t.queued}</b></div>
      <div class="card"><div class="muted small">Просмотры за 30 дн.</div><b>${fmtNum(t.views)}</b></div></div>
    <div class="small muted" style="margin:8px 0">Данные берутся из базы, без запросов к Instagram. Статистику Reels обновляет окно аккаунта. Прогрев только растит число собственных Reels в сутки в пределах лимита Meta.</div>
    ${d.accounts.map(dashCard).join("")}`);
  document.querySelectorAll("form.dash-warm").forEach((f) => {
    f.onsubmit = async (ev) => {
      ev.preventDefault();
      const body = { start: Number(f.start.value), target: Number(f.target.value), days: Number(f.days.value) };
      try { await api(`/api/ig/${f.dataset.aid}/warmup`, { method: "PUT", body }); toast("Прогрев запущен"); viewDashboard(); } catch (e) { fail(e); }
    };
  });
  document.querySelectorAll("[data-warm-stop]").forEach((b) => {
    b.onclick = async () => {
      try { await api(`/api/ig/${b.dataset.warmStop}/warmup`, { method: "DELETE" }); toast("Прогрев остановлен"); viewDashboard(); } catch (e) { fail(e); }
    };
  });
}

// --- Аналитика (#115) -----------------------------------------------------------------

async function viewAnalytics(accountId, refresh = false) {
  if (!refresh) render(`<h1>Аналитика</h1><div class="card muted">Загружаю каналы…</div>`);
  let d;
  try {
    d = await api(`/api/analytics${accountId ? `?account=${accountId}${refresh ? "&refresh=1" : ""}` : refresh ? "?refresh=1" : ""}`);
  } catch (e) { return render(`<h1>Аналитика</h1><div class="alert bad"><span class="msg">${h(e.message)}</span></div>`); }
  if (current.name !== "analytics") return;
  if (!d.accounts.length) {
    return render(`<h1>Аналитика</h1><div class="card muted">Сначала подключи аккаунт в разделе <a href="#/ig">Instagram</a>.</div>`);
  }
  const statusText = { ok: "ок", unavailable: "недоступен", new: "ещё не загружен", error: "ошибка" };
  const slides = d.viral.map((v) => `<article class="slide">
      <a href="${/^https:\/\//.test(v.permalink) ? h(v.permalink) : "#"}" target="_blank" rel="noreferrer" class="slide-thumb" data-thumb="${/^https:\/\//.test(v.thumb) ? h(encodeURI(v.thumb)) : ""}"><span class="slide-x">${h(String(v.times).replace(".", ","))}× медианы</span></a>
      <div class="slide-body"><b>@${h(v.channel)}</b>
        <div class="small muted">${h(v.caption)}</div>
        <div class="slide-stats small"><span>${fmtNum(v.likes)} лайков</span><span>${fmtNum(v.comments)} комментариев</span><span>${v.views == null ? "просмотры: нет данных" : `${fmtNum(v.views)} просмотров`}</span></div></div></article>`).join("");
  render(`<div class="row"><h1 style="margin:0">Аналитика</h1><span class="spacer"></span>
      <select id="an-acc">${d.accounts.map((a) => `<option value="${a.id}" ${a.id === d.account_id ? "selected" : ""}>@${h(a.username)}</option>`).join("")}</select>
      <button class="btn" id="an-refresh">Обновить</button></div>
    ${d.problem ? `<div class="alert bad"><span class="msg">${h(d.problem)}</span></div>` : ""}
    <h2>Залетевшие ролики</h2>
    <div class="small muted" style="margin-bottom:8px">Топ-10 по каналам аккаунта: ${h(d.rule)}.${d.updated_at ? ` Данные от ${h(fmtWhen(d.updated_at))}, обновляются раз в сутки.` : ""}</div>
    ${slides ? `<div class="carousel-wrap"><button class="btn small car-btn" data-dir="-1" aria-label="Назад">←</button><div class="carousel" id="carousel">${slides}</div><button class="btn small car-btn" data-dir="1" aria-label="Вперёд">→</button></div>`
      : `<div class="card muted">${d.channels.length ? "Залетевших роликов пока нет." : "Добавь каналы ниже: тут появятся ролики, которые зашли лучше обычного."}</div>`}
    <h2>Хештеги</h2>
    <div id="an-tags"><div class="card muted">Считаю…</div></div>
    <h2>Каналы аккаунта</h2>
    ${d.channels.length ? `<table class="plan"><thead><tr><th>Канал</th><th>Статус</th><th>Видео</th><th>Медиана лайков</th><th></th></tr></thead><tbody>
      ${d.channels.map((c) => `<tr data-cid="${c.id}"><td><b>@${h(c.username)}</b></td>
        <td class="small">${h(statusText[c.status] || c.status)}${c.error ? `<div class="muted">${h(c.error)}</div>` : ""}</td>
        <td class="small">${c.videos}</td><td class="small">${c.videos ? fmtNum(Math.round(c.median)) : "—"}</td>
        <td class="actions"><button class="btn small link danger" data-del="${c.id}">Убрать</button></td></tr>`).join("")}</tbody></table>` : ""}
    <form id="an-add" class="row" style="margin-top:12px" autocomplete="off"><input type="text" name="username" placeholder="@канал" spellcheck="false" style="max-width:260px"><button class="btn primary">Добавить канал</button><span class="field-error" id="an-err"></span></form>
    <div class="small muted" style="margin-top:8px">Подписки Instagram через API не отдаёт, поэтому каналы вводятся вручную. Чужую статистику Instagram показывает только для Business и Creator-каналов, нужен ключ Facebook Login (EAA…).</div>`);
  document.getElementById("an-acc").onchange = (ev) => { location.hash = `#/analytics/${ev.target.value}`; };
  const btn = document.getElementById("an-refresh");
  btn.onclick = () => { btn.disabled = true; btn.textContent = "Обновляю…"; viewAnalytics(d.account_id, true); };
  document.querySelectorAll(".slide-thumb[data-thumb]").forEach((el) => {
    if (el.dataset.thumb) el.style.backgroundImage = `url("${el.dataset.thumb}")`;
  });
  const car = document.getElementById("carousel");
  document.querySelectorAll(".car-btn").forEach((b) => { b.onclick = () => car.scrollBy({ left: Number(b.dataset.dir) * 300, behavior: "smooth" }); });
  document.querySelectorAll("[data-del]").forEach((b) => {
    b.onclick = () => api(`/api/analytics/channels/${b.dataset.del}`, { method: "DELETE" }).then(() => viewAnalytics(d.account_id)).catch(fail);
  });
  loadHashtags(d.account_id);
  document.getElementById("an-add").onsubmit = async (ev) => {
    ev.preventDefault();
    const input = ev.target.elements.username;
    try {
      await api("/api/analytics/channels", { method: "POST", body: { account_id: d.account_id, username: input.value } });
      viewAnalytics(d.account_id);
    } catch (e) { document.getElementById("an-err").textContent = e.message; }
  };
}

// --- Чат-помощник (#174) ----------------------------------------------------------------

async function viewChat() {
  let st;
  try { st = await api("/api/chat"); } catch (e) { return fail(e); }
  if (current.name !== "chat") return;
  const bubbles = st.messages.map((m) => `<div class="chat-msg ${m.role === "user" ? "me" : "bot"}"><div class="small muted">${m.role === "user" ? "Ты" : "Помощник"}</div>${h(m.text).replace(/\n/g, "<br>")}</div>`).join("");
  const wait = st.pending ? `<div class="chat-msg me"><div class="small muted">Ты</div>${h(st.pending.question)}</div><div class="chat-msg bot muted">${st.pending.waiting ? "Жду, пока закончится нарезка или другая тяжёлая работа…" : "Думаю…"}</div>` : "";
  render(`<div class="row"><h1 style="margin:0">Помощник</h1><span class="spacer"></span><span class="small muted">локальная модель ${h(st.model || "выключена")}, текст не уходит с ПК</span><button class="btn small link danger" id="chat-clear">Очистить</button></div>
    <div class="card small muted" style="margin:8px 0">Помощник отвечает по приложению и подсказывает команды, сам ничего не запускает. Пока идёт рендер, вопрос ждёт: две тяжёлые задачи сразу ПК не получает.</div>
    <div class="chat-log" id="chat-log">${bubbles || (st.pending ? "" : `<div class="muted">Спроси, например: «почему не вышел Reel?» или «как включить автоответ?»</div>`)}${wait}</div>
    ${st.error ? `<div class="alert bad"><span class="msg">${h(st.error)}</span></div>` : ""}
    <form id="chat-form" class="row" style="margin-top:10px" autocomplete="off"><input type="text" name="q" placeholder="Вопрос" style="flex:1;min-width:300px" ${st.pending ? "disabled" : ""} maxlength="1000"><button class="btn primary" ${st.pending ? "disabled" : ""}>Спросить</button></form>`);
  const log = document.getElementById("chat-log");
  log.scrollTop = log.scrollHeight;
  document.getElementById("chat-clear").onclick = () => confirmBox("Очистить историю чата?", "Очистить", async () => { try { await api("/api/chat", { method: "DELETE" }); viewChat(); } catch (e) { fail(e); } });
  document.getElementById("chat-form").onsubmit = async (ev) => {
    ev.preventDefault();
    const q = ev.target.elements.q.value.trim();
    if (!q) return;
    try { await api("/api/chat", { method: "POST", body: { question: q } }); viewChat(); } catch (e) { fail(e); }
  };
  if (st.pending) setTimeout(() => { if (current.name === "chat") viewChat(); }, 2000);
}

// --- Директ: автоответ (#173) -----------------------------------------------------------

function dmHint(msg) {
  const m = String(msg || "").toLowerCase();
  if (m.includes("нет права")) return "В панели Meta добавь право instagram_business_manage_messages (Instagram Login) или instagram_manage_messages (Facebook Login). Без Advanced Access отвечать можно только людям с ролью в приложении.";
  if (m.includes("страница facebook")) return "Для ключа Facebook Login аккаунт Instagram должен быть привязан к Странице Facebook.";
  return "";
}

async function viewDm() {
  render(`<h1>Директ</h1><div class="card muted">Загружаю…</div>`);
  let st;
  try { st = await api("/api/dm"); } catch (e) { return fail(e); }
  if (current.name !== "dm") return;
  if (!st.accounts.length) return render(`<h1>Директ</h1><div class="card muted">Сначала подключи аккаунт в разделе <a href="#/ig">Instagram</a>.</div>`);
  const blocks = st.accounts.map((a) => {
    const rules = a.rules.map((r) => `<tr><td class="small">${r.keywords.length ? h(r.keywords.join(", ")) : "<i>по умолчанию</i>"}${r.human ? ' <span class="muted">(позвать человека)</span>' : ""}</td><td class="small">${h(r.reply)}</td><td class="actions"><button class="btn small link danger" data-dm="del" data-aid="${a.id}" data-rid="${r.id}">Убрать</button></td></tr>`).join("");
    const recent = a.recent.map((m) => `<div class="small"><span class="muted">${h(fmtWhen(m.replied_at))}</span> ${h(m.status === "sent" ? "отправлено" : "не отправилось")}: ${h((m.text || m.error || "").slice(0, 80))}</div>`).join("");
    const hint = a.problem ? dmHint(a.problem) : "";
    return `<div class="card" data-aid="${a.id}">
      <div class="row"><b>@${h(a.username)}</b><span class="spacer"></span>
        <label><input type="checkbox" data-dm="on" data-aid="${a.id}" ${a.enabled ? "checked" : ""}> Автоответ включён</label>
        <button class="btn small" data-dm="check" data-aid="${a.id}" ${a.enabled ? "" : "disabled"}>Проверить сейчас</button></div>
      ${a.problem ? `<div class="alert bad"><span class="msg">${h(a.problem)}${hint ? `<div class="muted">${h(hint)}</div>` : ""}</span></div>` : ""}
      ${rules ? `<table class="plan"><thead><tr><th>Слова</th><th>Ответ</th><th></th></tr></thead><tbody>${rules}</tbody></table>` : `<div class="muted small" style="margin:8px 0">Правил пока нет. Без правила приложение никому не отвечает.</div>`}
      <form data-dm="add" data-aid="${a.id}" class="row" style="margin-top:8px" autocomplete="off">
        <input type="text" name="keywords" placeholder="цена, прайс (пусто = ответ по умолчанию)" style="min-width:240px">
        <input type="text" name="reply" placeholder="Ответ, можно {Привет|Здравствуй}" style="min-width:300px">
        <label class="small"><input type="checkbox" name="human"> позвать человека</label>
        <button class="btn primary">Добавить правило</button><span class="field-error" data-err></span></form>
      ${recent ? `<div style="margin-top:10px"><div class="small muted">Последние ответы (за час отправлено ${a.sent_hour} из ${a.max_per_hour})</div>${recent}</div>` : ""}
    </div>`;
  }).join("");
  render(`<h1>Директ</h1>
    <div class="card">
      <p style="margin-top:0"><b>Что делает этот раздел.</b> Приложение отвечает в Директе на сообщения, которые люди написали твоему аккаунту сами. Вебхука нет: раз в 5 минут (и по кнопке) приложение сверяет новые сообщения и отвечает по правилам. Ответить можно только в течение 24 часов после сообщения человека; на одно сообщение один ответ; писать первым Instagram не позволяет. Отвечает только на сообщения, пришедшие после включения. Ключевые слова ищутся как целые слова: «цена» не найдёт «цены», впиши нужные формы.</p>
      <p class="small muted" style="margin-bottom:0"><b>Живой человек.</b> Слова «человек», «оператор», «менеджер» (и твои правила «позвать человека») дают ответ «Передал владельцу» и уведомление тебе в Telegram. <b>Ограничение Meta:</b> пока приложение Meta без Advanced Access (проверка Meta), отвечать можно только людям с ролью в приложении.</p>
    </div>
    ${blocks}
    <div class="card"><b>Пометка об автоответе</b> <span class="muted small">(требование Meta, добавляется в конец каждого ответа)</span>
      <div class="row" style="margin-top:6px"><input type="text" id="dm-disc" value="${h(st.disclosure)}" style="min-width:300px"><button class="btn" id="dm-disc-save">Сохранить</button><button class="btn link" id="dm-disc-default">По умолчанию</button></div><div class="muted small" style="margin-top:4px">Этот текст видит собеседник, пиши его на нужном языке. Пустое поле отключает пометку.</div></div>`);
  document.querySelectorAll("[data-dm]").forEach((el) => {
    const aid = el.dataset.aid;
    const kind = el.dataset.dm;
    if (kind === "on") el.onchange = async () => { try { await api(`/api/ig/${aid}/dm`, { method: "POST", body: { enabled: el.checked } }); viewDm(); } catch (e) { fail(e); el.checked = !el.checked; } };
    if (kind === "check") el.onclick = async () => {
      el.disabled = true; el.textContent = "Проверяю…";
      try { const r = await api(`/api/ig/${aid}/dm/check`, { method: "POST", body: {} }); toast(r.problem ? r.problem : `Переписок ${r.checked}, отвечено ${r.replied}`); viewDm(); } catch (e) { fail(e); viewDm(); }
    };
    if (kind === "del") el.onclick = async () => { try { await api(`/api/ig/${aid}/dm/rules/${el.dataset.rid}`, { method: "DELETE" }); viewDm(); } catch (e) { fail(e); } };
    if (kind === "add") el.onsubmit = async (ev) => {
      ev.preventDefault();
      const f = ev.target.elements;
      try { await api(`/api/ig/${aid}/dm/rules`, { method: "POST", body: { keywords: f.keywords.value, reply: f.reply.value, human: f.human.checked } }); viewDm(); } catch (e) { ev.target.querySelector("[data-err]").textContent = e.message; }
    };
  });
  document.getElementById("dm-disc-save").onclick = async () => { try { await api("/api/dm/disclosure", { method: "PUT", body: { text: document.getElementById("dm-disc").value } }); toast("Сохранено"); } catch (e) { fail(e); } };
  document.getElementById("dm-disc-default").onclick = async () => { try { await api("/api/dm/disclosure", { method: "PUT", body: { text: null } }); viewDm(); } catch (e) { fail(e); } };
}

// --- Хештеги в «Аналитике» (#171) --------------------------------------------------------

function tagLine(tags) { return tags.map((t) => "#" + t).join(" "); }

async function loadHashtags(accountId, found = "") {
  const box = document.getElementById("an-tags");
  if (!box) return;
  let t;
  try { t = await api(`/api/analytics/hashtags?account=${accountId}`); } catch (e) { box.innerHTML = `<div class="alert bad"><span class="msg">${h(e.message)}</span></div>`; return; }
  if (!document.getElementById("an-tags")) return;
  const rows = t.ranking.map((r) => `<tr><td><label><input type="checkbox" data-tag="${h(r.tag)}"> #${h(r.tag)}</label></td><td class="small">${r.viral}</td><td class="small">${r.posts}</td><td class="small">${fmtNum(r.likes)}</td></tr>`).join("");
  box.innerHTML = `
    <div class="small muted" style="margin-bottom:8px">Рейтинг из подписей роликов твоих каналов: сначала хештеги залетевших роликов. Отметь нужные и скопируй строкой в шаблон (подборку можно обернуть в спинтакс {#а|#б}).</div>
    ${rows ? `<table class="plan"><thead><tr><th>Хештег</th><th>У залетевших</th><th>Роликов</th><th>Лайков</th></tr></thead><tbody>${rows}</tbody></table>
      <div class="row" style="margin-top:8px"><button class="btn small" id="tag-copy">Скопировать отмеченные</button><span class="muted small" id="tag-copied"></span></div>` : `<div class="card muted">Хештегов пока нет: добавь каналы ниже и обнови данные.</div>`}
    <form id="tag-search" class="row" style="margin-top:12px" autocomplete="off"><input type="text" name="tag" placeholder="#хештег" spellcheck="false" style="max-width:260px"><select name="kind"><option value="top">Топ</option><option value="recent">Свежие</option></select><button class="btn primary">Найти в Instagram</button><span class="muted small">Лимит Instagram: ${t.quota.used} из ${t.quota.total} разных хештегов за 7 дней</span><span class="field-error" id="tag-err"></span></form>
    <div id="tag-found">${found}</div>`;
  const copy = document.getElementById("tag-copy");
  if (copy) copy.onclick = async () => {
    const tags = [...box.querySelectorAll("[data-tag]:checked")].map((x) => x.dataset.tag);
    if (!tags.length) return toast("Отметь хештеги");
    try { await navigator.clipboard.writeText(tagLine(tags)); document.getElementById("tag-copied").textContent = "Скопировано"; } catch { document.getElementById("tag-copied").textContent = tagLine(tags); }
  };
  document.getElementById("tag-search").onsubmit = async (ev) => {
    ev.preventDefault();
    const f = ev.target.elements;
    const err = document.getElementById("tag-err");
    err.textContent = "";
    const go = ev.target.querySelector("button"); go.disabled = true;
    try {
      const r = await api("/api/analytics/hashtags/search", { method: "POST", body: { account_id: accountId, tag: f.tag.value, kind: f.kind.value } });
      const near = r.near.map((x) => `#${h(x.tag)} <span class="muted">${x.posts}</span>`).join(", ");
      document.getElementById("tag-found").innerHTML = `<div class="card" style="margin-top:8px"><b>#${h(r.tag)}</b>: найдено ${r.media.length} (${r.kind === "recent" ? "свежие" : "топ"}).${near ? `<div class="small" style="margin-top:6px">Рядом: ${near}</div>` : ""}<div class="small muted" style="margin-top:6px">Лимит: ${r.quota.used} из ${r.quota.total} за 7 дней.</div></div>`;
      loadHashtags(accountId, document.getElementById("tag-found").innerHTML);
    } catch (e) { err.textContent = e.message; go.disabled = false; }
  };
}

function guide() {
  return `<ol class="steps-guide">
      <li>Аккаунт Instagram профессиональный: Business или Creator.</li>
      <li>В <a href="https://developers.facebook.com/apps" target="_blank" rel="noreferrer">панели Meta</a> приложение типа Business с продуктом Instagram API.</li>
      <li>Ключ через «Instagram login» (начинается с IGAA) живёт 60 дней и продлевается сам. Ключ через «Facebook Login for Business» (EAA…, например системного пользователя бизнес-портфеля) нужен с правами instagram_basic и instagram_content_publish.</li>
      <li>Скопируй ключ. Для ключа EAA… укажи ещё ID аккаунта Instagram, если окно попросит. Вход тем же аккаунтом обновит ключ, а другим добавит аккаунт.</li>
    </ol>`;
}

function deleteAccount(a, list) {
  const others = list.filter((x) => x.id !== a.id);
  const del = async (body) => {
    try {
      await api(`/api/ig/${a.id}`, { method: "DELETE", body });
      closeModal();
      toast(`@${a.username} удалён`);
      poll();
      viewIg();
    } catch (e) { fail(e); }
  };
  if (!a.queued || !others.length) {
    const tail = a.queued ? ` Его Reels (${a.queued}) встанут на паузу до нового входа.` : "";
    return confirmBox(`Удалить @${a.username} из приложения? Ключ удалится из Keychain.${tail}`, "Удалить", () => del({}));
  }
  openModal(`<h2 style="margin-top:0">Удалить @${h(a.username)}</h2>
    <p>В плане ${a.queued} Reels этого аккаунта. Что с ними сделать?</p>
    <form id="acc-del"><label class="field"><span><input type="radio" name="what" value="move" checked> Перевести на</span>
      <select name="to">${others.map((x) => `<option value="${x.id}">@${h(x.username)}</option>`).join("")}</select></label>
      <label class="field"><span><input type="radio" name="what" value="unqueue"> Снять с плана</span></label>
      <div class="row"><span class="spacer"></span><button type="button" class="btn" data-act="cancel">Отмена</button><button class="btn danger">Удалить</button></div></form>`);
  const form = modal.querySelector("#acc-del");
  form.querySelector('[data-act="cancel"]').onclick = closeModal;
  form.onsubmit = (ev) => {
    ev.preventDefault();
    const move = form.elements.what.value === "move";
    del(move ? { move_to: Number(form.elements.to.value) } : { unqueue: true });
  };
}

function loginForm(data, label = "Подключить") {
  return `<form id="login" autocomplete="off"><label class="field"><span>Ключ доступа (хранится только в Keychain)</span>
      <input type="password" name="token" placeholder="IGAA… или EAA…" autocomplete="off" spellcheck="false"><div class="field-error"></div></label>
      <label class="field"><span>ID аккаунта Instagram (только для ключа EAA…, можно оставить пустым)</span>
      <input type="text" name="ig_user_id" inputmode="numeric" placeholder="17841…" autocomplete="off" spellcheck="false"><div class="field-error"></div></label>
      <div class="row"><span class="muted small">${data.can_store_secret ? "" : "Системного хранилища секретов нет: ключ нужно положить в .env."}</span><span class="spacer"></span>
      <button class="btn primary">${h(label)}</button></div></form>`;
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
  render(`<h1>Настройки</h1>
    <h2>Расписание</h2>
    <form id="schedule" class="card" autocomplete="off"><div id="slots" class="slots"></div>
      <div class="field-error" id="slots-error"></div>
      <div class="row"><button type="button" class="btn small" id="add-slot">Добавить слот</button><span class="spacer"></span><button class="btn primary">Сохранить расписание</button></div>
      <div class="small muted" style="margin-top:12px">${tzLine(data.tz)}</div>
      <div id="sched-preview" class="small" style="margin-top:8px"></div>
    </form>
    <form id="settings" class="card" autocomplete="off" style="margin-top:16px">
      <h2 style="margin-top:0">Публикация</h2>
      <div class="field"><span>Постоянные хэштеги</span><div class="muted small">Задаются в шаблоне публикаций, раздел <a href="#/templates">Шаблоны</a></div></div>
      <label class="switch" style="margin-bottom:10px"><input type="checkbox" name="auto_queue" ${v.auto_queue ? "checked" : ""}><span>Сразу ставить готовые задачи в очередь</span></label>
      <h2>Нарезка</h2>
      <label class="field"><span>Папка задач</span><input type="text" name="jobs_dir" value="${h(v.jobs_dir)}"><div class="field-error" data-for="jobs_dir"></div></label>
      <label class="field"><span>Модель распознавания речи (больше = точнее и медленнее)</span><select name="whisper_model">${data.whisper_models.map((m) => `<option ${m === v.whisper_model ? "selected" : ""}>${m}</option>`).join("")}</select></label>
      <label class="switch"><input type="checkbox" name="notify" ${v.notify ? "checked" : ""}><span>Уведомления на Маке</span></label>
      <div class="row" style="margin-top:16px"><span class="muted small">Хранится в ${h(data.env_path)}</span><span class="spacer"></span><button class="btn primary">Сохранить</button></div>
    </form>
    <h2>Постеры фильмов</h2>
    <form id="tmdb" class="card" autocomplete="off">
      <label class="field"><span>Ключ TMDB (API Key или Read Access Token)</span><input type="password" name="key" placeholder="Ключ не показывается после сохранения"><div class="field-error" data-for="key"></div></label>
      <div class="row"><span class="muted small" id="tmdb-state">…</span><a class="small" href="https://www.themoviedb.org/settings/api" target="_blank" rel="noreferrer">Как получить ключ</a><span class="spacer"></span>
        <button type="button" class="btn small link danger" id="tmdb-del" hidden>Удалить</button><button class="btn primary">Проверить и сохранить</button></div>
    </form>
    <h2>Язык интерфейса</h2><div class="card"><label class="field"><span>Язык окна</span>
      <select id="lang-select"><option value="ru">Русский</option><option value="en">English</option></select></label>
      <div class="small muted">Переводятся подписи в окне. Сообщения об ошибках с сервера, команды в терминале и уведомления остаются на русском.</div></div>
    <h2>Обновление</h2><div class="card"><div id="upd-card">${updateCard()}</div>
      <div class="row"><button class="btn small" id="upd-check">Проверить обновления</button><span class="spacer"></span>
      <button class="btn small primary" id="upd-open" ${UPDATE && UPDATE.state === "behind" ? "" : "hidden"}>Обновить…</button></div></div>
    <h2>Отчёт для диагностики</h2><div class="card"><div class="small muted">Собирает zip с версией, настройками и хвостами логов. Токены, ключи, chat id и имя пользователя вырезаются. Никуда не отправляется: файл откроется в папке, а решаешь ты, кому его показать.</div>
      <div class="row" style="margin-top:10px"><button class="btn small" id="report-btn">Собрать отчёт</button><span class="small muted" id="report-state"></span></div></div>
    <h2>Проверка окружения</h2><div class="card" id="doctor"><span class="muted">Проверяю…</span></div>`);
  const tmdb = document.getElementById("tmdb");
  const tmdbState = (on) => {
    document.getElementById("tmdb-state").textContent = on ? "Ключ сохранён в Связке ключей" : "Ключа нет: постеры только из своих файлов";
    document.getElementById("tmdb-del").hidden = !on;
  };
  api("/api/tmdb").then((r) => tmdbState(r.configured)).catch(() => {});
  tmdb.onsubmit = async (ev) => {
    ev.preventDefault();
    tmdb.querySelector(".field-error").textContent = "";
    try {
      const r = await api("/api/tmdb", { method: "PUT", body: { key: tmdb.elements.key.value.trim() } });
      tmdb.elements.key.value = "";
      tmdbState(r.configured);
      toast("Ключ TMDB проверен и сохранён");
    } catch (e) { tmdb.querySelector(".field-error").textContent = e.message; }
  };
  const langSelect = document.getElementById("lang-select");
  langSelect.value = RC_LANG;
  langSelect.onchange = () => RC_setLang(langSelect.value);
  document.getElementById("tmdb-del").onclick = async () => {
    try { const r = await api("/api/tmdb", { method: "DELETE" }); tmdbState(r.configured); } catch (e) { fail(e); }
  };
  scheduleEditor();
  const form = document.getElementById("settings");
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    form.querySelectorAll(".field-error").forEach((el) => { el.textContent = ""; });
    form.querySelectorAll(".invalid").forEach((el) => el.classList.remove("invalid"));
    const body = {
      hashtags: v.hashtags,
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
    document.getElementById("upd-check").onclick = async (ev) => {
      const btn = ev.currentTarget;
      if (btn.disabled) return;
      btn.disabled = true;
      btn.textContent = "Проверяю…";
      await loadUpdate(true);
      btn.disabled = false;
      btn.textContent = "Проверить обновления";
      document.getElementById("upd-card").innerHTML = updateCard();
      document.getElementById("upd-open").hidden = !(UPDATE && UPDATE.state === "behind");
    };
    document.getElementById("upd-open").onclick = openUpdate;
    document.getElementById("report-btn").onclick = async (ev) => {
      const btn = ev.currentTarget, state = document.getElementById("report-state");
      btn.disabled = true; state.textContent = "Собираю…";
      try {
        const r = await api("/api/report", { method: "POST", body: {} });
        state.textContent = `Готово: ${r.name} (${fmtBytes(r.size)})`;
      } catch (e) { state.textContent = ""; fail(e); }
      btn.disabled = false;
    };
    const checks = await api("/api/doctor");
    document.getElementById("doctor").innerHTML = `<ul class="checks">${checks.map((c) => `<li><span class="dot ${h(c.status)}"></span><span>${h(c.text)}</span></li>`).join("")}</ul>`;
  } catch (e) {
    document.getElementById("doctor").innerHTML = `<span style="color:var(--bad)">${h(e.message)}</span>`;
  }
}

// --- Шаблоны (фича 004, contracts/screens.md) ------------------------------------------

const SIZES = [["S", "S"], ["M", "M"], ["L", "L"], ["XL", "XL"]];
const BACKDROPS = [["none", "нет"], ["box", "плашка"], ["outline", "обводка"]];
const POSITIONS = [["top", "верх"], ["center", "центр"], ["above_subs", "над субтитрами"]];
let TPL = { list: null, current: null, draft: null, samples: [], sample: 0, timer: null, seq: 0 };

function seg(name, options, value) {
  return `<div class="seg" data-seg="${name}">${options.map(([v, label]) =>
    `<button type="button" data-v="${h(v)}" class="${String(v) === String(value) ? "on" : ""}">${h(label)}</button>`).join("")}</div>`;
}

function tagsText(tags) { return (tags || []).map((t) => "#" + t).join(" "); }

async function viewTemplates(selected) {
  render(`<h1>Шаблоны</h1><div class="muted">Загрузка…</div>`);
  try {
    TPL.list = await api("/api/templates");
    TPL.samples = await api("/api/templates/samples");
    TPL.banners = await api("/api/banners");
  } catch (e) { return fail(e); }
  const acc = TPL.list.accounts.find((a) => a.current) || TPL.list.accounts[0];
  const items = acc.templates;
  const pick = items.find((t) => String(t.id) === String(selected)) || items.find((t) => t.is_default) || items[0];
  TPL.current = pick && !pick.broken ? pick : null;
  TPL.draft = TPL.current ? JSON.parse(JSON.stringify(TPL.current)) : null;
  const title = acc.key === "default" ? "Аккаунт не подключён" : (STATE?.account?.username ? "@" + STATE.account.username : acc.key);
  const others = TPL.list.accounts.filter((a) => !a.current && a.templates.length);
  render(`<div class="row"><h1 style="flex:1">Шаблоны</h1></div>
    <div class="tpl-grid">
      <aside class="card tpl-list">
        <div class="muted small" style="margin-bottom:6px">${h(title)}</div>
        ${items.map((t) => `<a class="tpl-item ${TPL.current && t.id === TPL.current.id ? "active" : ""}" href="#/templates/${t.id}">
          <span>${h(t.name)}</span>${t.is_default ? `<span class="badge done chip">основной</span>` : ""}${t.broken ? `<span class="badge failed">повреждён</span>` : ""}
          ${items.length > 1 ? `<button type="button" class="tpl-del" title="Удалить шаблон" data-tdel="${t.id}">×</button>` : ""}</a>`).join("")}
        <button class="btn small" id="tpl-new" style="margin-top:8px">+ Новый шаблон</button>
        ${others.map((a) => `<div class="muted small" style="margin-top:14px">Другие аккаунты: ${h(a.key)}</div>
          ${a.templates.map((t) => `<div class="tpl-item muted">${h(t.name)}</div>`).join("")}`).join("")}
      </aside>
      <section class="card tpl-edit" id="tpl-edit"></section>
      <section class="tpl-preview" id="tpl-preview"></section>
    </div>`);
  document.getElementById("tpl-new").onclick = () => newTemplate();
  document.querySelectorAll("[data-tdel]").forEach((b) => {
    b.onclick = (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const t = items.find((x) => String(x.id) === b.dataset.tdel);
      if (t) deleteTemplate(t, items);
    };
  });
  if (!TPL.current) {
    document.getElementById("tpl-edit").innerHTML = `<div class="empty"><b>Шаблон повреждён</b>Выбери другой или создай новый.</div>`;
    return;
  }
  renderEditor();
  renderPreviewShell();
  schedulePreview(0);
}

function deleteTemplate(t, items) {
  const heir = items.filter((x) => x.id !== t.id).sort((a, b) => a.id - b.id)[0];
  const note = t.is_default && heir ? ` Основным станет «${heir.name}».` : "";
  confirmBox(`Удалить шаблон «${t.name}»? Задачи с ним перейдут на основной.${note}`, "Удалить", async () => {
    try {
      await api(`/api/templates/${t.id}`, { method: "DELETE" });
      editing = false;
      toast("Шаблон удалён");
      if (location.hash === "#/templates") viewTemplates(); else location.hash = "#/templates";
    } catch (e) { fail(e); }
  });
}

async function newTemplate() {
  try {
    const t = await api("/api/templates", { method: "POST", body: { name: `Шаблон ${Date.now() % 10000}`, from: TPL.current?.id } });
    toast("Шаблон создан");
    location.hash = `#/templates/${t.id}`;
  } catch (e) { fail(e); }
}

function renderEditor() {
  const d = TPL.draft;
  const c = d.cover;
  d.subs = d.subs || { text_color: "#FFFFFF", outline_color: "#000000", size: 78, margin_v: 640 };
  d.banners = d.banners || [];
  const sb = d.subs;
  const lib = TPL.banners || [];
  const box = document.getElementById("tpl-edit");
  box.innerHTML = `<form id="tpl-form" autocomplete="off">
    <label class="field"><span>Название</span><input type="text" name="name" value="${h(d.name)}"><div class="field-error" data-for="name"></div></label>
    <label class="field"><span>Описание</span><textarea name="caption_formula" rows="6">${h(d.caption_formula)}</textarea>
      <div class="row small" style="gap:6px;margin-top:4px">
        <button type="button" class="btn small" data-ins="{text}">{text}</button>
        <button type="button" class="btn small" data-ins="{hook}">{hook}</button>
        <button type="button" class="btn small" data-ins="{hashtags}">{hashtags}</button>
        <span class="muted">текст клипа · заголовок · хэштеги</span></div>
      <div class="row small" style="gap:6px;margin-top:6px">
        <button type="button" class="btn small" data-ins="{film}">{film}</button>
        <button type="button" class="btn small" data-ins="{year}">{year}</button>
        <button type="button" class="btn small" data-ins="{genre}">{genre}</button>
        <button type="button" class="btn small" data-ins="{plot}">{plot}</button>
        <span class="muted">фильм: название · год · жанр · описание</span></div>
      <div class="small muted" style="margin-top:6px">Спинтакс: <code>{Смотри|Зацени|Глянь}</code> выбирает один вариант на каждую публикацию, без повтора подряд на аккаунте. Группы можно вкладывать, в хуке тоже работают.</div>
      <div class="field-error" data-for="caption_formula"></div></label>
    <label class="field"><span>Постоянные хэштеги</span><input type="text" name="hashtags" value="${h(tagsText(d.hashtags))}"><div class="field-error" data-for="hashtags"></div></label>
    <label class="field"><span>Заголовок на обложке (пусто = без заголовка)</span><input type="text" name="hook_formula" value="${h(d.hook_formula)}" placeholder="{hook}"><div class="field-error" data-for="hook_formula"></div></label>
    <h2>Обложка</h2>
    <div class="tpl-cover">
      <div class="cf"><span>Размер</span>${seg("size", SIZES, c.size)}</div>
      <div class="cf"><span>Положение</span>${seg("position", POSITIONS, c.position)}</div>
      <div class="cf"><span>Подложка</span>${seg("backdrop", BACKDROPS, c.backdrop)}</div>
      <label class="cf"><span>Цвет текста</span><input type="color" name="text_color" value="${h(c.text_color)}"></label>
      <label class="cf"><span>Цвет подложки</span><input type="color" name="backdrop_color" value="${h(c.backdrop_color)}"></label>
      <label class="cf"><span>Непрозрачность подложки</span><input type="range" name="backdrop_opacity" min="0" max="100" value="${c.backdrop_opacity}"><b data-out="backdrop_opacity">${c.backdrop_opacity}%</b></label>
      <label class="cf"><span>Заголовок держится</span><input type="range" name="duration_s" min="1" max="5" step="0.5" value="${c.duration_s}"><b data-out="duration_s">${c.duration_s} с</b></label>
      <label class="cf"><span>Кадр обложки</span><input type="range" name="cover_at" min="0.1" max="0.9" step="0.1" value="${c.cover_at}"><b data-out="cover_at">${(c.duration_s * c.cover_at).toFixed(1)} с</b></label>
      <label class="switch"><input type="checkbox" name="uppercase" ${c.uppercase ? "checked" : ""}><span>Заголовок прописными</span></label>
    </div>
    <div class="field-error" data-for="cover"></div>
    <h2>Субтитры</h2>
    <div class="tpl-cover">
      <label class="cf"><span>Цвет текста</span><input type="color" name="sub_text_color" value="${h(sb.text_color)}"></label>
      <label class="cf"><span>Цвет обводки</span><input type="color" name="sub_outline_color" value="${h(sb.outline_color)}"></label>
      <label class="cf"><span>Размер</span><input type="range" name="sub_size" min="48" max="120" step="2" value="${sb.size}"><b data-out="sub_size">${sb.size}</b></label>
      <label class="cf"><span>Высота от низа</span><input type="range" name="sub_margin_v" min="200" max="1000" step="20" value="${sb.margin_v}"><b data-out="sub_margin_v">${sb.margin_v}</b></label>
    </div>
    <div class="field-error" data-for="subs"></div>
    <h2>Баннеры по умолчанию</h2>
    ${lib.length ? lib.map((b) => `<label class="switch"><input type="checkbox" data-banner="${b.id}" ${d.banners.some((x) => x.banner_id === b.id) ? "checked" : ""}><span>${h(b.name)}</span></label>`).join("") : `<div class="muted small">В библиотеке пока нет баннеров, их можно добавить в окне правки Reel.</div>`}
    <div class="muted small">Попадают на каждый Reel аккаунта, где у клипа нет своих баннеров.</div>
    <div class="field-error" data-for="banners"></div>
    <div id="tpl-warn"></div>
    <div class="row" style="margin-top:14px;gap:8px">
      ${TPL.current.is_default ? `<span class="muted small">Основной шаблон</span>` : `<button type="button" class="btn small" data-act="default">Сделать основным</button>`}
      <button type="button" class="btn small" data-act="copy">Копировать</button>
      ${TPL.list.accounts.find((a) => a.current)?.templates.length > 1 || (TPL.list.accounts[0]?.templates.length > 1) ? `<button type="button" class="btn small link danger" data-act="delete">Удалить</button>` : ""}
      <span class="spacer"></span><button class="btn primary">Сохранить</button>
    </div></form>`;
  const form = document.getElementById("tpl-form");
  const sync = () => {
    editing = true;
    const f = form.elements;
    d.name = f.name.value;
    d.caption_formula = f.caption_formula.value;
    d.hashtags = f.hashtags.value.split(/[\s,]+/).map((t) => t.replace(/^#/, "").toLowerCase()).filter(Boolean);
    d.hook_formula = f.hook_formula.value;
    c.text_color = f.text_color.value.toUpperCase();
    c.backdrop_color = f.backdrop_color.value.toUpperCase();
    c.uppercase = f.uppercase.checked;
    c.backdrop_opacity = Number(f.backdrop_opacity.value);
    c.duration_s = Number(f.duration_s.value);
    c.cover_at = Number(f.cover_at.value);
    sb.text_color = f.sub_text_color.value.toUpperCase();
    sb.outline_color = f.sub_outline_color.value.toUpperCase();
    sb.size = Number(f.sub_size.value);
    sb.margin_v = Number(f.sub_margin_v.value);
    form.querySelector('[data-out="sub_size"]').textContent = sb.size;
    form.querySelector('[data-out="sub_margin_v"]').textContent = sb.margin_v;
    d.banners = lib.filter((b) => form.querySelector(`[data-banner="${b.id}"]`)?.checked).map((b) =>
      d.banners.find((x) => x.banner_id === b.id) || { banner_id: b.id, kind: b.kind, image: b.image, text: b.text, style: b.style });
    form.querySelector('[data-out="duration_s"]').textContent = `${c.duration_s} с`;
    form.querySelector('[data-out="backdrop_opacity"]').textContent = `${c.backdrop_opacity}%`;
    form.querySelector('[data-out="cover_at"]').textContent = `${(c.duration_s * c.cover_at).toFixed(1)} с`;
    schedulePreview();
  };
  form.querySelectorAll("input,textarea").forEach((el) => { el.oninput = sync; });
  form.querySelectorAll("[data-seg]").forEach((g) => g.querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      g.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
      c[g.dataset.seg] = b.dataset.v;
      sync();
    };
  }));
  form.querySelectorAll("[data-ins]").forEach((b) => {
    b.onclick = () => {
      const ta = form.elements.caption_formula;
      const at = ta.selectionStart ?? ta.value.length;
      ta.value = ta.value.slice(0, at) + b.dataset.ins + ta.value.slice(ta.selectionEnd ?? at);
      ta.focus();
      sync();
    };
  });
  const act = (name, fn) => { const el = form.querySelector(`[data-act="${name}"]`); if (el) el.onclick = fn; };
  act("default", async () => {
    try { await api(`/api/templates/${TPL.current.id}/default`, { method: "POST" }); toast("Теперь это основной шаблон"); viewTemplates(TPL.current.id); } catch (e) { fail(e); }
  });
  act("copy", async () => {
    try { const t = await api(`/api/templates/${TPL.current.id}/copy`, { method: "POST" }); location.hash = `#/templates/${t.id}`; } catch (e) { fail(e); }
  });
  act("delete", () => {
    const acc = TPL.list.accounts.find((a) => a.current) || TPL.list.accounts[0];
    deleteTemplate(TPL.current, acc.templates);
  });
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    form.querySelectorAll(".field-error").forEach((el) => { el.textContent = ""; });
    try {
      const t = await api(`/api/templates/${TPL.current.id}`, { method: "PUT", body: d });
      editing = false;
      toast(`Сохранено, версия ${t.version}`);
      viewTemplates(t.id);
    } catch (e) {
      const key = (e.field || "").split(".")[0];
      const el = form.querySelector(`.field-error[data-for="${key}"]`);
      if (el) el.textContent = e.message; else fail(e);
    }
  };
}

function renderPreviewShell() {
  const opts = TPL.samples.map((s, i) => `<option value="${i}" ${i === TPL.sample ? "selected" : ""}>${s.sample ? "Образец" : `Клип ${s.clip}: ${h(s.hook || "без заголовка")}`}</option>`).join("");
  document.getElementById("tpl-preview").innerHTML = `
    <label class="field"><span>Пример</span><select id="tpl-sample">${opts}</select></label>
    <div class="phone"><img id="pv-cover" alt="Обложка"><div class="pv-wait" id="pv-wait">…</div></div>
    <div class="card pv-caption"><div class="small"><b>${h(STATE?.account?.username || "your_account")}</b> <span id="pv-text"></span></div>
      <div class="row small muted" style="margin-top:8px"><span id="pv-count"></span></div><div id="pv-problems"></div></div>
    <div id="pv-variants"></div>`;
  document.getElementById("tpl-sample").onchange = (ev) => { TPL.sample = Number(ev.target.value); schedulePreview(0); };
}

function schedulePreview(delay = 300) {
  clearTimeout(TPL.timer);
  TPL.timer = setTimeout(loadPreview, delay);
}

async function loadPreview() {
  const seq = ++TPL.seq;
  const s = TPL.samples[TPL.sample] || { sample: true };
  const body = { template: TPL.draft, ...(s.sample ? { sample: true } : { job_id: s.job_id, clip: s.clip }) };
  const wait = document.getElementById("pv-wait");
  if (wait) wait.hidden = false;
  let r;
  try { r = await api("/api/templates/preview", { method: "POST", body }); } catch (e) { if (wait) wait.hidden = true; return fail(e); }
  if (seq !== TPL.seq || !document.getElementById("pv-text")) return;
  wait.hidden = true;
  if (r.cover) document.getElementById("pv-cover").src = r.cover;
  const html = h(r.caption).replace(/(^|\s)(#[\wа-яё]+)/giu, '$1<span class="tag">$2</span>').replace(/\n/g, "<br>");
  document.getElementById("pv-text").innerHTML = html;
  const over = r.counts.chars > 2200 || r.counts.hashtags > 30;
  document.getElementById("pv-count").innerHTML = `<span style="${over ? "color:var(--bad)" : ""}">${r.counts.chars} / 2200 · ${r.counts.hashtags} / 30 #</span>`;
  const notes = [...r.problems.map((p) => `<div class="field-error">${h(p.message)}</div>`), ...r.warnings.map((w) => `<div class="warn small">${h(w.message)}</div>`)];
  document.getElementById("pv-problems").innerHTML = notes.join("");
  const vs = (r.variants || []).map((v) => `<div class="card pv-caption small">${v.hook ? `<b>${h(v.hook)}</b><br>` : ""}${h(v.caption).replace(/\n/g, "<br>")}</div>`);
  document.getElementById("pv-variants").innerHTML = vs.length ? `<div class="small muted" style="margin:8px 0 4px">Другие раскрытия спинтакса</div>${vs.join("")}` : "";
}

// --- старт ---------------------------------------------------------------------------

window.closeModal = closeModal;
// --- карусели и фото-сторис (#155) ----------------------------------------------------

const POST_KIND = { carousel: "Карусель", photo_story: "Фото-сторис" };
const POST_STATUS = { queued: "ждёт слота", uploading: "загружается", publishing: "публикуется", published: "опубликован", failed: "ошибка" };

let postDraft = null;  // {kind, files: [{file_id, name, kind}]}

function uploadPostFile(file) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/posts/files");
    xhr.setRequestHeader("X-RC-Token", TOKEN);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch (e) { data = {}; }
      if (xhr.status === 201) resolve(data); else reject(new Error(data.error || `Ошибка ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error("Приложение не отвечает"));
    xhr.send(file);
  });
}

async function viewPosts() {
  render(`<h1>Карусели и фото-сторис</h1><div class="muted">Загрузка…</div>`);
  let data;
  try { data = await api("/api/posts"); } catch (e) { return fail(e); }
  if (!postDraft) postDraft = { kind: "carousel", files: [] };
  const accounts = (STATE && STATE.accounts) || [];
  const accOpts = accounts.map((a) => `<option value="${a.id}" ${a.is_default ? "selected" : ""}>@${h(a.username)}</option>`).join("");
  render(`<h1>Карусели и фото-сторис</h1>
    <div class="small muted">Выходят по слотам аккаунта отдельно от Reels: не чаще ${data.carousels_per_day} карусели в день. Фото публикуются как короткое видео (5 с в карусели, 3 с в сторис), потому что Instagram принимает файл с ПК только как видео. В Telegram и YouTube не уходят.</div>
    <h2>Новый пост</h2>
    <form id="post-form" class="card stack" autocomplete="off">
      <div class="row"><span class="seg" id="post-kind"><button type="button" data-v="carousel">Карусель</button><button type="button" data-v="photo_story">Фото-сторис</button></span>
        <span class="spacer"></span>
        <select name="account">${accOpts}</select></div>
      <div id="post-files"></div>
      <div class="row"><button type="button" class="btn small" id="post-add">Добавить файлы</button>
        <input type="file" id="post-input" multiple accept="image/*,video/*" hidden>
        <span class="small muted" id="post-hint"></span></div>
      <label class="field" id="post-caption-box"><span>Описание</span><textarea name="caption" rows="4" placeholder="{Смотри|Глянь} это… можно со спинтаксом"></textarea></label>
      <label class="field"><span>Точное время (необязательно)</span><input type="datetime-local" name="at"></label>
      <div class="field-error" id="post-error"></div>
      <div class="row"><span class="spacer"></span><button class="btn primary" id="post-submit">Поставить в очередь</button></div>
    </form>
    <h2>Посты</h2><div id="post-list"></div>`);
  const form = document.getElementById("post-form");
  const input = document.getElementById("post-input");
  const err = document.getElementById("post-error");
  const drawDraft = () => {
    const story = postDraft.kind === "photo_story";
    form.querySelectorAll("#post-kind button").forEach((b) => b.classList.toggle("on", b.dataset.v === postDraft.kind));
    document.getElementById("post-caption-box").hidden = story;
    input.multiple = !story;
    input.accept = story ? "image/*" : "image/*,video/*";
    document.getElementById("post-hint").textContent = story ? "Одно фото." : `От ${data.limits.min} до ${data.limits.max} файлов, видео от 3 до 60 с.`;
    const box = document.getElementById("post-files");
    box.innerHTML = postDraft.files.length ? `<ol class="small" style="margin:8px 0">${postDraft.files.map((f, i) => `<li>${h(f.name)} <span class="muted">(${f.kind === "photo" ? "фото" : "видео"})</span>
      <button type="button" class="btn small" data-up="${i}" ${i === 0 ? "disabled" : ""}>↑</button>
      <button type="button" class="btn small" data-down="${i}" ${i === postDraft.files.length - 1 ? "disabled" : ""}>↓</button>
      <button type="button" class="btn small danger" data-del="${i}">Убрать</button></li>`).join("")}</ol>` : `<div class="small muted">Файлы не выбраны</div>`;
    box.querySelectorAll("[data-up]").forEach((b) => { b.onclick = () => { const i = Number(b.dataset.up); const f = postDraft.files; [f[i - 1], f[i]] = [f[i], f[i - 1]]; drawDraft(); }; });
    box.querySelectorAll("[data-down]").forEach((b) => { b.onclick = () => { const i = Number(b.dataset.down); const f = postDraft.files; [f[i + 1], f[i]] = [f[i], f[i + 1]]; drawDraft(); }; });
    box.querySelectorAll("[data-del]").forEach((b) => { b.onclick = () => { const [f] = postDraft.files.splice(Number(b.dataset.del), 1); api(`/api/posts/files/${f.file_id}`, { method: "DELETE" }).catch(() => {}); drawDraft(); }; });
  };
  form.querySelectorAll("#post-kind button").forEach((b) => {
    b.onclick = () => {
      if (postDraft.kind === b.dataset.v) return;
      postDraft.files.forEach((f) => api(`/api/posts/files/${f.file_id}`, { method: "DELETE" }).catch(() => {}));
      postDraft = { kind: b.dataset.v, files: [] };
      drawDraft();
    };
  });
  document.getElementById("post-add").onclick = () => input.click();
  input.onchange = async () => {
    const picked = Array.from(input.files || []);
    input.value = "";
    err.textContent = "";
    for (const file of picked) {
      if (postDraft.kind === "photo_story" && postDraft.files.length >= 1) break;
      document.getElementById("post-hint").textContent = `Загружаю ${file.name}…`;
      try { postDraft.files.push(await uploadPostFile(file)); } catch (e) { err.textContent = e.message; break; }
    }
    drawDraft();
  };
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    err.textContent = "";
    const submit = document.getElementById("post-submit");
    submit.disabled = true;
    try {
      const res = await api("/api/posts", { method: "POST", body: {
        kind: postDraft.kind,
        account_id: Number(form.elements.account.value) || null,
        files: postDraft.files.map((f) => f.file_id),
        caption: form.elements.caption.value,
        at: form.elements.at.value || null,
      } });
      postDraft = null;
      toast(`${POST_KIND[res.kind]} поставлена: ${res.when_local}`);
      viewPosts();
    } catch (e) { err.textContent = e.message; submit.disabled = false; }
  };
  drawDraft();
  const list = document.getElementById("post-list");
  const drawList = (d) => {
    list.innerHTML = d.posts.length ? `<table class="plan"><thead><tr><th>Вид</th><th>Аккаунт</th><th>Когда</th><th>Файлов</th><th>Статус</th><th></th></tr></thead><tbody>${d.posts.map((p) => `<tr>
      <td>${h(POST_KIND[p.kind])}${p.caption ? `<div class="small muted">${h(p.caption.slice(0, 80))}</div>` : ""}</td>
      <td>@${h(p.account || "?")}</td><td style="white-space:nowrap">${h(p.when_local)}</td><td>${p.items.length}</td>
      <td>${h(POST_STATUS[p.status] || p.status)}${p.error ? `<div class="small" style="color:var(--bad)">${h(p.error)}</div>` : ""}${p.permalink ? `<div class="small"><a href="${h(p.permalink)}" target="_blank" rel="noreferrer">открыть</a></div>` : ""}</td>
      <td style="white-space:nowrap">${p.status === "queued" ? `<button class="btn small" data-now="${p.id}">Сейчас</button> ` : ""}${p.status === "failed" ? `<button class="btn small" data-retry="${p.id}">Повторить</button> ` : ""}${["queued", "failed", "published"].includes(p.status) ? `<button class="btn small danger" data-rm="${p.id}">Удалить</button>` : ""}</td></tr>`).join("")}</tbody></table>` : `<div class="muted">Постов пока нет.</div>`;
    list.querySelectorAll("[data-now]").forEach((b) => { b.onclick = () => api(`/api/posts/${b.dataset.now}/now`, { method: "POST", body: {} }).then(() => { toast("Выйдет в ближайший проход публикатора"); viewPosts(); }).catch(fail); });
    list.querySelectorAll("[data-retry]").forEach((b) => { b.onclick = () => api(`/api/posts/${b.dataset.retry}/retry`, { method: "POST", body: {} }).then(() => viewPosts()).catch(fail); });
    list.querySelectorAll("[data-rm]").forEach((b) => { b.onclick = () => confirmBox("Удалить пост и его файлы? В Instagram ничего не удалится.", "Удалить", () => api(`/api/posts/${b.dataset.rm}`, { method: "DELETE" }).then(() => viewPosts()).catch(fail)); });
  };
  drawList(data);
  let lastRefresh = Date.now();
  current.onState = () => {
    if (editing || Date.now() - lastRefresh < 10000) return;
    lastRefresh = Date.now();
    api("/api/posts").then(drawList).catch(() => {});
  };
}

// --- обновление приложения (#153) ----------------------------------------------------

let UPDATE = null;

function drawUpdate() {
  const el = document.getElementById("side-update");
  const on = UPDATE && UPDATE.state === "behind";
  el.hidden = !on;
  if (on) el.textContent = "Доступна новая версия";
}

async function loadUpdate(force = false) {
  try {
    UPDATE = await api("/api/update");
    if (force || UPDATE.stale) UPDATE = await api("/api/update/check", { method: "POST", body: {} });
  } catch (e) { UPDATE = null; }
  drawUpdate();
  return UPDATE;
}

function updateCard() {
  const u = UPDATE;
  if (!u) return "Не удалось проверить";
  if (u.state === "behind") {
    return `<p>Доступна новая версия: новых изменений ${u.behind}.</p><ul class="small">${u.commits.map((c) => `<li>${h(c)}</li>`).join("")}</ul>`;
  }
  return u.state === "up_to_date" ? "Установлена последняя версия." : `Проверка недоступна: ${h(u.reason)}`;
}

function openUpdate() {
  openModal(`<h2>Обновление</h2><div id="upd-body">${updateCard()}</div>
    <div class="small muted">Обновление заменит код приложения; нарезка и публикация в это время не должны идти.</div>
    <div class="row"><span class="spacer"></span>
      <button class="btn" data-act="cancel">Закрыть</button>
      <button class="btn primary" data-act="ok" ${UPDATE && UPDATE.state === "behind" ? "" : "hidden"}>Обновить</button></div>`);
  modal.querySelector('[data-act="cancel"]').onclick = closeModal;
  const ok = modal.querySelector('[data-act="ok"]');
  ok.onclick = async () => {
    ok.disabled = true;
    document.getElementById("upd-body").textContent = "Обновляю: git pull и uv sync, это может занять пару минут…";
    try {
      UPDATE = await api("/api/update/apply", { method: "POST", body: {} });
      drawUpdate();
      document.getElementById("upd-body").textContent = UPDATE.restart === false ? "Версия уже последняя." : "Готово. Закрой окно и открой ReelsClipper снова, чтобы запустить новую версию.";
      ok.hidden = true;
    } catch (e) {
      document.getElementById("upd-body").innerHTML = `<span style="color:var(--bad)">${h(e.message)}</span>`;
      ok.disabled = false;
    }
  };
}

document.getElementById("side-update").onclick = openUpdate;

route();
poll();
loadUpdate();

// --- Расписание (фича 005, US4) --------------------------------------------------------

const WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"];
const SLOT_KINDS = [["daily", "Каждый день"], ["weekdays", "Дни недели"], ["monthdays", "Числа месяца"]];
const MAX_SLOTS = 20;

async function scheduleEditor() {
  const form = document.getElementById("schedule");
  let data;
  try { data = await api("/api/schedule"); } catch (e) { return fail(e); }
  let slots = data.slots.map((x) => ({ ...x, days: [...x.days] }));
  const preview = (d) => {
    document.getElementById("sched-preview").innerHTML =
      d.warnings.map((w) => `<div style="color:var(--warn)">${h(w)}</div>`).join("")
      + `<div><b>Ближайшие публикации:</b> <span class="muted">${d.upcoming.map(h).join(", ")}</span></div>`;
  };
  const dayButtons = (sl, i) => {
    if (sl.kind === "weekdays") {
      return `<div class="seg days">${WEEKDAYS.map((w, k) => `<button type="button" data-day="${i}:${k + 1}" class="${sl.days.includes(k + 1) ? "on" : ""}">${w}</button>`).join("")}</div>`;
    }
    if (sl.kind === "monthdays") {
      return `<div class="mgrid">${Array.from({ length: 31 }, (_, k) => k + 1).map((d) => `<button type="button" data-day="${i}:${d}" class="${sl.days.includes(d) ? "on" : ""}">${d}</button>`).join("")}</div>`;
    }
    return "";
  };
  const draw = () => {
    const box = document.getElementById("slots");
    box.innerHTML = slots.map((sl, i) => `<div class="slot" data-i="${i}">
      <div class="row"><input type="time" data-time="${i}" value="${h(sl.time)}" required>
        <div class="seg">${SLOT_KINDS.map(([k, label]) => `<button type="button" data-kind="${i}:${k}" class="${sl.kind === k ? "on" : ""}">${label}</button>`).join("")}</div>
        <span class="spacer"></span>${slots.length > 1 ? `<button type="button" class="btn small link danger" data-del="${i}">Удалить</button>` : ""}</div>
      ${dayButtons(sl, i)}</div>`).join("");
    document.getElementById("add-slot").disabled = slots.length >= MAX_SLOTS;
    box.querySelectorAll("[data-time]").forEach((el) => { el.oninput = () => { slots[Number(el.dataset.time)].time = el.value; }; });
    box.querySelectorAll("[data-kind]").forEach((el) => {
      el.onclick = () => {
        const [i, kind] = el.dataset.kind.split(":");
        const sl = slots[Number(i)];
        if (sl.kind !== kind) { sl.kind = kind; sl.days = kind === "weekdays" ? [1, 3, 5] : kind === "monthdays" ? [1, 15] : []; }
        draw();
      };
    });
    box.querySelectorAll("[data-day]").forEach((el) => {
      el.onclick = () => {
        const [i, d] = el.dataset.day.split(":").map(Number);
        const days = slots[i].days;
        slots[i].days = days.includes(d) ? days.filter((x) => x !== d) : [...days, d].sort((a, b) => a - b);
        draw();
      };
    });
    box.querySelectorAll("[data-del]").forEach((el) => { el.onclick = () => { slots.splice(Number(el.dataset.del), 1); draw(); }; });
  };
  document.getElementById("add-slot").onclick = () => { slots.push({ time: "12:00", kind: "daily", days: [] }); draw(); };
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const err = document.getElementById("slots-error");
    err.textContent = "";
    try {
      const d = await api("/api/schedule", { method: "PUT", body: { slots } });
      slots = d.slots.map((x) => ({ ...x, days: [...x.days] }));
      draw();
      preview(d);
      toast("Расписание сохранено, план пересчитан");
    } catch (e) { err.textContent = e.message; }
  };
  draw();
  preview(data);
}
