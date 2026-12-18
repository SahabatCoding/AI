"""Bagian C2 (v2.6): typo, definisi lokal, catatan panggilan LLM, perbandingan periode, saran sinonim, total."""
import json
import sqlite3
import time

import pytest

import common
import derived
import llm_adapter
from memory import Memory
from runner import Runner
from sanitizer import Sanitized
from trace import Trace


@pytest.fixture
def make(db_path, tmp_path):
    """Runner dengan LLM palsu. `ask.sent` berisi semua payload yang dikirim."""
    def build(reply=None, today=None, with_memory=False):
        config = common.load_config()
        config["database"]["path"] = str(db_path)
        config["cache"].update(pola_aktif=False, jawaban_detik=0)
        config["tanggal_acuan"] = today or config["tanggal_acuan"]
        sent = []

        def llm(payload, cfg, meta=None):
            sent.append(json.loads(payload))
            periods = [p for p in sent[-1]["placeholders"] if p.startswith("{periode")]
            base = {"status": "ok", "metric": "outstanding_pinjaman", "group_by": ["cabang"], "time_grain": None,
                    "filters": [{"dim": "periode", "op": "in", "values": periods}] if periods else []}
            return json.dumps(base | (reply or {}))
        memory = Memory(config["memory"] | {"path": str(tmp_path / "memory.db")}, common.load_registry()) \
            if with_memory else None
        runner = Runner(config, llm=llm, memory=memory)

        def ask(question, choice=None, group=None):
            ask.trace = Trace("silent", audit_path=tmp_path / "audit.db")
            # Grup tidak boleh diklaim klien: pakai pengguna uji yang memang terdaftar di grup itu.
            user = next(u["id"] for u in config["pengguna"] if u["grup"] == group) if group else "uji-1"
            return runner.run(question, ask.trace, group, user, choice)
        ask.sent, ask.runner, ask.memory = sent, runner, memory
        return ask
    return build


# --- 1. typo ---
@pytest.mark.parametrize("word", ["artinya", "maksudnya", "apa", "berapa", "ternyata", "hanya", "mana", "boleh", "bagian", "daftar",
                                  "sama", "dibandingkan", "hasilnya"])
def test_kata_sah_tidak_dikoreksi(make, word):
    clean = Sanitized()
    make().runner.sanitizer._fix_words(word, clean)
    assert clean.corrections == {}


@pytest.mark.parametrize("word, fixed", [("oustanding", "outstanding"), ("outstnding", "outstanding"), ("serunni", "seruni"),
                                         ("angrek", "anggrek"), ("agustsu", "agustus"), ("marett", "maret")])
def test_typo_asli_tetap_dikoreksi(make, word, fixed):
    assert make().runner.sanitizer._fix_words(word, Sanitized()) == fixed


def test_ternyata_tidak_menjadi_cabang_teratai(make):
    ask = make()
    answer = ask("ternyata outstanding per cabang maret 2026")
    assert answer["status"] == "ok" and len(answer["tabel"]["baris"]) == 8 and answer["koreksi"] == {}


def test_koreksi_ditampilkan_ke_user(make):
    assert make()("outstnding per cabang maret 2026")["koreksi"] == {"outstnding": "outstanding"}


# --- 2. definisi ---
@pytest.mark.parametrize("question", [
    "apa artinya outstanding pinjaman?", "Apa itu outstanding", "definisi sisa pinjaman", "outstanding itu apa?",
    "tolong jelaskan arti dari outstanding", "apa yang dimaksud dengan outstanding pinjaman", "apa maksud dari oustanding"])
def test_definisi_dari_kamus_tanpa_llm(make, question):
    ask = make()
    answer = ask(question)
    assert answer["status"] == "definisi" and answer["metrik"] == "outstanding_pinjaman"
    assert answer["sumber"] == "kamus lokal" and not ask.sent and "SUM(" not in json.dumps(answer)


def test_definisi_draf_dimensi_dan_tidak_dikenal(make):
    ask = make()
    draft = ask("apa itu pinjaman menunggak")
    assert draft["status"] == "belum_ada_definisi" and "definisi final" in draft["pesan"]
    assert ask("apa itu wilayah")["status"] == "definisi"
    assert ask("apa itu laba bersih")["status"] == "belum_ada_definisi"
    assert ask("apa itu rata-rata hari tunggakan", group="operasional")["status"] == "belum_ada_definisi"  # di luar haknya
    assert not ask.sent


