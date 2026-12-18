// Smoke-проход окна в браузере (T038): node tests/gui/smoke.js <url> <out_dir>.
// Печатает JSON со списком ошибок консоли; код выхода 1, если они есть.
const { chromium } = require("playwright");

(async () => {
  const [base, out] = process.argv.slice(2);
  const opts = process.env.PW_CHROMIUM ? { executablePath: process.env.PW_CHROMIUM } : {};
  const browser = await chromium.launch(opts);
  const errors = [];
  const shot = async (p, name) => p.screenshot({ path: `${out}/${name}.png`, fullPage: true });
  for (const scheme of ["light", "dark"]) {
    const p = await browser.newPage({ viewport: { width: 1100, height: 720 }, colorScheme: scheme });
    p.on("console", (m) => { if (m.type() === "error") errors.push(`${scheme}: ${m.text()}`); });
    p.on("pageerror", (e) => errors.push(`${scheme}: ${e.message}`));
    p.on("response", (r) => { if (r.status() >= 400) errors.push(`${scheme}: ${r.status()} ${r.url()}`); });
    await p.goto(base);
    await p.waitForSelector(".item[data-id]");
    await shot(p, `${scheme}-jobs`);
    if (scheme === "light") {
      for (const [n, name] of [[3, "job-ready"], [2, "job-upload"], [1, "job-pick"], [0, "job-failed"]]) {
        await p.goto(`${base}#/jobs`);
        await p.waitForSelector(".item[data-id]");
        await p.click(`.item[data-id] >> nth=${n}`);
        await p.waitForTimeout(1200);
        await shot(p, name);
      }
      // Фича 005 (T062): вкладки «Длина» и «Баннеры» у Reel 4 и окно «Загрузить свой ролик».
      await p.goto(`${base}#/jobs`);
      await p.waitForSelector(".item[data-id]");
      await p.click(".item[data-id] >> nth=3");
      await p.waitForSelector('[data-act="edit"][data-index="4"]');
      await p.click('[data-act="edit"][data-index="4"]');
      for (const [tab, name] of [["len", "reel-length"], ["ban", "reel-banners"]]) {
        await p.click(`.re-tabs [data-tab="${tab}"]`);
        await p.waitForTimeout(1500);
        if (tab === "len") {
          // #108: предпросмотр обрезки в окне 9:16 играет вокруг начала.
          await p.waitForSelector("#tr-video");
          await p.click('[data-play="start"]');
          await p.waitForTimeout(1200);
        }
        await shot(p, name);
      }
      await p.keyboard.press("Escape");
      await p.goto(`${base}#/jobs`);
      await p.waitForSelector("#upload-btn");
      await p.click("#upload-btn");
      await p.waitForTimeout(800);
      await shot(p, "upload");
      await p.keyboard.press("Escape");
      await p.goto(`${base}#/jobs`);
      await p.waitForSelector(".item[data-id]");
      await p.click(".item[data-id] >> nth=1");
      await p.click('a[href$="/pick"]');
      await p.waitForSelector(".cand");
      await shot(p, "pick");
    }
    // #185 дашборд и #189 «Концепт».
    await p.goto(`${base}#/dashboard`);
    await p.waitForSelector(".dash-grid");
    await shot(p, `${scheme}-dashboard`);
    await p.goto(`${base}#/concept`);
    await p.waitForSelector(".concept-banner");
    await p.waitForSelector(".concept-intro");
    await shot(p, `${scheme}-concept`);
    await p.goto(`${base}#/templates`);
    await p.waitForSelector("#tpl-form");
    await p.waitForSelector(".phone img");
    await shot(p, `${scheme}-templates`);
    for (const route of ["queue", "ig", "settings"]) {
      await p.goto(`${base}#/${route}`);
      await p.waitForTimeout(1500);
      await shot(p, `${scheme}-${route}`);
    }
    await p.close();
  }
  await browser.close();
  console.log(JSON.stringify(errors));
  process.exit(errors.length ? 1 : 0);
})();
