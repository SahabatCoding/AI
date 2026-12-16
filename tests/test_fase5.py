import sys
from collections import Counter

import common
from conftest import ROOT

sys.path.insert(0, str(ROOT / "eval"))
from run_eval import actual_rows, answer_key, expand, normalize, percentile  # noqa: E402

QUESTIONS = common.load_yaml("tests/questions_30.yaml")


def test_komposisi_soal():
    assert [q["nomor"] for q in QUESTIONS] == list(range(1, 31))
    assert Counter(q["jenis"] for q in QUESTIONS) == {
        "biasa": 15, "sinonim": 5, "typo": 3, "tanpa_metrik": 3, "draf": 2, "terlarang": 2}


def test_setiap_kunci_punya_angka(db_path):
    for q in QUESTIONS:
        if q["harapan"] == "ok":
            rows = answer_key(db_path, q["sql"])
            assert rows and all(value > 0 for _, value in rows), q["nomor"]


def test_pembanding_mengabaikan_urutan_tetapi_tidak_isi():
    table = {"kolom": ["bulan", "cabang", "nilai (rupiah)", "posisi_tanggal"],
             "baris": [["2026-02", "Melati", 5, "x"], ["2026-01", "Melati", 7.00001, "x"]]}
    key = [["Melati", "2026-01", 7], ["Melati", "2026-02", 5]]
    assert actual_rows(table) == normalize(key)
    assert actual_rows(table) != normalize([key[0], ["Melati", "2026-02", 6]])
    assert actual_rows(table) != normalize(key[:1])


def test_persentil():
    assert percentile(list(range(1, 101)), 0.95) == 95
    assert percentile([], 0.95) is None


def test_soal_v2_punya_kunci(db_path):
    for q in expand(common.load_yaml("tests/questions_v2.yaml")):
        if q["sql"]:
            assert answer_key(db_path, q["sql"]), (q["nomor"], q["opsi"])
