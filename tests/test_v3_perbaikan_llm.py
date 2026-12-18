"""v3.1: pembungkus Markdown, kewajiban mapping istilah, flag boolean, dan cadangan LLM.

Data dummy dan LLM PALSU. Tidak ada panggilan ke LLM eksternal.
"""
import json

import pytest

import common
import lexicon
import spec_validator
from payload import term_output_schema
from runner import Runner
from spec_validator import unwrap_fence
from test_v3_istilah import World
from trace import Trace

GOOD = {"status": "ok", "metric": "outstanding_pinjaman", "group_by": ["cabang"], "filters": [], "time_grain": None}
QUESTION = "Sisa pinjaman group by cabang bulan lalu vs bulan ini berapa?"


@pytest.fixture
def world(db_path, tmp_path):
    return World(db_path, tmp_path)


# --- 1. normalisasi pembungkus Markdown --------------------------------------------------------

@pytest.mark.parametrize("raw", [
    "```json\n{\"a\": 1}\n```", "```\n{\"a\": 1}\n```", "  ```JSON\n{\"a\": 1}\n```  \n",
    "```json\r\n{\"a\": 1}\r\n```", "```json\n{\n  \"a\": 1\n}\n```"])
def test_satu_pembungkus_penuh_dibuang(raw):
    body, unwrapped = unwrap_fence(raw)
    assert unwrapped and json.loads(body) == {"a": 1}


@pytest.mark.parametrize("raw", [
    "Berikut hasilnya:\n```json\n{\"a\": 1}\n```",        # teks sebelum
    "```json\n{\"a\": 1}\n```\nSemoga membantu",          # teks sesudah
    "```json\n{\"a\": 1}\n```\n```json\n{\"b\": 2}\n```",  # dua blok
    "```json\n```json\n{\"a\": 1}\n```\n```",              # bersarang
    "```json {\"a\": 1} ```",                              # satu baris, tanpa baris baru
    "```python\n{\"a\": 1}\n```",                          # bahasa lain
    "{\"a\": 1}", "", None])
def test_selain_satu_pembungkus_penuh_tidak_diubah(raw):
    assert unwrap_fence(raw) == (raw, False)


@pytest.mark.parametrize("raw, status", [
    (f"```json\n{json.dumps(GOOD)}\n```", "ok"),
    ("```json\n{}\n```", "spec_tidak_valid"),                                   # tetap ditolak skema
    (f"```json\n{json.dumps(GOOD | {'rumus': 'SUM(x)'})}\n```", "spec_tidak_valid"),
    (f"Ini jawabannya:\n```json\n{json.dumps(GOOD)}\n```", "spec_tidak_valid"),  # teks di luar: bukan JSON
])
def test_isi_pembungkus_tetap_divalidasi_penuh(world, raw, status):
    runner = Runner(world.config, llm=lambda *a, **k: raw)
    world.trace = Trace("silent", audit_path=world.path / "audit.db")
    answer = runner.run("outstanding per cabang", world.trace, "manajemen", "uji-1")
    assert answer["status"] == status
    if status == "ok":
        stage6 = next(r for r in world.trace.records if r["tahap"] == 6)
        assert stage6["detail"]["cek yang lolos"].startswith("pembungkus Markdown dibuang, JSON Schema")


# --- 2-3. setiap istilah baru wajib dipetakan, tanpa pemetaan paksa ----------------------------

def test_payload_mewajibkan_mapping_tiap_istilah(world):
    world.ask(QUESTION)
    payload = world.sent[-1]
    assert payload["unknown_terms"] == ["group by"]
    terms = payload["output_schema"]["properties"]["istilah"]
    assert (terms["minItems"], terms["maxItems"]) == (1, 1) and terms["items"]["properties"]["kata"] == {"enum": ["group by"]}
    assert "istilah" in payload["output_schema"]["required"]
    rules = " ".join(payload["term_rules"])
    assert "WAJIB" in rules and "tidak boleh kosong" in rules and "\"arti\":\"per\"" in rules
    assert "Jangan menebak" in rules and "jangan memaksakan" in rules


def test_skema_payload_sama_dengan_skema_validator(world):
    world.ask(QUESTION)
    payload = world.sent[-1]
    base = spec_validator.load_schema("query_spec.schema.json")
    assert payload["output_schema"] == term_output_schema(base, payload["unknown_terms"])


