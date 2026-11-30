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
      for (const [n, name] of [[2, "job-ready"], [1, "job-pick"], [0, "job-failed"]]) {
        await p.goto(`${base}#/jobs`);
        await p.waitForSelector(".item[data-id]");
        await p.click(`.item[data-id] >> nth=${n}`);
        await p.waitForTimeout(1200);
        await shot(p, name);
      }
      await p.goto(`${base}#/jobs`);
      await p.waitForSelector(".item[data-id]");
      await p.click(".item[data-id] >> nth=1");
      await p.click('a[href$="/pick"]');
      await p.waitForSelector(".cand");
      await shot(p, "pick");
    }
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
