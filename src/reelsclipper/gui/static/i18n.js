/* Язык окна RU/EN (A8). Русский текст остаётся в app.js и index.html как есть, а при языке «en»
   готовые узлы страницы переводятся по словарю i18n_en.js (подстановка фрагментов целыми словами,
   самые длинные первыми). Нет фрагмента в словаре: текст остаётся русским, это не ошибка.
   Выбор хранится в localStorage («rc-lang»); по умолчанию язык системы (ru, иначе en). */
"use strict";

function rcPickLang() {
  let saved = null;
  try { saved = localStorage.getItem("rc-lang"); } catch (e) { /* без хранилища: по умолчанию */ }
  if (saved === "ru" || saved === "en") return saved;
  return (navigator.language || "ru").toLowerCase().startsWith("ru") ? "ru" : "en";
}

const RC_LANG = rcPickLang();
const RC_LOCALE = RC_LANG === "en" ? "en-GB" : "ru-RU";
document.documentElement.lang = RC_LANG;

function RC_setLang(lang) {
  try { localStorage.setItem("rc-lang", lang); } catch (e) { /* нечем хранить: останется как есть */ }
  location.reload();
}

const RC_LETTER = /[A-Za-zА-Яа-яЁё0-9_]/;
const RC_SHORT = 3; // короткие ключи («с», «ч», «из», «до»): целый узел или после числа

// Чистая функция перевода строки: единственная точка, которую проверяют тесты (tests/gui).
function RC_tr(text, dict, re) {
  if (!re || !text || !/[А-Яа-яЁё]/.test(text)) return text;
  const lead = text.length - text.trimStart().length;
  const whole = text.trim().length;
  return text.replace(re, (m, offset) => {
    const en = dict[m];
    if (en === undefined) return m;
    if (RC_LETTER.test(m[0]) && offset > 0 && RC_LETTER.test(text[offset - 1])) return m;
    const end = offset + m.length;
    if (RC_LETTER.test(m[m.length - 1]) && end < text.length && RC_LETTER.test(text[end])) return m;
    if (m.length <= RC_SHORT && !(offset === lead && m.length === whole)
        && !/\d\s?$/.test(text.slice(Math.max(0, offset - 2), offset))) return m;
    return en;
  });
}

function RC_buildRe(dict) {
  const keys = Object.keys(dict).sort((a, b) => b.length - a.length);
  if (!keys.length) return null;
  return new RegExp(keys.map((k) => k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|"), "g");
}

(function () {
  if (RC_LANG !== "en" || typeof window.RC_EN === "undefined") return;
  const dict = window.RC_EN;
  const re = RC_buildRe(dict);
  const tr = (t) => RC_tr(t, dict, re);
  const SKIP = new Set(["SCRIPT", "STYLE", "TEXTAREA", "INPUT"]);
  const ATTRS = ["placeholder", "title", "aria-label", "alt"];

  function node(n) {
    if (n.nodeType === 3) {
      if (n.parentNode && SKIP.has(n.parentNode.nodeName)) return;
      const t = tr(n.nodeValue);
      if (t !== n.nodeValue) n.nodeValue = t;
    } else if (n.nodeType === 1) {
      if (n.nodeName === "SCRIPT" || n.nodeName === "STYLE") return;
      for (const a of ATTRS) { // у полей ввода переводим подсказки, а не введённые значения
        const v = n.getAttribute(a);
        if (v) { const t = tr(v); if (t !== v) n.setAttribute(a, t); }
      }
      if (!SKIP.has(n.nodeName)) for (const c of n.childNodes) node(c);
    }
  }

  const obs = new MutationObserver((records) => {
    obs.disconnect();
    try {
      for (const r of records) {
        if (r.type === "characterData") node(r.target);
        else if (r.type === "attributes") {
          const v = r.target.getAttribute(r.attributeName);
          const t = v ? tr(v) : v;
          if (t !== v) r.target.setAttribute(r.attributeName, t);
        } else r.addedNodes.forEach(node);
      }
    } finally { start(); }
  });
  function start() {
    obs.observe(document.documentElement, {
      subtree: true, childList: true, characterData: true,
      attributes: true, attributeFilter: ATTRS,
    });
  }

  const nativeConfirm = window.confirm.bind(window);
  window.confirm = (t) => nativeConfirm(tr(String(t)));
  const nativeAlert = window.alert.bind(window);
  window.alert = (t) => nativeAlert(tr(String(t)));
  document.title = tr(document.title);
  document.addEventListener("DOMContentLoaded", () => { node(document.body); start(); });
})();

// Переключатель RU | EN в боковой панели (виден всегда, чтобы вернуться, если язык не тот).
document.addEventListener("DOMContentLoaded", () => {
  const foot = document.getElementById("side-foot");
  if (!foot || !foot.parentNode) return;
  const box = document.createElement("div");
  box.className = "lang-switch";
  box.innerHTML = ["ru", "en"].map((l) =>
    `<button type="button" data-lang="${l}" class="${l === RC_LANG ? "active" : ""}" aria-pressed="${l === RC_LANG}">${l.toUpperCase()}</button>`
  ).join("");
  box.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-lang]");
    if (b && b.dataset.lang !== RC_LANG) RC_setLang(b.dataset.lang);
  });
  foot.parentNode.appendChild(box);
});