def test_pertanyaan_data_bukan_definisi(make):
    for question in ("berapa outstanding per cabang maret 2026", "apakah ada outstanding per cabang maret 2026",
                     "jelaskan outstanding per cabang maret 2026"):
        clean = Sanitized()
        try:
            make().runner.sanitizer.sanitize(question, clean)
        except common.StageStop:
            pass
        assert clean.definition == ""


# --- 3. catatan panggilan LLM ---
def fake_request(delays):
    calls = []

    def request(payload, config, meta):
        number = len(calls)
        calls.append(1)
        time.sleep(delays[number])
        meta.update({"token masuk": 1000 + number, "token keluar": 50 + number, "balasan mentah": f"balasan {number + 1}"})
        return f"balasan {number + 1}"
    return request


def test_tiap_panggilan_tercatat_dan_token_cocok(monkeypatch):
    monkeypatch.setattr(llm_adapter, "_request", fake_request([0.5, 0]))
    config = common.load_config()["llm"] | {"cadangan_detik": 0.05, "timeout_detik": 5}
    late, meta = [], {}
    config["susulan"] = lambda number, facts: late.append((number, facts))
    assert llm_adapter.call_llm("{}", config, meta) == "balasan 2"
    rows = meta["panggilan"]
    assert len(rows) == meta["jumlah panggilan"] == 2
    assert rows[0]["alasan"] == "pertama" and rows[1]["alasan"].startswith("cadangan") and rows[1]["hasil"] == "dipakai"
    assert "perkiraan" in rows[0]["token"] and llm_adapter.billed(meta) == (2002, 102)
    time.sleep(0.7)
    assert late[0][0] == 0 and late[0][1]["token masuk"] == 1000


def test_satu_panggilan_satu_baris(monkeypatch):
    monkeypatch.setattr(llm_adapter, "_request", fake_request([0]))
    meta = {}
    llm_adapter.call_llm("{}", common.load_config()["llm"], meta)
    assert len(meta["panggilan"]) == 1 and llm_adapter.billed(meta) == (1000, 50)


def test_angka_asli_panggilan_kalah_disusulkan_ke_log(tmp_path):
    trace = Trace("silent", audit_path=tmp_path / "audit.db")
    with trace.stage(5) as log:
        log["panggilan"] = [{"urutan": 1}, {"urutan": 2}]
    trace.late_call(0, {"token masuk": 1000})
    con = sqlite3.connect(tmp_path / "audit.db")
    saved = json.loads(con.execute("SELECT catatan FROM audit_log WHERE tahap=5").fetchone()[0])
    con.close()
    assert saved["detail"]["panggilan"][0]["angka asli (menyusul)"] == {"token masuk": 1000}


# --- 4. perbandingan periode ---
@pytest.mark.parametrize("word", ["vs", "versus", "dibanding", "dibandingkan", "dibandingkan dengan", "dengan", "dan"])
def test_dua_periode_jadi_dua_kolom(make, word):
    ask = make({"time_grain": "bulan"})
    answer = ask(f"sisa pinjaman per cabang bulan lalu {word} bulan ini berapa?")
    assert ask.sent[0]["question"] == "outstanding per cabang {periode_1} dan {periode_2} berapa?"
    table = answer["banding"]
    assert table["kolom"] == ["cabang", "November 2026 (rupiah)", "Desember 2026 (rupiah)", "selisih (rupiah)", "selisih (%)"]
    raw = {(r[0], r[1]): r[2] for r in answer["tabel"]["baris"]}
    for name, first, second, gap, percent in table["baris"]:
        assert (first, second) == (raw["2026-11", name], raw["2026-12", name])
        assert gap == second - first and percent == round(100 * gap / first, 1)
    assert table["total"][0] == sum(r[1] for r in table["baris"]) and len(table["posisi"]) == 2
    assert answer["grafik"]["tipe"] == "berdampingan" and answer["grafik"]["titik"] == 16


