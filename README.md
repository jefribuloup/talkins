# Talkins

Web app Flask untuk **mengobrol dengan data Excel/spreadsheet**. Ada dua cara memasukkan data:
**unggah file Excel** atau **tempel link spreadsheet** (Google Sheets publik atau URL file `.xlsx`).
Lalu tanya dengan bahasa sehari-hari (Indonesia/Inggris), lihat angka dan grafik, rapikan data,
otak-atik rumus, dan jadikan slide.
Yang diubah hanya salinan kerja di server; file di komputer maupun spreadsheet online pengguna tidak disentuh.

> **Status:** Talkins dikembangkan secara independen oleh **LONTARA ACCA SYSTEMS** (Makassar) dan saat ini
> belum menerima pendanaan dari pihak mana pun. Microsoft Excel, Google Sheets, Google Drive, dan Gemini adalah
> merek dagang pemiliknya masing-masing; Talkins tidak berafiliasi dengan, disponsori, atau didukung oleh mereka.
> Situs: <https://talkins.lontaras.com>

## Fitur

**Masukkan data (dua metode)**
- **File:** `.xlsx`, `.xls`, `.xlsm`, satu atau banyak sheet
- **Link spreadsheet:** Google Sheets publik (Share → Anyone with the link → Viewer) atau URL file Excel publik (maks. 20 MB, anti-SSRF)
- Dashboard dan popup unggah di workspace sama-sama punya dua tab: **File** dan **Link spreadsheet**
- File besar lewat Google Drive (maks. 30 MB, dapat diubah); unggah langsung di Vercel maks. 4 MB
- Batas isi: 500.000 sel per sheet, 1.000.000 sel per file, 30 sheet (dapat diubah, lihat env)
- Deteksi file atau link yang sudah pernah dimasukkan; daftar bisa ditampilkan sebagai **List** atau **Grid**

**Chat dengan data**
- AI menerima README data (kolom, tipe, rentang, contoh baris), menulis query SQL, server menjalankannya
  di **seluruh baris** (DuckDB), lalu AI menjelaskan hasilnya. Tidak bergantung pada fitur khusus satu model.
- Jawaban bisa berupa **tabel** dan **grafik** (donut, pie, batang, garis) langsung di chat
- **Ubah data lewat chat** (mis. "ubah kolom B jadi huruf besar", "buat kolom total"): pratinjau dulu, lalu tombol **Terapkan**
- Progres nyata per tahap (memuat, menghitung, menganalisis) dengan persentase
- Di bawah jawaban chatbot: **salin, audio (baca jawaban), bintang 1-5** (disimpan), dan **coba lagi**;
  di bawah pertanyaan user: salin dan kirim ulang; setiap pesan menampilkan waktu relatif ("5 menit yang lalu")
- Hanya menjawab seputar isi file atau spreadsheet yang dimasukkan
- Bahasa jawaban mengikuti bahasa pertanyaan; bahasa antarmuka awal mengikuti negara pengunjung (bisa diganti ID/EN)

**Olah data**
- Tampilan seperti Excel: edit sel, rumus, blok sel dengan **drag**, shift, atau ctrl
- **Klik kanan pada blok sel** (di HP: tekan lama) membuka menu: salin nilai, buat grafik dari blok,
  dan daftar rumus yang cocok dengan isi blok (SUM, AVERAGE, COUNT, IF, VLOOKUP, XLOOKUP, tanggal, teks, dst.)
  yang bisa disalin atau langsung ditulis ke sel di bawahnya
- Buang baris kosong/duplikat, urutkan, filter, ubah ke angka, hapus kolom
- Reset ke data asli dan unduh salinan `.xlsx` (sumber asli, baik file maupun link, tidak diubah)

**Rumus, rekap, slide**
- Tab Rumus: rumus per sel, sumbernya, dan saran rumus (termasuk XLOOKUP, DATEDIF, WEEKDAY)
- Tab Rekap: duplikat, sel kosong, format, galat, statistik, grafik
- Slide otomatis dari data, dirapikan dengan AI (opsional), mode presentasi, unduh `.pptx`

**Akun dan keamanan**
- Daftar/masuk manual atau Google (tombol dan One Tap; di HP memakai pengalihan halaman penuh)
- **Verifikasi email saat mendaftar**: akun baru (manual maupun Google) baru dibuat setelah tautan di email diklik
- **Lupa kata sandi**: tautan reset dikirim ke email akun (berlaku 30 menit, sekali pakai)
- Pengaturan username, kata sandi, hapus akun
- Halaman admin `/doktordum` (statistik pengguna), hanya untuk akun Google di `ADMIN_EMAILS`; selain itu 404

**Antarmuka**
- Bahasa Indonesia/Inggris dan tema gelap/terang; berpindah halaman tanpa reload penuh
- **Tampilan HP ala aplikasi**: menu ☰ (navigasi dan akun), tab bawah **Data | Chat & Rumus**, aksi file dalam satu menu

## Teknologi

Flask, pandas, openpyxl, DuckDB, Neon Postgres, Google Gemini (utama), Groq (cadangan),
python-pptx, HTML/CSS/JS tanpa framework, deploy di Vercel.

## Struktur

```
api/index.py           routing Flask, halaman admin /doktordum
lib/auth.py            akun, login Google, verifikasi email, lupa kata sandi
lib/db.py              schema dan query Postgres
lib/mailer.py          kirim email lewat SMTP
lib/excel_engine.py    baca file atau link, olah data, ekspor
lib/chat_engine.py     chat, query, tabel, grafik
lib/chat_actions.py    ubah data lewat chat (pratinjau dan terapkan)
lib/query_engine.py    eksekusi SQL aman di DuckDB
lib/data_readme.py     README data (ringkasan untuk AI)
lib/cell_formula.py    perhitungan rumus sel
lib/formula_engine.py  saran rumus
lib/recap_engine.py    rekap otomatis
lib/slide_engine.py    slide dan PPTX
lib/feedback.py        masukan pengguna
lib/guard.py           rate limit dan pencatatan pemakaian AI
lib/safe_fetch.py      unduh link dengan aman
templates/             halaman (index, dashboard, workspace, login, reset, admin, dst.)
static/css/            main, workspace, mobile, how, legal
static/js/             router, i18n, workspace, upload, mobile, admin, dst.
```

