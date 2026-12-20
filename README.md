# Talkins

Web app Flask untuk **mengobrol dengan data Excel/spreadsheet**. Ada dua cara memasukkan data:
**unggah file Excel** atau **tempel link spreadsheet** (Google Sheets publik atau URL file `.xlsx`).
Lalu tanya dengan bahasa sehari-hari (Indonesia/Inggris), lihat angka dan grafik, rapikan data,
otak-atik rumus, dan jadikan slide.
Yang diubah hanya salinan kerja di server; file di komputer maupun spreadsheet online pengguna tidak disentuh.

## Fitur

**Masukkan data (dua metode)**
- **File:** `.xlsx`, `.xls`, `.xlsm`, satu atau banyak sheet
- **Link spreadsheet:** Google Sheets publik (Share → Anyone with the link → Viewer) atau URL file Excel publik (maks. 20 MB, anti-SSRF)
- File besar lewat Google Drive (maks. 30 MB, dapat diubah)
- Upload langsung di Vercel maks. 4 MB
- Deteksi file atau link yang sudah pernah dimasukkan
- Daftar file dan link di dashboard bisa ditampilkan sebagai **List** atau **Grid** (pilihan diingat di peramban)

**Chat dengan data**
- AI menyusun query SQL yang dijalankan di server (DuckDB) pada seluruh baris
- Grafik donut, kolom, dan garis langsung di chat
- Ubah data atau buat kolom baru lewat chat (pratinjau dulu, lalu **Terapkan**)
- Indikator progres, salin, dan kirim ulang pertanyaan
- Hanya menjawab seputar isi file atau spreadsheet yang dimasukkan
- Bahasa jawaban chatbot mengikuti bahasa pertanyaan user (Indonesia, English, atau bahasa lain), bukan bahasa tombol ID/EN
- Bahasa awal otomatis menurut negara pengunjung (Indonesia → Indonesia, negara lain → English); bisa diganti lewat tombol ID/EN

**Olah data**
- Tampilan seperti Excel dan edit sel, termasuk rumus
- Buang baris kosong/duplikat, urutkan, filter, ubah ke angka, hapus kolom
- Reset ke data asli dan unduh salinan `.xlsx` (sumber asli, baik file maupun link, tidak diubah)

**Rumus, rekap, slide**
- Tab Rumus: rumus per sel, sumbernya, dan saran rumus
- Tab Rekap: duplikat, sel kosong, format, galat, statistik, grafik
- Slide otomatis dari data, dirapikan dengan AI (opsional), mode presentasi, unduh `.pptx`

**Akun dan antarmuka**
- Daftar/masuk manual atau Google (tombol dan One Tap)
- Pengaturan username, kata sandi, hapus akun
- Bahasa Indonesia/Inggris, tema gelap/terang

## Teknologi

Flask, pandas, openpyxl, DuckDB, Neon Postgres, Google Gemini (utama), Groq (cadangan),
python-pptx, HTML/CSS/JS tanpa framework, deploy di Vercel.

## Struktur

```
api/index.py         routing Flask
lib/auth.py          akun, login Google, pengaturan
lib/db.py            schema dan query Postgres
lib/excel_engine.py  baca file atau link, olah data, ekspor
lib/chat_engine.py   chat, query, grafik
lib/chat_actions.py  ubah data lewat chat
lib/query_engine.py  eksekusi SQL di DuckDB
lib/cell_formula.py  perhitungan rumus sel
lib/formula_engine.py saran rumus
lib/recap_engine.py  rekap otomatis
lib/slide_engine.py  slide dan PPTX
lib/data_readme.py   ringkasan data untuk AI
lib/guard.py         rate limit dan pencatatan pemakaian AI
lib/safe_fetch.py    unduh link dengan aman
templates/, static/  antarmuka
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
| `APP_BASE_URL`, `GOOGLE_REDIRECT_URI` | Menimpa alamat redirect (opsional) | - |
| `REQUIRE_LOGIN` | `0` mengizinkan tamu | `1` |
| `DRIVE_MAX_MB`, `URL_MAX_MB` | Batas ukuran file | `30`, `20` |
| `GUEST_RETENTION_DAYS` | Masa simpan file/link tamu | `30` |
| `CRON_SECRET` | Wajib agar pembersihan harian berjalan | - |
| `ADMIN_TOKEN` | Akses laporan `/api/admin/usage` | - |
| `COMPANY_NAME`, `CONTACT_EMAIL` | Ditampilkan di halaman Privasi/Syarat | - |
| `CSP_MODE` | Mode Content Security Policy | `report-only` |

## Batas pemakaian bawaan

| Aksi | Per pengguna | Per IP |
|---|---|---|
| Chat | 8/menit, 150/hari | 60/menit, 2000/hari |
| Rapikan slide (AI) | 3/menit, 30/hari | 20/menit, 300/hari |
| Unggah | 6/menit, 60/hari | 30/menit, 600/hari |

Dapat diubah lewat env `RL_<JENIS>_<USER|IP>_<MIN|DAY>`, mis. `RL_CHAT_USER_DAY=50`
(`0` = tanpa batas). Batas ini tidak menambah kuota dari penyedia AI.

## Privasi

Pertanyaan, riwayat chat, contoh baris, ringkasan data, dan hasil query (bisa memuat isi baris)
dikirim ke Google Gemini atau Groq. Jangan unggah data sangat sensitif. Detail ada di `/privasi`.

## Batasan

- Jawaban AI bisa keliru; periksa hasil yang penting.
- Rumus bawaan hanya terbaca dari `.xlsx/.xlsm` (500 baris pertama tiap sheet).
- Setelah urutkan/filter/hapus baris, info rumus per sel tidak tersedia sampai di-reset.
- Belum ada paket berbayar, pembayaran, atau berbagi file antar tim.

## Lisensi

MIT, lihat [LICENSE](LICENSE).
