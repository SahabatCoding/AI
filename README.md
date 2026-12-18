# Prototipe tanya-jawab data mart

Semua data di sini **fiktif**. Hasil ukur terbaru ada di [LAPORAN-v2.md](LAPORAN-v2.md), hasil v1 di [LAPORAN.md](LAPORAN.md).

## Menjalankan (PowerShell, dari folder `prototipe`)

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python data\seed.py
.venv\Scripts\python -m pytest -q
.venv\Scripts\python src\cli.py "Berapa outstanding cabang Melati Maret 2026?"
```

Opsi CLI: `--quiet` (satu baris per tahap), `--json-log` (simpan ke `logs/<tanggal>.jsonl`),
`--grup keuangan` (ganti hak akses). Tanpa pertanyaan = mode tanya berulang.

API key dibaca dari environment variable `TOKENKU_API_KEY`, base URL dari `TOKENKU_BASE_URL`. Jangan tulis keduanya di file.

## Halaman chat

```powershell
.venv\Scripts\python src\web.py
```

Buka http://localhost:8600. Kiri = sesi, tengah = percakapan, kanan = log teknis dan statistik sesi.

- **Pengguna** di kanan atas menentukan hak akses dan memory. Daftarnya ada di `config.yaml`.
- **Pengaturan sesi:** tanpa LLM (hanya tahap 1-4), tanpa memory, tanpa cache pola, ganti model.
- **Memory saya:** pola yang tersimpan, pilihan yang diingat, dan istilah pribadi. Semuanya bisa dihapus.
- **Persetujuan memory** hanya muncul untuk pengguna Squad Reporting.
- **Unduh .md** menghasilkan log sesi yang bisa dikirim ke AI pemeriksa.
- Ubah `data/metric_registry.yaml` atau `data/allowlist.yaml`, lalu tanya lagi. Tidak perlu mulai ulang.
  Naikkan `versi` metrik bila rumusnya berubah, supaya memory lama tidak terpakai.

Bawaannya hanya bisa dibuka dari komputer itu sendiri. `--host 0.0.0.0` membukanya ke jaringan **tanpa login**:
siapa pun bisa memakai kuota LLM dan melihat sesi semua orang.

### Grafik

- Muncul otomatis: garis untuk rincian per waktu, batang untuk rincian per cabang/wilayah/produk. Satu angka tampil besar tanpa grafik.
- Bentuknya dipilih kode di `src/chart.py` dan digambar browser dari baris tabel yang sama. LLM tidak terlibat dan tidak ada library luar.
- Tipe bisa diganti lewat pilihan di atas grafik, atau disebut di pertanyaan ("pie chart", "batang tegak"). Donat hanya muncul sebagai pilihan bila paling banyak 5 bagian.
- Dua rincian sekaligus, misalnya "per produk per bulan", tampil sebagai batang bertumpuk.
- Lebih dari 24 kategori atau 6 warna: yang teratas tampil, sisanya digabung jadi "Lainnya". Hanya untuk metrik dengan `bisa_dijumlah: true` di kamus; rata-rata tidak pernah dijumlah.
- Lebih dari 24 titik waktu, atau hasil lebih dari 100 baris, hanya tampil sebagai tabel dengan alasannya.
- "Tren" tanpa rentang waktu ditanyakan dulu (misalnya 3, 6, atau 12 bulan terakhir).
- Bila ada periode tanpa data, garis diputus, tidak disambung.

### Kata, sinonim, dan definisi

- "Apa arti outstanding?" dijawab dari kamus, tanpa LLM.
- `bukan_typo` di `data/allowlist.yaml`: kata yang tidak boleh dikoreksi. Tambahkan di sini bila ada kata sah yang berubah.
- `calon_sinonim`: kata belum resmi yang memunculkan saran. Pilihan user terkumpul di menu Persetujuan memory. Setelah pemilik bisnis setuju, pindahkan kata itu ke `sinonim` di `data/metric_registry.yaml`.
- Dua periode ("bulan lalu vs bulan ini") tampil sebagai dua kolom dengan selisih.

## Set data uji

| Set | Isi | Dipakai untuk |
|---|---|---|
| `mini` (bawaan aplikasi) | 8 cabang, sekitar 5 ribu baris | demo dan soal uji yang sudah ada |
| `kecil` | 15 cabang, 4.667 pinjaman, 60 ribu baris, dengan kasus tepi | akurasi |
| `besar` | 15 cabang, 78 ribu pinjaman, 1 juta baris (sekitar 120 MB) | kecepatan |

```bash
python data/seed_uji.py kecil
python data/seed_uji.py besar
```

Untuk memakainya di halaman chat, ganti `database: path:` di `config.yaml` menjadi `data/uji_kecil.db`, lalu jalankan ulang server.
Evaluasi memakai `--data mini|kecil|besar` (bawaan: `kecil`). `--balasan <hasil_*.json>` memakai ulang balasan LLM yang tersimpan, jadi gratis.

## Evaluasi

```powershell
.venv\Scripts\python eval\run_eval.py --ulang 3
```

Menjalankan 47 soal di `tests/questions_30.yaml` dan `tests/questions_v2.yaml` (sekitar 126 pertanyaan lewat LLM) dan menyimpan hasil ke `eval/`.
Untuk membandingkan model atau penyedia, ubah bagian `llm` di `config.yaml` lalu jalankan lagi.

## Membaca log

Contoh keluaran nyata untuk pertanyaan yang ditolak di tahap 3:

```
┌─ [1/8] INPUT     OK  0.0 ms ────────────────────────────────────────────────────────────────────┐
│ pertanyaan asli  Berapa pinjaman menunggak di wilayah Barat?                                    │
│ grup user        manajemen                                                                      │
│ catatan          teks asli hanya ada di laptop ini, tidak dikirim ke LLM                        │
└─────────────────────────────────────────────────────────────────────────────────────────────────┘
┌─ [2/8] SANITIZER OK  0.8 ms ────────────────────────────────────────────────────────────────────┐
│ pertanyaan berplaceholder   berapa pinjaman menunggak di wilayah {wilayah_1}?                   │
│ peta placeholder (lokal,    {                                                                   │
│ TIDAK dikirim)                "wilayah_1": "Barat"                                              │
│                             }                                                                   │
│ typo dikoreksi              -                                                                   │
│ kata ditolak                -                                                                   │
└─────────────────────────────────────────────────────────────────────────────────────────────────┘
┌─ [3/8] FILTER    DITOLAK  0.3 ms ───────────────────────────────────────────────────────────────┐
│ jumlah metrik      8 di kamus -> 6 setelah buang draf -> 6 sesuai hak grup                      │
│ kandidat (skor)    -                                                                            │
│ metrik penghalang  pinjaman_menunggak (masih draf)                                              │
│ dimensi yang ikut  -                                                                            │
│ Alasan: Belum ada definisi untuk pertanyaan ini.                                                │
└─────────────────────────────────────────────────────────────────────────────────────────────────┘
[4/8] PAYLOAD   DILEWATI  0.0 ms  alur berhenti di tahap sebelumnya
[5/8] LLM       DILEWATI  0.0 ms  alur berhenti di tahap sebelumnya
[6/8] VALIDASI  DILEWATI  0.0 ms  alur berhenti di tahap sebelumnya
[7/8] SQL       DILEWATI  0.0 ms  alur berhenti di tahap sebelumnya
[8/8] HASIL     DILEWATI  0.0 ms  alur berhenti di tahap sebelumnya

