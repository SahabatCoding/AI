"""Bagian A4: bentuk grafik dipilih kode, angkanya selalu dari tabel."""
import json

import pytest

import chart
import common
from runner import Runner
from trace import Trace


def table(*rows, keys=("cabang",)):
    return {"kolom": [*keys, "nilai (rupiah)", "posisi_tanggal"], "baris": [list(r) + ["x"] for r in rows]}


@pytest.mark.parametrize("data, grain, kind", [
    (table((5,), keys=()), None, "angka"),
    (table(("2026-01", 5), ("2026-02", 7), keys=("bulan",)), "bulan", "garis"),
    (table(("Melati", 5), ("Kenanga", 7)), None, "batang"),
    (table(("Melati", 5)), None, None),
    (table(("Melati", 5), ("Kenanga", None)), None, None),
    (table(), None, None),
    (table(*[(f"C{i}", i) for i in range(24)]), None, "batang"),
    (table(*[(f"C{i}", i) for i in range(25)]), None, "batang"),
    (table(*[(f"2025-W{i:02d}", i) for i in range(1, 26)], keys=("minggu",)), "minggu", None),
    (table(("2026-01", "Melati", 5), ("2026-02", "Melati", 7), keys=("bulan", "cabang")), "bulan", "berdampingan"),
    (table(("2026", "Melati", "Kilau", 5), ("2026", "Melati", "Roda", 7), keys=("tahun", "cabang", "produk")), "tahun", None)])
def test_pemilihan_bentuk(data, grain, kind):
    result = chart.choose(data, grain)
    assert result["tipe"] == kind and result["aturan"]


def test_hasil_terpotong_hanya_tabel():
    assert chart.choose(table(("a", 1), ("b", 2)), None, truncated=True)["tipe"] is None


def test_batang_urut_turun_dan_memuat_semua_nilai():
    data = table(("a", 2), ("b", 9), ("c", 5))
    result = chart.choose(data, None)
    assert [data["baris"][i][result["nilai"]] for i in result["urutan"]] == [9, 5, 2]


@pytest.mark.parametrize("label, after", [
    ("2026-11", "2026-12"), ("2025-12", "2026-01"), ("2025-Q4", "2026-Q1"), ("2026-Q1", "2026-Q2"),
    ("2025", "2026"), ("2025-W52", "2026-W01"), ("2026-W53", "2027-W01")])
def test_periode_berikutnya(label, after):
    assert chart.following(label) == after


def test_periode_tanpa_data_memutus_garis():
    data = table(("2026-01", 5), ("2026-03", 7), ("2026-04", 8), keys=("bulan",))
    assert chart.choose(data, "bulan")["putus"] == [1]


@pytest.fixture
def ask(db_path, tmp_path):
    def call(question, choice=None, group=None, metric="outstanding_pinjaman", group_by=(), grain=None):
        config = common.load_config()
        config["database"]["path"] = str(db_path)
        config["cache"]["pola_aktif"] = False
        sent = []

        def llm(payload, cfg, meta=None):
            sent.append(json.loads(payload))
            return json.dumps({"status": "ok", "metric": metric, "group_by": list(group_by), "time_grain": grain,
                               "filters": [{"dim": "periode", "op": "in", "values": ["{periode_1}"]}]
                               if sent[0]["placeholders"] else []})
        trace = Trace("silent", audit_path=tmp_path / "audit.db")
        return Runner(config, llm=llm).run(question, trace, group, choice=choice), trace, sent
    return call


def test_grafik_tercatat_di_log_tanpa_panggilan_llm_tambahan(ask):
    answer, trace, sent = ask("outstanding per cabang maret 2026", group_by=["cabang"])
    record = trace.records[-1]
    assert record["tahap"] == "8a" and record["status"] == "OK" and record["detail"]["tipe"] == "batang"
    assert len(sent) == 1 and answer["grafik"]["titik"] == 8 and "Melati" not in json.dumps(record)


@pytest.mark.parametrize("question", [
    "tampilkan grafik outstanding per cabang maret 2026", "outstanding per cabang maret 2026 dalam bentuk graph",
    "chart batang outstanding per cabang maret 2026"])
def test_kata_grafik_tidak_sampai_ke_llm(ask, question):
    answer, _, sent = ask(question, group_by=["cabang"])
    assert answer["grafik"]["tipe"] == "batang"
    assert not any(w in sent[0]["question"] for w in ("grafik", "graph", "chart", "batang", "bentuk"))


def test_minta_grafik_tanpa_pertanyaan_diberi_petunjuk(ask):
    answer, _, sent = ask("apakah bisa ditampilkan dalam bentuk graph")
    assert answer["status"] == "ditolak" and "Grafik muncul otomatis" in answer["pesan"] and not sent


def test_tren_tanpa_rentang_bertanya(ask):
    answer, _, sent = ask("tren outstanding")
    assert answer["klarifikasi"]["jenis"] == "rentang" and not sent
    assert [o["id"] for o in answer["klarifikasi"]["opsi"]] == ["3", "6", "12"]
    choice = {"jenis": "rentang", "pilihan": "6", "sumber": "klarifikasi"}
    answer, _, sent = ask("tren outstanding", choice, grain="bulan")
    assert sent[0]["question"] == "tren outstanding {periode_1}"
    assert answer["periode"] == ["1 Jul 2026 - 31 Des 2026"]
    assert answer["grafik"]["tipe"] == "garis" and answer["grafik"]["titik"] == 6 and answer["grafik"]["putus"] == []


