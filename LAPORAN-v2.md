# Laporan Prototipe Tanya-Jawab Data Mart v2

Tanggal: 16 Desember 2026. Semua data fiktif. Sumber angka: `eval/hasil_2026-12-16_1049_deepseek-v4-1-flash.json`, kecuali disebutkan lain. Hasil v1 ada di [LAPORAN.md](LAPORAN.md).

## 1. Ringkasan

**Semua target ukur di prompt v2 tercapai pada evaluasi ini.** Yang belum terjawab: kestabilan TokenKu di jam lain, dan definisi metrik dari pemilik bisnis.

| Ukuran | v1 | v2 | Target | Tercapai |
|---|---|---|---|---|
| Akurasi, termasuk panggilan yang gagal | 100% (69/69) | 100% (111/111) | ≥ 90% | Ya |
| Recall filter, 30 teratas | 100% | 100% | ≥ 95% | Ya |
| LLM p50 | 1,4 detik | 1,5 detik | ≤ 3 detik | Ya |
| LLM p95 | 5,8 detik | 4,5 detik | ≤ 6 detik | Ya |
| LLM terlama | 20,1 detik | 9,3 detik | batas total 10 detik | Ya |
| Jalur lokal p95 | 1,07 detik | 0,07 detik | < 1 detik | Ya |
| Penolakan yang benar | 6/7 | 7/8 | belum ada | - |
| Biaya per pertanyaan lewat LLM | belum dihitung | Rp1,74 | belum ada | - |

- Waktu di tabel diukur di server. Waktu sampai tabel tampil di browser dicatat per jawaban di halaman chat.
- v2 memakai 41 soal (30 lama, 11 baru), diulang 3 kali. Di antaranya 10 skenario bertanya balik, semuanya benar.
- Recall dan biaya dihitung ulang dari data run yang sama, karena skrip evaluasi awalnya keliru menghitung keduanya.
- Penolakan yang meleset tetap soal 26 ("biaya operasional"): ditolak, tetapi alasannya "kata tidak dikenal".

## 2. Yang berubah

| Bagian | Hasil |
|---|---|
| A. UI chat | Tiga panel (sesi, percakapan, log teknis), menjadi tiga tab di HP. Tangkapan layar di `tangkapan-layar/` |
| A2. Bertanya balik | Periode "dari/sejak <bulan>", dua metrik sekaligus, metrik tidak jelas, "sepanjang/selama" pada metrik rata-rata, dan permintaan dari LLM. Maksimal satu putaran |
| A3. Memory | Personal, pilihan yang diingat, istilah pribadi, dan global dengan persetujuan Squad Reporting |
| B. Pengukuran | Waktu, token, biaya, dan sumber jawaban per pertanyaan; p50/p95 per jalur |
| C. Perbaikan | C1-C7 selesai, lihat bagian 3 |
| D. Evaluasi | `tests/questions_v2.yaml` menambah 11 soal |

Tes otomatis: 245 lulus. Regresi 13 pertanyaan user memberi hasil yang sama, kecuali nomor 12 ("dari Juli 2026") yang sekarang bertanya dulu.

## 3. Latensi

Empat cara dibandingkan, masing-masing 30 panggilan bergantian (`eval/latensi_2026-12-16_1026.json`):

| Cara | p50 | p95 | Terlama |
|---|---|---|---|
| Awal | 1,2 detik | 6,2 detik | 13,9 detik |
| Bagian statis di awal | 1,2 detik | 20,5 detik | 25,0 detik |
| Aturan diringkas (token turun 19%) | 1,2 detik | 3,2 detik | 10,7 detik |
| Panggilan cadangan setelah 2,5 detik | 1,1 detik | 4,9 detik | 7,3 detik |

- **Yang dipakai: panggilan cadangan.** Median semua cara hampir sama, jadi ukuran payload tampaknya bukan penyebab utama. Selisih p95 pada 30 panggilan masih bisa kebetulan.
- Tanpa panggilan cadangan, 4 dari 69 panggilan gagal karena batas 10 detik (`eval/hasil_2026-12-16_1021_...json`). Dengan panggilan cadangan, 0 dari 111.
- **Biayanya lebih tinggi dari perkiraan awal.** Cadangan terpakai di 32 dari 111 pertanyaan (29%), bukan 7% seperti di uji kecil.

## 4. Berbeda dari prompt v2, atas keputusan pemilik

| Prompt v2 | Yang dibuat | Alasan |
|---|---|---|
| Saldo tanpa periode: bertanya | Langsung dijawab dengan posisi terbaru, tanggalnya ditampilkan | Terlalu sering bertanya mengganggu |
| Memory "di luar lingkup" tetapi juga diminta | Dibuat | Dua bagian prompt bertentangan |

Penyesuaian teknis dari developer, silakan dikoreksi:

