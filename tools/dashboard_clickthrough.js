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

// Bandingkan dengan lebar layar perangkat: kalau isi lebih lebar, browser ponsel memperkecil halaman dan innerWidth ikut membesar.
async function overflow(page) { return page.evaluate(() => Math.max(document.documentElement.scrollWidth, window.innerWidth) - Math.round(visualViewport.width * visualViewport.scale)); }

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
  check(await page.evaluate(() => document.activeElement.id) === 'user', 'login: focus starts in username field');
  check(await page.locator('label[for=pw]').isVisible() && await page.locator('label[for=user]').isVisible(), 'login: visible labels for username and password');
  await page.screenshot({ path: OUT + 'login.png' });

  // wrong password via keyboard Enter
  await page.keyboard.type('admin');
  await page.keyboard.press('Tab');
  await page.keyboard.type('salah');
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => document.getElementById('loginErr').textContent.length > 0, null, { timeout: 5000 });
  check((await page.textContent('#loginErr')).includes('password salah'), 'login: wrong password shows text error');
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

  // layar live dan pemilih karakter
  await page.waitForSelector('#pvImg:not([hidden])', { timeout: 15000 });
  const f1 = await page.getAttribute('#pvImg', 'src'); await page.waitForTimeout(1500);
  check(f1 !== await page.getAttribute('#pvImg', 'src'), 'Layar live: picture keeps updating');
  await page.waitForFunction(() => document.getElementById('nowText').textContent.length > 5, null, { timeout: 30000 });
  ok(`Sedang dikerjakan AI: shows "${await page.textContent('#nowState')}" and the sentence being spoken`);
  await page.click('#pvBig');
  await page.waitForSelector('#bigImg:not([hidden])');
  await page.click('#screenDlg [data-close]');
  ok('Perbesar opens the large screen and Tutup closes it');
  await page.click('.nav a[href="#pengaturan"]');
  await page.waitForFunction(() => document.querySelectorAll('.char').length === 4);
  await page.check('input[name=castMode][value=manual]');
  await page.check('input[name=castSize][value="2"]');
  await page.click('.char:has(input:not(:checked))');
  const pair = await page.$$eval('.char:has(input:checked)', (e) => e.map((x) => x.querySelector('input').value));
  await page.click('#chSave');
  await page.click('#dlgOk');
  await page.waitForFunction(() => /^Sedang live: \w+ dan \w+$/.test(document.getElementById('chNow').textContent), null, { timeout: 15000 });
  const now = (await page.textContent('#chNow')).toLowerCase();
  check(pair.length === 2 && pair.every((id) => now.includes(id)), `Karakter host: the chosen pair is on air (${pair})`);
  ok('Karakter host: 4 women, switching to a pair during live asks for confirmation and is applied');
  await page.setInputFiles('#demoFile', { name: 'kuku.png', mimeType: 'image/png', buffer: await page.screenshot() });
  await page.fill('#demoText', 'Oleskan lem tipis di kuku.');
  await page.click('#demoAdd');
  await page.waitForFunction(() => { const i = document.querySelector('.steps img'); i?.scrollIntoView(); return i?.naturalWidth > 0; }, null, { timeout: 15000 });
  ok('Demo produk: a step with a photo is uploaded and previewed');
  await page.click('.steps button');
  await page.click('#dlgOk');
  await page.waitForFunction(() => !document.querySelector('.steps li'), null, { timeout: 10000 });
  ok('Demo produk: the step can be removed');
  await page.click('.nav a[href="#live"]');

  // pages: each sidebar link shows exactly one view, header title follows, Back returns
  for (const [h, title] of [['#pesanan', 'Pesanan & resi'], ['#retur', 'Retur'], ['#stok', 'Stok'], ['#performa', 'Performa toko'], ['#laba', 'Laba bersih'], ['#iklan', 'Iklan'], ['#kalkulator', 'Kalkulator'], ['#pengaturan', 'Pengaturan'], ['#akun', 'Akun dan pengguna'], ['#live', 'Pantau live'], ['#laporan', 'Laporan live']]) {
    await page.click(`.top a[href="${h}"][data-view]`);
    await page.waitForFunction((t) => document.getElementById('viewTitle').textContent === t, title, { timeout: 3000 }).catch(() => {});
    const st = await page.evaluate(() => ({ shown: [...document.querySelectorAll('.view')].filter((v) => !v.hidden).map((v) => v.id),
      cur: document.querySelector('.top a[aria-current=page]')?.getAttribute('href'), title: document.getElementById('viewTitle').textContent }));
    check(st.shown.length === 1 && st.shown[0] === 'v-' + h.slice(1) && st.cur === h && st.title === title, `page ${h}: one view shown, menu marked, title "${st.title}"`);
  }
  await page.goBack();
  check(await page.evaluate(() => !document.getElementById('v-live').hidden), 'browser Back returns to the previous page (Pantau live)');
  await page.goForward();

  // report
  await page.click('#reportBtn');
  await page.waitForSelector('#report dl.summary');
  ok('Muat laporan renders summary' + (await page.locator('#report table').count() ? ' and hourly table' : ' (no hourly rows yet, empty message shown)'));
  const csvHref = await page.getAttribute('#csvLink', 'href');
  const csv = await page.evaluate(async (h) => { const r = await fetch(h); return [r.status, (await r.text()).split('\n')[0]]; }, csvHref);
  check(csv[0] === 200, `Unduh CSV link ${csvHref} returns 200 (${csv[1].slice(0, 60)})`);
  await page.screenshot({ path: OUT + 'report.png' });

  // accounts (owner): add an admin piket through the dialog
  await page.click('.ucard');
  await page.waitForSelector('#users li');
  check(await page.isVisible('#addUserBtn') && await page.isVisible('#audit'), 'owner sees Pengguna dashboard and Aktivitas admin');
  await page.click('#addUserBtn');
  await page.waitForSelector('#userDlg[open]');
  check(await page.evaluate(() => document.activeElement.id) === 'uName', 'add-account dialog: focus in first field');
  await page.fill('#uName', 'Rina Malam'); await page.fill('#uUser', 'rina'); await page.fill('#uPw', 'pendek');
  await page.click('#userSave');
  check((await page.textContent('#userErr')).includes('minimal 10'), 'add-account dialog: short password shows an error in the dialog');
  await page.fill('#uPw', 'piket-malam-01');
  await page.click('#userSave');
  await page.waitForSelector('#userDlg:not([open])', { state: 'attached' });
  await page.waitForFunction(() => document.getElementById('users').textContent.includes('Rina Malam'));
  ok('owner adds account "rina" (Admin piket) and it appears in the list');
  await page.screenshot({ path: OUT + 'accounts.png', fullPage: true });

  const pc = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const pp = await pc.newPage();
  await pp.goto(URL + '#akun');
  await pp.fill('#user', 'rina'); await pp.fill('#pw', 'piket-malam-01'); await pp.press('#pw', 'Enter');
  await pp.waitForSelector('#app:not([hidden])');
  await pp.waitForTimeout(500);
  check(await pp.isVisible('#notOwner') && !(await pp.isVisible('#addUserBtn')) && !(await pp.isVisible('#audit')),
    'admin piket: own account only, no user list or activity log');
  check((await pp.textContent('#viewTitle')) === 'Akun saya', 'admin piket: menu says "Akun saya"');
  await pp.click('.nav a[href="#pengaturan"]');
  await pp.waitForTimeout(500);
  check(!(await pp.isVisible('#connectShopee')) && !(await pp.isVisible('#connectTiktok')) && !(await pp.isVisible('#addShop')) && await pp.isVisible('#shopsNotOwner'), 'admin piket: no Hubungkan toko buttons');
  check(await pp.evaluate(async () => (await fetch('/api/users')).status) === 403, 'admin piket: /api/users answers 403');
  await pc.close();

  // Super Admin 1: hanya pesanan, desktop dan ponsel
  await page.click('#addUserBtn');
  await page.waitForSelector('#userDlg[open]');
  await page.fill('#uName', 'Budi Gudang'); await page.fill('#uUser', 'packing'); await page.fill('#uPw', 'tim-packing-01');
  await page.check('#userForm input[name=role][value=packing]');
  await page.screenshot({ path: OUT + 'packing-dialog.png' });
  await page.click('#userSave');
  await page.waitForFunction(() => document.getElementById('users').textContent.includes('Super Admin 1'));
  for (const [name, viewport] of [['desktop', { width: 1280, height: 800 }], ['mobile', { width: 390, height: 844 }]]) {
    const kc = await browser.newContext({ viewport });
    const kp = await kc.newPage();
    const refused = [];
    kp.on('response', (r) => { if (r.status() === 403) refused.push(r.url()); });
    kp.on('pageerror', (e) => refused.push('error ' + e.message));
    await kp.goto(URL + '#pengaturan');
    await kp.fill('#user', 'packing'); await kp.fill('#pw', 'tim-packing-01'); await kp.press('#pw', 'Enter');
    await kp.waitForSelector('#app:not([hidden])');
    await kp.waitForTimeout(6000);
    check(await kp.isVisible('#v-pesanan') && !(await kp.isVisible('#v-pengaturan')), `packing ${name}: opens Pesanan even from #pengaturan`);
    const menu = await kp.evaluate(() => [...document.querySelectorAll('a[data-view]')].filter((a) => a.offsetParent || a.getClientRects().length).map((a) => a.dataset.view).join());
    check(menu === (name === 'desktop' ? 'pesanan' : ''), `packing ${name}: menu only shows "${menu}"`);
    check(!(await kp.isVisible('#stopBtn')) && !(await kp.isVisible('#state')), `packing ${name}: no live controls`);
    check((await kp.getAttribute('.stages button[aria-pressed=true]', 'data-stage')) === 'kirim', `packing ${name}: starts at Perlu dikirim`);
    check(refused.length === 0, `packing ${name}: page asks for nothing it may not see (${refused.join(' ') || 'none'})`);
    await kp.screenshot({ path: OUT + `packing-${name}.png` });
    await kp.evaluate(() => { location.hash = '#akun'; });
    await kp.waitForTimeout(300);
    check(await kp.isVisible('#v-pesanan') && !(await kp.isVisible('#v-akun')), `packing ${name}: #akun stays on Pesanan`);
    const out = kp.locator('[data-action=logout]:visible');
    check(await out.count() === 1, `packing ${name}: exactly one Keluar button`);
    await out.click();
    await kp.waitForSelector('#login:not([hidden])');
    ok(`packing ${name}: Keluar returns to login`);
    await kc.close();
  }
  await page.click('#auditBtn');
  await page.waitForFunction(() => document.getElementById('audit').textContent.includes('rina'));
  ok('activity log shows rina logging in');
  await page.click('.nav a[href="#live"]');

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
  const lm = await page.evaluate(() => ['header', 'nav', 'main'].filter((t) => document.querySelector(t)).join(','));
  check(lm === 'header,nav,main', 'landmarks present: ' + lm);
  const unlabeled = await page.$$eval('input, textarea', (els) => els.filter((e) => !(e.labels && e.labels.length)).map((e) => e.id));
  check(unlabeled.length === 0, 'every field has a <label>');

  await page.click('.top [data-action=theme]');
  const dark = await page.evaluate(() => [document.documentElement.dataset.theme, getComputedStyle(document.body).color, localStorage.getItem('tema')]);
  check(dark[0] === 'dark' && dark[2] === 'dark', `dark mode switches on and is remembered (${dark.join(', ')})`);
  await page.screenshot({ path: OUT + 'desktop-dark.png' });
  await page.click('.top [data-action=theme]');
  // mobile
  const m = await browser.newContext({ ...devices['iPhone 13'] });
  const mp = await m.newPage();
  mp.on('console', (msg) => { if (msg.type() === 'error') errors.push('mobile ' + msg.text()); });
  await m.addCookies(await ctx.cookies());
  await mp.goto(URL);
  await mp.waitForSelector('#app:not([hidden])');
  await mp.waitForTimeout(3000);
  check(await overflow(mp) <= 0, `mobile 390px: no horizontal overflow (${await overflow(mp)}px)`);
  check(await mp.isVisible('#stopBtn') && await mp.isVisible('#pauseBtn'), 'mobile: Jeda and Stop darurat visible under the header while live');
  check(await mp.isVisible('#tabbar') && !(await mp.isVisible('.nav')), 'mobile: bottom tab bar instead of the top menu');
  await mp.screenshot({ path: OUT + 'mobile.png' });
  const tabs = await mp.$$eval('#tabbar > *', (as) => as.filter((a) => a.offsetParent).map((a) => { const r = a.getBoundingClientRect(); return [a.textContent.trim(), Math.round(r.width), Math.round(r.height)]; }));
  check(tabs.length === 5 && tabs.every(([, w, h]) => w >= 44 && h >= 44), 'mobile: 5 tabs, each at least 44x44 (' + tabs.map((t) => t.join(' ')).join(', ') + ')');
  const covered = await mp.evaluate(() => {
    window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'instant' });
    const last = document.querySelector('#v-live .foot-note').getBoundingClientRect();
    return last.bottom - document.getElementById('tabbar').getBoundingClientRect().top;
  });
  check(covered <= 0, `mobile: last line of the page is not hidden behind the tab bar (${Math.round(covered)}px)`);
  await mp.click('#tabbar a[href="#pesanan"]');
  await mp.waitForTimeout(800);
  check(await mp.evaluate(() => !document.getElementById('v-pesanan').hidden && document.querySelector('#tabbar a[aria-current=page]').getAttribute('href') === '#pesanan'), 'mobile: Pesanan tab opens the orders page');
  check(await overflow(mp) <= 0, `mobile: orders page has no horizontal overflow (${await overflow(mp)}px)`);
  await mp.screenshot({ path: OUT + 'mobile-orders.png' });
  await mp.click('#menuBtn');
  await mp.click('#menuDlg a[href="#pengaturan"]');
  await mp.waitForTimeout(500);
  check(await mp.isVisible('#addShop'), 'mobile: Pengaturan shows the connect-shop controls to the owner');
  check(await overflow(mp) <= 0, `mobile: settings page has no horizontal overflow (${await overflow(mp)}px)`);
  await mp.screenshot({ path: OUT + 'mobile-settings.png' });
  await mp.click('#menuBtn');
  await mp.click('#menuDlg a[href="#akun"]');
  await mp.waitForSelector('#users li');
  check(await overflow(mp) <= 0, `mobile: account page has no horizontal overflow (${await overflow(mp)}px)`);
  await mp.screenshot({ path: OUT + 'mobile-accounts.png' });
  await mp.click('#menuBtn');
  await mp.click('#menuDlg a[href="#laporan"]');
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

  await page.click('.top [data-action=logout]');
  await page.waitForSelector('#login:not([hidden])');
  ok('Keluar returns to login');

  const extra = errors.slice(errBefore).filter((e) => !e.includes('401'));
  check(extra.length === 0, 'no console errors after login: ' + (extra.join(' | ') || 'none'));
  log.push('console errors total (incl. expected 401 from the deliberate wrong password): ' + JSON.stringify(errors));
  console.log(log.join('\n'));
  await browser.close();
})().catch((e) => { console.log(log.join('\n')); console.error('SCRIPT ERROR', e); process.exit(1); });
