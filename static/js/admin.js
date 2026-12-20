/*
 * admin.js — halaman /doktordum (statistik pengguna Talkins).
 * Dijalankan ulang oleh router tiap halaman ini dibuka, jadi semua yang dipasang di sini
 * (listener global, request berjalan) dibersihkan saat pindah halaman.
 *
 * Tanpa polling otomatis: tiap muat ulang = query ke database Neon, dan itu menahan database tetap
 * menyala (menghabiskan jatah compute). Data dimuat sekali saat halaman dibuka, lalu hanya saat
 * tombol Segarkan ditekan, rentang hari diganti, atau tab dibuka lagi setelah data berumur > STALE_MS.
 */
(function () {
  "use strict";

  var root = document.getElementById("adminRoot");
  if (!root) return;

  var ENDPOINT = root.getAttribute("data-endpoint") || "/api/doktordum/users";
  var STALE_MS = 5 * 60 * 1000; // buka tab lagi: muat ulang hanya bila data sudah lebih tua dari ini
  var TZ = "Asia/Makassar";

  var $ = function (id) { return document.getElementById(id); };
  var rangeEl = $("rangeDays"), btn = $("btnRefresh"), statusEl = $("adminStatus");
  var chartEl = $("signupChart"), bodyEl = $("recentBody"), updatedEl = $("updatedAt");

  var nf = new Intl.NumberFormat("id-ID");
  var dateFmt = new Intl.DateTimeFormat("id-ID", { day: "numeric", month: "short", year: "numeric", timeZone: TZ });
  var dateTimeFmt = new Intl.DateTimeFormat("id-ID", {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: TZ,
  });
  var dayFmt = new Intl.DateTimeFormat("id-ID", { day: "numeric", month: "short", timeZone: "UTC" });

  var ctl = null;      // request yang sedang berjalan
  var seq = 0;         // penanda request terbaru (abaikan balasan yang sudah usang)
  var lastLoadAt = 0;  // kapan data terakhir berhasil dimuat
  var alive = true;

  function setStatus(msg) {
    if (!statusEl) return;
    if (msg) { statusEl.textContent = msg; statusEl.hidden = false; }
    else { statusEl.textContent = ""; statusEl.hidden = true; }
  }

  function fmtDate(iso, withTime) {
    var d = new Date(iso);
    if (isNaN(d)) return "–";
    return (withTime ? dateTimeFmt : dateFmt).format(d);
  }

  // "2026-12-15" (tanggal WITA dari server) -> "15 Des"; diformat di UTC supaya tanggalnya tidak bergeser
  function fmtDay(ymd) {
    var p = String(ymd).split("-");
    if (p.length !== 3) return String(ymd);
    return dayFmt.format(new Date(Date.UTC(+p[0], +p[1] - 1, +p[2])));
  }

  function renderTotals(t) {
    root.querySelectorAll("[data-stat]").forEach(function (el) {
      var v = t ? t[el.getAttribute("data-stat")] : null;
      el.textContent = typeof v === "number" ? nf.format(v) : "–";
    });
  }

  function renderChart(daily) {
    chartEl.textContent = "";
    var peak = 0;
    daily.forEach(function (d) { if (d.signups > peak) peak = d.signups; });

    daily.forEach(function (d) {
      var bar = document.createElement("div");
      bar.className = "adm-bar" + (d.signups ? "" : " is-zero");
      bar.style.height = peak ? (d.signups / peak * 100) + "%" : "0";
      bar.title = fmtDay(d.date) + ": " + nf.format(d.signups) + " pendaftar";
      chartEl.appendChild(bar);
    });

    var total = daily.reduce(function (a, d) { return a + d.signups; }, 0);
    chartEl.setAttribute("aria-label",
      "Grafik pendaftar baru per hari, " + daily.length + " hari terakhir, total " + nf.format(total) + " pendaftar");
    $("chartFrom").textContent = daily.length ? fmtDay(daily[0].date) : "–";
    $("chartTo").textContent = daily.length ? fmtDay(daily[daily.length - 1].date) : "–";
    $("chartPeak").textContent = daily.length ? "Tertinggi " + nf.format(peak) + " / hari · total " + nf.format(total) : "–";
  }

  function cell(tr, text, cls) {
    var td = document.createElement("td");
    td.textContent = text;
    if (cls) td.className = cls;
    tr.appendChild(td);
  }

  function renderRecent(rows) {
    bodyEl.textContent = "";
    if (!rows.length) {
      var tr0 = document.createElement("tr");
      var td0 = document.createElement("td");
      td0.colSpan = 6; td0.className = "adm-empty"; td0.textContent = "Belum ada pengguna.";
      tr0.appendChild(td0); bodyEl.appendChild(tr0);
      return;
    }
    rows.forEach(function (u) {
      var tr = document.createElement("tr");
      cell(tr, u.name || "–");
      cell(tr, u.username || "–");
      cell(tr, u.email || "–");
      cell(tr, u.provider === "manual" ? "Manual" : "Google", "adm-provider");
      cell(tr, fmtDate(u.created_at, true));
      cell(tr, u.last_login_at ? fmtDate(u.last_login_at, true) : "–");
      bodyEl.appendChild(tr);
    });
  }

  function load() {
    if (!alive) return;
    if (ctl) ctl.abort();
    var mine = ++seq;
    ctl = new AbortController();
    var signal = ctl.signal;
    var days = parseInt(rangeEl && rangeEl.value, 10) || 30;
    if (btn) btn.disabled = true;

    window.fetch(ENDPOINT + "?days=" + days, { credentials: "same-origin", signal: signal, noLoader: true })
      .then(function (res) {
        return res.json().then(function (data) {
          if (!res.ok) throw new Error((data && data.error) || "Statistik belum bisa dimuat.");
          return data;
        });
      })
      .then(function (data) {
        if (!alive || mine !== seq) return;
        lastLoadAt = Date.now();
        renderTotals(data.totals);
        renderChart(data.daily || []);
        renderRecent(data.recent || []);
        updatedEl.textContent = fmtDate(data.generated_at || new Date().toISOString(), true) + " WITA";
        setStatus("");
      })
      .catch(function (err) {
        if (!alive || mine !== seq || (err && err.name === "AbortError")) return;
        setStatus((err && err.message) || "Statistik belum bisa dimuat. Coba lagi sebentar lagi.");
        if (bodyEl.querySelector(".adm-empty") && bodyEl.textContent.trim() === "Memuat…") {
          bodyEl.querySelector(".adm-empty").textContent = "Gagal memuat.";
        }
      })
      .then(function () {
        if (alive && mine === seq && btn) btn.disabled = false;
      });
  }

  function cleanup() {
    alive = false;
    if (ctl) ctl.abort();
  }

  if (btn) btn.addEventListener("click", load);
  if (rangeEl) rangeEl.addEventListener("change", load);

  // Balik ke tab ini setelah lama ditinggal: segarkan hanya bila datanya sudah basi
  document.addEventListener("visibilitychange", function () {
    if (alive && !document.hidden && Date.now() - lastLoadAt > STALE_MS) load();
  }, { signal: window.MejaRouter ? window.MejaRouter.signal : undefined });

  // Pindah halaman lewat router (tanpa reload) atau menutup tab: hentikan request yang berjalan
  window.addEventListener("mejadata:pageleave", cleanup, { once: true });
  window.addEventListener("pagehide", cleanup, { once: true });

  load();
})();
