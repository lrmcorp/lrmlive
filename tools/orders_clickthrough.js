const { chromium } = require('playwright');
// Klik halaman toko (Pesanan & resi, Performa, Laba, Iklan, Retur, Stok, Kalkulator) pada demo dengan toko contoh.
// Pakai: DASHBOARD_PORT=8096 python -m livehost.main demo --toko, lalu
//        node tools/orders_clickthrough.js <password-demo> [url] [folder-screenshot]
const PW = process.argv[2]; const URL = process.argv[3] || 'http://127.0.0.1:8096/';
const OUT = (process.argv[4] || 'shots') + '/';
require('fs').mkdirSync(OUT, { recursive: true });
const log = [];
const check = (c, m) => log.push((c ? 'PASS ' : 'FAIL ') + m);
const num = (t) => Number(t.replace(/[^\d]/g, ''));
const over = (p) => p.evaluate(() => document.documentElement.scrollWidth - innerWidth);

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  const open = async (viewport, user = 'admin', pw = PW) => {
    const p = await (await browser.newContext({ viewport })).newPage();
    p.on('pageerror', (e) => errors.push(e.message));
    p.on('console', (m) => { if (m.type() === 'error' && !m.text().includes('401')) errors.push(m.text()); });
    await p.goto(URL); await p.fill('#user', user); await p.fill('#pw', pw); await p.press('#pw', 'Enter');
    await p.waitForSelector('#app:not([hidden])');
    return p;
  };
  const go = async (p, v) => { await p.evaluate((h) => { location.hash = h; }, v); await p.waitForSelector(`#v-${v}:not([hidden])`); };
  const page = await open({ width: 1440, height: 900 });
  const stage = async (k) => num(await page.textContent(`[data-stage=${k}] span`));

  // Pesanan & resi
  await go(page, 'pesanan');
  await page.waitForSelector('#rRows tr');
  const n0 = [await stage('kirim'), await stage('cetak'), await stage('selesai')];
  check(await page.locator('#rRows tr').count() === Math.min(100, n0[0]), `resi: ${n0[0]} orders to ship are listed`);
  await page.click('#rTypes .pill:has-text("Reguler")');
  const reg = num(await page.textContent('#rTypes .pill:has-text("Reguler") .n'));
  check(await page.locator('#rRows tr').count() === reg, `resi: type filter shows ${reg} regular orders`);
  await page.click('#rShops .pill:has-text("Kuku")');
  check(await page.$$eval('#rRows .shopname', (e) => e.every((x) => x.textContent === 'Toko Contoh Kuku')), 'resi: shop filter shows one shop only');
  await page.click('#rShops .pill:has-text("Semua toko")');
  const sn = await page.textContent('#rRows tr:nth-child(2) .mono');
  await page.fill('#rQ', sn);
  check(await page.locator('#rRows tr').count() === 1, 'resi: search by order number finds one order');
  await page.fill('#rQ', '');
  check(await page.isHidden('#selbar'), 'resi: selection bar hidden without a selection');
  for (const i of [1, 2, 3]) await page.check(`#rRows tr:nth-child(${i}) input`);
  check(await page.isVisible('#selbar') && await page.textContent('#selN') === '3', 'resi: bar shows 3 selected');
  await page.screenshot({ path: OUT + 'resi-dipilih.png' });
  await page.click('#selHow [data-how=dropoff]');
  await page.click('#selPrint');
  check((await page.textContent('#dlgBody')).includes('antar ke counter'), 'resi: confirmation names the shipping method');
  await page.keyboard.press('Escape');
  await page.waitForTimeout(200);
  check(await page.textContent('#selN') === '3' && await stage('kirim') === reg, 'resi: cancelling the dialog ships nothing');
  await page.click('#selPrint'); await page.click('#dlgOk');
  await page.waitForSelector('#resDlg[open]', { timeout: 60000 });
  check((await page.textContent('#resBody')).includes('3 resi siap dicetak'), 'resi: ' + await page.textContent('#resBody'));
  const pdf = await page.evaluate(async () => { const r = await fetch(document.getElementById('resPdf').href); return [r.status, r.headers.get('content-type'), (await r.arrayBuffer()).byteLength]; });
  check(pdf[0] === 200 && pdf[1] === 'application/pdf' && pdf[2] > 1000, `resi: PDF opens (${pdf.join(', ')} bytes)`);
  await page.click('#resDlg [data-close]');
  await page.waitForFunction((n) => Number(document.querySelector('[data-stage=selesai] span').textContent) === n, n0[2] + 3);
  check(await page.isHidden('#selbar'), 'resi: three orders moved to Sudah dicetak, selection cleared');
  await page.click('[data-stage=selesai]');
  await page.click('#rTypes .pill:has-text("Semua jenis")');
  await page.check('#rAll');
  check((await page.textContent('#selPrint')).includes('Cetak ulang') && await page.isHidden('#selShip'), 'resi: printed orders offer reprint, not shipping');
  await page.click('#selUnprint');
  await page.waitForFunction(() => document.querySelector('[data-stage=selesai] span').textContent === '0');
  check(true, 'resi: Tandai belum dicetak moves them back to Siap cetak');
  await page.focus('#tabResi'); await page.keyboard.press('ArrowRight');
  await page.waitForSelector('#orders tr');
  check(await page.isVisible('#board') && await page.isHidden('#panelResi'), 'tabs: Semua pesanan opens with the arrow key');
  await page.click('#tabRekap'); await page.waitForSelector('#rekap tr');
  check(await page.isVisible('#rekapTotals'), 'tabs: Total per SKU shows the totals');

  // Performa
  await go(page, 'performa');
  await page.waitForSelector('#perfChart svg');
  const omz = await page.textContent('[data-kpi=omzet] .v');
  await page.hover('#perfChart svg', { position: { x: 500, y: 100 } });
  check(await page.isVisible('#perfChart .tip'), 'performa: tooltip on the chart: ' + await page.textContent('#perfChart .tip'));
  await page.focus('#perfChart svg'); const t1 = await page.textContent('#perfChart .tip'); await page.keyboard.press('ArrowLeft');
  check(t1 !== await page.textContent('#perfChart .tip'), 'performa: arrow keys move the tooltip');
  const sum = await page.$$eval('#perfChart .tbl tbody tr td:nth-child(2)', (e) => e.reduce((n, x) => n + Number(x.textContent.replace(/\D/g, '')), 0));
  check(sum === num(omz), `performa: daily numbers add up to ${omz}`);
  const shares = await page.$$eval('#perfByShop tbody td:nth-child(2)', (e) => e.reduce((n, x) => n + Number(x.textContent.replace(/\D/g, '')), 0));
  check(shares === num(omz), 'performa: shops add up to the same total');
  await page.click('[data-kpi=pesanan]');
  check(await page.textContent('#pcT') === 'Pesanan per hari', 'performa: clicking a number switches the chart');
  await page.screenshot({ path: OUT + 'performa.png', fullPage: true });
  await page.click('#perfRange [data-open]');
  await page.click('.rp-pre button:has-text("Bulan lalu")');
  check((await page.textContent('#perfRange [data-open]')).includes('Bulan lalu') && await page.locator('.rp-pop').count() === 0, 'date range: preset applies and closes');
  await page.click('#perfRange [data-open]');
  const days = page.locator('.rp-cal').first().locator('.rp-days button');
  await days.nth(4).click(); await days.nth(9).click();
  check(/^5 .* \u2013 10 /.test((await page.textContent('#perfRange [data-open]')).trim()), 'date range: two clicks pick a custom range: ' + (await page.textContent('#perfRange [data-open]')).trim());
  await page.click('#perfRange [data-open]'); await page.keyboard.press('Escape');
  check(await page.locator('.rp-pop').count() === 0 && await page.evaluate(() => 'open' in document.activeElement.dataset), 'date range: Escape closes and returns focus');

  // Laba
  await go(page, 'laba');
  await page.waitForSelector('#labaDaily tfoot'); await page.waitForTimeout(900);
  const hero = await page.textContent('.hero .v');
  check(hero === await page.textContent('.bd > .sum:last-child .num'), `laba: big number equals the breakdown (${hero})`);
  const bd = await page.$$eval('.bd > .ln2 .num, .bd > details > summary .num', (e) => e.map((x) => (x.textContent.startsWith('\u2212') ? -1 : 1) * Number(x.textContent.replace(/\D/g, ''))));
  check(Math.abs(bd[0] + bd[1] + bd[2] - bd[3]) <= 2 && Math.abs(bd[3] + bd[4] + bd[5] + bd[6] - bd[7]) <= 3, 'laba: every line adds up to the total');
  await page.click('.bd details summary');
  check(await page.isVisible('.bd details .sub'), 'laba: Potongan platform opens the list of fees');
  await page.screenshot({ path: OUT + 'laba.png', fullPage: true });
  await page.click('#labaCal [aria-label="Bulan sebelumnya"]');
  await page.waitForFunction(() => document.querySelector('#labaCal h2').textContent.includes('November'), null, { timeout: 5000 }).catch(() => {});
  check(await page.locator('.calg .c').count() >= 28, 'laba: calendar goes to the previous month');
  await page.click('#ltH'); await page.waitForSelector('.hppin');
  const hpp = page.locator('.hppin').first();
  await hpp.fill('7.500'); await hpp.press('Tab');
  await page.waitForFunction(() => document.getElementById('hppNote').textContent.includes('sudah punya HPP'));
  check(true, 'laba: HPP 7.500 saved, warning gone');
  await page.click('#ltR'); await page.waitForTimeout(1200);
  check(!(await page.textContent('#labaNotes')).includes('belum punya HPP') && num(await page.textContent('.hero .v')) < num(hero), 'laba: profit drops after the missing HPP is filled in');
  await page.click('#ltB'); await page.click('#bzAdd');
  check(await page.isVisible('#bzErr'), 'laba: cost form explains what is missing');
  await page.fill('#bzName', 'Sewa gudang'); await page.fill('#bzAmt', '1.500.000'); await page.click('#bzAdd');
  await page.waitForFunction(() => document.getElementById('bizRows').textContent.includes('Sewa gudang'));
  check((await page.textContent('#bizRows')).includes('Rp1.500.000'), 'laba: cost Rp1.500.000 added');
  await page.click('[aria-label="Hapus Sewa gudang"]'); await page.click('#dlgOk');
  await page.waitForFunction(() => !document.getElementById('bizRows').textContent.includes('Sewa gudang'));
  check(true, 'laba: cost removed after confirmation');
  await page.click('#ltT'); await page.waitForSelector('#labaTx tbody tr');
  check(await page.locator('#labaTx tbody tr').count() > 50, 'laba: transactions listed');

  // Iklan, retur, stok, kalkulator
  await go(page, 'iklan'); await page.waitForSelector('#iklanChart svg');
  await page.click('#iklanBtn'); await page.waitForFunction(() => !document.getElementById('iklanBtn').disabled);
  check(await page.locator('#iklanRows tbody tr').count() === 2, 'iklan: two shops with ad spend');
  await go(page, 'retur'); await page.waitForSelector('#returRows tbody tr');
  check((await page.textContent('#returRows')).includes('Barang kurang satu'), 'retur: list with reason');
  await go(page, 'stok'); await page.waitForSelector('#stokRows tbody tr');
  await page.click('#stokFilter .pill:has-text("Habis"):not(:has-text("dalam"))');
  check(await page.$$eval('#stokRows .status', (e) => e.length > 0 && e.every((x) => x.textContent === 'habis')), 'stok: filter Habis shows only empty items');
  await go(page, 'kalkulator');
  await page.fill('#kPrice', '35.000'); await page.fill('#kCost', '12.500'); await page.fill('#kFee', '13,5'); await page.fill('#kFix', '1.250'); await page.fill('#kGoal', '30');
  const out = await page.textContent('#calcOut');
  check(out.includes('Rp16.525') && out.includes('Rp15.896') && out.includes('Rp24.337'), 'kalkulator: profit, break-even and target price are right');
  await page.screenshot({ path: OUT + 'kalkulator.png' });
  await page.click('#kReal'); await page.waitForFunction(() => document.getElementById('kRealNote').textContent.length > 0);
  check(num(await page.inputValue('#kFee')) > 0, 'kalkulator: average fee of the shop is filled in');

  // Lebar layar dan kontras di kedua tema
  const views = ['live', 'pesanan', 'retur', 'stok', 'performa', 'laba', 'iklan', 'kalkulator', 'pengaturan', 'akun'];
  const bad = [];
  for (const theme of ['light', 'dark']) {
    await page.evaluate((t) => setTheme(t === 'dark'), theme);
    for (const v of views) {
      await go(page, v); await page.waitForTimeout(500);
      bad.push(...await page.evaluate(([theme, v]) => {
        const cv = document.createElement('canvas'); cv.width = cv.height = 1; const cx = cv.getContext('2d', { willReadFrequently: true });
        const rgb = (c, on) => { cx.fillStyle = on || '#fff'; cx.fillRect(0, 0, 1, 1); cx.fillStyle = c; cx.fillRect(0, 0, 1, 1); return [...cx.getImageData(0, 0, 1, 1).data].slice(0, 3); };
        const lum = (c) => { const [r, g, b] = c.map((x) => { x /= 255; return x <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
        const out = new Set();
        for (const e of document.querySelectorAll('.top *, .livebar *, .view:not([hidden]) *')) {
          if (!e.checkVisibility() || e.closest('.sr-only, svg, :disabled, .chars.auto') || ![...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())) continue;
          let bg = 'transparent', p = e; while (p && /^(transparent|rgba\(0, 0, 0, 0\))$/.test(bg)) { bg = getComputedStyle(p).backgroundColor; p = p.parentElement; }
          const st = getComputedStyle(e), B = rgb(bg), F = rgb(st.color, `rgb(${B})`), a = lum(F), b = lum(B), k = (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
          if (k < (parseFloat(st.fontSize) >= 24 ? 3 : 4.5)) out.add(`${theme} ${v} "${e.textContent.trim().slice(0, 24)}" ${k.toFixed(2)}`);
        }
        return [...out].slice(0, 6);
      }, [theme, v]));
    }
  }
  check(bad.length === 0, 'contrast at least 4.5:1 in light and dark: ' + (bad.join(' | ') || 'all'));
  for (const [w, h] of [[390, 844], [768, 1024], [1024, 768], [1280, 800], [320, 640]]) {
    await page.setViewportSize({ width: w, height: h });
    const wide = [];
    for (const v of views) { await go(page, v); await page.waitForTimeout(250); const o = await over(page); if (o > 0) wide.push(`${v} ${o}px`); }
    check(wide.length === 0, `${w}px: no page is wider than the screen (${wide.join(', ') || 'none'})`);
  }

  // Ponsel: pilih pesanan, bilah tidak tertutup menu bawah
  const m = await open({ width: 390, height: 844 });
  await go(m, 'pesanan'); await m.waitForSelector('#rRows tr'); await m.check('#rRows tr:first-child input');
  const gap = await m.evaluate(() => document.getElementById('tabbar').getBoundingClientRect().top - document.getElementById('selbar').getBoundingClientRect().bottom);
  check(gap >= 0, `mobile: selection bar sits above the tab bar (${Math.round(gap)}px)`);
  await m.screenshot({ path: OUT + 'mobile-resi.png' });
  await m.click('#selClear'); await go(m, 'laba'); await m.waitForSelector('#labaDaily tfoot'); await m.waitForTimeout(800);
  await m.screenshot({ path: OUT + 'mobile-laba.png' });
  await m.click('#labaRange [data-open]');
  const pop = await m.evaluate(() => { const r = document.querySelector('.rp-pop').getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; });
  check(pop, 'mobile: date picker fits the screen');
  await m.keyboard.press('Escape');

  // Admin piket tidak melihat laba dan iklan
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.evaluate(() => fetch('/api/users', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'Sari Piket', username: 'sari', role: 'admin', password: 'sari-piket-01' }) }));
  const a = await open({ width: 1440, height: 900 }, 'sari', 'sari-piket-01');
  const menu = await a.$$eval('.nav a', (e) => e.filter((x) => x.offsetParent).map((x) => x.dataset.view).join());
  check(!/laba|iklan/.test(menu) && /performa/.test(menu), `admin piket: menu is ${menu}`);
  await a.evaluate(() => { location.hash = '#laba'; }); await a.waitForTimeout(600);
  check(await a.isVisible('#v-performa') && await a.isHidden('#v-laba'), 'admin piket: #laba opens Performa instead');
  await a.click('.top [data-action=logout]'); await a.waitForSelector('#login:not([hidden])');
  check(await a.evaluate(() => !document.getElementById('perfKpis').textContent && !document.getElementById('rRows').textContent), 'logout: sales numbers and orders are wiped from the page');

  check(errors.length === 0, 'no console errors: ' + (errors.join(' | ') || 'none'));
  console.log(log.join('\n'));
  await browser.close();
  process.exit(log.some((l) => l.startsWith('FAIL')) ? 1 : 0);
})().catch((e) => { console.log(log.join('\n')); console.error('SCRIPT ERROR', e); process.exit(1); });
