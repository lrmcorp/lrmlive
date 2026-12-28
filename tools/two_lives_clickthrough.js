const { chromium, devices } = require('playwright');
// Periksa dashboard saat Shopee dan TikTok live bersamaan. Pakai:
//   DASHBOARD_PORT=8097 python -m livehost.main demo --both
//   node tools/two_lives_clickthrough.js <password-demo> http://127.0.0.1:8097/ [folder-screenshot]
const [PW, URL, DIR] = process.argv.slice(2); const OUT = (DIR || 'shots') + '/';
require('fs').mkdirSync(OUT, { recursive: true });
let bad = 0;
const check = (c, m) => { if (!c) bad++; console.log((c ? 'PASS ' : 'FAIL ') + m); };
const state = (p) => p.evaluate(() => document.getElementById('state').dataset.state);
(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage(); const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.goto(URL);
  await page.fill('#user', 'admin'); await page.fill('#pw', PW); await page.press('#pw', 'Enter');
  await page.waitForSelector('#lives:not([hidden])');
  const tabs = await page.$$eval('#lives button', (b) => b.map((x) => [x.dataset.live, x.getAttribute('aria-pressed')].join()));
  check(tabs.join(' ') === 'shopee,true tiktok,false', 'two live tabs, Shopee first: ' + tabs.join(' '));
  await page.waitForFunction(() => document.querySelectorAll('#comments li').length >= 2, null, { timeout: 40000 });
  await page.screenshot({ path: OUT + 'dua-shopee.png' });
  const shot = async () => { await page.waitForSelector('#pvImg:not([hidden])'); await page.waitForTimeout(1200); return page.locator('.screen').first().screenshot(); };
  const a = await shot();
  await page.click('[data-live=tiktok]');
  await page.waitForFunction(() => document.getElementById('state').dataset.state === 'live' && !document.getElementById('chatForm').hidden);
  await page.waitForTimeout(1500);
  check(await page.locator('#comments li').count() === 0, 'TikTok: no Shopee comments left on screen');
  check((await page.textContent('#testText')).includes('TikTok'), 'TikTok: rehearsal banner names TikTok');
  check(!a.equals(await shot()), 'TikTok: the screen shows its own host');
  await page.fill('#chatName', 'rina'); await page.fill('#chatText', 'kak harganya berapa?'); await page.click('#chatBtn');
  await page.waitForFunction(() => [...document.querySelectorAll('#comments li')].some((l) => /rina/.test(l.textContent) && /dijawab AI/.test(l.textContent)), null, { timeout: 40000 });
  check(true, 'TikTok: a typed comment is answered by the TikTok host');
  await page.screenshot({ path: OUT + 'dua-tiktok.png' });
  await page.click('.nav a[href="#pengaturan"]');
  await page.waitForFunction(() => document.getElementById('chNow').textContent.startsWith('TikTok'));
  const t = await page.textContent('#chNow');
  await page.click('[data-live=shopee]');
  await page.waitForFunction(() => document.getElementById('chNow').textContent.startsWith('Shopee'));
  const s = await page.textContent('#chNow');
  check(t.split(': ')[1] !== s.split(': ')[1], `different hosts: "${s}" and "${t}"`);
  await page.click('.nav a[href="#live"]');
  await page.waitForFunction(() => document.querySelectorAll('#comments li').length >= 2);
  check(!(await page.textContent('#comments')).includes('kak harganya berapa?') || !(await page.textContent('#comments')).includes('rina '), 'back on Shopee: its own comments return');

  const m = await browser.newContext({ ...devices['iPhone 13'] }); await m.addCookies(await ctx.cookies());
  const mp = await m.newPage(); await mp.goto(URL); await mp.waitForSelector('#lives:not([hidden])'); await mp.waitForTimeout(2500);
  const wide = () => mp.evaluate(() => Math.max(document.documentElement.scrollWidth, innerWidth) - Math.round(visualViewport.width * visualViewport.scale));
  check(await wide() <= 0, `mobile: no horizontal overflow (${await wide()}px)`);
  const small = await mp.$$eval('#lives button', (e) => e.filter((x) => x.getBoundingClientRect().height < 44).length);
  check(small === 0, 'mobile: tabs at least 44px tall');
  await mp.screenshot({ path: OUT + 'dua-mobile.png' }); await m.close();

  // Stop TikTok: Shopee harus tetap berjalan.
  await page.click('[data-live=tiktok]'); await page.waitForFunction(() => document.getElementById('state').dataset.state === 'live');
  await page.click('#stopBtn'); await page.waitForSelector('dialog[open]');
  check((await page.textContent('dialog[open]')).includes('Hentikan live TikTok'), 'stop dialog names TikTok');
  await page.screenshot({ path: OUT + 'dua-stop.png' });
  await page.click('#dlgOk'); await page.waitForFunction(() => document.getElementById('state').dataset.state === 'stopped');
  await page.click('[data-live=shopee]'); await page.waitForTimeout(1500);
  check(await state(page) === 'live', 'Shopee is still live after TikTok was stopped');
  const n = await page.locator('#utterances li').count(); // satu jawaban panjang bisa 15 detik
  const more = await page.waitForFunction((n) => document.querySelectorAll('#utterances li').length > n, n, { timeout: 30000 }).then(() => true, () => false);
  check(more, 'Shopee host keeps talking');
  check(errors.length === 0, 'no page errors ' + errors.join(' | '));
  await browser.close(); console.log('KELUAR ' + bad); process.exit(bad ? 1 : 0);
})().catch((e) => { console.log('SCRIPT ERROR ' + e.message.slice(0, 400)); process.exit(1); });
