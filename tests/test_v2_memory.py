"""Bagian A3: memory personal dan global."""
import json
import sqlite3
import time

import pytest

import common
from memory import Memory
from runner import Runner
from trace import Trace

QUESTION = "outstanding cabang melati maret 2026"
REPLY = {"status": "ok", "metric": "outstanding_pinjaman", "group_by": [], "time_grain": None, "filters": [
    {"dim": "cabang", "op": "in", "values": ["{cabang_1}"]}, {"dim": "periode", "op": "in", "values": ["{periode_1}"]}]}


class World:
    def __init__(self, db_path, tmp_path):
        self.config = common.load_config()
        self.config["database"]["path"] = str(db_path)
        self.config["cache"]["pola_aktif"] = False
        self.config["memory"]["path"] = str(tmp_path / "memory.db")
        self.registry = common.load_registry()
        self.path, self.sent, self.reply = tmp_path, [], REPLY
        self.memory = Memory(self.config["memory"], self.registry)

    def ask(self, question=QUESTION, user="a", group="manajemen", choice=None, memory=True):
        def llm(payload, cfg, meta=None):
            self.sent.append(payload)
            return json.dumps(self.reply)
        # Gerbang akses hanya mengenal pengguna terdaftar; daftarkan pengguna uji dengan grupnya.
        self.config["pengguna"] = [u for u in self.config["pengguna"] if u["id"] != user] + [{"id": user, "grup": group}]
        runner = Runner(self.config, llm=llm, memory=self.memory if memory else None)
        self.trace = Trace("silent", audit_path=self.path / "audit.db")
        return runner.run(question, self.trace, group, user, choice)

    def metric(self, name):
        return self.memory.metrics[name]


@pytest.fixture
def world(db_path, tmp_path):
    return World(db_path, tmp_path)


def test_diulang_tanpa_llm_hasil_sama(world):
    first = world.ask()
    start = time.perf_counter()
    again = world.ask("Outstanding cabang Melati Maret 2026?")
    assert time.perf_counter() - start < 1
    assert again["nilai"] == first["nilai"] and again["sumber"] == "memory personal" and len(world.sent) == 1
    assert [r["status"] for r in world.trace.records] == ["OK"] * 3 + ["DILEWATI"] * 2 + ["OK"] * 3 + ["DILEWATI"]
    assert "memory personal" in world.trace.records[4]["alasan"]


def test_nilai_lain_memakai_pola_sama_dengan_angka_sendiri(world):
    first, other = world.ask(), world.ask("outstanding cabang kenanga juni 2026")
    assert other["sumber"] == "memory personal" and other["nilai"] != first["nilai"]


def test_memory_tidak_terlihat_pengguna_lain(world):
    world.ask()
    assert world.ask(user="b")["sumber"] == "LLM"
    assert world.memory.listing("c")["entri"] == []


@pytest.mark.parametrize("change", [{"versi": 99}, {"status": "draf"}, {"grup_akses": ["risiko"]}])
def test_kamus_berubah_memory_tidak_dipakai(world, change):
    world.ask()
    world.metric("outstanding_pinjaman").update(change)
    assert world.memory.find("a", "outstanding cabang {cabang_1} {periode_1}", "manajemen") is None
    assert world.memory.listing("a")["entri"][0]["status"] == "nonaktif"


def test_hak_grup_tetap_diperiksa(world):
    world.reply = REPLY | {"metric": "rata_outstanding"}
    question = "rata-rata outstanding cabang melati maret 2026"
    assert world.ask(question)["status"] == "ok"
    assert world.ask(question, group="operasional")["status"] == "belum_ada_definisi"


def test_jawaban_salah_menonaktifkan(world):
    key = world.ask()["kunci"]["memory"]
    world.memory.deactivate("a", key, "salah")
    assert world.ask()["sumber"] == "LLM"          # ditanyakan ulang ke LLM
    assert world.ask()["sumber"] == "LLM"          # jawaban yang sama tidak mengaktifkannya lagi
    world.reply = REPLY | {"group_by": ["cabang"]}
    world.ask()
    assert world.ask()["sumber"] == "memory personal"  # jawaban berbeda boleh disimpan


def test_kedaluwarsa(world):
    world.ask()
    world.memory._run("UPDATE memory_personal SET terakhir = 0")
    assert world.ask()["sumber"] == "LLM"


