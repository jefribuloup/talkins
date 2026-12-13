/*
 * http.js — pesan error yang ramah untuk SEMUA request fetch di aplikasi.
 *
 * Masalah yang diselesaikan:
 * - Server/platform kadang membalas teks polos atau HTML (mis. "Request Entity Too Large" dari
 *   Vercel untuk body > ±4,5 MB). `res.json()` lalu gagal dengan pesan teknis
 *   `Unexpected token 'R', "Request En"... is not valid JSON` yang sampai ke layar user.
 * - Jaringan putus -> `TypeError: Failed to fetch`.
 *
 * Cara kerja: window.fetch dibungkus sekali (dimuat PERTAMA di tiap halaman). Kalau body balasan
 * bukan JSON, `res.json()` melempar Error berisi kalimat ramah sesuai status HTTP & bahasa aktif.
 * Kode lama (`const data = await res.json(); if (!res.ok) throw new Error(data.error ...)`) tetap
 * jalan tanpa diubah, dan `err.message` yang ditampilkan ke user selalu pesan yang mudah dipahami.
 */
(function () {
  if (window.MejaHttp) return; // router bisa memuat ulang script saat pindah halaman

  var LANG_KEY = "meja-data-lang";

  var MSG = {
    id: {
      tooLarge:
        "Data yang dikirim terlalu besar. Kalau kamu sedang mengunggah file, kecilkan dulu ukurannya " +
        "(maksimal sekitar {mb} MB) atau unggah lewat link.",
      fileTooLarge:
        "File “{name}” berukuran {size} MB, sedangkan batas unggahan sekitar {mb} MB. " +
        "Kecilkan dulu filenya (hapus sheet atau baris yang tidak dipakai) atau unggah lewat link.",
      session: "Sesi kamu sudah habis. Silakan masuk lagi.",
      forbidden: "Kamu tidak punya akses ke data ini.",
      notFound:
        "Data yang diminta tidak ditemukan. Mungkin file sudah dihapus atau sesi sudah berganti. " +
        "Coba muat ulang halaman atau unggah filenya lagi.",
      busy: "Server sedang sibuk atau butuh waktu terlalu lama. Tunggu sebentar lalu coba lagi.",
      rateLimit: "Terlalu banyak permintaan dalam waktu singkat. Tunggu sebentar lalu coba lagi.",
      server: "Maaf, server sedang bermasalah. Coba lagi beberapa saat lagi.",
      generic: "Maaf, permintaanmu belum berhasil diproses. Coba lagi sebentar lagi.",
      offline: "Koneksi internet sedang terputus. Periksa jaringanmu lalu coba lagi.",
      network: "Tidak bisa terhubung ke server. Periksa koneksi internetmu lalu coba lagi.",
      errorTitle: "Upload belum berhasil",
      close: "Tutup pesan",
    },
    en: {
      tooLarge:
        "The data you sent is too large. If you're uploading a file, make it smaller " +
        "(up to about {mb} MB) or upload it via a link.",
      fileTooLarge:
        "The file “{name}” is {size} MB, but the upload limit is about {mb} MB. " +
        "Please shrink it (remove unused sheets or rows) or upload it via a link.",
      session: "Your session has expired. Please sign in again.",
      forbidden: "You don't have access to this data.",
      notFound:
        "The requested data couldn't be found. The file may have been deleted or your session changed. " +
        "Try reloading the page or uploading the file again.",
      busy: "The server is busy or took too long. Please wait a moment and try again.",
      rateLimit: "Too many requests in a short time. Please wait a moment and try again.",
      server: "Sorry, the server is having trouble. Please try again in a little while.",
      generic: "Sorry, we couldn't process your request. Please try again in a moment.",
      offline: "Your internet connection is down. Check your network and try again.",
      network: "Can't reach the server. Check your internet connection and try again.",
      errorTitle: "Upload didn't go through",
      close: "Dismiss message",
    },
  };

  function lang() {
    try {
      return localStorage.getItem(LANG_KEY) === "en" ? "en" : "id";
    } catch (e) {
      return "id";
    }
  }

  // Batas unggahan (MB) dikirim server lewat <meta name="max-upload-mb">; default 4 MB (batas Vercel).
  function maxMb() {
    var m = document.querySelector('meta[name="max-upload-mb"]');
    var n = m ? parseFloat(m.getAttribute("content")) : NaN;
    return n > 0 ? n : 4;
  }

  function fill(text, vars) {
    return text.replace(/\{(\w+)\}/g, function (_, k) {
      return vars && vars[k] !== undefined ? vars[k] : "{" + k + "}";
    });
  }

  function msg(key, vars) {
    return fill(MSG[lang()][key], vars);
  }

  function forStatus(status) {
    if (status === 413) return msg("tooLarge", { mb: maxMb() });
    if (status === 401) return msg("session");
    if (status === 403) return msg("forbidden");
    if (status === 404) return msg("notFound");
    if (status === 408 || status === 502 || status === 503 || status === 504) return msg("busy");
    if (status === 429) return msg("rateLimit");
    if (status >= 500) return msg("server");
    return msg("generic");
  }

  // Cek ukuran file SEBELUM dikirim -> user langsung dapat penjelasan, tanpa menunggu upload gagal.
  // Mengembalikan pesan ramah (string) kalau terlalu besar, atau "" kalau aman.
  function checkUploadSize(file) {
    if (!file || typeof file.size !== "number") return "";
    var limit = maxMb() * 1024 * 1024;
    if (file.size <= limit) return "";
    return msg("fileTooLarge", {
      name: file.name || "",
      size: (file.size / (1024 * 1024)).toFixed(1),
      mb: maxMb(),
    });
  }

  // Tampilkan status upload DI LUAR kotak dropzone (elemen `el` ada tepat di bawah kotak).
  // - error  -> kartu error (ikon, judul, pesan ramah, tombol tutup)
  // - lainnya (memproses / berhasil) -> satu baris teks biasa
  // Pesan dimasukkan lewat textContent (bukan innerHTML) supaya aman dari injeksi HTML.
  function renderStatus(el, message, isError) {
    if (!el) return;
    el.textContent = "";
    el.classList.remove("is-error");
    if (!message) return;
    if (!isError) {
      el.textContent = message;
      return;
    }
    el.classList.add("is-error");

    var icon = document.createElement("span");
    icon.className = "upload-error-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = "!";

    var title = document.createElement("strong");
    title.className = "upload-error-title";
    title.textContent = msg("errorTitle");

    var text = document.createElement("span");
    text.className = "upload-error-text";
    text.textContent = message;

    var body = document.createElement("div");
    body.className = "upload-error-body";
    body.appendChild(title);
    body.appendChild(text);

    var close = document.createElement("button");
    close.type = "button";
    close.className = "upload-error-close";
    close.setAttribute("aria-label", msg("close"));
    close.textContent = "×";
    close.addEventListener("click", function () {
      renderStatus(el, "", false);
    });

    el.appendChild(icon);
    el.appendChild(body);
    el.appendChild(close);
  }

  // Pesan error dari server ditulis dalam bahasa Indonesia (lib/*.py, api/index.py).
  // Saat UI berbahasa Inggris, pesan diterjemahkan di sini. {1}, {2} = bagian yang berubah.
  // Kalau menambah pesan baru di server, tambahkan juga barisnya di bawah.
  var SERVER_EN = [
    ['Sheet "{1}" terlalu besar ({2} baris × {3} kolom). Maksimal {4} sel per sheet dan {5} sel per file. Pecah datanya atau hapus kolom/baris yang tidak perlu.',
     'Sheet "{1}" is too large ({2} rows × {3} columns). The limit is {4} cells per sheet and {5} cells per file. Split the data or delete unneeded rows/columns.'],
    ["File ini terlalu besar saat dibuka (lebih dari {1} MB isi data). Kurangi data (hapus sheet/kolom yang tidak perlu) lalu unggah lagi.", "This file is too large once opened (over {1} MB of data). Reduce it (remove unneeded sheets/columns) and upload again."],
    ["File terlalu besar untuk diproses (maksimal {1} MB).", "The file is too large to process (maximum {1} MB)."],
    ["File punya {1} sheet (maksimal {2}). Kurangi jumlah sheet lalu unggah lagi.", "The file has {1} sheets (maximum {2}). Remove some sheets and upload again."],
    ["Format harus .xlsx / .xls / .xlsm", "The format must be .xlsx / .xls / .xlsm"],
    ["Link tidak valid. Gunakan alamat yang diawali http:// atau https://", "Invalid link. Use an address starting with http:// or https://"],
    ["Link tidak valid.", "Invalid link."],
    ["Link tidak valid", "Invalid link"],
    ["Link ini tidak bisa dipakai. Gunakan link publik (http/https) ke file .xlsx atau Google Sheets, bukan alamat internal/pribadi.", "This link can't be used. Use a public (http/https) link to an .xlsx file or Google Sheets, not an internal/private address."],
    ["Gagal mengambil data dari link. Pastikan link bisa diakses publik (Google Sheets: Share -> Anyone with the link -> Viewer).", "Couldn't fetch data from the link. Make sure it's publicly accessible (Google Sheets: Share -> Anyone with the link -> Viewer)."],
    ["Link dialihkan terlalu banyak kali.", "The link redirects too many times."],
    ["Unduhan dari link terlalu lama. Coba lagi atau unggah file langsung.", "Downloading from the link took too long. Try again or upload the file directly."],
    ["Unduhan dari link terputus. Coba lagi sebentar lagi.", "The download from the link was interrupted. Try again shortly."],
    ["tujuan koneksi tidak diizinkan", "connection target not allowed"],
    ["ID file Google Drive tidak valid.", "Invalid Google Drive file ID."],
    ["Izin Google Drive tidak ditemukan. Coba unggah ulang dan setujui izin akses.", "Google Drive permission not found. Upload again and approve access."],
    ["Tidak bisa menghubungi Google Drive. Coba lagi sebentar lagi.", "Can't reach Google Drive. Try again shortly."],
    ["Izin Google Drive ditolak atau sudah habis. Coba unggah ulang dan setujui izin akses.", "Google Drive permission was denied or has expired. Upload again and approve access."],
    ["File tidak ditemukan di Google Drive.", "File not found in Google Drive."],
    ["Google Drive belum bisa membuka file ini. Coba lagi sebentar lagi.", "Google Drive couldn't open this file yet. Try again shortly."],
    ["File ini ada di tempat sampah Google Drive.", "This file is in the Google Drive trash."],
    ["Gagal mengunduh file dari Google Drive. Coba lagi sebentar lagi.", "Couldn't download the file from Google Drive. Try again shortly."],
    ["Unduhan dari Google Drive terputus. Coba lagi sebentar lagi.", "The download from Google Drive was interrupted. Try again shortly."],
    ["Server belum memiliki pustaka pembaca untuk format ini ({1}). Simpan file sebagai .xlsx lalu unggah ulang, atau hubungi admin.", "The server can't read this format yet ({1}). Save the file as .xlsx and upload again, or contact the admin."],
    ["File/spreadsheet tidak bisa dibaca. Pastikan formatnya didukung (.xlsx/.xls/.xlsm) dan, untuk link, aksesnya publik.", "The file/spreadsheet can't be read. Make sure the format is supported (.xlsx/.xls/.xlsm) and, for links, that access is public."],
    ["Tidak ada data yang bisa dibaca dari file/link ini", "No readable data in this file/link"],
    ["Tidak ada file", "No file"],
    ["File belum bisa dibaca. Pastikan formatnya .xlsx/.xls/.xlsm, tidak rusak, dan tidak diberi kata sandi.", "The file couldn't be read. Make sure it's .xlsx/.xls/.xlsm, not corrupted, and not password protected."],
    ["Link belum bisa dibuka. Pastikan link-nya benar dan filenya bisa diakses publik, lalu coba lagi.", "The link couldn't be opened. Check that it's correct and publicly accessible, then try again."],
    ["File dari Google Drive belum bisa diproses. Pastikan formatnya .xlsx/.xls/.xlsm lalu coba lagi.", "The Google Drive file couldn't be processed. Make sure it's .xlsx/.xls/.xlsm and try again."],
    ["Sheet tidak ditemukan.", "Sheet not found."],
    ["Sheet tidak ditemukan", "Sheet not found"],
    ["Kolom {1} tidak ada di sheet ini", "Column {1} doesn't exist in this sheet"],
    ["Aksi tidak dikenal: {1}", "Unknown action: {1}"],
    ["Aksi pada data belum berhasil dijalankan. Coba lagi atau pilih aksi lain.", "The action couldn't be applied. Try again or choose another action."],
    ["Posisi sel tidak valid", "Invalid cell position"],
    ["Posisi sel di luar batas Excel", "Cell position is outside Excel's limits"],
    ["Isian terlalu panjang (maksimal {1} karakter)", "Input is too long (maximum {1} characters)"],
    ["Sel terlalu jauh dari data (maksimal {1} baris / {2} kolom setelah data terakhir)", "The cell is too far from the data (maximum {1} rows / {2} columns past the last data)"],
    ["Terlalu banyak rumus isian (maksimal {1} per sheet)", "Too many formulas (maximum {1} per sheet)"],
    ["row_start/row_count harus angka", "row_start/row_count must be numbers"],
    ["row_start/row_end harus angka.", "row_start/row_end must be numbers."],
    ["start_row/start_col harus angka.", "start_row/start_col must be numbers."],
    ["sheet dan columns (daftar nama kolom) wajib diisi.", "sheet and columns (list of column names) are required."],
    ["Kolom tidak ditemukan: {1}", "Column not found: {1}"],
    ["Pilihan kosong atau formatnya salah.", "The selection is empty or badly formatted."],
    ["Pilihan terlalu besar (maksimal {1} sel).", "The selection is too large (maximum {1} cells)."],
    ["Referensi antar-sheet belum didukung.", "Cross-sheet references aren't supported yet."],
    ["Array konstan / referensi tabel belum didukung.", "Array constants / table references aren't supported yet."],
    ["Nama tidak dikenal: {1}", "Unknown name: {1}"],
    ["Karakter tidak valid: {1}", "Invalid character: {1}"],
    ["Ada bagian rumus yang tidak bisa dibaca.", "Part of the formula can't be read."],
    ["Kurung buka hilang setelah nama fungsi.", "Missing opening parenthesis after the function name."],
    ["Kurung tutup atau pemisah argumen hilang.", "Missing closing parenthesis or argument separator."],
    ["Kurung tutup hilang.", "Missing closing parenthesis."],
    ["Rumus tidak lengkap atau ada operator di tempat yang salah.", "The formula is incomplete or has a misplaced operator."],
    ["Rumus harus diawali tanda =", "A formula must start with ="],
    ["Rumus kosong.", "The formula is empty."],
    ["Rumus terlalu panjang (maksimal {1} karakter).", "The formula is too long (maximum {1} characters)."],
    ["Rumus terlalu bersarang.", "The formula is nested too deeply."],
    ["Fungsi {1} belum didukung.", "The {1} function isn't supported yet."],
    ["Rumus tidak bisa dibaca.", "The formula can't be read."],
    ["IF butuh 2 atau 3 argumen.", "IF needs 2 or 3 arguments."],
    ["IFERROR butuh 2 argumen.", "IFERROR needs 2 arguments."],
    ["{1} butuh {2} argumen.", "{1} needs {2} arguments."],
    ["TEXTJOIN butuh pemisah, abaikan-kosong, dan minimal 1 teks.", "TEXTJOIN needs a delimiter, ignore-empty, and at least 1 text."],
    ["File ini belum punya sheet yang bisa dibuat slide.", "This file has no sheet that can be turned into slides."],
    ["Deck slide tidak valid.", "Invalid slide deck."],
    ["Terlalu banyak slide (maksimal {1}).", "Too many slides (maximum {1})."],
    ["Deck terlalu besar (maksimal {1} KB).", "The deck is too large (maximum {1} KB)."],
    ["Ada slide dengan jenis yang tidak dikenal.", "A slide has an unknown type."],
    ["Struktur deck terlalu kompleks.", "The deck structure is too complex."],
    ["Ada teks slide yang terlalu panjang.", "Some slide text is too long."],
    ["Ada daftar di slide yang terlalu panjang.", "A list on a slide is too long."],
    ["Slide belum berhasil dibuat. Coba lagi sebentar lagi.", "The slides couldn't be created. Try again shortly."],
    ["Slide masih kosong, belum ada yang bisa dirapikan.", "The slides are empty, there's nothing to polish."],
    ["Asisten AI belum bisa merapikan slide sekarang. Slide aslinya tetap aman, coba lagi nanti.", "The AI assistant can't polish the slides right now. Your original slides are safe; try again later."],
    ["Slide masih kosong, belum ada yang bisa diunduh.", "The slides are empty, there's nothing to download."],
    ["File PowerPoint belum berhasil dibuat. Coba lagi sebentar lagi.", "The PowerPoint file couldn't be created. Try again shortly."],
    ["Tulis pertanyaanmu dulu, lalu kirim lagi.", "Type your question first, then send it again."],
    ["Asisten AI sedang sibuk atau ada gangguan sementara. Tunggu beberapa saat lalu coba lagi.", "The AI assistant is busy or temporarily unavailable. Wait a moment and try again."],
    ["Silakan masuk dulu.", "Please sign in first."],
    ["Terlalu banyak permintaan. Coba lagi dalam sekitar {1} detik.", "Too many requests. Try again in about {1} seconds."],
    ["Terlalu banyak permintaan. Coba lagi dalam sekitar {1} menit.", "Too many requests. Try again in about {1} minutes."],
    ["Terlalu banyak permintaan. Coba lagi dalam sekitar {1} jam.", "Too many requests. Try again in about {1} hours."],
    ["Fitur AI sedang dinonaktifkan sementara. Rekap, rumus, manipulasi data, dan slide tanpa AI tetap bisa dipakai.", "AI features are temporarily disabled. Summaries, formulas, data tools, and non-AI slides still work."],
    // edit data lewat chat (lib/chat_actions.py)
    ["Perintah edit tidak valid.", "Invalid edit command."],
    ["Perintah edit harus berisi 1 sampai {1} perubahan.", "An edit command must contain 1 to {1} changes."],
    ["Kolom {1} diubah dua kali dalam satu perintah.", "Column {1} is changed twice in one command."],
    ["Rumus terlalu berat untuk data sebesar ini. Hindari rumus yang membaca seluruh kolom di tiap baris.", "This formula is too heavy for data this size. Avoid formulas that read a whole column in every row."],
    ["Semua hasil rumus {1} galat ({2}). Rumus tidak cocok untuk data ini.", "Every result of {1} is an error ({2}). The formula doesn't fit this data."],
  ];

  function translateServer(text) {
    if (lang() !== "en" || typeof text !== "string") return text;
    for (var i = 0; i < SERVER_EN.length; i++) {
      var order = [];
      var pattern = SERVER_EN[i][0]
        .replace(/[.*+?^$()|[\]\\]/g, "\\$&")
        .replace(/\{(\d)\}/g, function (_, n) {
          order.push(n);
          return "(.+?)";
        });
      var match = text.match(new RegExp("^" + pattern + "$"));
      if (!match) continue;
      var vars = {};
      order.forEach(function (n, k) {
        var value = match[k + 1];
        // angka ribuan gaya Indonesia (55.501) -> gaya Inggris (55,501)
        vars[n] = /^\d{1,3}(\.\d{3})+$/.test(value) ? value.replace(/\./g, ",") : value;
      });
      return fill(SERVER_EN[i][1], vars);
    }
    return text; // pesan yang belum terdaftar ditampilkan apa adanya
  }

  var nativeFetch = window.fetch;
  if (typeof nativeFetch === "function") {
    window.fetch = function () {
      return nativeFetch.apply(this, arguments).then(
        function (res) {
          var nativeJson = res.json;
          res.json = function () {
            return nativeJson.call(res).then(
              function (data) {
                if (data && typeof data.error === "string") data.error = translateServer(data.error);
                return data;
              },
              function () {
                // Body bukan JSON (teks polos / HTML dari server atau platform)
                throw new Error(forStatus(res.status));
              }
            );
          };
          return res;
        },
        function (err) {
          if (err && err.name === "AbortError") throw err; // dibatalkan sengaja (mis. pindah halaman)
          throw new Error(navigator.onLine === false ? msg("offline") : msg("network"));
        }
      );
    };
  }

  window.MejaHttp = {
    forStatus: forStatus,
    translateServer: translateServer,
    checkUploadSize: checkUploadSize,
    message: msg,
    renderStatus: renderStatus,
  };
})();
