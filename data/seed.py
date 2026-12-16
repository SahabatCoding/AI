"""Membuat database SQLite berisi DATA FIKTIF. Seed tetap, jadi hasil selalu sama.

Potret (snapshot) saldo diambil tiap Jumat dan tiap akhir bulan, bukan tiap hari,
supaya jumlah baris tetap sekitar 5.000. Satu pinjaman muncul di banyak potret.
"""
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

SEED = 20261216
START, END = date(2025, 1, 1), date(2026, 12, 31)
LOAN_COUNT = 248
DEFAULT_PATH = Path(__file__).with_name("datamart.db")

BRANCHES = [
    ("C01", "Melati", "Barat"), ("C02", "Kenanga", "Barat"), ("C03", "Cempaka", "Barat"),
    ("C04", "Anggrek", "Tengah"), ("C05", "Flamboyan", "Tengah"), ("C06", "Dahlia", "Tengah"),
    ("C07", "Teratai", "Timur"), ("C08", "Seruni", "Timur"),
]
PRODUCTS = [
    ("P01", "Gadai Kilau"), ("P02", "Gadai Roda"),
    ("P03", "Gadai Gawai"), ("P04", "Gadai Usaha"),
]

# Nama kolom sengaja berbeda dari id/sinonim di kamus metrik, supaya pemeriksa
# kebocoran bisa menolak semua nama kolom tanpa pengecualian.
DDL = """
CREATE TABLE dim_cabang (cabang_kode TEXT PRIMARY KEY, nama_cabang TEXT NOT NULL, wilayah_nama TEXT NOT NULL);
CREATE TABLE dim_produk (produk_kode TEXT PRIMARY KEY, nama_produk TEXT NOT NULL);
CREATE TABLE dim_tanggal (tgl TEXT PRIMARY KEY, minggu_kode TEXT NOT NULL, bulan_kode TEXT NOT NULL,
                          kuartal_kode TEXT NOT NULL, tahun_kode TEXT NOT NULL);
CREATE TABLE fact_pinjaman_harian (
    tgl TEXT NOT NULL REFERENCES dim_tanggal, cabang_kode TEXT NOT NULL REFERENCES dim_cabang,
    produk_kode TEXT NOT NULL REFERENCES dim_produk, no_pinjaman TEXT NOT NULL,
    tgl_pencairan TEXT NOT NULL, nilai_os INTEGER NOT NULL, qty_bj INTEGER NOT NULL, dpd INTEGER NOT NULL,
    PRIMARY KEY (tgl, no_pinjaman));
CREATE INDEX idx_pencairan ON fact_pinjaman_harian (tgl_pencairan);
"""


def all_dates():
    return [START + timedelta(days=i) for i in range((END - START).days + 1)]


def date_row(d):
    iso = d.isocalendar()
    return (d.isoformat(), f"{iso.year}-W{iso.week:02d}", f"{d:%Y-%m}",
            f"{d.year}-Q{(d.month - 1) // 3 + 1}", str(d.year))


def fact_rows():
    rng = random.Random(SEED)
    snapshots = [d for d in all_dates() if d.weekday() == 4 or (d + timedelta(days=1)).day == 1]
    for n in range(1, LOAN_COUNT + 1):
        opened = START + timedelta(days=rng.randrange((END - START).days))
        closed = opened + timedelta(days=rng.randint(45, 210))
        due = opened + timedelta(days=rng.choice([60, 90, 120]))
        branch, product = rng.choice(BRANCHES)[0], rng.choice(PRODUCTS)[0]
        balance = rng.randint(10, 500) * 100_000
        items = rng.randint(1, 5)
        for d in snapshots:
            if opened <= d <= closed:
                yield (d.isoformat(), branch, product, f"FIKTIF-{n:05d}",
                       opened.isoformat(), balance, items, max(0, (d - due).days))
                if rng.random() < 0.15:  # cicilan sebagian
                    balance = max(100_000, int(balance * 0.8) // 1000 * 1000)


def build(path=DEFAULT_PATH):
    path = Path(path)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    try:
        con.executescript(DDL)
        con.executemany("INSERT INTO dim_cabang VALUES (?,?,?)", BRANCHES)
        con.executemany("INSERT INTO dim_produk VALUES (?,?)", PRODUCTS)
        con.executemany("INSERT INTO dim_tanggal VALUES (?,?,?,?,?)", map(date_row, all_dates()))
        con.executemany("INSERT INTO fact_pinjaman_harian VALUES (?,?,?,?,?,?,?,?)", fact_rows())
        con.commit()
        return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("dim_cabang", "dim_produk", "dim_tanggal", "fact_pinjaman_harian")}
    finally:
        con.close()


if __name__ == "__main__":
    counts = build()
    print(f"Database fiktif dibuat: {DEFAULT_PATH}")
    for table, count in counts.items():
        print(f"  {table:<22} {count:>6} baris")
