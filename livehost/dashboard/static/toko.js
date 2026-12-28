// Halaman toko: Pesanan & resi, Performa, Laba, Iklan, Retur, Stok, Kalkulator, mode gelap, dan menu.
// Fungsi dasar ($, el, api, chip, fmtRp, notify, busy, confirmAction) ada di index.html. Teks pembeli hanya lewat textContent.
"use strict";

const icon = (name) => {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  for (const [k, v] of [["class", "hi"], ["fill", "none"], ["stroke", "currentColor"], ["stroke-width", "2"], ["aria-hidden", "true"]]) s.setAttribute(k, v);
  const u = document.createElementNS("http://www.w3.org/2000/svg", "use"); u.setAttribute("href", "#i-" + name); s.append(u);
  return s;
};
const sv = (tag, attrs, ...kids) => {
  const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
  n.append(...kids); return n;
};
const minus = (n) => (n > 0 ? "\u2212" : n < 0 ? "+" : "") + fmtRp(Math.abs(n));
const rp = (n) => (n < 0 ? "\u2212" : "") + fmtRp(Math.abs(n));
const dec = (n, d = 2) => n == null ? "-" : n.toLocaleString("id-ID", {minimumFractionDigits: d, maximumFractionDigits: d});
const pct = (n) => n == null ? "-" : n.toLocaleString("id-ID", {maximumFractionDigits: 1}) + "%";
const shortRp = (n) => { const a = Math.abs(n), s = n < 0 ? "\u2212" : "", f = (x) => x.toLocaleString("id-ID", {maximumFractionDigits: 1});
  return s + (a >= 1e9 ? f(a / 1e9) + " M" : a >= 1e6 ? f(a / 1e6) + " jt" : a >= 1e3 ? f(a / 1e3) + " rb" : f(a)); };
const qs = (o) => new URLSearchParams(Object.entries(o).filter(([, v]) => v)).toString();

// Tanggal: teks YYYY-MM-DD dalam WIB, dihitung sebagai UTC supaya zona waktu perangkat tidak menggeser hari.
const today = () => new Date().toLocaleDateString("en-CA", {timeZone: TZ});
const dObj = (s) => new Date(s + "T00:00:00Z");
const addDays = (s, n) => new Date(dObj(s).getTime() + n * 864e5).toISOString().slice(0, 10);
const dayCount = (a, b) => Math.round((dObj(b) - dObj(a)) / 864e5) + 1;
const fmtDay = (s, o = {day: "numeric", month: "short", year: "numeric"}) => dObj(s).toLocaleDateString("id-ID", {...o, timeZone: "UTC"});
const spanText = (a, b) => a === b ? fmtDay(a) : `${fmtDay(a)} \u2013 ${fmtDay(b)}`;
const monthEnd = (m) => { const [y, mo] = m.split("-").map(Number); return new Date(Date.UTC(y, mo, 0)).toISOString().slice(0, 10); };
const addMonth = (m, n) => { const [y, mo] = m.split("-").map(Number); return new Date(Date.UTC(y, mo - 1 + n, 1)).toISOString().slice(0, 7); };
const PRESETS = [["Hari ini", () => [today(), today()]], ["Kemarin", () => [addDays(today(), -1), addDays(today(), -1)]],
  ["Minggu ini", () => [addDays(today(), -((dObj(today()).getUTCDay() + 6) % 7)), today()]], ["Bulan ini", () => [today().slice(0, 7) + "-01", today()]],
  ["7 hari terakhir", () => [addDays(today(), -6), today()]], ["14 hari terakhir", () => [addDays(today(), -13), today()]],
  ["30 hari terakhir", () => [addDays(today(), -29), today()]],
  ["Bulan lalu", () => { const m = addMonth(today().slice(0, 7), -1); return [m + "-01", monthEnd(m)]; }]];
const presetOf = (a, b) => PRESETS.find(([, f]) => { const [x, y] = f(); return x === a && y === b; })?.[0];
const MAX_DAYS = 366;

function rangePicker(box, state, quick, onChange) {
  const def = [state.from, state.to];
  let pop = null, pick = null, month = null;
  const close = (focus) => { pop?.remove(); pop = pick = null; draw(); if (focus) box.querySelector("[data-open]").focus(); };
  const set = (a, b) => { state.from = a; state.to = b; close(true); onChange(); };
  function draw() {
    const kids = quick.map((name) => {
      const b = el("button", {type: "button", class: "pill", textContent: name.replace(" terakhir", ""), "aria-pressed": String(presetOf(state.from, state.to) === name)});
      b.onclick = () => set(...PRESETS.find((p) => p[0] === name)[1]());
      return b;
    });
    const name = presetOf(state.from, state.to);
    const open = el("button", {type: "button", class: "pill", "data-open": "1", "aria-haspopup": "dialog", "aria-expanded": String(!!pop)},
      icon("calendar"), spanText(state.from, state.to), name && !quick.includes(name) ? el("span", {class: "n", textContent: "\u00b7 " + name}) : null);
    open.onclick = () => pop ? close(true) : openPop();
    box.replaceChildren(...kids, open, ...(pop ? [pop] : []));
  }
  function openPop() {
    pop = el("div", {class: "rp-pop", role: "dialog", "aria-label": "Pilih rentang tanggal"});
    month = addMonth(state.to.slice(0, 7), -1); draw(); fill();
    pop.querySelector(".rp-pre button").focus();
  }
  function cal(m, first) {
    const max = today(), start = m + "-01", lead = dObj(start).getUTCDay(), n = Number(monthEnd(m).slice(8));
    const [a, b] = pick ? [pick, pick] : [state.from, state.to];
    const nav = (n2, label, sym, off) => { const x = el("button", {type: "button", class: "rp-nav", "aria-label": label, textContent: sym, disabled: off});
      x.onclick = () => { month = addMonth(month, n2); fill(); pop.querySelector(`[aria-label="${label}"]:not(:disabled)`)?.focus(); }; return x; };
    const days = el("div", {class: "rp-days"}, ...["M", "S", "S", "R", "K", "J", "S"].map((t) => el("span", {textContent: t, "aria-hidden": "true"})),
      ...Array.from({length: lead}, () => el("span")));
    for (let i = 1; i <= n; i++) {
      const d = `${m}-${String(i).padStart(2, "0")}`;
      const x = el("button", {type: "button", textContent: i, "aria-label": fmtDay(d, {day: "numeric", month: "long", year: "numeric"}), disabled: d > max,
        class: d === a ? "a" : d === b ? "b" : d > a && d < b ? "in" : "", "aria-pressed": String(d >= a && d <= b)});
      x.onclick = () => {
        if (!pick) { pick = d; fill(); pop.querySelector("button.a")?.focus(); return; }
        const [p, q] = d < pick ? [d, pick] : [pick, d];
        if (dayCount(p, q) > MAX_DAYS) { notify("Rentang tanggal maksimal 366 hari."); return; }
        set(p, q);
      };
      days.append(x);
    }
    const last = m >= today().slice(0, 7);
    const wide = matchMedia("(min-width: 1024px)").matches;
    return el("div", {class: "rp-cal"}, el("h3", {}, first ? nav(-1, "Bulan sebelumnya", "\u2039") : el("i", {class: "rp-nav"}),
      el("span", {textContent: fmtDay(start, {month: "long", year: "numeric"})}),
      !first || !wide ? nav(1, "Bulan berikutnya", "\u203a", last) : el("i", {class: "rp-nav"})), days);
  }
  function fill() {
    const wide = matchMedia("(min-width: 1024px)").matches;
    const reset = el("button", {type: "button", class: "btn ghost", textContent: "Hapus filter"});
    reset.onclick = () => set(...def);
    pop.replaceChildren(
      el("div", {class: "rp-pre"}, ...PRESETS.map(([name, f]) => { const b = el("button", {type: "button", textContent: name, "aria-pressed": String(!pick && presetOf(state.from, state.to) === name)});
        b.onclick = () => set(...f()); return b; })),
      el("div", {class: "rp-cals"}, cal(wide ? month : addMonth(month, 1), true), ...(wide ? [cal(addMonth(month, 1), false)] : [])),
      el("div", {class: "rp-foot"}, el("span", {textContent: pick ? "Pilih tanggal akhir" : `${spanText(state.from, state.to)} (${dayCount(state.from, state.to)} hari)`}),
        el("span", {class: "row"}, reset, el("span", {class: "hint", textContent: "Maks 366 hari"}))));
  }
  box.addEventListener("keydown", (e) => { if (e.key === "Escape" && pop) { e.stopPropagation(); close(true); } });
  document.addEventListener("pointerdown", (e) => { if (pop && !box.contains(e.target)) close(false); });
  draw();
  return draw;
}