def test_periode_berjalan_diberi_label_parsial(make):
    answer = make({"time_grain": "bulan"}, today="2026-12-11")("outstanding per cabang bulan lalu vs bulan ini")
    assert answer["banding"]["kolom"][1:3] == ["November 2026 (rupiah)", "Desember 2026 (parsial) (rupiah)"]


def test_vs_di_luar_periode_tetap_ditolak(make):
    ask = make()
    assert ask("outstanding melati vs kenanga maret 2026")["status"] == "ditolak" and not ask.sent


def test_persen_kosong_bila_nilai_lama_tidak_ada():
    table = {"kolom": ["bulan", "cabang", "nilai (rupiah)"], "baris": [["2026-01", "A", 0], ["2026-02", "A", 5], ["2026-02", "B", 7]]}
    periods = [{"awal": "2026-01-01", "akhir": "2026-01-31"}, {"awal": "2026-02-01", "akhir": "2026-02-28"}]
    result = derived.compare(table, {"time_grain": "bulan", "group_by": ["cabang"]}, periods, False, False, "2026-12-31")
    assert result["baris"] == [["A", 0, 5, 5, None], ["B", None, 7, None, None]] and result["total"] is None


# --- 5. saran sinonim ---
def test_hutang_menjadi_saran_lalu_tercatat_sebagai_calon(make):
    ask = make(with_memory=True)
    question = "Sisa hutang per cabang bulan lalu berapa ya?"
    refused = ask(question)
    assert refused["status"] == "ditolak" and refused["alternatif_id"] == ["outstanding_pinjaman"] and not ask.sent
    choice = {"jenis": "metrik", "pilihan": "outstanding_pinjaman", "label": "Outstanding Pinjaman", "sumber": "alternatif_diklik"}
    answer = ask(question, choice)
    assert answer["status"] == "ok" and ask.sent[0]["question"] == "outstanding per cabang {periode_1} berapa ya?"
    assert ask.memory.synonyms() == [{"istilah": "hutang", "metrik": "outstanding_pinjaman", "dipilih": 1, "pengguna": 1}]
    assert ask(question)["status"] == "ditolak"  # kamus tidak berubah sendiri


def test_kata_asing_lain_tidak_diberi_saran(make):
    ask = make()
    for question in ("hutang budi per cabang", "hutang selain melati", "xyzzy per cabang"):
        assert ask(question)["alternatif"] == []


def test_calon_sinonim_menunjuk_metrik_sah_dan_belum_resmi():
    metrics = {m["id"]: m for m in common.load_registry()["metrik"]}
    for word, ids in common.load_yaml("data/allowlist.yaml")["calon_sinonim"].items():
        assert all(metrics[key]["status"] == "tervalidasi" for key in ids)
        assert not any(word in m["sinonim"] for m in metrics.values())


# --- 6. sinonim disamakan ---
def test_sinonim_memakai_memory_yang_sama(make):
    ask = make(with_memory=True)
    assert ask("Sisa pinjaman per cabang bulan lalu berapa ya?")["sumber"] == "LLM"
    for question in ("Outstanding per cabang bulan lalu berapa ya?", "sisa outstanding per cabang bulan lalu berapa ya?",
                     "baki debet per cabang bulan lalu berapa ya?"):
        answer = ask(question)
        assert answer["sumber"] == "memory personal" and answer["metrik"] == "outstanding_pinjaman"
    assert len(ask.sent) == 1


@pytest.mark.parametrize("question", ["rata-rata jaminan per cabang", "outstanding pinjaman baru per cabang", "barang per cabang"])
def test_tidak_disamakan_bila_ada_kata_metrik_lain(make, question):
    from metric_filter import FilterResult
    runner, found = make().runner, FilterResult()
    try:
        runner.filter.filter(question, "manajemen", found)
    except common.StageStop:
        return
    assert runner.filter.canonical(question, found) == question


# --- 7. total ---
def test_total_hanya_untuk_yang_boleh_dijumlah(make):
    answer = make()("outstanding per cabang maret 2026")
    assert answer["total"] == sum(r[1] for r in answer["tabel"]["baris"])
    assert make({"metric": "rata_outstanding"})("rata-rata outstanding per cabang maret 2026")["total"] is None
    assert make({"time_grain": "bulan", "group_by": []})("outstanding per bulan 2026")["total"] is None
