import json
import sqlite3
import time

import pytest

import acuan
import common
import llm_adapter
import seed
from common import StageStop
from executor import QueryError, run_query
from metric_filter import MetricFilter
from runner import Runner
from sql_compiler import SqlCompiler
from trace import Trace, format_cell

PERIODS = [("2025-06-01", "2025-06-30"), ("2026-03-01", "2026-03-31"), ("2026-10-01", "2026-12-31")]


def make_spec(metric, filters, group_by=(), grain=None):
    return {"status": "ok", "metric": metric, "group_by": list(group_by), "time_grain": grain,
            "filters": [{"dim": d, "op": "in", "values": ["{" + v + "}" for v in vs]} for d, vs in filters.items()]}


def execute(db_path, spec, placeholders):
    sql, params = SqlCompiler(common.load_registry(), 100).compile(spec, placeholders)
    return run_query(db_path, sql, params, 10, 100)[:2]


def period(awal, akhir):
    return {"teks": "", "awal": awal, "akhir": akhir}


# --- compiler vs SQL acuan tulisan tangan ---
@pytest.mark.parametrize("metric", acuan.SQL)
def test_angka_sama_dengan_acuan(db_path, metric):
    spec = make_spec(metric, {"cabang": ["cabang_1"], "periode": ["periode_1"]})
    for _, cabang, _ in seed.BRANCHES:
        for awal, akhir in PERIODS:
            columns, rows = execute(db_path, spec, {"cabang_1": cabang, "periode_1": period(awal, akhir)})
            assert rows[0][columns.index("nilai")] == pytest.approx(
                acuan.hitung(db_path, metric, cabang, awal, akhir))


@pytest.mark.parametrize("metric", acuan.SQL)
def test_rincian_per_cabang_per_bulan_sama_dengan_acuan(db_path, metric):
    spec = make_spec(metric, {"periode": ["periode_1"]}, ["cabang"], "bulan")
    columns, rows = execute(db_path, spec, {"periode_1": period("2026-01-01", "2026-03-31")})
    got = {(r[0], r[1]): r[columns.index("nilai")] for r in rows}
    for month, days in (("2026-01", 31), ("2026-02", 28), ("2026-03", 31)):
        for _, cabang, _ in seed.BRANCHES:
            expected = acuan.hitung(db_path, metric, cabang, f"{month}-01", f"{month}-{days}")
            assert got.get((month, cabang), 0) == pytest.approx(expected or 0)


def test_cabang_tanpa_pinjaman_aktif_tidak_memakai_saldo_lama(tmp_path):
    path = tmp_path / "kecil.db"
    con = sqlite3.connect(path)
    with con:
        con.executescript(seed.DDL)
        con.executemany("INSERT INTO dim_cabang VALUES (?,?,?)", seed.BRANCHES)
        con.executemany("INSERT INTO dim_tanggal VALUES (?,?,?,?,?)", map(seed.date_row, seed.all_dates()))
        con.executemany("INSERT INTO fact_pinjaman_harian VALUES (?,?,?,?,?,?,?,?)", [
            ("2026-03-06", "C01", "P01", "A", "2026-03-01", 500, 1, 0),
            ("2026-03-31", "C02", "P01", "B", "2026-03-01", 900, 1, 0)])
    con.close()
    spec = make_spec("outstanding_pinjaman", {"periode": ["periode_1"]}, ["cabang"])
    _, rows = execute(path, spec, {"periode_1": period("2026-03-01", "2026-03-31")})
    assert [r[:2] for r in rows] == [["Kenanga", 900]]


def test_nilai_hanya_lewat_parameter(db_path):
    spec = make_spec("outstanding_pinjaman", {"cabang": ["cabang_1"]})
    evil = "x'); DROP TABLE dim_cabang; --"
    sql, params = SqlCompiler(common.load_registry(), 100).compile(spec, {"cabang_1": evil})
    assert evil not in sql and params["cabang_1"] == evil
    assert execute(db_path, spec, {"cabang_1": evil})[1][0][0] is None


# --- eksekusi ---
@pytest.mark.parametrize("sql", ["DELETE FROM dim_cabang", "DROP TABLE dim_cabang", "CREATE TABLE x (a)"])
def test_koneksi_read_only(db_path, sql):
    with pytest.raises(QueryError):
        run_query(db_path, sql, {}, 10, 100)


def test_batas_waktu(db_path):
    endless = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT MAX(i) FROM n"
    start = time.monotonic()
    with pytest.raises(QueryError, match="melewati"):
        run_query(db_path, endless, {}, 0.3, 100)
    assert time.monotonic() - start < 3


# --- alur penuh dengan LLM palsu ---
class FakeLLM:
    def __init__(self, reply):
        self.reply, self.calls = reply, 0

    def __call__(self, payload_json, config, meta=None):
        self.calls += 1
        meta.update({"token masuk": 1000, "token keluar": 50})
        return json.dumps(self.reply)


@pytest.fixture
def ask(db_path, tmp_path):
    def build(reply, **changes):
        config = common.load_config()
        config["database"] |= {"path": str(db_path)} | changes
        config["cache"]["pola_path"] = str(tmp_path / "cache.db")
        llm = FakeLLM(reply)
        runner = Runner(config, llm=llm)

        def call(question, **kwargs):
            trace = Trace("silent", audit_path=tmp_path / "audit.db")
            return runner.run(question, trace, **kwargs), trace
        return call, llm, runner
    return build