// Toko: satu warna tetap per toko menurut urutan dihubungkan, sama di semua halaman.
const shopKey = (s) => `${s.platform}:${s.shop_id}`;
function shopColor(key) {
  const i = [...(ui.shops || [])].sort((a, b) => a.id - b.id).findIndex((s) => shopKey(s) === key);
  return i >= 0 && i < 8 ? `var(--c${i + 1})` : "var(--c0)";
}
const dot = (key) => { const d = el("i", {class: "dot", "aria-hidden": "true"}); d.style.setProperty("--dot", shopColor(key)); return d; };
const pill = (label, on, n, onclick, lead) => { const b = el("button", {type: "button", class: "pill", "aria-pressed": String(on)}, lead, label, n == null ? null : el("span", {class: "n", textContent: fmtNum(n)})); b.onclick = onclick; return b; };
function redraw(box, nodes) {  // gambar ulang tanpa kehilangan fokus keyboard
  const i = [...box.children].indexOf(document.activeElement);
  box.replaceChildren(...nodes);
  if (i >= 0) box.children[i]?.focus();
}
function shopPills(id, state, onChange, counts, only) {
  const list = (ui.shops || []).filter((s) => !only || s.platform === only);
  $(id).hidden = list.length < 2;
  const go = (k) => () => { state.shop = k; shopPills(id, state, onChange, counts, only); onChange(); };
  redraw($(id), [pill("Semua toko", !state.shop, counts?.[""], go("")),
    ...list.map((s) => pill(s.name || s.shop_id, state.shop === shopKey(s), counts ? counts[shopKey(s)] || 0 : null, go(shopKey(s)), dot(shopKey(s))))]);
}
const shopQ = (k) => k ? {platform: k.split(":")[0], shop: k.slice(k.indexOf(":") + 1)} : {};
const shopTag = (r) => el("span", {class: "shopname"}, dot(shopKey(r)), r.shop_name || "Tanpa toko");
const note = (text, bad, ...extra) => el("div", {class: "note-row" + (bad ? " err" : ""), role: bad ? "alert" : null}, el("p", {textContent: text}), ...extra);
const ensureShops = async () => { if (!ui.shops) await loadShop(); };
function table(cols, rows, foot, cls = "") {
  const cell = (tag, c, v) => el(tag, {class: c.num ? "num" : "", scope: tag === "th" ? "row" : null}, v);
  return el("table", {class: "grid-t " + cls}, el("thead", {}, el("tr", {}, ...cols.map((c) => el("th", {scope: "col", class: c.num ? "num" : "", textContent: c.t})))),
    el("tbody", {}, ...rows.map((r) => el("tr", {}, ...cols.map((c, i) => cell(i ? "td" : "th", c, c.f(r)))))),
    foot ? el("tfoot", {}, el("tr", {}, ...cols.map((c, i) => cell(i ? "td" : "th", c, c.s ? c.s(foot) : "")))) : null);
}
const empty = (text) => el("p", {class: "empty", textContent: text});
// Jawaban lama tidak boleh menimpa pilihan yang lebih baru.
const latest = {};
async function load(key, path, draw, errBox) {
  const n = latest[key] = (latest[key] || 0) + 1;
  try { const r = await api(path); if (n === latest[key] && ui.me) draw(r); }
  catch (e) { if (n === latest[key] && e.status !== 401) $(errBox).replaceChildren(note("Gagal memuat: " + e.message, true)); }
}
async function refreshData(btn, kinds, reload) {
  await busy($(btn), "Memperbarui...", async () => {
    const errs = [];
    for (const k of kinds) { const r = await api(`/api/data/${k}/refresh`, {method: "POST"}); errs.push(...r.errors); }
    if (errs.length) notify([...new Set(errs)].join(" ")); else announce("Data diperbarui.");
  });
  reload();
}