def test_tren_yang_jelas_tidak_ditanya_rentang(ask):
    for question in ("tren outstanding 2026", "outstanding per tahun", "outstanding per cabang"):
        assert ask(question)[0]["status"] != "klarifikasi"


def test_hak_akses_tanpa_data_grafik(ask):
    answer, _, _ = ask("grafik rata-rata outstanding per cabang", group="operasional")
    assert answer["status"] == "belum_ada_definisi" and not {"tabel", "grafik"} & set(answer)


# --- G2: pilihan tipe, bertumpuk, Top N + Lainnya ---
def grid(axis, series, keys=("cabang", "produk")):
    return table(*[(a, s, i + j + 1) for i, a in enumerate(axis) for j, s in enumerate(series)], keys=keys)


def test_top_n_menggabung_sisanya_hanya_bila_bisa_dijumlah():
    data = table(*[(f"C{i}", i) for i in range(30)])
    both = chart.choose(data, None, additive=True)
    assert len(both["urutan"]) == 23 and len(both["lainnya"]) == 7 and both["titik"] == 24
    assert sorted(both["urutan"] + both["lainnya"]) == list(range(30)) and both["top_n"] == "Top 23 + Lainnya"
    average = chart.choose(data, None)
    assert len(average["urutan"]) == 24 and average["lainnya"] == [] and "tidak bisa dijumlah" in average["catatan"][0]


def test_bertumpuk_hanya_untuk_metrik_yang_bisa_dijumlah():
    data = grid(["2026-01", "2026-02", "2026-03"], ["A", "B"], ("bulan", "produk"))
    assert chart.choose(data, "bulan", additive=True)["pilihan"] == ["bertumpuk", "berdampingan"]
    assert chart.choose(data, "bulan")["pilihan"] == ["berdampingan"]
    many = grid([f"2026-{m:02d}" for m in range(1, 13)], ["A", "B", "C"], ("bulan", "produk"))
    assert chart.choose(many, "bulan", additive=True)["pilihan"] == ["bertumpuk"]
    assert chart.choose(many, "bulan")["tipe"] is None


def test_rincian_yang_lebih_sedikit_jadi_warna_dan_deret_dibatasi():
    few_first = chart.choose(grid(["P1", "P2"], list("ABCDE"), ("produk", "cabang")), None, additive=True)
    assert few_first["sumbu"] == list("EDCBA") and few_first["deret"] == ["P1", "P2"]
    wide = chart.choose(grid(["2026-01", "2026-02"], list("HGFEDCBA"), ("bulan", "cabang")), "bulan", additive=True)
    assert wide["deret"] == list("ABCDE") and wide["deret_lain"] and "3 sisanya" in wide["catatan"][0]


def test_periode_kosong_terputus_di_batang_bertumpuk():
    data = grid(["2026-01", "2026-03"], ["A", "B"], ("bulan", "produk"))
    assert chart.choose(data, "bulan", additive=True)["putus"] == [1]


def test_donat_hanya_sampai_lima_bagian_dan_tidak_pernah_jadi_bawaan():
    def result(count, **options):
        return chart.choose(table(*[(f"C{i}", i + 1) for i in range(count)]), None, **options)
    assert result(5, additive=True)["tipe"] == "batang" and "donat" in result(5, additive=True)["pilihan"]
    assert "donat" not in result(6, additive=True)["pilihan"] and "donat" not in result(5)["pilihan"]
    assert result(5, additive=True, wanted=("donat",))["tipe"] == "donat"
    refused = result(6, additive=True, wanted=("donat",))
    assert refused["tipe"] == "batang" and "tidak cocok" in refused["catatan"][0]


def test_rata_rata_tidak_pernah_ditandai_bisa_dijumlah():
    marked = [m for m in common.load_registry()["metrik"] if m.get("bisa_dijumlah")]
    assert len(marked) == 4 and all(m["rumus"].startswith(("SUM(", "COUNT(")) for m in marked)


@pytest.mark.parametrize("question, kind", [
    ("pie chart outstanding per produk maret 2026", "donat"),
    ("outstanding per produk maret 2026 dalam bentuk donat", "donat"),
    ("diagram batang tegak outstanding per produk maret 2026", "tegak"),
    ("grafik batang outstanding per produk maret 2026", "batang")])
def test_tipe_yang_disebut_user_dipakai_tanpa_sampai_ke_llm(ask, question, kind):
    answer, trace, sent = ask(question, group_by=["produk"])
    assert answer["grafik"]["tipe"] == kind and sent[0]["question"] == "outstanding per produk {periode_1}"
    assert "donat" in trace.records[-1]["detail"]["pilihan tipe"]


# --- dua set data uji ---
def test_set_data_uji_tetap_dan_memuat_kasus_tepi(tmp_path):
    import seed_uji
    first, second = (list(seed_uji.fact_rows(5000, 7)) for _ in range(2))
    assert first == second and 4900 < len(first) <= 5000
    counts = seed_uji.build(tmp_path / "uji.db", 5000, 7)
    assert counts["baris potret"] == len(first) and counts["tanggal potret"] == 23
    assert counts["cabang (termasuk 1 kosong)"] == 15
    assert counts["baris tanpa nilai saldo"] and counts["baris menunggak"]
    assert seed_uji.EMPTY_BRANCH not in {row[1] for row in first}
    assert not any(row[0].startswith(seed_uji.MISSING_MONTH) for row in first)
