"""Bagian A2: bertanya balik saat ragu."""
import json

import pytest

import common
from runner import Runner
from trace import Trace


def spec(metric, group_by=(), grain=None, names=("periode_1",)):
    return {"status": "ok", "metric": metric, "group_by": list(group_by), "time_grain": grain,
            "filters": [{"dim": n.rsplit("_", 1)[0], "op": "in", "values": ["{" + n + "}"]} for n in names]}


@pytest.fixture
def ask(db_path, tmp_path):
    def call(question, reply=None, choice=None, group=None, masking=False):
        config = common.load_config()
        config["database"]["path"] = str(db_path)
        config["cache"]["pola_path"] = str(tmp_path / "cache.db")
        sent = []

        def llm(payload, cfg, meta=None):
            sent.append(json.loads(payload))
            return json.dumps(reply)
        trace = Trace("silent", audit_path=tmp_path / "audit.db", masking=masking)
        answer = Runner(config, llm=llm).run(question, trace, group, choice=choice and choice | {"sumber": "klarifikasi"})
        return answer, trace, sent
    return call


def options(answer):
    return [o["id"] for o in answer["klarifikasi"]["opsi"]]


def value(db_path, sql):
    con = common.connect_readonly(db_path)
    try:
        return con.execute(sql).fetchone()[0]
    finally:
        con.close()


@pytest.mark.parametrize("question", [
    "outstanding dari juli 2026", "outstanding sejak juli", "outstanding mulai bulan juli 2026",
    "outstanding dari awal juli 2026"])
def test_periode_terbuka_bertanya_tanpa_llm(ask, question):
    answer, trace, sent = ask(question)
    assert answer["status"] == "klarifikasi" and options(answer) == ["hanya", "sampai_acuan"] and not sent
    assert [o["label"] for o in answer["klarifikasi"]["opsi"]] == [
        "Hanya 1 Jul 2026 - 31 Jul 2026", "1 Jul 2026 sampai 31 Des 2026"]
    assert [r["tahap"] for r in trace.records] == [1, 2, 3, "5a", 4, 5, 6, 7, 8]


@pytest.mark.parametrize("choice, end", [("hanya", "2026-07-31"), ("sampai_acuan", "2026-12-31")])
def test_kedua_pilihan_periode_menghasilkan_angka_benar(ask, db_path, choice, end):
    answer, _, _ = ask("jumlah pinjaman baru dari juli 2026", spec("jml_pinjaman_baru"),
                       {"jenis": "periode", "pilihan": choice})
    expected = value(db_path, "SELECT COUNT(DISTINCT no_pinjaman) FROM fact_pinjaman_harian "
                              f"WHERE tgl_pencairan BETWEEN '2026-07-01' AND '{end}'")
    assert answer["nilai"] == [expected]


@pytest.mark.parametrize("question", [
    "outstanding dari januari sampai maret 2026", "outstanding sejak juli sampai sekarang",
    "outstanding dari desember 2026", "outstanding dari cabang melati juli 2026", "outstanding per cabang"])
def test_yang_jelas_tidak_ditanya(ask, question):
    assert ask(question, {})[0]["status"] != "klarifikasi"


def test_sejak_sampai_sekarang(ask):
    answer, _, _ = ask("pinjaman baru sejak juli sampai sekarang", spec("jml_pinjaman_baru"))
    assert answer["periode"] == ["1 Jul 2026 - 31 Des 2026"]


@pytest.mark.parametrize("question, choice, rewritten", [
    ("berapa pinjaman cabang melati", "outstanding_pinjaman", "berapa outstanding cabang {cabang_1}"),
    ("outstanding dan jumlah agunan cabang melati", "jml_barang_jaminan", "barang jaminan cabang {cabang_1}"),
    ("rata-rata tunggakan dan outstanding", "rata_hari_tunggakan", "rata-rata hari tunggakan"),
    ("pinjaman menunggak per jenis pinjaman", "jml_pinjaman_aktif", "pinjaman aktif per jenis pinjaman")])
