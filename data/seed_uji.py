"""Dua set data uji FIKTIF dari skrip yang sama: `kecil` (akurasi) dan `besar` (kecepatan).

    python data/seed_uji.py kecil
    python data/seed_uji.py besar

Berbeda dari seed.py: potret hanya tiap akhir bulan, sebaran timpang, dan memuat kasus tepi:
pinjaman lunas, menunggak, cair di tengah bulan, nilai kosong, satu bulan tanpa potret,
dan satu cabang tanpa pinjaman. Ukuran dan seed ada di config.yaml bagian data_uji.
"""
import argparse
import random
import sqlite3
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import seed  # noqa: E402
from common import ROOT, load_config  # noqa: E402

BRANCHES = seed.BRANCHES + [
    ("C09", "Kamboja", "Barat"), ("C10", "Lavender", "Tengah"), ("C11", "Bougenvil", "Tengah"),
    ("C12", "Sakura", "Timur"), ("C13", "Tulip", "Timur"), ("C14", "Krisan", "Barat"),
    ("C15", "Edelweis", "Timur"),
]
EMPTY_BRANCH = "C15"
# Beberapa cabang dan produk jauh lebih ramai dari yang lain.
BRANCH_WEIGHTS = [22, 14, 6, 17, 4, 9, 3, 7, 5, 2, 4, 3, 1, 3, 0]
PRODUCT_WEIGHTS = [50, 28, 15, 7]
MISSING_MONTH = "2025-04"
EMPTY_RATE = 0.002
DDL = seed.DDL.replace("nilai_os INTEGER NOT NULL", "nilai_os INTEGER").replace("dpd INTEGER NOT NULL", "dpd INTEGER")


def month_ends():
    days = [d for d in seed.all_dates() if (d + timedelta(days=1)).day == 1]
    return [d for d in days if f"{d:%Y-%m}" != MISSING_MONTH]


def fact_rows(limit, seed_number):
    """Hasilkan baris sampai mendekati `limit`, tanpa memotong riwayat satu pinjaman."""
    rng, snapshots, total, number = random.Random(seed_number), month_ends(), 0, 0
    first = date(2024, 1, 1)
    while total + len(snapshots) <= limit:
        number += 1
        opened = first + timedelta(days=rng.randrange((seed.END - first).days + 1))
        closed = opened + timedelta(days=int(min(1100, rng.lognormvariate(6.6, 0.6))))
        branch = rng.choices(BRANCHES, BRANCH_WEIGHTS)[0][0]
        product = rng.choices(seed.PRODUCTS, PRODUCT_WEIGHTS)[0][0]
        balance = int(min(500, max(5, rng.lognormvariate(4.2, 0.9)))) * 100_000
        items = rng.choices((1, 2, 3, 4, 5), (60, 22, 10, 5, 3))[0]
        # Sebagian besar lancar; sisanya menunggak mulai tanggal tertentu.
        late_from = opened + timedelta(days=rng.randint(60, 400)) if rng.random() < 0.22 else None
        for day in snapshots:
            if not opened <= day <= closed:
                continue
            late = max(0, (day - late_from).days) if late_from else 0
            yield (day.isoformat(), branch, product, f"FIKTIF-{number:06d}", opened.isoformat(),
                   None if rng.random() < EMPTY_RATE else balance, items, None if rng.random() < EMPTY_RATE else late)
            total += 1
            if rng.random() < 0.3:
                balance = max(100_000, int(balance * 0.85) // 1000 * 1000)


def build(path, limit, seed_number):
    path = Path(path)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    try:
        con.executescript(DDL)
        con.executemany("INSERT INTO dim_cabang VALUES (?,?,?)", BRANCHES)
        con.executemany("INSERT INTO dim_produk VALUES (?,?)", seed.PRODUCTS)
        con.executemany("INSERT INTO dim_tanggal VALUES (?,?,?,?,?)", map(seed.date_row, seed.all_dates()))
        con.executemany("INSERT INTO fact_pinjaman_harian VALUES (?,?,?,?,?,?,?,?)", fact_rows(limit, seed_number))
        con.commit()
        con.execute("ANALYZE")
        one = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
        fact = "FROM fact_pinjaman_harian"
        return {"baris potret": one(f"SELECT COUNT(*) {fact}"),
                "pinjaman": one(f"SELECT COUNT(DISTINCT no_pinjaman) {fact}"),
                "tanggal potret": one(f"SELECT COUNT(DISTINCT tgl) {fact}"),
                "cabang (termasuk 1 kosong)": one("SELECT COUNT(*) FROM dim_cabang"),
                "baris tanpa nilai saldo": one(f"SELECT COUNT(*) {fact} WHERE nilai_os IS NULL"),
                "baris tanpa hari tunggakan": one(f"SELECT COUNT(*) {fact} WHERE dpd IS NULL"),
                "baris menunggak": one(f"SELECT COUNT(*) {fact} WHERE dpd > 0")}
    finally:
        con.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    settings = load_config()["data_uji"]
    parser = argparse.ArgumentParser(description="Buat set data uji fiktif")
    parser.add_argument("set", choices=list(settings["set"]))
    chosen = settings["set"][parser.parse_args().set]
    start = time.time()
    counts = build(ROOT / chosen["path"], chosen["baris"], settings["seed"])
    print(f"{chosen['path']} dibuat dalam {time.time() - start:.0f} detik")
    for name, count in counts.items():
        print(f"  {name:<28} {count:>9,}".replace(",", "."))


if __name__ == "__main__":
    main()
