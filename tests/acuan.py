"""SQL ACUAN: ditulis tangan, tidak memakai kamus maupun compiler.

Angka dari sini menjadi kunci untuk menguji compiler (Fase 4) dan 30 soal (Fase 5).
Parameter: :cabang (nama cabang), :awal dan :akhir (tanggal ISO, inklusif).
"""
import sqlite3

_SALDO = """
SELECT {agg} FROM fact_pinjaman_harian f JOIN dim_cabang c ON c.cabang_kode = f.cabang_kode
WHERE c.nama_cabang = :cabang
  AND f.tgl = (SELECT MAX(tgl) FROM fact_pinjaman_harian WHERE tgl BETWEEN :awal AND :akhir)
"""

SQL = {
    "outstanding_pinjaman": _SALDO.format(agg="SUM(f.nilai_os)"),
    "jml_barang_jaminan": _SALDO.format(agg="SUM(f.qty_bj)"),
    "jml_pinjaman_aktif": _SALDO.format(agg="COUNT(*)"),
    "rata_outstanding": _SALDO.format(agg="AVG(f.nilai_os)"),
    "rata_hari_tunggakan": _SALDO.format(agg="AVG(f.dpd)"),
    "jml_pinjaman_baru": """
        SELECT COUNT(*) FROM (
            SELECT DISTINCT f.no_pinjaman, f.tgl_pencairan AS pertama
            FROM fact_pinjaman_harian f JOIN dim_cabang c ON c.cabang_kode = f.cabang_kode
            WHERE c.nama_cabang = :cabang)
        WHERE pertama BETWEEN :awal AND :akhir""",
}


def hitung(db_path, metric, cabang, awal, akhir):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(SQL[metric], {"cabang": cabang, "awal": awal, "akhir": akhir}).fetchone()[0]
    finally:
        con.close()