- **Pilihan diingat setelah dua kali sama berturut-turut,** bukan sekali, supaya satu salah klik tidak menjadi kebiasaan.
- **"Sepanjang periode" menawarkan rincian per bulan,** karena metrik rata-rata sepanjang periode belum ada.
- **Grup mengikuti pengguna uji,** tidak dipilih terpisah, supaya memory tidak tercampur antar hak akses. Grup "IT" tidak ada di kamus.
- **Bonus skor dari memory dimatikan (bobot 0),** karena bisa membuat dua user mendapat jawaban berbeda.
- **Pilihan pribadi tidak ikut ke memory global,** jadi user lain tetap ditanya.
- **Alternatif untuk metrik draf tidak pernah dipakai otomatis,** walau sering diklik.

## 5. Masih `[putuskan]`

1. Definisi final "pinjaman baru". Sekarang memakai tanggal pencairan.
2. Perlu tidaknya metrik "rata-rata tunggakan sepanjang periode".
3. Pemilik bisnis dan laporan acuan tiap metrik. Semuanya masih `[__]` di kamus.
4. Batas hari "pinjaman menunggak", supaya metriknya bisa keluar dari draf.
5. Lama periode untuk memory global. Prototipe memakai 0 hari sebagai simulasi, aturan BRD 3 bulan.

## 6. Temuan dan batas

- **FR-22, FR-23, FR-25, aturan 20%, dan target p95 tidak ditemukan di BRD yang ada di folder proyek.** Angkanya diambil dari prompt v2, belum dicocokkan ke BRD terbaru.
- Akurasi 100% berasal dari soal yang disusun pembuat sistem. Pertanyaan user asli akan lebih beragam.
- Evaluasi hanya mewakili beberapa menit di satu hari. Pada hari yang sama, 13 dari 167 panggilan sebelumnya melewati 10 detik.
- LLM belum pernah meminta klarifikasi sendiri selama evaluasi. Jalurnya baru diuji dengan balasan buatan.
- Pengguna dipilih tanpa login, jadi pemisahan memory hanya simulasi, bukan pengaman.
- `log_masking` menutup nilai asli di log, percakapan, dan memory. Wajib dinyalakan sebelum memakai data asli.

## 7. Tambahan v2.5: grafik (tahap G1)

Dari `prompt-dev-datamart-ui-chat-v2.5.md`, bagian A4. Yang dikerjakan hanya G1.

- Query spec **tidak perlu diubah**: rincian per minggu/bulan/kuartal/tahun sudah didukung lewat `time_grain`.
- Uji browser dengan LLM asli: angka di grafik sama dengan tabel di 3 grafik yang dicek, waktu gambar 1-3 ms, tidak ada permintaan ke luar.
- "Tren" tanpa rentang sekarang bertanya dulu. Sebelumnya dijawab untuk semua data.
- Kata "grafik/graph/chart" dibuang di lokal sebelum payload dibuat.
- Evaluasi akurasi penuh tidak diulang, karena payload untuk soal yang ada tidak berubah.

## 8. Dua set data uji dan grafik G2

### Set data

Skrip `data/seed_uji.py`, seed tetap, semua fiktif. Kasus tepi: pinjaman lunas, menunggak, cair di tengah bulan, nilai kosong, April 2025 tanpa potret, dan satu cabang tanpa pinjaman.

Balasan LLM dari evaluasi 2026-12-16 10:49 dipakai ulang, lalu jawabannya dibandingkan dengan SQL acuan di tiap set. Ini sah karena payload tidak memuat data. LLM tidak dipanggil lagi, jadi waktu di bawah **tidak termasuk LLM**.

| Ukuran (3 putaran) | `kecil`, 60 ribu baris | `besar`, 1 juta baris |
|---|---|---|
| Akurasi | 100% | 100% |
| Waktu lokal p50 | 58 ms | 196 ms |
| Waktu lokal p95 | 78 ms | 545 ms |
| Query paling lama | 44 ms | 1.023 ms |

Uji 1 juta baris menemukan dua pemindaian tabel penuh (rentang tanggal data dan pencarian potret terakhir). Setelah diperbaiki, p50 turun dari 441 ms menjadi 196 ms, tapi ukuran set data sebelum perbaikan sedikit berbeda.
**Angka ini dari SQLite di laptop, hanya indikasi kasar. Kecepatan produksi harus diuji ulang di PostgreSQL dengan volume nyata.**

Yang masih paling lambat: pinjaman baru selama setahun, sekitar 1 detik, karena menghitung nomor pinjaman unik.

### Grafik G2

- Pilihan tipe, batang bertumpuk, berdampingan, donat, dan Top N + Lainnya.
- Kamus punya field lokal baru `bisa_dijumlah`. Yang tidak ditandai tidak pernah dijumlah di grafik.
- Uji browser dengan LLM asli di set `kecil`: jumlah nilai yang digambar sama dengan jumlah di tabel untuk semua tipe, waktu gambar di bawah 10 ms, tidak ada permintaan ke luar.
- Lebih dari 24 kategori tidak ada di data, jadi Top N untuk kategori diuji dengan tabel buatan. Top 5 + Lainnya untuk warna diuji dengan data.

