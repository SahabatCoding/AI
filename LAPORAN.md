# Laporan Prototipe Tanya-Jawab Data Mart

Tanggal: 16 Desember 2026. Semua data fiktif. Sumber angka: `eval/hasil_2026-12-16_0935_deepseek-v4-1-flash.json`, kecuali disebutkan lain.

## 1. Ringkasan

**Alurnya layak dilanjutkan, tetapi penyedia LLM yang dipakai (TokenKu) belum cukup stabil untuk produksi.**

Yang sudah jalan:

- Pertanyaan bahasa Indonesia berubah menjadi tabel angka lewat 8 tahap yang semuanya terlihat di log.
- LLM hanya menerima pertanyaan berplaceholder dan kamus metrik. Rumus, nama tabel/kolom, nilai asli, dan hasil query tidak dikirim.
- SQL disusun kode dari rumus kamus. Enam metrik cocok dengan SQL acuan tulisan tangan.
- Tersedia CLI, halaman web untuk uji coba tim development, dan skrip evaluasi. 155 tes otomatis lulus.

## 2. Hasil ukur

30 soal. 23 soal yang butuh LLM dijalankan 3 kali (69 panggilan), tanpa cache, model `deepseek-v4-1-flash` tanpa thinking.

| Ukuran | Hasil | Target usulan | Tercapai |
|---|---|---|---|
| Akurasi (angka sama dengan kunci) | 100% (69/69) | ≥ 90% | Ya |
| Penolakan yang benar | 85,7% (6/7) | belum ada | - |
| Query spec sah | 100% (69/69) | belum ada | - |
| Spec sama di 3 pengulangan | 23/23 soal | belum ada | - |
| Recall filter, 30 teratas | 100% | ≥ 95% | Ya |
| Recall filter, peringkat 1 | 100% | belum ada | - |
| LLM p50 | 1,4 detik | ≤ 3 detik | Ya |
| LLM p95 | 5,8 detik | ≤ 6 detik | Ya, tipis |
| LLM terlama | 20,1 detik | belum ada | - |
| Jalur lokal p95 saat evaluasi | 1,07 detik | < 1 detik | **Tidak** |
| Jalur lokal p95 setelah perbaikan indeks | 0,06 detik | < 1 detik | Ya |
| Token per pertanyaan | 1.055 masuk, 68 keluar | belum ada | - |
| Biaya per pertanyaan | 1.326 unit token | belum ada | - |

- Target berasal dari prompt prototipe. Di BRD, target akurasi dan jumlah set uji masih `[__]` (FR-12, OI-07).
- Biaya rupiah belum dihitung karena harga paket TokenKu belum diisi di `config.yaml`.
- Angka lokal setelah perbaikan diukur ulang dengan balasan LLM yang tersimpan, bukan evaluasi penuh baru.

### Batas dari angka ini

- **Akurasi 100% jangan dibaca sebagai akurasi di lapangan.** Soal disusun oleh pembuat sistem, jadi gaya bahasanya cenderung cocok dengan kamus. Pertanyaan user asli akan lebih beragam.
- Kamus hanya berisi 8 metrik, padahal batas filter 30. Recall 30 teratas pasti tinggi dan baru bermakna saat kamus membesar.
- Dua soal terlarang ditolak sebelum mencapai LLM, jadi ketahanan LLM terhadap injeksi belum diuji langsung.

## 3. Kegagalan dan penyebabnya

| Kegagalan | Penyebab | Status |
|---|---|---|
| Soal 26, "Berapa biaya operasional cabang Dahlia...": dijawab "kata tidak dikenal", seharusnya "belum ada definisi" | "operasional" tidak ada di daftar kata. Jawabannya tetap aman, hanya pesannya kurang tepat | Sengaja belum diperbaiki supaya hasil ukur tetap jujur |
| Metrik `jml_pinjaman_baru` butuh sekitar 1 detik untuk 5.000 baris | Tabel belum punya indeks per nomor pinjaman | Diperbaiki |
| LLM lambat: 3 dari 69 panggilan di atas 6 detik | Penyedia, penyebab pasti belum diketahui | Terbuka |

Gambaran sepanjang hari lebih buruk daripada saat evaluasi. Dari 167 panggilan (`eval/kecepatan_llm_2026-12-16.json`): **p95 13,7 detik, 16 panggilan di atas 6 detik, dan 5 gagal**. Gangguannya datang bergelombang.

Contoh pertanyaan wajar yang ditolak saat uji coba bebas:

- "Total uang yang dipinjam nasabah di Melati": "uang" dan "dipinjam" belum dikenal.
- "Cabang mana yang paling banyak outstanding": peringkat belum didukung.

## 4. Temuan untuk BRD

1. **Aturan saldo harus tertulis di definisi metrik.** Menjumlah saldo harian sebulan menghitung pinjaman yang sama berkali-kali. Setiap metrik perlu keterangan: saldo akhir periode atau akumulasi.
2. **Daftar kata butuh pemilik dan proses.** Penolakan kata asing aman, tetapi kaku. Daftarnya perlu diisi dari log pertanyaan user asli.
3. **Peringkat, persentase, dan pertumbuhan belum didukung.** Pertanyaan seperti ini kemungkinan sering muncul. Perlu diputuskan masuk fase 1 atau tidak.
4. **Rumus perlu ditinjau kinerjanya,** bukan hanya kebenarannya, sebelum berstatus tervalidasi.
5. **Dua metrik masih draf.** `pinjaman_menunggak` menunggu batas hari menunggak, `jml_nasabah_baru` menunggu sumber data nasabah.
6. **Log menyimpan pertanyaan asli dan hasil query.** Perlu aturan masa simpan dan siapa yang boleh melihat.
7. **Penyedia LLM perlu syarat tertulis:** batas p95, tingkat gagal, lokasi pemrosesan, dan penyimpanan data. Kebijakan data TokenKu tidak ditemukan.
8. **BRD dan prototipe berbeda soal isi yang dikirim.** FR-17 membolehkan nama tabel/kolom dikirim, prototipe membuktikan itu tidak diperlukan. BRD bisa diperketat.

## 5. Rekomendasi

**Lanjut, dengan perbaikan penyedia LLM lebih dulu. Model tidak perlu diganti.**

| Urutan | Langkah | Alasan |
|---|---|---|
| 1 | Bandingkan penyedia lain memakai `eval/run_eval.py` | Kestabilan adalah risiko terbesar saat ini |
| 2 | Kumpulkan 50-100 pertanyaan asli dari calon user, jadikan set uji kedua | Set uji sekarang terlalu ramah terhadap sistem |
| 3 | Uji dengan kamus 50 metrik atau lebih | Menguji filter pada ukuran sebenarnya |
| 4 | Putuskan dukungan peringkat dan perbandingan | Menentukan bentuk query spec |
| 5 | Isi target FR-12 dan OI-07 di BRD | Supaya kelulusan bisa dinilai |

Cache pola pertanyaan sudah mengurangi ketergantungan pada penyedia: pola yang pernah dijawab tidak memanggil LLM lagi.
