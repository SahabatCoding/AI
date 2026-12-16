import json

import pytest

import common
import llm_adapter
from common import StageStop
from metric_filter import NO_DEFINITION
from payload import PayloadBuilder
from runner import Runner
from sanitizer import Sanitized
from trace import Trace

QUESTION = "Berapa outstanding pinjaman cabang Melati bulan Maret 2026?"
GOOD = {"status": "ok", "metric": "outstanding_pinjaman", "group_by": [], "time_grain": None,
        "filters": [{"dim": "cabang", "op": "in", "values": ["{cabang_1}"]},
                    {"dim": "periode", "op": "in", "values": ["{periode_1}"]}]}


@pytest.fixture(scope="module")
def config(db_path):
    cfg = common.load_config()
    cfg["database"]["path"] = str(db_path)
    cfg["cache"]["pola_aktif"] = False
    return cfg


def run(config, tmp_path, reply, question=QUESTION):
    """Jalankan alur dengan LLM palsu; kembalikan (jawaban, trace, payload yang dikirim)."""
    sent = []

    def fake_llm(payload_json, llm_config, meta=None):
        sent.append(payload_json)
        return reply if isinstance(reply, str) else json.dumps(reply)

    trace = Trace("silent", audit_path=tmp_path / "audit.db")
    return Runner(config, llm=fake_llm).run(question, trace), trace, sent


# --- payload tidak bocor ---
@pytest.mark.parametrize("question", [
    QUESTION, "os melati dan kenanga wilayah barat produk gadai roda per bulan tahun 2025",
    "rata-rata hari tunggakan per wilayah kuartal lalu", "jumlah barang gadai bulan ini"])
def test_payload_tidak_memuat_rumus_tabel_kolom_atau_nilai(config, tmp_path, question):
    _, _, sent = run(config, tmp_path, GOOD, question)
    text = sent[0].lower()
    for secret in ("nilai_os", "qty_bj", "dpd", "fact_", "dim_", "cabang_kode", "select", "sum(", "avg(",
                   "melati", "kenanga", "gadai roda", "barat", "2025", "2026", "maret", "manajemen"):
        assert secret not in text, secret
    assert set(json.loads(sent[0])) == {"task", "rules", "question", "placeholders", "metrics", "dimensions",
                                        "output_schema"}


@pytest.mark.parametrize("bad", [
    "SUM(f.nilai_os)", "fact_pinjaman_harian", "nilai_os", "Melati", "maret", "2026-03-01", "3174012345678901"])
def test_pemindai_memblokir_kebocoran(config, bad):
    runner = Runner(config, llm=None)
    clean = runner.sanitizer.sanitize("outstanding cabang Melati maret")
    payload = json.loads(runner.payload.build(clean, runner.filter.filter(clean.question, "manajemen")))
    payload["question"] += f" {bad} "
    with pytest.raises(StageStop, match="kebocoran"):
        runner.payload.check(json.dumps(payload, ensure_ascii=False), clean.placeholders)


def test_kolom_tambahan_di_kamus_diblokir(config):
    runner = Runner(config, llm=None)
    clean = Sanitized(question="outstanding")
    payload = json.loads(runner.payload.build(clean, runner.filter.filter("outstanding", "manajemen")))
    payload["metrics"][0]["rumus"] = "rahasia"
    with pytest.raises(StageStop, match="kontrak"):
        runner.payload.check(json.dumps(payload), {})


def test_llm_tidak_dipanggil_bila_payload_bocor(config, tmp_path, monkeypatch):
    monkeypatch.setattr(PayloadBuilder, "build", lambda self, s, f: '{"question": "Melati"}')
    answer, trace, sent = run(config, tmp_path, GOOD)
    assert sent == [] and answer["status"] == "ditolak"
    assert [r["status"] for r in trace.records][3:] == ["DITOLAK"] + ["DILEWATI"] * 4


# --- validasi balasan ---
def test_spec_benar_diterima(config, tmp_path):
    answer, trace, _ = run(config, tmp_path, GOOD)
    assert answer["spec"] == GOOD
    assert [r["status"] for r in trace.records[:6]] == ["OK"] * 6


CABANG, PERIODE = GOOD["filters"]


@pytest.mark.parametrize("change", [
    {"metric": "pinjaman_menunggak"}, {"metric": "karangan"}, {"metric": None}, {"group_by": ["nasabah"]},
    {"group_by": ["periode"]}, {"time_grain": "hari"}, {"sql": "DROP TABLE x"}, {"filters": [CABANG]},
    {"filters": [PERIODE, {**CABANG, "values": ["Melati"]}]},
    {"filters": [PERIODE, {**CABANG, "values": ["{cabang_2}"]}]},
    {"filters": [PERIODE, {**CABANG, "dim": "wilayah"}]}, {"filters": [PERIODE, {**CABANG, "op": "not_in"}]},
    {"filters": [PERIODE, CABANG, CABANG]}])
def test_spec_salah_ditolak(config, tmp_path, change):
    answer, trace, sent = run(config, tmp_path, {**GOOD, **change})
    assert answer["status"] == "spec_tidak_valid" and trace.records[5]["status"] == "DITOLAK"
    assert len(sent) == 1  # tidak diulang otomatis


@pytest.mark.parametrize("reply", ["", "maaf saya tidak bisa", "```json\n{}\n```", "[]", "null"])
def test_balasan_bukan_json_yang_sah_ditolak(config, tmp_path, reply):
    assert run(config, tmp_path, reply)[0]["status"] == "spec_tidak_valid"


def test_beberapa_periode_wajib_dirinci(config, tmp_path):
    question = "outstanding melati maret 2025 dan maret 2026"
    spec = {**GOOD, "filters": [CABANG, {**PERIODE, "values": ["{periode_1}", "{periode_2}"]}]}
    assert run(config, tmp_path, spec, question)[0]["status"] == "spec_tidak_valid"
    assert run(config, tmp_path, {**spec, "time_grain": "bulan"}, question)[0]["spec"]["time_grain"] == "bulan"


def test_unknown_menjadi_belum_ada_definisi(config, tmp_path):
    reply = {"status": "unknown", "metric": None, "group_by": [], "filters": [], "time_grain": None}
    answer, _, _ = run(config, tmp_path, reply)
    assert answer["status"] == "belum_ada_definisi" and answer["pesan"] == NO_DEFINITION


# --- adapter ---
def test_tanpa_key_gagal_dengan_pesan_jelas(config, tmp_path, monkeypatch):
    monkeypatch.delenv(config["llm"]["api_key_env"], raising=False)
    trace = Trace("silent", audit_path=tmp_path / "audit.db")
    answer = Runner(config, llm=llm_adapter.call_llm).run(QUESTION, trace)
    assert answer["status"] == "gagal" and "belum diisi" in answer["rincian"]
    assert trace.records[4]["status"] == "GAGAL"