Belum ada definisi untuk pertanyaan ini.
Apakah maksudmu: Rata-rata Hari Tunggakan, Jumlah Pinjaman Aktif, Outstanding Pinjaman?
```

| Status | Arti |
|---|---|
| OK | Tahap selesai, alur lanjut |
| DITOLAK | Dihentikan dengan sengaja oleh aturan, alasannya tertulis |
| GAGAL | Ada kesalahan teknis |
| DILEWATI | Tidak dijalankan karena alur sudah berhenti |

- **Tahap 2** menunjukkan apa yang disamarkan. Peta placeholder memuat nilai asli dan hanya ada di laptop.
- **Tahap 3** menunjukkan skor. Puluhan = nama atau sinonim cocok utuh, di bawah 5 = hanya sebagian kata cocok.
- **Tahap 4** memuat seluruh isi yang dikirim ke penyedia LLM, tanpa prompt tersembunyi.
- **Tahap 5** memuat balasan mentah, **tahap 6** cek yang lolos. Balasan yang salah ditolak, tidak diulang otomatis.
- **Tahap 7** memuat SQL dan parameternya, **tahap 8** tabel hasil. `posisi_tanggal` = tanggal saldo yang dipakai.
- `log_masking: true` di `config.yaml` menyamarkan nilai asli di log. **Wajib aktif bila memakai data asli.** Awalnya mati karena datanya fiktif.
- Catatan yang sama disimpan di `data/audit.db`, tabel `audit_log`, **termasuk pertanyaan asli dan hasil query**.

## Aturan yang perlu diketahui

- Potret saldo diambil tiap Jumat dan akhir bulan, sehingga tabel fakta sekitar 5.000 baris.
- Metrik `saldo_akhir` memakai potret terakhir dalam periode. Menjumlah semua tanggal akan
  menghitung pinjaman yang sama berkali-kali.
- `jml_pinjaman_baru` dihitung dari `tgl_pencairan`. Definisi final menunggu pemilik bisnis.
- Bulan atau kuartal tanpa tahun memakai tahun dari `tanggal_acuan` di `config.yaml`.
- Rentang hanya didukung antar bulan ("Januari sampai Maret 2026"). Tanggal persis belum didukung.
- Menyebut metrik draf selalu dijawab "belum ada definisi", walau ada metrik lain yang mirip.
- Pertanyaan ambigu ("berapa pinjaman", "dari Juli 2026") dijawab dengan pertanyaan balik, maksimal satu kali.
- Semua syarat di pertanyaan wajib muncul di balasan LLM. Bila ada yang terlewat, balasan ditolak.
- Kata baru ditambahkan di `data/allowlist.yaml`, sinonim metrik di `data/metric_registry.yaml`.
- Nama kolom database sengaja berbeda dari istilah di kamus, supaya kebocoran mudah dideteksi.
- `tests/acuan.py` berisi SQL tulisan tangan yang menjadi angka kunci untuk fase berikutnya.
- Satu pertanyaan = satu metrik. Bila menyebut dua, user diminta memilih.
- Cabang tanpa pinjaman aktif tidak muncul di rincian per cabang.

## Keamanan, kamus bisnis, dan memory istilah (v3)

**Hanya untuk lingkungan uji dengan data dummy.** Identitas pengguna dikirim klien dan belum diautentikasi.
Grup selalu diambil dari daftar `pengguna` di `config.yaml`, tidak pernah dari klien (`src/access.py`).

- **Gerbang akses** (tahap 1, sebelum cache): pengguna terdaftar, grup sesuai, grup ada di `datamart.grup_akses`.
  Hit cache jawaban diperiksa ulang: metrik masih tervalidasi, versinya sama, dan grup masih berhak.
- **Kamus bisnis** (`src/dictionary.py`): hanya tabel/kolom di `kamus_bisnis.sumber` yang dibaca, dipaksa
  authorizer SQLite pada koneksi read-only. Snapshot disimpan di `data/kamus.db` dan dicek ulang tiap
  `sinkron_menit`. Refresh manual hanya oleh admin (`autentikasi.admin`). Sinkron gagal atau kamus lebih tua dari
  `maks_usang_jam` tidak melonggarkan apa pun; istilah baru justru tidak dikirim ke LLM.
- **Deteksi sensitif** (tahap 2): email, URL, telepon, pola ID dari `kamus_bisnis.pola_id` (format DUMMY),
  nilai berperlakuan `blokir` (persis dan mirip), nama setelah gelar, NIK, dan kata berhuruf kapital yang tidak
  dikenal. Semua ditolak; log hanya mencatat jenisnya. Teks asli tidak dicatat di log tahap 1 bila memuat kata
  yang belum dikenal.
- **Istilah baru ke LLM** (`istilah_baru.aktif`, **default false**). Bila aktif, kata di luar allowlist hanya
  dikirim bila semuanya ada di `data/kosakata_umum.txt` (dummy), tidak mirip nilai bisnis atau kode, paling
  banyak `maks_kata`, dan paling banyak `rasio_maks` dari pertanyaan. Selain itu ditahan tanpa mencatat katanya.
  Jangan diaktifkan di production sebelum ada persetujuan keamanan.
- **Validasi pemetaan LLM**: istilah harus yang dikirim, arti hanya kata allowlist (bukan `belum_didukung`,
  bukan nilai bisnis), instruksi harus cocok dengan query spec. Setelah itu pertanyaan dinormalisasi, lalu
  allowlist, filter metrik (hak akses), dan validasi spec diulang. Istilah yang tidak dipahami = status `clarify`,
  user diminta menulis ulang.
- **Memory istilah** (`memory_istilah` di `data/memory.db`): pemetaan baru disimpan sebagai `kandidat` dan hanya
  dipakai pengusulnya. Menjadi global (`terkonfirmasi`) hanya lewat penyetuju; suara "benar" dari user hanya
  informasi pendukung. Lingkup `umum` berlaku lintas divisi, lingkup `bisnis` hanya untuk data mart dan grup
  yang sama. Spec dari pertanyaan berisi istilah kandidat tidak disimpan ke memory personal.
  Koreksi, nonaktifkan, dan hapus lewat dialog persetujuan global (penyetuju).
- Singkatan seperti `brp` dan `jml` tetap ditangani lokal oleh `singkatan` di `data/allowlist.yaml`.
- Arti dari LLM hanya boleh memakai `allowed_words` yang dikirim di payload (kata umum dan instruksi, tanpa
  istilah metrik). Validator memakai himpunan yang sama. Kandidat dari LLM tidak dipakai ulang siapa pun
  sebelum disetujui penyetuju.

### Calon sinonim metrik (lokal, tanpa LLM)

Kata yang belum dikenal (contoh: "hutang") tidak perlu ditambahkan manual ke `metric_registry.yaml`.

1. **Memory istilah yang sudah disetujui** dipakai lebih dulu. Artinya selalu sinonim resmi metrik saat ini,
   dan hanya berlaku bila metriknya masih tervalidasi, versinya sama, dan grup user berhak.
2. **Konteks kalimat** (`src/synonym.py`): kata asing dianggap pengganti satu kata di nama/sinonim metrik.
   "**sisa** hutang" → Outstanding Pinjaman (sisa pinjaman), "hutang **aktif**" → Jumlah Pinjaman Aktif,
   "**rata-rata** hutang" → dua pilihan. Kata pendamping harus khas (kata "pinjaman" saja tidak cukup).
   Seluruh kalimat lalu diperiksa ulang oleh filter metrik: metrik draf, di luar hak grup, atau yang sudah
   disebut utuh tidak disarankan.
3. **`calon_sinonim`** di `allowlist.yaml` tetap dipakai bila ada, tetapi tidak wajib dirawat, dan tetap
   diperiksa terhadap seluruh kalimat.
4. User memilih metrik dari tombol saran. Pilihan **hanya berlaku untuk pertanyaan itu** dan dicatat sebagai
   bukti. Pilihan diperiksa ulang di server. "Jawaban salah" menghapus bukti itu.
5. Penyetuju menyetujui atau menolak di dialog persetujuan global (bagian "Calon sinonim metrik"). Setelah
   disetujui, kata itu dipakai untuk semua user data mart yang berhak atas metriknya. Satu kata = satu metrik.

Hanya untuk satu kata asing per pertanyaan. Kata yang sama atau mirip nilai master data (mis. "gadaian" mirip
produk "Gadai ...") tidak disarankan. Matikan lewat `sinonim_lokal.aktif: false`.

## Kecepatan dan cache (`config.yaml`)

| Pengaturan | Fungsi |
|---|---|
| `cache.pola_aktif` | Pola pertanyaan yang sama tidak memanggil LLM lagi, walau cabang atau periodenya berbeda. Tersimpan di `data/cache.db`, hanya berisi placeholder |
| `cache.jawaban_detik` | Pertanyaan identik dari user yang sama dijawab dari memori. Hanya terasa di mode tanya berulang |
| `filter.rasio_skor` | Metrik dengan skor jauh di bawah yang teratas tidak dikirim |
| `batas_total_detik` | Batas waktu satu pertanyaan (10 detik). Lewat dari ini user mendapat "tidak bisa menjawab", tanpa diulang otomatis |
| `llm.cadangan_detik` | Kirim panggilan kedua bila yang pertama lambat (2,5 detik). Menambah biaya token |

Perilaku cache pola:

- **Kunci:** hash dari isi payload (pertanyaan berplaceholder, metrik yang boleh dilihat grup, aturan) dan pengaturan LLM. Kamus, hak akses, atau model berubah berarti kunci berubah, jadi tidak perlu dibersihkan manual.
- **Isi:** hanya balasan LLM yang lolos validasi, berisi placeholder. Tidak ada nilai asli atau hasil query. Angka selalu dihitung ulang dari database.
- **Masa berlaku:** `cache.pola_hari` (30 hari).
- **Hak akses:** diperiksa lebih dulu di tahap 3, jadi grup tanpa hak tetap ditolak walau pola itu sudah tersimpan.

Hapus `data/cache.db` bila ingin memaksa semua pertanyaan memanggil LLM lagi.