@pytest.mark.parametrize("question", [
    "outstanding nasabah Budi Santoso", "berapa pinjaman menunggak", "laba bersih", "detailkan outstanding"])
def test_yang_ditolak_tidak_disimpan(world, question):
    world.ask(question)
    assert not any(world.memory.listing("a")[k] for k in ("entri", "pilihan"))


def test_isi_memory_tanpa_nilai_dan_tidak_ikut_payload(world):
    world.ask()
    world.memory.add_term("a", "duit nyangkut", "outstanding_pinjaman", set())
    world.ask("duit nyangkut wilayah barat maret 2026")
    assert json.loads(world.sent[-1])["question"] == "outstanding wilayah {wilayah_1} {periode_1}"
    assert not any(word in world.sent[-1].lower() for word in ("nyangkut", "memory", "llm_ok"))
    con = sqlite3.connect(world.memory.path)
    text = "\n".join(con.iterdump()).lower()
    con.close()
    assert "{cabang_1}" in text and not any(v in text for v in ("melati", "barat", "2026-03", "maret"))


@pytest.mark.parametrize("term, metric", [
    ("outstanding", "jml_barang_jaminan"), ("melati", "outstanding_pinjaman"), ("a1", "outstanding_pinjaman"),
    ("uang beredar", "pinjaman_menunggak"), ("uang beredar", "karangan")])
def test_istilah_pribadi_yang_tidak_sah(world, term, metric):
    runner = Runner(world.config, memory=world.memory)
    with pytest.raises(ValueError):
        world.memory.add_term("a", term, metric, runner.sanitizer.vocabulary)


def pick(option):
    return {"jenis": "periode", "pilihan": option, "label": "x", "sumber": "klarifikasi"}


def test_pilihan_yang_selalu_sama_tidak_ditanya_lagi(world):
    question = "outstanding melati dari juli 2026"
    assert world.ask(question, choice=pick("sampai_acuan"))["status"] == "ok"
    assert world.ask(question)["status"] == "klarifikasi"      # baru sekali
    world.ask(question, choice=pick("sampai_acuan"))
    answer = world.ask("outstanding kenanga dari agustus 2026")
    assert answer["periode"] == ["1 Agu 2026 - 31 Des 2026"] and answer["kebiasaan"]
    world.memory.forget_choice("a", answer["kunci"]["pilihan"])
    assert world.ask(question)["status"] == "klarifikasi"


def test_pilihan_berbeda_mengulang_hitungan(world):
    question = "outstanding melati dari juli 2026"
    for option in ("hanya", "sampai_acuan"):
        world.ask(question, choice=pick(option))
    assert world.ask(question)["status"] == "klarifikasi"


def test_global_berlaku_setelah_disetujui(world):
    world.ask(user="a")
    assert world.memory.proposals() == []          # baru satu pengguna
    world.ask(user="b")
    (proposal,) = world.memory.proposals()
    assert proposal["status"] == "usulan" and proposal["pengguna"] == 2 and proposal["persen"] == 100
    assert world.ask(user="c")["sumber"] == "LLM"
    world.memory.decide(proposal["id"], True, "squad")
    assert world.ask(user="d")["sumber"] == "memory global"
    world.metric("outstanding_pinjaman")["versi"] = 99
    assert world.ask(user="e")["sumber"] == "LLM"


def test_usulan_ditolak_tidak_muncul_lagi(world):
    world.ask(user="a")
    world.memory.propose("a", "outstanding cabang {cabang_1} {periode_1}")
    world.memory.decide(world.memory.proposals()[0]["id"], False, "squad")
    world.ask(user="b")
    assert [p["status"] for p in world.memory.proposals()] == ["ditolak"]


def test_lama_periode_global(world):
    world.config["memory"]["global"]["lama_hari"] = 90
    world.ask(user="a"), world.ask(user="b")
    assert world.memory.proposals() == []
    world.memory._run("UPDATE memory_akses SET waktu = waktu - ?", (91 * 86400,))
    assert len(world.memory.proposals()) == 1


def test_bonus_skor(world):
    world.ask()
    assert world.memory.bonus("a") == {}
    world.config["memory"]["bonus_skor"] = 2
    assert world.memory.bonus("a") == {"outstanding_pinjaman": 2}
    world.ask()
    assert world.trace.records[2]["detail"]["bonus dari memory"] == {"outstanding_pinjaman": 2}


def test_tanpa_memory(world):
    world.ask(memory=False)
    assert world.memory.listing("a")["entri"] == []
