"""Jawaban 13 pertanyaan user tidak boleh berubah tanpa disengaja (LLM diganti balasan aslinya)."""
import json

import pytest

import common
import web
from runner import Runner
from trace import Trace

CASES = common.load_yaml("tests/regresi_13.yaml")


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"soal{c['nomor']}")
def test_regresi(db_path, tmp_path, case):
    config = common.load_config()
    config["database"]["path"] = str(db_path)
    config["cache"]["pola_aktif"] = False
    llm = web.without_llm if case["tanpa_llm"] else lambda payload, cfg, meta=None: case["balasan_llm"]
    trace = Trace("silent", audit_path=tmp_path / "audit.db")
    answer = Runner(config, llm=llm).run(case["tanya"], trace)
    if case["nomor"] == 12:  # "dari Juli 2026": satu-satunya yang sekarang bertanya dulu
        assert answer["status"] == "klarifikasi"
        trace = Trace("silent", audit_path=tmp_path / "audit.db")
        answer = Runner(config, llm=llm).run(case["tanya"], trace, choice={
            "jenis": "periode", "pilihan": "hanya", "sumber": "klarifikasi"})
    else:
        assert "5a" not in [r["tahap"] for r in trace.records]
    stopped = next((r["nama"] for r in trace.records if r["status"] in ("DITOLAK", "GAGAL")), None)
    assert stopped == case["berhenti_di"]
    if not stopped:
        assert answer["tabel"]["kolom"] == case["tabel"]["kolom"]
        for got, expected in zip(answer["tabel"]["baris"], case["tabel"]["baris"], strict=True):
            assert got == pytest.approx(expected) if all(isinstance(v, (int, float)) for v in got) else \
                [round(v, 6) if isinstance(v, float) else v for v in got] == \
                [round(v, 6) if isinstance(v, float) else v for v in expected]


@pytest.mark.parametrize("case", common.load_yaml("tests/regresi_7.yaml"), ids=lambda c: f"sesi{c['nomor']}")
def test_regresi_sesi_kedua(db_path, tmp_path, case):
    config = common.load_config()
    config["database"]["path"] = str(db_path)
    config["cache"]["pola_aktif"] = False
    compare = {"status": "ok", "metric": "outstanding_pinjaman", "group_by": ["cabang"], "time_grain": "bulan",
               "filters": [{"dim": "periode", "op": "in", "values": ["{periode_1}", "{periode_2}"]}]}
    reply = json.dumps(case.get("spec", compare))
    trace = Trace("silent", audit_path=tmp_path / "audit.db")
    answer = Runner(config, llm=lambda payload, cfg, meta=None: reply).run(case["tanya"], trace)
    assert answer["status"] == case.get("sekarang", "ok")
    if "tabel" in case:
        assert answer["tabel"] == case["tabel"]