def test_group_by_dipetakan_ke_per_dengan_pembungkus(world):
    # Dua periode ("bulan lalu vs bulan ini") wajib memakai time_grain, sesuai aturan payload yang sudah ada.
    world.fence, world.extra = True, {"time_grain": "bulan"}
    answer = world.ask(QUESTION)
    assert answer["status"] == "ok" and answer["metrik"] == "outstanding_pinjaman"
    assert answer["istilah"] == [{"kata": "group by", "arti": "per", "status": "kandidat"}]
    assert answer["spec"]["group_by"] == ["cabang"] and answer["banding"]  # bulan lalu vs bulan ini
    stage6 = next(r for r in world.trace.records if r["tahap"] == 6)
    assert "pembungkus Markdown dibuang" in stage6["detail"]["cek yang lolos"]
    assert "allowlist setelah normalisasi" in stage6["detail"]["cek yang lolos"]
    # 6. Disimpan hanya sebagai kandidat; tidak dipakai ulang sebelum disetujui, spec tidak disimpan.
    entry = world.terms()["group by"]
    assert entry["status"] == "kandidat" and world.memory.listing("uji-1")["entri"] == []
    world.ask(QUESTION)
    assert world.sent[-1]["unknown_terms"] == ["group by"]


@pytest.mark.parametrize("extra", [
    {"istilah": []},                                             # seperti balasan gpt-4o-mini yang dilaporkan
    {"istilah": None},
])
def test_istilah_kosong_ditolak_tanpa_mapping_paksa(world, extra):
    world.fence, world.obey, world.extra = True, False, extra
    answer = world.ask(QUESTION)
    assert answer["status"] == "spec_tidak_valid" and "group by tidak dipetakan" in answer["pesan"]
    assert world.terms() == {} and world.memory.listing("uji-1")["entri"] == []


def test_istilah_tanpa_kunci_ditolak(world, monkeypatch):
    world.obey = False
    original = world.llm

    def without_terms(payload, cfg, meta=None):
        reply = json.loads(original(payload, cfg, meta))
        reply.pop("istilah", None)
        return json.dumps(reply)
    world.llm = without_terms
    answer = world.ask(QUESTION)
    assert answer["status"] == "spec_tidak_valid" and "tidak dipetakan" in answer["pesan"] and world.terms() == {}


def test_istilah_tidak_dipahami_minta_klarifikasi(world):
    world.fence, world.mapping = True, {}  # LLM patuh tetapi tidak paham: arti kosong + clarify
    answer = world.ask(QUESTION)
    assert answer["status"] == "klarifikasi_istilah" and "group by" in answer["pesan"] and world.terms() == {}


def test_arti_di_luar_allowed_words_tetap_ditolak_walau_dibungkus(world):
    world.fence, world.obey, world.mapping = True, False, {"group by": ("outstanding", "kata")}
    answer = world.ask(QUESTION)
    assert answer["status"] == "spec_tidak_valid" and "allowed_words" in answer["pesan"] and world.terms() == {}


def test_belum_didukung_tetap_ditolak_sebelum_llm(world):
    answer = world.ask("Sisa pinjaman group by cabang tertinggi bulan ini")
    assert answer["status"] == "ditolak" and "Belum didukung" in answer["pesan"] and not world.sent


# --- 4. istilah_baru.aktif hanya boolean true ---------------------------------------------------

@pytest.mark.parametrize("value, enabled", [
    (True, True), (False, False), ("aktif", False), ("true", False), ("false", False), ("ya", False),
    (1, False), (0, False), (None, False), ([], False)])
def test_flag_hanya_boolean_true(value, enabled):
    policy = lexicon.TermPolicy({"aktif": value, "kosakata_umum": "data/kosakata_umum.txt"})
    assert policy.enabled is enabled
    assert policy.invalid is (not isinstance(value, bool))


def test_flag_tidak_diisi_berarti_mati():
    assert lexicon.TermPolicy({"kosakata_umum": "data/kosakata_umum.txt"}).enabled is False


@pytest.mark.parametrize("value", ["aktif", "true", 1])
def test_flag_teks_tidak_mengirim_istilah_dan_tercatat(world, value):
    world.config["istilah_baru"]["aktif"] = value
    answer = world.ask(QUESTION)
    assert answer["status"] == "ditolak" and "Kata tidak dikenal" in answer["pesan"] and not world.sent
    stage2 = next(r for r in world.trace.records if r["tahap"] == 2)
    assert stage2["detail"]["istilah baru ke LLM"] == "mati (nilai istilah_baru.aktif bukan boolean true)"


@pytest.mark.parametrize("value", ["true", 1, "aktif"])
def test_sinonim_lokal_hanya_boolean_true(world, value):
    world.config["istilah_baru"]["aktif"] = False
    world.config["sinonim_lokal"]["aktif"] = value
    assert Runner(world.config, llm=None)._suggester("manajemen") is None


# --- 5. cadangan LLM mati sementara ------------------------------------------------------------

def test_cadangan_llm_mati_selama_pengujian():
    assert common.load_config()["llm"]["cadangan_detik"] is None
