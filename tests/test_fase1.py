import re
import sqlite3
from pathlib import Path

import pytest
import yaml

import acuan
import seed

REGISTRY = yaml.safe_load(
    (Path(seed.__file__).with_name("metric_registry.yaml")).read_text(encoding="utf-8"))
PUBLIC_FIELDS = ("id", "nama", "sinonim", "deskripsi", "dimensi_berlaku", "grain_waktu")
PERIODS = [("2025-06-01", "2025-06-30"), ("2026-03-01", "2026-03-31"), ("2026-10-01", "2026-12-31")]


def python_value(metric, cabang, awal, akhir):
    """Hitung ulang dengan Python murni, sebagai pembanding SQL acuan."""
    code = {name: kode for kode, name, _ in seed.BRANCHES}[cabang]
    rows = list(seed.fact_rows())
    if metric == "jml_pinjaman_baru":
        opened = {r[3]: r[4] for r in rows if r[1] == code}
        return sum(awal <= d <= akhir for d in opened.values())
    last = max(r[0] for r in rows if awal <= r[0] <= akhir)
    sel = [r for r in rows if r[0] == last and r[1] == code]
    if metric == "jml_pinjaman_aktif":
        return len(sel)
    column, average = {"outstanding_pinjaman": (5, False), "jml_barang_jaminan": (6, False),
                       "rata_outstanding": (5, True), "rata_hari_tunggakan": (7, True)}[metric]
    if not sel:
        return None
    total = sum(r[column] for r in sel)
    return total / len(sel) if average else total


@pytest.mark.parametrize("metric", acuan.SQL)
def test_sql_acuan_sama_dengan_python(db_path, metric):
    for _, cabang, _ in seed.BRANCHES:
        for awal, akhir in PERIODS:
            assert acuan.hitung(db_path, metric, cabang, awal, akhir) == pytest.approx(
                python_value(metric, cabang, awal, akhir))


def test_data_bisa_diulang_dan_ukurannya_wajar(db_path):
    first, second = list(seed.fact_rows()), list(seed.fact_rows())
    assert first == second
    assert 4500 <= len(first) <= 5500


def test_menjumlah_semua_tanggal_memberi_angka_yang_salah(db_path):
    con = sqlite3.connect(db_path)
    naive = con.execute("""SELECT SUM(nilai_os) FROM fact_pinjaman_harian JOIN dim_cabang USING (cabang_kode)
        WHERE nama_cabang='Melati' AND tgl BETWEEN '2026-03-01' AND '2026-03-31'""").fetchone()[0]
    con.close()
    assert naive > acuan.hitung(db_path, "outstanding_pinjaman", "Melati", "2026-03-01", "2026-03-31")


def test_komposisi_kamus():
    metrics = REGISTRY["metrik"]
    assert len({m["id"] for m in metrics}) == len(metrics) == 8
    valid = [m for m in metrics if m["status"] == "tervalidasi"]
    assert {m["id"] for m in valid} == set(acuan.SQL)
    assert all(m["rumus"] for m in valid)
    assert all(not m["rumus"] for m in metrics if m["status"] == "draf")
    dimensions = {d["id"] for d in REGISTRY["dimensi"]}
    assert all(set(m["dimensi_berlaku"]) <= dimensions for m in metrics)


def test_bagian_publik_kamus_tidak_memuat_nama_tabel_atau_kolom(db_path):
    con = sqlite3.connect(db_path)
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    names = set(tables) | {r[1] for t in tables for r in con.execute(f"PRAGMA table_info({t})")}
    con.close()
    public = yaml.safe_dump([{k: item[k] for k in PUBLIC_FIELDS if k in item}
                             for item in REGISTRY["metrik"] + REGISTRY["dimensi"]])
    assert not names & set(re.findall(r"\w+", public.lower()))