// ---------- Pesanan & resi
const STAGES = [["kirim", "Perlu dikirim"], ["cetak", "Siap cetak"], ["selesai", "Sudah dicetak"]];
const TYPES = [["reguler", "Reguler & Hemat", "truck"], ["instant", "Instant", "clock"], ["kargo", "Kargo", "bag"], ["", "Semua jenis"]];
const resi = {rows: null, stage: "kirim", type: "", shop: "", q: "", courier: "", sel: new Set(), show: 100, how: "pickup", max: 50};
function dueText(iso) {
  if (!iso) return ["-", false];
  const h = (new Date(iso) - Date.now()) / 36e5;
  const t = (x) => x < 1 ? `${Math.max(1, Math.round(x * 60))} menit` : x < 48 ? `${Math.floor(x)} jam` : `${Math.floor(x / 24)} hari`;
  return h < 0 ? [`lewat ${t(-h)}`, true] : [`${t(h)} lagi`, h < 6];
}
function resiMatch(r, skip = "") {
  const q = resi.q.toLowerCase();
  return (skip === "stage" || r.stage === resi.stage) && (skip === "type" || !resi.type || r.type === resi.type)
    && (skip === "shop" || !resi.shop || shopKey(r) === resi.shop) && (!resi.courier || r.carrier === resi.courier)
    && (!q || [r.order_id, r.buyer, r.tracking_number, ...r.items.flatMap((i) => [i.sku, i.name, i.variant])].some((x) => String(x || "").toLowerCase().includes(q)));
}
async function loadResi() {
  const n = latest.resi = (latest.resi || 0) + 1;
  try {
    const r = await api("/api/resi");
    if (n !== latest.resi || !ui.me) return;
    resi.rows = r.rows; resi.max = r.max; resi.capped = r.capped;
    const have = new Set(r.rows.map((x) => x.key)); for (const k of resi.sel) if (!have.has(k)) resi.sel.delete(k);
    await ensureShops(); drawResi();
  } catch (e) {
    if (n === latest.resi && e.status !== 401) { $("rsState").className = "empty error"; $("rsState").hidden = false; $("rsState").textContent = "Gagal memuat pesanan: " + e.message; }
  }
}
function resiRow(r) {
  const [due, hot] = dueText(r.ship_by), on = resi.sel.has(r.key);
  const box = el("input", {type: "checkbox", checked: on, "aria-label": `Pilih pesanan ${r.order_id}`, "data-key": r.key});
  return el("tr", {class: on ? "on" : "", "data-row": r.key},
    el("td", {}, el("label", {class: "pickbox"}, box)),
    el("td", {}, shopTag(r), el("span", {class: "sm mono", textContent: r.order_id}), el("span", {class: "sm", textContent: dateTime(r.create_time)}),
      r.retry ? chip(["kirim ulang", "bad"]) : null),
    el("td", {}, ...r.items.flatMap((i) => [el("span", {}, el("b", {textContent: `${i.qty}\u00d7 `}), i.name, i.variant ? ` \u00b7 ${i.variant}` : ""), el("span", {class: "sm mono", textContent: i.sku || "tanpa SKU"})])),
    el("td", {}, r.buyer || "-", el("span", {class: "sm", textContent: fmtRp(r.total) + (r.cod ? " \u00b7 COD" : "")})),
    el("td", {}, r.carrier || "-", el("span", {class: "sm mono", textContent: r.tracking_number || "Belum ada resi"})),
    el("td", {}, r.stage === "selesai" ? [dateTime(r.printed_at), el("span", {class: "sm", textContent: r.printed_by ? "oleh " + r.printed_by : ""})]
      : el("span", {class: "due" + (hot ? " hot" : "")}, hot ? icon("exclamation") : null, due)));
}
function drawResi() {
  const rows = resi.rows || [];
  const count = (skip, key) => rows.reduce((m, r) => { if (resiMatch(r, skip)) { m[""]++; const k = key(r); m[k] = (m[k] || 0) + 1; } return m; }, {"": 0});
  const st = count("stage", (r) => r.stage), ty = count("type", (r) => r.type), sh = count("shop", shopKey);
  redraw($("rStages"), STAGES.map(([k, t]) => { const b = el("button", {type: "button", "aria-pressed": String(resi.stage === k), "data-stage": k}, t, el("span", {textContent: fmtNum(st[k] || 0)}));
    b.onclick = () => { resi.stage = k; resi.sel.clear(); resi.show = 100; drawResi(); }; return b; }));
  redraw($("rTypes"), TYPES.map(([k, t, ic]) => pill(t, resi.type === k, ty[k] || 0, () => { resi.type = k; resi.show = 100; resi.sel.clear(); drawResi(); }, ic ? icon(ic) : null)));
  shopPills("rShops", resi, () => { resi.show = 100; resi.sel.clear(); drawResi(); }, sh);
  const couriers = [...new Set(rows.map((r) => r.carrier).filter(Boolean))].sort();
  if (!couriers.includes(resi.courier)) resi.courier = "";
  $("rCourier").replaceChildren(new Option("Semua kurir", ""), ...couriers.map((c) => new Option(c, c))); $("rCourier").value = resi.courier;
  const list = resi.list = rows.filter((r) => resiMatch(r));
  $("rLast").textContent = resi.stage === "selesai" ? "Dicetak" : "Batas kirim";
  $("rRows").replaceChildren(...list.slice(0, resi.show).map(resiRow));
  $("rWrap").hidden = !list.length; $("rMore").hidden = list.length <= resi.show;
  $("rsState").className = "empty"; $("rsState").hidden = list.length > 0;
  $("rsState").textContent = !(ui.shops || []).length ? "Pesanan tampil di sini setelah toko terhubung." : resi.q || resi.type || resi.shop || resi.courier ? "Tidak ada pesanan yang cocok dengan pilihan ini."
    : {kirim: "Tidak ada pesanan yang perlu dikirim.", cetak: "Tidak ada resi yang menunggu dicetak.", selesai: "Belum ada resi yang dicetak dari sini."}[resi.stage];
  drawSel();
}
function drawSel() {
  const n = resi.sel.size, on = n > 0 && ui.order.tab === "resi" && currentView() === "pesanan";
  $("selbar").hidden = !on; document.documentElement.classList.toggle("has-sel", on);
  $("selN").textContent = n;
  $("selHow").hidden = $("selShip").hidden = resi.stage !== "kirim";
  $("selUnprint").hidden = resi.stage !== "selesai";
  $("selPrint").querySelector("span").textContent = {kirim: "Atur & cetak resi", cetak: "Cetak resi", selesai: "Cetak ulang"}[resi.stage];
  const shown = (resi.list || []).slice(0, resi.show), some = shown.filter((r) => resi.sel.has(r.key)).length;
  $("rAll").checked = some > 0 && some === shown.length; $("rAll").indeterminate = some > 0 && some < shown.length;
}
function toggleSel(key, on) {
  if (on && !resi.sel.has(key) && resi.sel.size >= resi.max) { announce(`Maksimal ${resi.max} pesanan sekali proses.`); return false; }
  on ? resi.sel.add(key) : resi.sel.delete(key); return true;
}
$("rRows").addEventListener("change", (e) => {
  const k = e.target.dataset.key; if (!k) return;
  if (!toggleSel(k, e.target.checked)) { e.target.checked = false; notify(`Maksimal ${resi.max} pesanan sekali proses.`, "info"); }
  e.target.closest("tr").classList.toggle("on", e.target.checked); drawSel();
});
$("rAll").onchange = () => {
  const shown = (resi.list || []).slice(0, resi.show), on = $("rAll").checked;
  let full = false;
  for (const r of shown) if (!toggleSel(r.key, on)) { full = true; break; }
  drawResi();
  if (full) notify(`Dipilih ${resi.max} pesanan teratas, batas sekali proses.`, "info");
};
$("rMore").onclick = () => { resi.show += 100; drawResi(); };
$("rQ").addEventListener("input", () => { resi.q = $("rQ").value.trim(); resi.show = 100; resi.sel.clear(); drawResi(); });
$("rCourier").onchange = () => { resi.courier = $("rCourier").value; resi.show = 100; resi.sel.clear(); drawResi(); };
$("selClear").onclick = () => { resi.sel.clear(); drawResi(); $("rAll").focus(); };
$("selHow").onclick = (e) => { const b = e.target.closest("button"); if (!b) return; resi.how = b.dataset.how;
  $("selHow").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); };
function showResult(title, body, fails, pdf) {
  $("resT").textContent = title; $("resBody").textContent = body;
  $("resList").replaceChildren(...fails.map((f) => el("li", {}, el("b", {class: "mono", textContent: f.order_id || f.key}), el("br"), f.error)));
  $("resPdf").hidden = !pdf; if (pdf) $("resPdf").href = pdf; else $("resPdf").removeAttribute("href");
  $("resDlg").showModal(); (pdf ? $("resPdf") : $("resDlg").querySelector("[data-close]")).focus();
}
const selected = () => (resi.rows || []).filter((r) => resi.sel.has(r.key)).map((r) => r.key);
const howName = () => resi.how === "pickup" ? "pickup kurir" : "antar ke counter";
async function runResi(btn, ship, print) {
  const orders = selected(); if (!orders.length) return;
  if (ship && !await confirmAction(`Atur pengiriman ${orders.length} pesanan?`, `Cara kirim: ${howName()}. Permintaan langsung dikirim ke Shopee atau TikTok dan tidak bisa dibatalkan dari sini.`, print ? "Atur dan cetak" : "Atur pengiriman")) return;
  document.querySelectorAll("#selbar button, #rWrap input").forEach((b) => { b.disabled = true; });
  await busy(btn, ship ? "Mengatur..." : "Menyiapkan...", async () => {
    let ok = orders, fails = [], pdf = null;
    if (ship) {
      const r = await api("/api/resi/arrange", {method: "POST", body: JSON.stringify({orders, method: resi.how})});
      ok = r.results.filter((x) => x.ok).map((x) => x.key); fails = r.results.filter((x) => !x.ok);
    }
    const shipped = ok.length;
    if (print && ok.length) {
      btn.querySelector("span").textContent = "Menyiapkan resi...";
      const r = await api("/api/resi/labels", {method: "POST", body: JSON.stringify({orders: ok})});
      pdf = r.pdf; fails.push(...r.results.filter((x) => !x.ok)); ok = r.results.filter((x) => x.ok).map((x) => x.key);
    }
    resi.sel.clear();
    const parts = [ship ? `${shipped} pesanan sudah diatur (${howName()}).` : "", print ? `${ok.length} resi siap dicetak.` : "", fails.length ? `${fails.length} perlu dicek:` : ""];
    showResult(fails.length && !shipped ? "Belum berhasil" : fails.length ? "Sebagian berhasil" : "Selesai", parts.filter(Boolean).join(" "), fails, pdf);
  });
  document.querySelectorAll("#selbar button, #rWrap input").forEach((b) => { b.disabled = false; });
  await Promise.all([loadResi(), loadShop()]);
}
$("selShip").onclick = () => runResi($("selShip"), true, false);
$("selPrint").onclick = () => runResi($("selPrint"), resi.stage === "kirim", true);
$("selUnprint").onclick = async () => {
  await busy($("selUnprint"), "Menyimpan...", async () => { const r = await api("/api/resi/unprint", {method: "POST", body: JSON.stringify({orders: selected()})});
    resi.sel.clear(); announce(`${r.changed} pesanan kembali ke Siap cetak.`); });
  loadResi();
};
function tabList(id, pick) {  // tab dengan panah kiri dan kanan
  $(id).addEventListener("click", (e) => { const b = e.target.closest("[data-tab]"); if (b) pick(b.dataset.tab); });
  $(id).addEventListener("keydown", (e) => {
    const all = [...$(id).querySelectorAll("[data-tab]")], i = all.indexOf(e.target), d = {ArrowRight: 1, ArrowLeft: -1}[e.key];
    if (i < 0 || !d) return; const b = all[(i + d + all.length) % all.length]; pick(b.dataset.tab); b.focus();
  });
}
tabList("oTabs", setTab);