Tidak dikerjakan:
- **Grafik kecil per metrik**: satu pertanyaan hanya menghasilkan satu metrik, dan menggabung beberapa pertanyaan di luar cakupan v2.5.
- **Tabel komparasi**: dikerjakan manual, tidak tampil di aplikasi (keputusan user).

## 9. Perbaikan v2.6 (Bagian C2)

Sebelum = log sesi `f93fea4af569`. Sesudah = pertanyaan yang sama diulang di browser dengan LLM asli, 2026-12-16.

| Butir | Sebelum | Sesudah |
|---|---|---|
| 1. Typo | "artinya" menjadi "harinya"; "ternyata" menjadi cabang Teratai | Kata sah tidak disentuh. "outstnding", "Serunni", "Agustsu" tetap dikoreksi, dan koreksinya ditampilkan |
| 2. "apa artinya outstanding pinjaman?" | Lewat LLM 2,8 detik, lalu ditolak | Dijawab dari kamus, 0,11 detik, 0 token |
| 3. Catatan panggilan LLM | "jumlah panggilan: 2", satu balasan | Satu baris per panggilan dengan alasan, waktu, token, dan rumus biaya |
| 4. "bulan lalu vs bulan ini" | Ditolak, "vs" tidak dikenal | Satu kolom per periode, selisih, dan persen. Label "parsial" bila periode belum selesai |
| 5. "sisa hutang per cabang" | Ditolak tanpa saran | Tombol "Outstanding Pinjaman". Klik tercatat sebagai calon sinonim |
| 6. "sisa outstanding per cabang" | Lewat LLM, 4,0 detik | Memory yang sama dengan "sisa pinjaman", 0,14 detik |
| 7. Tabel | Urutan tetap, tanpa total | Bisa diurutkan per kolom, baris total untuk metrik yang boleh dijumlah |

Keputusan yang berbeda dari teks v2.6:
- Nama cabang, produk, dan bulan tetap boleh dikoreksi. Bila tidak, typo yang sudah benar selama ini ikut mati.
- Panggilan kedua bukan retry, tetapi cadangan setelah `cadangan_detik`. Token panggilan yang kalah cepat adalah perkiraan, lalu angka aslinya disusulkan ke log bila balasannya tiba.
- Saran hanya untuk kata di `calon_sinonim` (`data/allowlist.yaml`). Kata asing lain tidak diberi saran, karena bisa berupa nama orang.

### Pengukuran kecepatan (butir 6)

40 panggilan per varian, tanpa panggilan cadangan (`eval/latensi_2026-12-16_1233.json`):

| Payload | Token masuk | p50 | p95 | Jawaban salah |
|---|---|---|---|---|
| Sekarang | 1.243 | 1,2 detik | 9,0 detik | 0 |
| Tanpa aturan klarifikasi | 1.068 | 1,4 detik | 11,0 detik | 0 |
| Padat | 849 | 1,4 detik | 5,0 detik | 0 |

Payload yang lebih kecil tidak menurunkan p50. Perbedaan p95 berasal dari beberapa panggilan yang sangat lambat, jadi 40 sampel belum cukup untuk menyebut varian padat lebih cepat. Payload tidak diubah.

Simulasi batas panggilan cadangan dari 120 panggilan itu (`eval/simulasi_cadangan.py`):

| Batas | p95 | Panggilan kedua |
|---|---|---|
| 1,5 detik | 3,2 detik | 32% |
| 2,5 detik (dipakai) | 3,9 detik | 22% |
| 4 detik | 5,3 detik | 12% |
| Mati | 9,0 detik | 0% |

Evaluasi penuh setelah perubahan (set `kecil`, 3 putaran, 111 panggilan): akurasi 100%, penolakan benar 7 dari 8 (soal 26, sama seperti sebelumnya), LLM p50 1,3 detik, p95 4,4 detik, Rp1,53 per pertanyaan.

Belum dikerjakan, menunggu keputusan: jalur tanpa LLM untuk pertanyaan sederhana.

### Pelengkap setelah audit v2.6

- `tests/regresi_7.yaml`: 7 pertanyaan sesi `f93fea4af569`. Hasil nomor 1, 2, 4, dan 6 sama persis; nomor 3, 5, dan 7 berubah sesuai butir C2.
- 6 soal evaluasi baru (42-47): tren, perbandingan cabang, satu angka, batang bertumpuk, dua periode, dan arti istilah.
- Evaluasi 2026-12-16 13:53 (set `kecil`, 3 putaran, 126 panggilan): akurasi 100% dari yang terjawab, 98,4% bila gangguan dihitung. Dua pertanyaan gagal karena LLM tidak menjawab dalam 9,5 detik, walau sudah ada panggilan cadangan. LLM p50 1,2 detik, p95 4,9 detik.

Menunggu orang, bukan kode: lihat bagian 5, ditambah keputusan calon sinonim, toleransi pembulatan, pemeriksaan manual minimal 10 soal, dan jalur tanpa LLM.