## Instalasi

Butuh Python dan database Postgres yang mendukung SSL (mis. Neon).

```bash
pip install -r requirements.txt
export DATABASE_URL="postgresql://...?sslmode=require"
export SECRET_KEY="string-acak-panjang"
export GEMINI_API_KEY="..."
python -c "from lib import db; db.init_db()"   # sekali, untuk database baru
python api/index.py                            # http://localhost:5000
```

**Deploy Vercel:** import repo, isi environment variables, lalu deploy.

**Login Google:** buat OAuth Client ID (Web) di Google Cloud Console.
- Authorized JavaScript origins: `https://DOMAIN` dan `http://localhost:5000`
- Authorized redirect URI: `https://DOMAIN/auth/google/callback`
- Untuk unggah via Drive, aktifkan Google Drive API (scope `drive.file`)

## Environment variables

| Variabel | Keterangan | Bawaan |
|---|---|---|
| `DATABASE_URL` / `POSTGRES_URL` | Koneksi Postgres (wajib) | - |
| `SECRET_KEY` | Kunci sesi (wajib di produksi) | - |
| `GEMINI_API_KEY` | AI utama | - |
| `GEMINI_MODEL`, `GEMINI_FALLBACK_MODEL` | Model Gemini | `gemini-flash-latest`, `gemini-flash-lite-latest` |
| `GROQ_API_KEY`, `GROQ_MODEL` | AI cadangan | model `openai/gpt-oss-120b` |
| `LLM_MAX_OUTPUT_TOKENS` | Batas keluaran AI | `4096` |
| `AI_ENABLED` | `0` mematikan fitur AI | `1` |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Login Google dan Drive | - |
| `APP_BASE_URL` | Alamat situs, mis. `https://talkins.lontaras.com`; **wajib** agar tautan email (verifikasi, reset) benar | - |
| `GOOGLE_REDIRECT_URI` | Menimpa alamat redirect Google (opsional) | - |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | Server email pengirim; **wajib** untuk verifikasi pendaftaran dan lupa kata sandi | port `465` |
| `MAIL_FROM` | Nama dan alamat pengirim, mis. `Talkins <no-reply@lontaras.com>` | `SMTP_USER` |
| `ADMIN_EMAILS` | Email akun Google yang boleh membuka `/doktordum` (pisahkan dengan koma) | - |
| `REQUIRE_LOGIN` | `0` mengizinkan tamu | `1` |
| `DRIVE_MAX_MB`, `URL_MAX_MB` | Batas ukuran file | `30`, `20` |
| `MAX_SHEETS`, `MAX_SHEET_CELLS`, `MAX_TOTAL_CELLS`, `MAX_UNZIPPED_MB` | Batas isi file | `30`, `500000`, `1000000`, `60` |
| `QUERY_TIMEOUT_SECONDS`, `QUERY_MEMORY_LIMIT` | Batas query DuckDB dari chat | `10`, `512MB` |
| `GUEST_RETENTION_DAYS` | Masa simpan file/link tamu | `30` |
| `CRON_SECRET` | Wajib agar pembersihan harian berjalan | - |
| `ADMIN_TOKEN` | Akses laporan `/api/admin/usage` dan daftar masukan | - |
| `COMPANY_NAME`, `CONTACT_EMAIL` | Ditampilkan di halaman Privasi/Syarat | - |
| `CSP_MODE` | Mode Content Security Policy | `report-only` |

## Batas pemakaian bawaan

| Aksi | Per pengguna | Per IP |
|---|---|---|
| Chat | 30/menit, 150/hari (masa uji coba; semula 8/menit) | 60/menit, 2000/hari |
| Rapikan slide (AI) | 3/menit, 30/hari | 20/menit, 300/hari |
| Unggah | 6/menit, 60/hari | 30/menit, 600/hari |

Dapat diubah lewat env `RL_<JENIS>_<USER|IP>_<MIN|DAY>`, mis. `RL_CHAT_USER_DAY=50`
(`0` = tanpa batas). Batas ini tidak menambah kuota dari penyedia AI. Pendaftaran, masuk, verifikasi, dan
lupa kata sandi punya batas sendiri per IP dan per alamat email (mis. 2 email per menit per alamat).

## Privasi

Pertanyaan, riwayat chat, contoh baris, ringkasan data, dan hasil query (bisa memuat isi baris)
dikirim ke Google Gemini atau Groq. Jangan unggah data sangat sensitif. Detail ada di `/privasi`.

## Batasan

- Jawaban AI bisa keliru; periksa hasil yang penting.
- Rumus bawaan hanya terbaca dari `.xlsx/.xlsm` (500 baris pertama tiap sheet).
- Setelah urutkan/filter/hapus baris, info rumus per sel tidak tersedia sampai di-reset.
- Rumus yang bisa dihitung server terbatas pada fungsi yang didukung (sekitar 45, termasuk XLOOKUP dan fungsi tanggal);
  fungsi lain dijawab "belum didukung".
- Sesi login lama di perangkat lain belum otomatis keluar setelah kata sandi direset.
- Belum ada paket berbayar, pembayaran, atau berbagi file antar tim.

## Lisensi

MIT, lihat [LICENSE](LICENSE).