def test_pilihan_metrik_menulis_ulang_pertanyaan(ask, question, choice, rewritten):
    _, _, sent = ask(question, {}, {"jenis": "metrik", "pilihan": choice})
    assert sent[0]["question"] == rewritten


def test_dua_metrik_bertanya(ask):
    answer, _, sent = ask("rata-rata tunggakan dan outstanding")
    assert set(options(answer)) == {"rata_hari_tunggakan", "outstanding_pinjaman"} and not sent


def test_pilihan_tidak_bisa_melewati_draf_dan_hak_akses(ask):
    for metric, group in (("pinjaman_menunggak", "manajemen"), ("rata_outstanding", "operasional")):
        answer, _, sent = ask("berapa pinjaman", {}, {"jenis": "metrik", "pilihan": metric}, group)
        assert answer["status"] == "belum_ada_definisi" and not sent


def test_sepanjang_periode(ask):
    question = "rata-rata tunggakan sepanjang tahun 2026"
    assert options(ask(question)[0]) == ["akhir", "rinci"]
    _, _, sent = ask(question, {}, {"jenis": "definisi", "pilihan": "rinci"})
    assert sent[0]["question"] == "rata-rata hari tunggakan {periode_1} per bulan"
    assert ask("jumlah pinjaman baru selama 2025", {})[0]["status"] != "klarifikasi"


def test_maksimal_satu_putaran(ask):
    answer, _, _ = ask("berapa pinjaman dari juli 2026", {}, {"jenis": "metrik", "pilihan": "outstanding_pinjaman"})
    assert answer["status"] == "tidak_bisa_menjawab" and "klarifikasi" not in answer


CLARIFY = {"status": "clarify", "metric": None, "group_by": [], "filters": [], "time_grain": None}


@pytest.mark.parametrize("kind, ids, labels", [
    ("dimension", ["cabang", "produk"], ["Cabang", "Produk"]),
    ("scope", ["{cabang_1}", "{cabang_2}"], ["Melati", "Kenanga"])])
def test_llm_boleh_meminta_klarifikasi(ask, kind, ids, labels):
    reply = CLARIFY | {"clarify": {"type": kind, "options": ids}}
    answer, _, _ = ask("outstanding melati kenanga", reply)
    assert answer["status"] == "klarifikasi"
    assert [o["label"] for o in answer["klarifikasi"]["opsi"]] == labels


@pytest.mark.parametrize("clarification", [
    None, {"type": "metric", "options": ["outstanding_pinjaman", "karangan"]},
    {"type": "metric", "options": ["outstanding_pinjaman"]}, {"type": "lain", "options": ["cabang", "produk"]},
    {"type": "scope", "options": ["{cabang_1}", "{cabang_9}"]},
    {"type": "metric", "options": ["Pilih salah satu ya", "cabang"]}])
def test_klarifikasi_llm_yang_salah_ditolak(ask, clarification):
    reply = CLARIFY | ({"clarify": clarification} if clarification else {})
    assert ask("outstanding melati", reply)[0]["status"] == "spec_tidak_valid"


def test_pilih_satu_cabang(ask):
    _, _, sent = ask("outstanding cabang melati dan kenanga maret 2026", {}, {"jenis": "nilai", "pilihan": "{cabang_2}"})
    assert sent[0]["question"] == "outstanding cabang {cabang_2} {periode_1}"
    assert sent[0]["placeholders"] == ["{periode_1}", "{cabang_2}"]


def test_masking_menutup_label_pilihan(ask):
    reply = CLARIFY | {"clarify": {"type": "scope", "options": ["{cabang_1}", "{cabang_2}"]}}
    _, trace, _ = ask("outstanding melati kenanga", reply, masking=True)
    assert "Melati" not in json.dumps(trace.records) and "elati" not in json.dumps(trace.records)