SIMPLE = make_spec("outstanding_pinjaman", {"cabang": ["cabang_1"], "periode": ["periode_1"]})


def test_alur_penuh_sama_dengan_acuan(ask, db_path):
    call, _, _ = ask(SIMPLE)
    answer, trace = call("Berapa outstanding pinjaman cabang Melati bulan Maret 2026?")
    assert answer["nilai"] == [acuan.hitung(db_path, "outstanding_pinjaman", "Melati", "2026-03-01", "2026-03-31")]
    assert [r["status"] for r in trace.records] == ["OK"] * 8 + ["DILEWATI"]
    assert "1200 unit" in trace.records[7]["detail"]["perkiraan biaya"]


def test_cache_jawaban(ask):
    call, llm, runner = ask(SIMPLE)
    question = "outstanding cabang melati maret 2026"
    first, _ = call(question)
    second, trace = call("  Outstanding cabang MELATI maret 2026 ")
    assert second == first and llm.calls == 1
    assert [r["status"] for r in trace.records] == ["OK"] + ["DILEWATI"] * 6 + ["OK"]
    assert runner.answers.get(("orang lain", "manajemen", question)) is None
    assert runner.answers.get(("lokal", "keuangan", question)) is None
    runner.answers.seconds = 0
    assert runner.answers.get(("lokal", "manajemen", question)) is None


def test_cache_pola_dipakai_untuk_nilai_lain(ask, db_path, tmp_path):
    call, llm, _ = ask(SIMPLE)
    call("outstanding cabang melati maret 2026")
    answer, _ = call("outstanding cabang dahlia juni 2025")
    assert llm.calls == 1
    assert answer["nilai"] == [acuan.hitung(db_path, "outstanding_pinjaman", "Dahlia", "2025-06-01", "2025-06-30")]
    call("outstanding per cabang melati maret 2026")
    assert llm.calls == 2  # pola berbeda
    assert b"elati" not in (tmp_path / "cache.db").read_bytes()


def test_balasan_tidak_sah_tidak_disimpan(ask):
    call, llm, _ = ask(SIMPLE | {"metric": "karangan"})
    for _ in range(2):
        assert call("outstanding cabang melati maret 2026")[0]["status"] == "spec_tidak_valid"
    assert llm.calls == 2


@pytest.mark.parametrize("metric", ["outstanding", "jumlah pinjaman aktif"])
def test_periode_di_luar_data_tidak_dijawab_nol(ask, metric):
    reply = SIMPLE | {"metric": {"outstanding": "outstanding_pinjaman"}.get(metric, "jml_pinjaman_aktif")}
    assert ask(reply)[0](f"{metric} cabang melati tahun 2020")[0]["status"] == "tidak_ada_data"


def test_rincian_lebih_besar_dari_periode_ditolak(ask):
    call, _, _ = ask(SIMPLE | {"time_grain": "kuartal"})
    assert call("outstanding melati maret 2026 per kuartal")[0]["status"] == "spec_tidak_valid"


def test_batas_baris_diberi_catatan(ask):
    call, _, _ = ask(make_spec("outstanding_pinjaman", {}, ["cabang"]), maks_baris=3)
    answer, _ = call("outstanding per cabang")
    assert len(answer["nilai"]) == 3 and "3 baris pertama" in answer["catatan"]


@pytest.mark.parametrize("question", ["outstanding dan jumlah agunan cabang melati", "outstanding pinjaman baru"])
def test_dua_metrik_sekaligus_tidak_dijawab_separuh(question):
    f = MetricFilter(common.load_registry(), common.load_yaml("data/allowlist.yaml"))
    found = f.filter(question, "manajemen")
    assert len(found.unsure) == 2 and "lebih dari satu metrik" in found.unsure_reason


# --- batas waktu total dan panggilan cadangan ---
LLM_CONFIG = {"penyedia": "uji", "model": "uji", "timeout_detik": 5, "cadangan_detik": None}


@pytest.mark.parametrize("hedge", [None, 0.1])
def test_batas_waktu_total_llm(monkeypatch, hedge):
    monkeypatch.setattr(llm_adapter, "_request", lambda *args: time.sleep(3))
    start = time.monotonic()
    with pytest.raises(llm_adapter.LLMError, match="tidak menjawab"):
        llm_adapter.call_llm("{}", LLM_CONFIG | {"timeout_detik": 0.4, "cadangan_detik": hedge})
    assert time.monotonic() - start < 1


@pytest.mark.parametrize("delays, expected_calls", [([0, 0], 1), ([0.6, 0], 2)])
def test_panggilan_cadangan(monkeypatch, delays, expected_calls):
    calls = []

    def fake_request(payload, config, meta):
        calls.append(1)
        number = len(calls)
        time.sleep(delays[number - 1])
        return f"balasan {number}"

    monkeypatch.setattr(llm_adapter, "_request", fake_request)
    meta, start = {}, time.monotonic()
    raw = llm_adapter.call_llm("{}", LLM_CONFIG | {"cadangan_detik": 0.1}, meta)
    assert raw == f"balasan {expected_calls}" and meta["jumlah panggilan"] == expected_calls
    assert time.monotonic() - start < 0.5


def test_format_angka():
    assert [format_cell(v) for v in (45561000, 53.5, 1234.567, 10.0, None, "Melati")] == [
        "45.561.000", "53,5", "1.234,57", "10", "-", "Melati"]