// ---------- Grafik garis harian: satu sumbu, garis silang + keterangan, bisa digeser dengan panah keyboard.
function lineChart(box, rows, key, label, fmt) {
  if (rows.length < 2) { box.replaceChildren(empty("Pilih rentang lebih dari satu hari untuk melihat grafiknya.")); return; }
  const W = Math.max(300, box.clientWidth || 900), H = 256, L = 56, R = 12, T = 12, B = 28;
  const max = Math.max(...rows.map((r) => r[key])), top = niceTop(max);
  const x = (i) => L + i * (W - L - R) / (rows.length - 1), y = (v) => T + (H - T - B) * (1 - v / top);
  const svg = sv("svg", {viewBox: `0 0 ${W} ${H}`, role: "img", tabindex: "0", preserveAspectRatio: "none",
    "aria-label": `${label} per hari, ${spanText(rows[0].day, rows.at(-1).day)}. Tertinggi ${fmt(max)}. Pakai panah kiri dan kanan untuk membaca tiap hari.`});
  for (let i = 0; i <= 4; i++) { const v = top * i / 4;
    svg.append(sv("line", {class: "grid", x1: L, x2: W - R, y1: y(v), y2: y(v)}), sv("text", {x: L - 8, y: y(v) + 4, "text-anchor": "end"}, shortRp(v))); }
  const ticks = Math.min(rows.length, W < 500 ? 4 : 8);
  for (let t = 0; t < ticks; t++) { const i = Math.round(t * (rows.length - 1) / (ticks - 1));
    svg.append(sv("text", {x: x(i), y: H - 6, "text-anchor": t === 0 ? "start" : t === ticks - 1 ? "end" : "middle"}, fmtDay(rows[i].day, {day: "numeric", month: "short"}))); }
  svg.append(sv("path", {class: "ln", d: rows.map((r, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(r[key]).toFixed(1)}`).join("")}));
  const cross = sv("line", {class: "cross", y1: T, y2: H - B}), pt = sv("circle", {class: "pt", r: 5});
  cross.style.display = pt.style.display = "none"; svg.append(cross, pt);
  const tip = el("div", {class: "tip", hidden: true, role: "status"});
  let at = rows.length - 1;
  const show = (i) => {
    at = Math.max(0, Math.min(rows.length - 1, i));
    const r = rows[at], cx = x(at);
    cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); pt.setAttribute("cx", cx); pt.setAttribute("cy", y(r[key]));
    cross.style.display = pt.style.display = ""; tip.hidden = false;
    tip.replaceChildren(fmtDay(r.day, {weekday: "short", day: "numeric", month: "short"}), el("b", {textContent: fmt(r[key])}));
    const half = tip.offsetWidth / 2, px = cx / W * box.clientWidth;
    tip.style.left = Math.max(0, Math.min(box.clientWidth - 2 * half, px - half)) + "px";
  };
  const hide = () => { tip.hidden = true; cross.style.display = pt.style.display = "none"; };
  svg.addEventListener("pointermove", (e) => { const b = svg.getBoundingClientRect(); show(Math.round(((e.clientX - b.left) / b.width * W - L) / (W - L - R) * (rows.length - 1))); });
  svg.addEventListener("pointerleave", hide); svg.addEventListener("blur", hide); svg.addEventListener("focus", () => show(at));
  svg.addEventListener("keydown", (e) => { const d = {ArrowLeft: -1, ArrowRight: 1}[e.key]; if (d) { e.preventDefault(); show(at + d); } });
  box.replaceChildren(el("div", {class: "chart"}, svg, tip));
}
function niceTop(v) { if (!(v > 0)) return 4; const p = 10 ** Math.floor(Math.log10(v)); return [1, 1.2, 1.6, 2, 2.4, 3.2, 4, 5, 6, 8, 10].map((m) => m * p).find((m) => m >= v); }
let resizeT; window.addEventListener("resize", () => { clearTimeout(resizeT); resizeT = setTimeout(() => {
  if (perf.data && currentView() === "performa") drawPerfChart(); if (iklan.data && currentView() === "iklan") drawAdChart(); }, 200); });

// ---------- Performa
const perf = {from: addDays(today(), -6), to: today(), shop: "", metric: "omzet"};
const KPI = [["omzet", "Omzet", fmtRp, 1], ["pesanan", "Pesanan", fmtNum, 1], ["pcs", "Barang terjual", (n) => fmtNum(n) + " pcs", 1],
  ["rata", "Rata-rata per pesanan", fmtRp, 1], ["batal_persen", "Pesanan batal", pct, -1]];
const perfDraw = rangePicker($("perfRange"), perf, ["7 hari terakhir", "14 hari terakhir", "30 hari terakhir", "Hari ini"], () => loadPerf());
function delta(now, prev, good, isPct) {
  if (prev == null) return null;
  if (!prev && !now) return "sama";
  if (!prev && !isPct) return "sebelumnya 0";
  const d = isPct ? now - prev : 100 * (now - prev) / prev, t = Math.abs(d) < .05 ? "sama" : `${d > 0 ? "\u2191" : "\u2193"} ${dec(Math.abs(d), 1)}${isPct ? " poin" : "%"}`;
  return el("span", {class: t === "sama" ? "" : d * good > 0 ? "up" : "down", textContent: t});
}
async function loadPerf() {
  await ensureShops(); perfDraw(); shopPills("perfShops", perf, loadPerf);
  await load("perf", "/api/performa?" + qs({date_from: perf.from, date_to: perf.to, ...shopQ(perf.shop)}), drawPerf, "perfNotes");
}
function drawPerf(r) {
  perf.data = r;
  $("performaAt").textContent = "Diperbarui " + clock(nowIso()).slice(0, 5) + " WIB";
  const notes = [], bf = r.backfill;
  if (bf?.running) { notes.push(note(`Mengambil riwayat pesanan... ${bf.total ? Math.round(100 * bf.done / bf.total) : 0}%`));
    clearTimeout(perf.t); perf.t = setTimeout(() => { if (currentView() === "performa" && ui.me) loadPerf(); }, 3000); }
  else if (r.can_backfill && !r.comparable) {
    const btn = (d) => { const b = el("button", {type: "button", class: "btn", textContent: `Ambil ${d} hari`}); b.onclick = () => busy(b, "Memulai...", async () => {
      await api("/api/orders/backfill", {method: "POST", body: JSON.stringify({days: d})}); loadPerf(); }); return b; };
    const since = r.complete_from ? `Data pesanan lengkap sejak ${fmtDay(r.complete_from)}.` : "Pesanan belum pernah disinkron lengkap.";
    notes.push(note(since + (r.complete ? " Perbandingan dengan periode sebelumnya belum bisa dihitung." : " Angka di bawah belum lengkap untuk rentang ini."), false, btn(30), btn(90), btn(180)));
  }
  if (bf?.error) notes.push(note("Riwayat belum lengkap: " + bf.error, true));
  $("perfNotes").replaceChildren(...notes);
  redraw($("perfKpis"), KPI.map(([k, t, f, good]) => { const b = el("button", {type: "button", class: "kpi", "aria-pressed": String(perf.metric === k), "data-kpi": k},
    el("span", {class: "k", textContent: t}), el("span", {class: "v", textContent: f(r.now[k])}), el("span", {class: "d"}, delta(r.now[k], r.prev?.[k], good, k === "batal_persen") || "tanpa pembanding"));
    b.onclick = () => { perf.metric = k; $("perfKpis").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); drawPerfChart(); }; return b; }));
  drawPerfChart();
  const tot = r.shops.reduce((n, s) => n + s.omzet, 0), key = (s) => shopKey(s);
  const some = r.shops.filter((s) => s.omzet > 0);
  $("perfByShop").replaceChildren(...(!r.shops.length ? [empty("Belum ada penjualan di rentang ini.")] : [
    el("div", {class: "split", role: "img", "aria-label": some.map((s) => `${s.name} ${pct(100 * s.omzet / tot)}`).join(", ")}, ...some.map((s) => { const i = el("i", {title: `${s.name}: ${fmtRp(s.omzet)}`}); i.style.flex = s.omzet; i.style.setProperty("--dot", shopColor(key(s))); return i; })),
    el("div", {style: "overflow-x:auto"}, table([{t: "Toko", f: (s) => el("span", {class: "shopname"}, dot(key(s)), s.name)}, {t: "Omzet", num: 1, f: (s) => fmtRp(s.omzet)}, {t: "Porsi", num: 1, f: (s) => tot ? pct(100 * s.omzet / tot) : "-"},
      {t: "Pesanan", num: 1, f: (s) => fmtNum(s.pesanan)}, {t: "Perubahan", num: 1, f: (s) => delta(s.omzet, s.prev_omzet, 1) || "-"}], r.shops))]));
  const rank = (title, rows, val, none) => el("section", {class: "box"}, el("div", {class: "box-h"}, el("h2", {textContent: title})), rows.length
    ? el("ul", {class: "rank"}, ...rows.map((m) => el("li", {}, el("span", {}, m.name, m.variant ? el("span", {class: "muted", textContent: ` \u00b7 ${m.variant}`}) : null), el("span", {class: "r"}, val(m))))) : empty(none));
  $("perfLists").replaceChildren(...(r.comparable ? [rank("Omzetnya paling naik", r.up, (m) => el("span", {class: "up", textContent: "+" + fmtRp(m.diff)}), "Tidak ada yang naik."),
    rank("Omzetnya paling turun", r.down, (m) => el("span", {class: "down", textContent: rp(m.diff)}), "Tidak ada yang turun.")]
    : [rank("Omzet terbesar", r.top, (m) => fmtRp(m.omzet), "Belum ada penjualan.")]));
}
function drawPerfChart() {
  const r = perf.data, [k, t, f] = KPI.find((x) => x[0] === perf.metric);
  $("pcT").textContent = `${t} per hari`;
  lineChart($("perfChart"), r.daily, k, t, f);
  if (r.prev) $("perfChart").append(el("p", {class: "hint", style: "margin-top:.5rem", textContent: `Perubahan dibanding ${spanText(r.prev_from, r.prev_to)}.`}));
  $("perfChart").append(el("details", {class: "tbl"}, el("summary", {textContent: "Lihat angka per hari"}), el("div", {style: "overflow-x:auto"},
    table([{t: "Tanggal", f: (d) => fmtDay(d.day, {weekday: "short", day: "numeric", month: "short"})}, ...KPI.map(([a, b, c]) => ({t: b, num: 1, f: (d) => c(d[a])}))], [...r.daily].reverse()))));
}
$("perfBtn").onclick = () => busy($("perfBtn"), "Memperbarui...", async () => {
  const r = await api("/api/orders/sync", {method: "POST"}); if (r.errors?.length) notify("Sebagian toko gagal disinkron: " + r.errors.join("; ")); await loadPerf(); });

// ---------- Laba
const laba = {from: today().slice(0, 7) + "-01", to: today(), shop: "", tab: "ringkasan", month: today().slice(0, 7), money: 0};
const labaDraw = rangePicker($("labaRange"), laba, ["Hari ini"], () => loadLaba());
const labaQ = () => qs({date_from: laba.from, date_to: laba.to, ...shopQ(laba.shop)});
tabList("labaTabs", (t) => { laba.tab = t; loadLaba(); });
async function loadLaba() {
  for (const [t, a, b] of [["ringkasan", "ltR", "lpR"], ["transaksi", "ltT", "lpT"], ["biaya", "ltB", "lpB"], ["hpp", "ltH", "lpH"]]) {
    const on = laba.tab === t; $(a).setAttribute("aria-selected", String(on)); $(a).tabIndex = on ? 0 : -1; $(b).hidden = !on; }
  $("labaBar").hidden = laba.tab === "biaya" || laba.tab === "hpp";
  if (laba.tab === "biaya") return load("biaya", "/api/laba/biaya", drawBiz, "bizRows");
  if (laba.tab === "hpp") return load("hpp", "/api/laba/hpp", (r) => { laba.hpp = r; drawHpp(); }, "hppRows");
  await ensureShops(); labaDraw(); shopPills("labaShops", laba, loadLaba);
  if (laba.tab === "transaksi") return load("labatx", "/api/laba/transaksi?" + labaQ(), drawTx, "labaTx");
  loadCal();
  return load("laba", "/api/laba?" + labaQ(), drawLaba, "labaNotes");
}
function countUp(node, to) {
  const from = laba.money; laba.money = to;
  if (matchMedia("(prefers-reduced-motion: reduce)").matches || from === to) { node.textContent = rp(to); return; }
  const t0 = performance.now();
  const step = (t) => { const k = Math.min(1, (t - t0) / 600), e = 1 - (1 - k) ** 3; node.textContent = rp(from + (to - from) * e); if (k < 1 && node.isConnected) requestAnimationFrame(step); };
  requestAnimationFrame(step);
}
function drawLaba(r) {
  const t = r.totals, goTab = (tab, text) => { const b = el("button", {type: "button", class: "btn", textContent: text}); b.onclick = () => { laba.tab = tab; loadLaba(); }; return b; };
  $("labaNotes").replaceChildren(...[
    r.errors.length && note([...new Set(r.errors)].join(" "), true),
    !r.complete && note(r.complete_from ? `Pesanan lengkap baru sejak ${fmtDay(r.complete_from)}. Ambil riwayat di halaman Performa supaya rentang ini lengkap.` : "Belum ada toko yang selesai disinkron."),
    r.waiting.orders && note(`${fmtNum(r.waiting.orders)} pesanan (${fmtRp(r.waiting.sales)}) belum masuk hitungan karena platform belum memberi rincian dananya. Rincian diambil bertahap.`),
    r.no_cost.skus && note(`${fmtNum(r.no_cost.skus)} SKU (${fmtNum(r.no_cost.pcs)} pcs) belum punya HPP, jadi laba terlihat lebih besar dari sebenarnya.`, false, goTab("hpp", "Isi HPP")),
    r.ads_topup && r.totals.ads && note(`Potongan platform memuat isi saldo iklan ${fmtRp(r.ads_topup)}. Biaya iklan mungkin terhitung dua kali.`),
  ].filter(Boolean));
  const v = el("p", {class: "v"});
  const line = (name, small, val, cls = "") => el("div", {class: "ln2 " + cls}, el("span", {}, cls ? el("b", {textContent: name}) : name, small ? el("small", {textContent: small}) : null), el("span", {class: "num"}, cls ? el("b", {textContent: val}) : val));
  const fold = (name, val, parts, none) => !parts.length ? line(name, none, val) : el("details", {}, el("summary", {}, el("div", {class: "ln2"}, el("span", {}, name, el("span", {class: "chev", "aria-hidden": "true", textContent: "\u2304"})), el("span", {class: "num", textContent: val}))),
    ...parts.map((p) => el("div", {class: "ln2 sub"}, el("span", {textContent: p.name}), el("span", {class: "num", textContent: minus(p.amount)}))));
  $("labaTop").replaceChildren(
    el("div", {class: "l"}, el("div", {class: "hero"}, el("p", {textContent: "Laba bersih"}), v, el("p", {textContent: t.margin == null ? "belum ada penjualan yang bisa dihitung" : `${pct(t.margin)} dari penjualan`})),
      el("div", {class: "kpi"}, el("span", {class: "k", textContent: "Pesanan"}), el("span", {class: "v", textContent: fmtNum(t.orders)}), el("span", {class: "d", textContent: "tidak termasuk batal"})),
      el("div", {class: "kpi"}, el("span", {class: "k", textContent: "ROAS aktual"}), el("span", {class: "v", textContent: dec(t.roas)}), el("span", {class: "d", textContent: "penjualan \u00f7 iklan"}))),
    el("div", {class: "box bd"}, line("Penjualan", "harga jual setelah diskon toko", fmtRp(t.sales)), fold("Potongan platform", minus(t.fees), r.fees),
      line("Penyesuaian", "pengembalian dana ke pembeli", minus(t.refund)), line("Dana bersih dari platform", "", rp(t.net), "sum"), line("HPP", "harga pokok barang terjual", minus(t.hpp)),
      line("Iklan Shopee", `termasuk PPN ${dec(r.vat, r.vat % 1 ? 1 : 0)}%`, minus(t.ads)), fold("Biaya usaha", minus(t.biz), r.costs, r.biz_included ? "belum diisi" : "tidak dibagi per toko"),
      line("Laba bersih", "", rp(t.profit), "sum")));
  countUp(v, t.profit);
  const top = Math.max(1, ...r.daily.map((d) => Math.abs(d.profit))), m = (k) => ({num: 1, f: (d) => d[k] ? fmtRp(d[k]) : "-", s: (x) => fmtRp(x[k])});
  $("labaDaily").replaceChildren(table([{t: "Tanggal", f: (d) => fmtDay(d.day, {weekday: "short", day: "numeric", month: "short"}), s: () => "Total"}, {t: "Pesanan", num: 1, f: (d) => fmtNum(d.orders), s: (x) => fmtNum(x.orders)},
    {t: "Penjualan", ...m("sales")}, {t: "Potongan", ...m("fees")}, {t: "Penyesuaian", ...m("refund")}, {t: "HPP", ...m("hpp")}, {t: "Iklan", ...m("ads")}, {t: "ROAS", num: 1, f: (d) => dec(d.roas), s: (x) => dec(x.roas)}, {t: "Biaya", ...m("biz")},
    {t: "Laba bersih", num: 1, f: (d) => el("b", {textContent: rp(d.profit)}), s: (x) => rp(x.profit)},
    {t: "", f: (d) => { const i = el("i", {class: d.profit < 0 ? "neg" : ""}); i.style.width = 100 * Math.abs(d.profit) / top + "%"; return el("div", {class: "meter", "aria-hidden": "true"}, i); }}], r.daily, t));
}
function loadCal() {
  const m = laba.month, end = monthEnd(m) > today() ? today() : monthEnd(m);
  return load("cal", "/api/laba?" + qs({date_from: m + "-01", date_to: end, ...shopQ(laba.shop)}), (r) => drawCal(r, m), "labaCal");
}
function drawCal(r, m) {
  const t = r.totals, act = r.daily.filter((d) => d.orders), win = act.filter((d) => d.profit >= 0).length, cur = m === today().slice(0, 7);
  const nav = (n, label, sym, off) => { const b = el("button", {type: "button", class: "pill", "aria-label": label, textContent: sym, disabled: off}); b.style.background = "var(--slate-100)";
    b.onclick = async () => { laba.month = addMonth(m, n); await loadCal(); $("labaCal").querySelector(`[aria-label="${label}"]`)?.focus(); }; return b; };
  const stat = (k, v) => el("div", {}, el("dt", {textContent: k}), el("dd", {textContent: v}));
  $("labaCal").replaceChildren(el("div", {class: "box-h"}, el("h2", {textContent: "Kalender laba " + fmtDay(m + "-01", {month: "long", year: "numeric"})}), el("div", {class: "row"}, nav(-1, "Bulan sebelumnya", "\u2039"), nav(1, "Bulan berikutnya", "\u203a", cur))),
    el("dl", {class: "summary", style: "margin-bottom:1rem"}, stat("Laba bersih", rp(t.profit)), stat("Penjualan", fmtRp(t.sales)), stat("Rata-rata per hari", act.length ? rp(t.profit / r.daily.length) : "-"), stat("Hari untung / rugi", `${win} / ${act.length - win}`)),
    el("div", {class: "calg"}, ...["Min", "Sen", "Sel", "Rab", "Kam", "Jum", "Sab"].map((x) => el("div", {class: "h", textContent: x})),
      ...Array.from({length: dObj(m + "-01").getUTCDay()}, () => el("div")),
      ...r.daily.map((d) => el("div", {class: "c" + (d.orders ? d.profit >= 0 ? " pos" : " neg" : ""), title: `${fmtDay(d.day)}: ${rp(d.profit)}`}, String(Number(d.day.slice(8))), el("b", {textContent: d.orders || d.profit ? shortRp(d.profit) : "-"})))));
}
function drawTx(r) {
  const m = (k) => ({num: 1, f: (x) => x.ready ? rp(x[k]) : "-"});
  $("labaTx").replaceChildren(...(r.rows.length ? [table([{t: "Pesanan", f: (x) => [shopTag(x), el("span", {class: "sm mono", textContent: x.order_id}), el("span", {class: "sm", textContent: dateTime(x.create_time)})]},
    {t: "Pcs", num: 1, f: (x) => fmtNum(x.pcs)}, {t: "Penjualan", num: 1, f: (x) => fmtRp(x.sales)}, {t: "Potongan", ...m("fees")}, {t: "Penyesuaian", ...m("refund")}, {t: "Dana bersih", ...m("net")},
    {t: "HPP", num: 1, f: (x) => !x.ready ? "-" : x.no_cost ? chip(["belum diisi", "warn"]) : fmtRp(x.hpp)}, {t: "Laba kotor", num: 1, f: (x) => x.ready ? el("b", {textContent: rp(x.gross)}) : chip(["menunggu rincian dana", ""])}], r.rows),
    el("p", {class: "hint pad", style: "padding-bottom:.75rem", textContent: `Laba kotor = dana bersih dikurangi HPP, sebelum iklan dan biaya usaha.${r.total > r.rows.length ? ` Menampilkan ${r.rows.length} dari ${fmtNum(r.total)} pesanan terbaru.` : ""}`})]
    : [empty("Belum ada pesanan di rentang ini.")]));
}
const rpIn = (s) => { const d = String(s).trim().replace(/^rp\.?\s*/i, ""); if (!d) return null;
  const n = Number(/^\d{1,3}(\.\d{3})+(,\d+)?$/.test(d) ? d.replaceAll(".", "").replace(",", ".") : d.replace(",", ".")); return Number.isFinite(n) ? n : NaN; };
function drawBiz(r) {
  $("vatIn").value = dec(r.vat, r.vat % 1 ? 2 : 0); if (!$("bzFrom").value) $("bzFrom").value = today().slice(0, 7) + "-01";
  $("bizRows").replaceChildren(r.rows.length ? table([{t: "Nama", f: (c) => el("b", {textContent: c.name})}, {t: "Jumlah", num: 1, f: (c) => fmtRp(c.amount)}, {t: "Berulang", f: (c) => ({bulanan: "tiap bulan", harian: "tiap hari", sekali: "sekali"})[c.kind]},
    {t: "Berlaku", f: (c) => c.kind === "sekali" ? fmtDay(c.start_day) : `${fmtDay(c.start_day)} \u2013 ${c.end_day ? fmtDay(c.end_day) : "sekarang"}`},
    {t: "", num: 1, f: (c) => { const b = el("button", {type: "button", class: "btn danger", textContent: "Hapus", "aria-label": `Hapus ${c.name}`}); b.onclick = async () => {
      if (!await confirmAction(`Hapus biaya ${c.name}?`, "Laba di semua tanggal yang memakai biaya ini ikut berubah.", "Hapus")) return;
      try { await api(`/api/laba/biaya/${c.id}`, {method: "DELETE"}); announce("Biaya dihapus."); } catch (e) { if (e.status !== 401) notify(e.message); } loadLaba(); }; return b; }}], r.rows)
    : empty("Belum ada biaya usaha. Tambahkan gaji, sewa, atau kemasan supaya laba bersihnya benar."));
}
$("bzKind").onchange = () => { $("bzToW").hidden = $("bzKind").value === "sekali"; };
$("bizForm").addEventListener("submit", async (e) => {
  e.preventDefault(); $("bzErr").hidden = true;
  const amount = rpIn($("bzAmt").value), name = $("bzName").value.trim();
  if (!name) return formError("bzErr", "Isi nama biaya."); if (!(amount > 0)) return formError("bzErr", "Isi jumlah biaya dengan angka lebih dari 0."); if (!$("bzFrom").value) return formError("bzErr", "Pilih tanggal mulai.");
  try { await api("/api/laba/biaya", {method: "POST", body: JSON.stringify({name, amount, kind: $("bzKind").value, start_day: $("bzFrom").value, end_day: $("bzKind").value === "sekali" ? null : $("bzTo").value || null})});
    $("bzName").value = $("bzAmt").value = $("bzTo").value = ""; announce(`Biaya ${name} ditambahkan.`); loadLaba(); $("bzName").focus();
  } catch (e2) { if (e2.status !== 401) formError("bzErr", e2.message); }
});
$("vatForm").addEventListener("submit", async (e) => { e.preventDefault(); const n = rpIn($("vatIn").value); if (!(n >= 0 && n <= 100)) return notify("PPN harus 0 sampai 100 persen.");
  try { await api("/api/laba/ppn", {method: "PUT", body: JSON.stringify({percent: n})}); notify("PPN iklan disimpan.", "info"); } catch (e2) { if (e2.status !== 401) notify(e2.message); } });
function drawHpp() {
  const q = $("hppQ").value.trim().toLowerCase(), all = laba.hpp || [], none = all.filter((r) => r.cost == null).length;
  const rows = all.filter((r) => !q || (r.sku + " " + r.name + " " + r.variant).toLowerCase().includes(q)).slice(0, 300);
  $("hppNote").textContent = all.length ? (none ? `${fmtNum(none)} dari ${fmtNum(all.length)} SKU belum punya HPP. ` : "Semua SKU sudah punya HPP. ") + "HPP berlaku untuk semua tanggal dan semua toko. Kosongkan untuk menghapus." : "";
  $("hppRows").replaceChildren(rows.length ? table([{t: "Produk", f: (r) => [el("b", {textContent: r.name || "Tidak ada di pesanan terbaru"}), r.variant ? ` \u00b7 ${r.variant}` : "", el("span", {class: "sm mono", textContent: r.sku.startsWith("tanpa-kode:") ? "tanpa SKU" : r.sku})]},
    {t: "Terjual 90 hari", num: 1, f: (r) => fmtNum(r.pcs) + " pcs"}, {t: "Harga jual", num: 1, f: (r) => r.price == null ? "-" : fmtRp(r.price)},
    {t: "HPP per pcs (Rp)", num: 1, f: (r) => { const i = el("input", {class: "hppin", inputMode: "numeric", value: r.cost == null ? "" : fmtNum(r.cost), placeholder: "isi HPP", "aria-label": `HPP ${r.name} ${r.variant} ${r.sku}`}); i.onchange = () => saveHpp(r, i); return i; }}], rows)
    : empty(q ? "Tidak ada barang yang cocok." : "Barang tampil di sini setelah ada pesanan."));
}
async function saveHpp(r, inp) {
  const cost = rpIn(inp.value);
  if (cost != null && !(cost >= 0)) { notify("HPP harus berupa angka."); inp.value = r.cost == null ? "" : fmtNum(r.cost); return; }
  try { await api("/api/laba/hpp", {method: "PUT", body: JSON.stringify({sku: r.sku, cost})}); r.cost = cost; inp.value = cost == null ? "" : fmtNum(cost); announce(`HPP ${r.name} ${cost == null ? "dihapus" : "disimpan"}.`);
    const none = laba.hpp.filter((x) => x.cost == null).length; $("hppNote").textContent = none ? `${fmtNum(none)} SKU belum punya HPP.` : "Semua SKU sudah punya HPP.";
  } catch (e) { if (e.status !== 401) notify("HPP belum tersimpan: " + e.message); }
}
$("hppQ").addEventListener("input", drawHpp);
$("labaBtn").onclick = () => refreshData("labaBtn", ["dana", "iklan"], loadLaba);

// ---------- Iklan, retur, stok
const iklan = {from: addDays(today(), -6), to: today(), shop: ""};
const iklanDraw = rangePicker($("iklanRange"), iklan, ["7 hari terakhir", "30 hari terakhir"], () => loadIklan());
async function loadIklan() {
  await ensureShops(); iklanDraw(); shopPills("iklanShops", iklan, loadIklan, null, "shopee");
  await load("iklan", "/api/iklan?" + qs({date_from: iklan.from, date_to: iklan.to, ...shopQ(iklan.shop)}), (r) => {
    iklan.data = r; const t = r.totals;
    $("iklanNotes").replaceChildren(...(r.errors.length ? [note([...new Set(r.errors)].join(" "), true)] : []));
    $("iklanKpis").replaceChildren(...[["Biaya iklan", fmtRp(t.expense), `termasuk PPN ${dec(r.vat, 0)}%`], ["Omzet dari iklan", fmtRp(t.gmv), "menurut Shopee"], ["ROAS", dec(t.roas), "omzet iklan \u00f7 biaya"],
      ["Klik", fmtNum(t.clicks), `${fmtNum(t.impressions)} kali tampil`], ["Biaya per klik", t.clicks ? fmtRp(t.expense / t.clicks) : "-", `${fmtNum(t.orders)} pesanan dari iklan`]]
      .map(([k, v, d]) => el("div", {class: "kpi"}, el("span", {class: "k", textContent: k}), el("span", {class: "v", textContent: v}), el("span", {class: "d", textContent: d}))));
    drawAdChart();
    $("iklanRows").replaceChildren(r.shops.length ? table([{t: "Toko", f: (s) => el("span", {class: "shopname"}, dot(shopKey(s)), s.name)}, {t: "Biaya", num: 1, f: (s) => fmtRp(s.expense)}, {t: "Omzet iklan", num: 1, f: (s) => fmtRp(s.gmv)}, {t: "ROAS", num: 1, f: (s) => dec(s.roas)}, {t: "Klik", num: 1, f: (s) => fmtNum(s.clicks)}, {t: "Pesanan", num: 1, f: (s) => fmtNum(s.orders)}], r.shops)
      : empty("Belum ada data iklan di rentang ini. Klik Perbarui untuk mengambilnya dari Shopee."));
  }, "iklanNotes");
}
function drawAdChart() { const r = iklan.data; lineChart($("iklanChart"), r.daily, "expense", "Biaya iklan", fmtRp);
  $("iklanChart").append(el("details", {class: "tbl"}, el("summary", {textContent: "Lihat angka per hari"}), el("div", {style: "overflow-x:auto"}, table([{t: "Tanggal", f: (d) => fmtDay(d.day, {weekday: "short", day: "numeric", month: "short"})}, {t: "Biaya", num: 1, f: (d) => fmtRp(d.expense)}, {t: "Omzet iklan", num: 1, f: (d) => fmtRp(d.gmv)}, {t: "ROAS", num: 1, f: (d) => dec(d.roas)}, {t: "Klik", num: 1, f: (d) => fmtNum(d.clicks)}], [...r.daily].reverse())))); }
$("iklanBtn").onclick = () => refreshData("iklanBtn", ["iklan"], loadIklan);

const RETUR = {REQUESTED: ["menunggu jawaban toko", "warn"], ACCEPTED: ["diterima", "info"], CANCELLED: ["dibatalkan", ""], JUDGING: ["ditinjau Shopee", "info"], REFUND_PAID: ["dana dikembalikan", "ok"], CLOSED: ["ditutup", ""], PROCESSING: ["diproses", "info"], SELLER_DISPUTE: ["toko mengajukan banding", "warn"]};
const retur = {shop: ""};
const itemsText = (items) => items.map((i) => `${i.qty || 1}\u00d7 ${i.name}${i.variant ? " \u00b7 " + i.variant : ""}`).join(", ") || "-";
async function loadRetur() {
  await ensureShops(); shopPills("returShops", retur, loadRetur);
  await load("retur", "/api/retur?" + qs(shopQ(retur.shop)), (r) => {
    $("returNotes").replaceChildren(...(r.errors.length ? [note([...new Set(r.errors)].join(" "), true)] : []));
    const first = {t: "Pesanan", f: (x) => [shopTag(x), el("span", {class: "sm mono", textContent: x.order_id}), el("span", {class: "sm", textContent: dateTime(x.create_time)})]};
    const wrap = (t) => el("div", {style: "overflow-x:auto"}, t);
    $("returCancels").replaceChildren(r.cancels.length ? wrap(table([first, {t: "Produk", f: (x) => itemsText(x.items)}, {t: "Total", num: 1, f: (x) => fmtRp(x.total)}], r.cancels)) : empty("Tidak ada permintaan batal."));
    $("returRows").replaceChildren(r.rows.length ? wrap(table([first, {t: "Produk", f: (x) => itemsText(x.items)}, {t: "Alasan", f: (x) => x.reason || "-"}, {t: "Status", f: (x) => chip(RETUR[x.status] || [String(x.status || "-").toLowerCase().replaceAll("_", " "), ""])},
      {t: "Jawab sebelum", f: (x) => x.due && x.status === "REQUESTED" ? dateTime(x.due) : "-"}, {t: "Dana kembali", num: 1, f: (x) => fmtRp(x.refund)}], r.rows)) : empty("Belum ada pengajuan retur dari toko Shopee."));
  }, "returNotes");
}
$("returBtn").onclick = () => refreshData("returBtn", ["retur"], loadRetur);

const stok = {shop: "", filter: "", show: 200};
const STOK_F = [["", "Semua", () => true], ["habis", "Habis", (r) => r.stock <= 0], ["tipis", "Habis dalam 7 hari", (r) => r.stock > 0 && r.days_left != null && r.days_left <= 7], ["diam", "Tidak terjual 14 hari", (r) => r.stock > 0 && !r.sold]];
async function loadStok() {
  await ensureShops(); shopPills("stokShops", stok, loadStok, null, "shopee");
  await load("stok", "/api/stok?" + qs(shopQ(stok.shop)), (r) => { stok.data = r; $("stokAt").textContent = r.updated_at ? "Diambil " + dateTime(r.updated_at) : "";
    $("stokNotes").replaceChildren(...(r.errors.length ? [note([...new Set(r.errors)].join(" "), true)] : [])); drawStok(); }, "stokNotes");
}
function drawStok() {
  const all = stok.data?.rows || [], q = $("stokQ").value.trim().toLowerCase();
  redraw($("stokFilter"), STOK_F.map(([k, t, f]) => pill(t, stok.filter === k, all.filter(f).length, () => { stok.filter = k; stok.show = 200; drawStok(); })));
  const rows = all.filter(STOK_F.find((x) => x[0] === stok.filter)[2]).filter((r) => !q || (r.name + " " + r.variant + " " + r.sku).toLowerCase().includes(q));
  const more = el("button", {type: "button", class: "btn", textContent: "Tampilkan lagi", hidden: rows.length <= stok.show}); more.onclick = () => { stok.show += 200; drawStok(); };
  $("stokRows").replaceChildren(rows.length ? table([{t: "Produk", f: (r) => [el("b", {textContent: r.name}), r.variant ? ` \u00b7 ${r.variant}` : "", el("span", {class: "sm mono", textContent: r.sku || "tanpa SKU"})]}, {t: "Toko", f: shopTag}, {t: "Harga", num: 1, f: (r) => r.price == null ? "-" : fmtRp(r.price)},
    {t: "Terjual 14 hari", num: 1, f: (r) => fmtNum(r.sold)}, {t: "Stok", num: 1, f: (r) => el("b", {textContent: fmtNum(r.stock)})},
    {t: "Perkiraan habis", f: (r) => r.stock <= 0 ? chip(["habis", "bad"]) : r.days_left == null ? "-" : r.days_left <= 7 ? chip([`${Math.max(1, Math.round(r.days_left))} hari lagi`, "warn"]) : `${fmtNum(Math.round(r.days_left))} hari lagi`}], rows.slice(0, stok.show))
    : empty(all.length ? "Tidak ada barang yang cocok." : "Belum ada data stok. Klik Perbarui untuk mengambilnya dari Shopee."), el("div", {class: "more"}, more));
}
$("stokQ").addEventListener("input", drawStok);
$("stokBtn").onclick = () => refreshData("stokBtn", ["stok"], loadStok);

// ---------- Kalkulator
function drawCalc() {
  const v = Object.fromEntries(["Price", "Cost", "Fee", "Fix", "Ads", "Pack", "Goal"].map((k) => [k, rpIn($("k" + k).value)]));
  if (Object.values(v).some(Number.isNaN)) { $("calcOut").replaceChildren(empty("Isi dengan angka saja, misalnya 35.000 atau 8,5.")); return; }
  const n = (k) => v[k] || 0, fixed = n("Cost") + n("Fix") + n("Pack"), rate = (n("Fee") + n("Ads")) / 100;
  if (!v.Price && !v.Cost) { $("calcOut").replaceChildren(empty("Isi harga jual dan HPP untuk melihat hasilnya.")); return; }
  const line = (k, x, c = "") => el("div", {class: "ln2 " + c}, el("span", {}, c ? el("b", {textContent: k}) : k), el("span", {class: "num"}, c ? el("b", {textContent: x}) : x));
  const p = n("Price"), profit = p * (1 - rate) - fixed, need = (g) => 1 - rate - g > 0 ? Math.ceil(fixed / (1 - rate - g)) : null;
  $("calcOut").replaceChildren(el("div", {class: "bd", style: "padding:0"}, ...(p ? [line("Harga jual", fmtRp(p)), line("Potongan platform", minus(p * n("Fee") / 100)), line("Biaya tetap per pesanan", minus(n("Fix"))), line("Iklan", minus(p * n("Ads") / 100)), line("HPP", minus(n("Cost"))), line("Kemasan dan lain-lain", minus(n("Pack"))),
    line(profit < 0 ? "Rugi per barang" : "Untung per barang", `${rp(profit)} (${pct(100 * profit / p)})`, "sum")] : []),
    line("Harga impas", need(0) == null ? "tidak tercapai" : fmtRp(need(0))), ...(v.Goal ? [line(`Harga jual untuk untung ${pct(v.Goal)}`, need(v.Goal / 100) == null ? "tidak tercapai" : fmtRp(need(v.Goal / 100)))] : [])));
}
$("calcForm").addEventListener("input", drawCalc); $("calcForm").addEventListener("submit", (e) => e.preventDefault());
$("kReal").onclick = () => busy($("kReal"), "Menghitung...", async () => {
  const r = await api("/api/laba?" + qs({date_from: addDays(today(), -29), date_to: today()}));
  if (!r.totals.sales) { $("kRealNote").textContent = "Belum ada pesanan dengan rincian dana."; return; }
  $("kFee").value = dec(100 * r.totals.fees / r.totals.sales, 1); $("kFix").value = ""; $("kRealNote").textContent = `Dari ${fmtNum(r.totals.orders)} pesanan. Biaya tetap sudah termasuk di dalamnya.`; drawCalc();
});

// ---------- Halaman, tema, menu, dan mulai
const PAGE_LOAD = {performa: loadPerf, laba: loadLaba, iklan: loadIklan, retur: loadRetur, stok: loadStok, kalkulator: drawCalc};
function resetPages() {  // data akun sebelumnya tidak boleh tertinggal di layar
  for (const k of Object.keys(latest)) latest[k]++;
  clearTimeout(perf.t);
  Object.assign(resi, {rows: null, list: null, stage: "kirim", type: "", shop: "", q: "", courier: "", show: 100}); resi.sel.clear(); $("rQ").value = "";
  perf.data = iklan.data = stok.data = laba.hpp = null; laba.money = 0; laba.tab = "ringkasan"; perf.shop = laba.shop = iklan.shop = retur.shop = stok.shop = "";
  ui.shops = null; ui.order.tab = "resi"; $("selbar").hidden = true; document.documentElement.classList.remove("has-sel", "solo");
  for (const id of ["rRows", "rStages", "rTypes", "rShops", "perfNotes", "perfKpis", "perfChart", "perfByShop", "perfLists", "labaNotes", "labaTop", "labaDaily", "labaCal", "labaTx", "bizRows", "hppRows", "iklanKpis", "iklanChart", "iklanRows", "returCancels", "returRows", "stokRows", "calcOut"]) $(id).replaceChildren();
  $("resPdf").removeAttribute("href"); document.querySelectorAll("dialog[open]").forEach((d) => d.close());
}
function setTheme(dark, save) {
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document.querySelectorAll('[data-action="theme"]').forEach((b) => b.setAttribute("aria-pressed", String(dark)));
  if (save) try { localStorage.setItem("tema", dark ? "dark" : "light"); } catch { /* mode privat: tema tidak disimpan */ }
}
setTheme(document.documentElement.dataset.theme === "dark");
document.querySelectorAll('[data-action="theme"]').forEach((b) => { b.onclick = () => setTheme(document.documentElement.dataset.theme !== "dark", true); });
$("menuBtn").onclick = () => {
  const links = [...document.querySelectorAll(".nav a")].filter((a) => !a.hidden).map((a) => { const c = el("a", {href: a.getAttribute("href"), textContent: VIEWS[a.dataset.view], "aria-current": a.getAttribute("aria-current")}); c.onclick = () => $("menuDlg").close(); return el("li", {}, c); });
  const acc = el("a", {href: "#akun", textContent: akunLabel()}); acc.onclick = () => $("menuDlg").close();
  $("menuList").replaceChildren(...links, el("li", {}, acc)); $("menuDlg").showModal();
};
setInterval(() => { if (ui.me && !document.hidden && currentView() === "pesanan" && ui.order.tab === "resi" && !resi.sel.size && !document.querySelector("dialog[open]")) loadResi(); }, 60000);

fetch("/api/me").then((r) => r.json()).then((m) => m.logged_in ? start(m.user) : showLogin()).catch(() => showLogin());
