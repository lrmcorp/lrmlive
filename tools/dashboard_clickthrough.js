const { chromium, devices } = require('playwright');
// Klik semua kontrol dashboard pada demo yang sedang jalan, lalu cetak PASS/FAIL.
// Pakai: DASHBOARD_PORT=8099 python -m livehost.main demo, lalu
//        node tools/dashboard_clickthrough.js <password-demo> [url] [folder-screenshot]
const PW = process.argv[2]; const URL = process.argv[3] || 'http://127.0.0.1:8099/';
const OUT = (process.argv[4] || 'shots') + '/';
require('fs').mkdirSync(OUT, { recursive: true });
const log = [];
const ok = (m) => { log.push('PASS ' + m); };
const fail = (m) => { log.push('FAIL ' + m); };
const check = (c, m) => c ? ok(m) : fail(m);

async function overflow(page) { return page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth); }

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  const errors = [];
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  page.on('pageerror', (e) => errors.push('pageerror ' + e.message));

  await page.goto(URL);
  await page.waitForSelector('#login:not([hidden])');
  check(errors.length === 0, `first load without session: console errors = ${errors.length}`);
  check(await page.evaluate(() => document.activeElement.id) === 'pw', 'login: focus starts in password field');
  check(await page.locator('label[for=pw]').isVisible(), 'login: visible label for password');
  await page.screenshot({ path: OUT + 'login.png' });

  // wrong password via keyboard Enter
  await page.keyboard.type('salah');
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => document.getElementById('loginErr').textContent.length > 0, null, { timeout: 5000 });
  check((await page.textContent('#loginErr')).includes('Password salah'), 'login: wrong password shows text error');
  const errBefore = errors.length;

  await page.fill('#pw', PW);
  await page.keyboard.press('Enter');
  await page.waitForSelector('#app:not([hidden])');
  await page.waitForFunction(() => document.getElementById('state').dataset.state === 'live', null, { timeout: 10000 });
  ok('login: correct password opens dashboard, state = live');
  check(await page.isVisible('#testBanner'), 'test-session banner visible (rule 6)');

  // wait for traffic
  await page.waitForFunction(() => document.querySelectorAll('#comments li').length >= 3 && document.querySelectorAll('#utterances li').length >= 2, null, { timeout: 40000 });
  ok('comments and utterance log fill from websocket');
  await page.waitForFunction(() => document.querySelectorAll('#queue li').length >= 1, null, { timeout: 200000 });
  ok('admin queue receives an escalation');
  const statusTexts = await page.$$eval('#comments [data-status]', (els) => els.map((e) => e.textContent));
  check(statusTexts.every((t) => !/escalated|skipped|answered|queued/.test(t)), `comment status labels in Indonesian: ${[...new Set(statusTexts)].join(', ')}`);
  await page.screenshot({ path: OUT + 'desktop-light.png', fullPage: false });

  let item = page.locator('#queue li[data-user]:not([data-user=""])').first();
  await item.locator('button[data-action=ban]').click();
  await page.waitForSelector('dialog[open]');
  check(await page.evaluate(() => document.activeElement.id) === 'dlgCancel', 'ban dialog: focus on Batal');
  await page.keyboard.press('Escape');
  await page.waitForSelector('dialog:not([open])', { state: 'attached' });
  ok('ban dialog: Escape closes without action');
  await item.locator('button[data-action=ban]').click();
  await page.click('#dlgOk');
  await page.waitForFunction(() => document.getElementById('announce').textContent.includes('diblokir'), null, { timeout: 5000 });
  ok('Blokir after confirm: announced "diblokir"');

  // queue item: answer
  const first = page.locator('#queue li').first();
  const name = await first.getAttribute('data-name');
  const banBtn = await first.locator('button[data-action=ban]').count();
  check(banBtn === 1, 'queue item from websocket has Blokir button (user_id carried)');
  await first.locator('input').fill('Untuk pertanyaan itu admin cek dulu ya kak.');
  await first.locator('button[type=submit]').click();
  await page.waitForFunction((n) => ![...document.querySelectorAll('#queue li')].some((li) => li.dataset.name === n && li.querySelector('input').value), name, { timeout: 5000 });
  await page.waitForFunction(() => [...document.querySelectorAll('#utterances li')].some((li) => li.textContent.includes('admin cek dulu')), null, { timeout: 40000 });
  ok(`Ucapkan jawaban: item for ${name} left the queue and the text appears in the AI log as "teks admin"`);

  // ensure another queue item for ignore and ban
  await page.waitForFunction(() => document.querySelectorAll('#queue li').length >= 1, null, { timeout: 200000 });
  item = page.locator('#queue li').first(); let id = await item.getAttribute('data-id');
  await item.locator('button[data-action=ignore]').click();
  await page.waitForFunction((i) => !document.getElementById('e' + i), id, { timeout: 5000 });
  ok('Abaikan removes the item');

  // manual takeover
  await page.fill('#manualText', 'Halo semua, admin di sini, terima kasih sudah mampir.');
  await page.click('#sayBtn');
  await page.waitForFunction(() => [...document.querySelectorAll('#utterances li')].some((li) => li.textContent.includes('admin di sini')), null, { timeout: 40000 });
  ok('Ucapkan sekarang: manual text spoken and logged');

  // pause / resume
  await page.click('#pauseBtn');
  await page.waitForFunction(() => document.getElementById('state').dataset.state === 'paused');
  check(await page.textContent('#pauseBtn') === 'Lanjutkan', 'Jeda: state Dijeda, button becomes Lanjutkan');
  await page.waitForTimeout(6000);
  check(await page.evaluate(() => document.getElementById('state').dataset.state) === 'paused', 'paused state survives metric events and polling (6 s)');
  await page.click('#pauseBtn');
  await page.waitForFunction(() => document.getElementById('state').dataset.state === 'live');
  ok('Lanjutkan: back to live');

  // nav anchors
  for (const h of ['#komentar', '#ucapan', '#laporan', '#antrian']) {
    await page.click(`nav a[href="${h}"]`);
    check(await page.evaluate((x) => location.hash === x && !!document.querySelector(x), h), `nav link ${h} has a real target`);
    await page.waitForTimeout(700);
  }

  // report
  await page.click('#reportBtn');
  await page.waitForSelector('#report dl.summary');
  ok('Muat laporan renders summary' + (await page.locator('#report table').count() ? ' and hourly table' : ' (no hourly rows yet, empty message shown)'));
  const csvHref = await page.getAttribute('#csvLink', 'href');
  const csv = await page.evaluate(async (h) => { const r = await fetch(h); return [r.status, (await r.text()).split('\n')[0]]; }, csvHref);
  check(csv[0] === 200, `Unduh CSV link ${csvHref} returns 200 (${csv[1].slice(0, 60)})`);
  await page.locator('#laporan').screenshot({ path: OUT + 'report.png' });

  // keyboard: tab through header controls, focus outline visible
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.focus('#pauseBtn');
  await page.keyboard.press('Tab');
  check(await page.evaluate(() => document.activeElement.id) === 'stopBtn', 'Tab order: Jeda then Stop darurat');
  const outline = await page.evaluate(() => getComputedStyle(document.activeElement).outlineStyle + ' ' + getComputedStyle(document.activeElement).outlineWidth);
  check(/^solid [2-9]px/.test(outline), `focus-visible outline on keyboard focus: ${outline}`);
  const cursors = await page.$$eval('button:not(:disabled), a[href]', (els) => els.filter((e) => getComputedStyle(e).cursor !== 'pointer').map((e) => e.id || e.textContent));
  check(cursors.length === 0, `every enabled button/link has cursor:pointer (${cursors.join(',') || 'all'})`);
  const small = await page.$$eval('button, nav a, input, textarea, .btn', (els) => els.filter((e) => e.offsetParent && e.getBoundingClientRect().height < 44).map((e) => e.id || e.textContent));
  check(small.length === 0, `tap targets >= 44px tall (${small.join(',') || 'all'})`);
  const h1 = await page.$$eval('h1', (e) => e.filter((x) => x.offsetParent).length);
  check(h1 === 1, 'one visible h1');
  const lm = await page.evaluate(() => ['header', 'nav', 'main', 'footer'].filter((t) => document.querySelector(t)).join(','));
  check(lm === 'header,nav,main,footer', 'landmarks present: ' + lm);
  const unlabeled = await page.$$eval('input, textarea', (els) => els.filter((e) => !(e.labels && e.labels.length)).map((e) => e.id));
  check(unlabeled.length === 0, 'every field has a <label>');

  /* theme toggle removed: house style is light only */
  // mobile
  const m = await browser.newContext({ ...devices['iPhone 13'] });
  const mp = await m.newPage();
  mp.on('console', (msg) => { if (msg.type() === 'error') errors.push('mobile ' + msg.text()); });
  await m.addCookies(await ctx.cookies());
  await mp.goto(URL);
  await mp.waitForSelector('#app:not([hidden])');
  await mp.waitForTimeout(3000);
  check(await overflow(mp) <= 0, `mobile 390px: no horizontal overflow (${await overflow(mp)}px)`);
  check(await mp.isVisible('#stopBtnM') && await mp.isVisible('#pauseBtnM'), 'mobile: Jeda and Stop darurat visible in fixed bottom bar');
  await mp.screenshot({ path: OUT + 'mobile.png' });
  await mp.click('#menuBtn');
  await mp.waitForTimeout(300);
  check(await mp.getAttribute('#menuBtn', 'aria-expanded') === 'true' && await mp.isVisible('nav a[href="#laporan"]'), 'mobile: menu button opens the sidebar (aria-expanded=true)');
  await mp.screenshot({ path: OUT + 'mobile-menu.png' });
  await mp.keyboard.press('Escape');
  await mp.waitForTimeout(300);
  check(await mp.evaluate(() => document.activeElement.id) === 'menuBtn' && !(await mp.isVisible('nav a[href="#laporan"]')), 'mobile: Escape closes the sidebar and returns focus to the menu button');
  await mp.click('#menuBtn'); await mp.waitForTimeout(300);
  await mp.click('nav a[href="#laporan"]');
  await mp.click('#reportBtn');
  await mp.waitForSelector('#report dl.summary');
  check(await overflow(mp) <= 0, `mobile: report does not widen the page (${await overflow(mp)}px)`);
  await mp.screenshot({ path: OUT + 'mobile-report.png' });
  // narrow 320 + zoomed text
  await mp.setViewportSize({ width: 320, height: 640 });
  await mp.evaluate(() => { document.documentElement.style.fontSize = '200%'; });
  await mp.waitForTimeout(300);
  check(await overflow(mp) <= 0, `320px with 200% text: no horizontal overflow (${await overflow(mp)}px)`);
  await mp.screenshot({ path: OUT + 'zoom200.png' });
  await m.close();

  // emergency stop last
  await page.click('#stopBtn');
  await page.waitForSelector('dialog[open]');
  await page.click('#dlgOk');
  await page.waitForFunction(() => document.getElementById('state').dataset.state === 'stopped', null, { timeout: 10000 });
  check(await page.isDisabled('#stopBtn') && await page.isDisabled('#pauseBtn') && await page.isDisabled('#sayBtn'), 'Stop darurat: state Berhenti, controls disabled');
  check((await page.textContent('#notices')).includes('Live berhenti'), 'stop reason shown as notice');
  await page.screenshot({ path: OUT + 'stopped.png' });

  await page.click('#logoutBtn');
  await page.waitForSelector('#login:not([hidden])');
  ok('Keluar returns to login');

  const extra = errors.slice(errBefore).filter((e) => !e.includes('401'));
  check(extra.length === 0, 'no console errors after login: ' + (extra.join(' | ') || 'none'));
  log.push('console errors total (incl. expected 401 from the deliberate wrong password): ' + JSON.stringify(errors));
  console.log(log.join('\n'));
  await browser.close();
})().catch((e) => { console.log(log.join('\n')); console.error('SCRIPT ERROR', e); process.exit(1); });
