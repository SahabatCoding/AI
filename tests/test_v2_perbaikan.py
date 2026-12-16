"""Bagian C prototipe v2: batas total, definisi, cache per hak akses, dan masking log."""
import json
import sqlite3
import time

import pytest

import common
import llm_adapter
from runner import CANNOT_ANSWER, Runner
from trace import Trace

REPLY = {"status": "ok", "metric": "outstanding_pinjaman", "group_by": ["cabang"], "time_grain": None,
         "filters": [{"dim": "periode", "op": "in", "values": ["{periode_1}"]}]}


@pytest.fixture
def make(db_path, tmp_path):
    def build(llm=None, masking=False, **changes):
        config = common.load_config() | changes
        config["database"]["path"] = str(db_path)
        config["cache"]["pola_path"] = str(tmp_path / "cache.db")
        runner = Runner(config, llm=llm or (lambda payload, cfg, meta=None: json.dumps(REPLY)))

        def ask(question, **kwargs):
            trace = Trace("silent", audit_path=tmp_path / "audit.db", masking=masking)
            return runner.run(question, trace, **kwargs), trace
        return ask
    return build


def test_batas_total_memberi_pesan_umum(make, monkeypatch):
    monkeypatch.setattr(llm_adapter, "_request", lambda *args: time.sleep(5))
    ask = make(llm=llm_adapter.call_llm, batas_total_detik=1)
    start = time.monotonic()
    answer, trace = ask("outstanding per cabang maret 2026")
    assert time.monotonic() - start < 1.5
    assert answer["status"] == "gagal" and answer["pesan"] == CANNOT_ANSWER
    assert "tidak menjawab" in trace.records[4]["alasan"]


def test_jawaban_memuat_periode_dan_posisi_data(make):
    answer, _ = make()("outstanding per cabang maret 2026")
    assert answer["periode"] == ["1 Mar 2026 - 31 Mar 2026"] and answer["posisi_data"] == ["31 Mar 2026"]
    assert "posisi data: 31 Mar 2026" in answer["pesan"]


def test_saldo_tanpa_periode_dijawab_posisi_terbaru(make):
    reply = REPLY | {"filters": []}
    answer, _ = make(llm=lambda payload, cfg, meta=None: json.dumps(reply))("outstanding per cabang")
    assert answer["posisi_data"] == ["31 Des 2026"] and "periode: tidak disebut" in answer["pesan"]


def test_cache_pola_tidak_melewati_hak_akses(make):
    reply = {"status": "ok", "metric": "rata_outstanding", "group_by": [], "filters": [], "time_grain": None}
    ask = make(llm=lambda payload, cfg, meta=None: json.dumps(reply))
    assert ask("rata-rata outstanding", group="keuangan")[0]["status"] == "ok"
    assert ask("rata-rata outstanding", group="operasional")[0]["status"] == "belum_ada_definisi"


@pytest.mark.parametrize("question, secrets", [
    ("outstanding melati per cabang maret 2026", ["elati", "enanga", "2026-03"]),
    ("outstanding nasabah Budi Santoso", ["Budi", "Santoso"]),
    ("outstanding budi santoso", ["budi", "santoso"]),
    ("outstanding nik 3174012345678901", ["3174012345678901"])])
def test_masking_tidak_menyimpan_nilai_asli(make, tmp_path, question, secrets):
    reply = REPLY | {"filters": REPLY["filters"] + [{"dim": "cabang", "op": "in", "values": ["{cabang_1}"]}]}
    answer, trace = make(llm=lambda p, cfg, meta=None: json.dumps(reply), masking=True)(question)
    con = sqlite3.connect(tmp_path / "audit.db")
    saved = "".join(r[0] for r in con.execute("SELECT catatan FROM audit_log"))
    con.close()
    for secret in secrets:
        assert secret not in saved and secret not in json.dumps(trace.records, ensure_ascii=False)
    if answer["status"] == "ok":  # user tetap melihat jawabannya
        assert answer["tabel"]["baris"][0][0] == "Melati"


def test_kamus_punya_kolom_definisi():
    for metric in common.load_registry()["metrik"]:
        assert metric["cara_hitung"] and metric["pemilik_bisnis"] and metric["laporan_acuan"]
