"""Menjalankan soal uji dengan LLM asli, tanpa cache, lalu mengukur hasilnya.

Contoh: python eval/run_eval.py --ulang 3
Soal yang sampai ke LLM diulang supaya kestabilan terlihat. Gangguan teknis penyedia
(timeout, koneksi) dihitung terpisah dari jawaban yang salah.
"""
import argparse
import json
import math
import statistics
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from common import connect_readonly, load_config, load_registry, load_yaml  # noqa: E402
from memory import Memory  # noqa: E402
from runner import Runner  # noqa: E402
from trace import Trace  # noqa: E402


def normalize(rows):
    """Bandingkan isi, bukan urutan baris atau urutan kolom rincian."""
    return sorted((sorted(map(str, row[:-1])), round(row[-1], 4)) for row in rows)


def answer_key(db_path, sql):
    con = connect_readonly(db_path)
    try:
        return normalize([list(r) for r in con.execute(sql)])
    finally:
        con.close()


def actual_rows(table):
    columns = table["kolom"]
    value = next(i for i, c in enumerate(columns) if c.startswith("nilai"))
    keys = [i for i, c in enumerate(columns) if i != value and c != "posisi_tanggal"]
    return normalize([[row[i] for i in keys] + [row[value]] for row in table["baris"]])


def percentile(values, share):
    return sorted(values)[math.ceil(share * len(values)) - 1] if values else None


METRICS = {m["id"] for m in load_registry()["metrik"]}


def expand(questions):
    """Soal klarifikasi menjadi satu baris per pilihan, masing-masing dengan kunci sendiri."""
    for question in questions:
        for option, sql in question.get("pilih", {None: question.get("sql")}).items():
            metric = option if question.get("metrik") and option in METRICS else question.get("metrik")
            yield question | {"opsi": option, "sql": sql, "metrik": metric}


def prepare(runner, question):
    """Langkah pertama soal dua langkah. Kembalikan (pilihan user, alasan salah)."""
    trace = Trace("silent", audit_path="eval/audit_eval.db")
    answer = runner.run(question["tanya"], trace, question.get("grup"), "uji")
    if question.get("ulang_memory"):
        return None, None if answer["status"] == "ok" else f"percobaan pertama: {answer['status']}"
    if answer["status"] != "klarifikasi":
        return None, f"tidak bertanya balik: {answer['status']}"
    if question["opsi"] not in [o["id"] for o in answer["klarifikasi"]["opsi"]]:
        return None, "pilihan yang diharapkan tidak ditawarkan"
    return {"jenis": answer["klarifikasi"]["jenis"], "pilihan": question["opsi"], "sumber": "klarifikasi"}, None


def run_once(runner, question, db_path):
    choice = problem = None
    if question["opsi"] or question.get("ulang_memory"):
        choice, problem = prepare(runner, question)
    trace = Trace("silent", audit_path="eval/audit_eval.db")  # riwayat user tidak tercampur
    answer = runner.run(question["tanya"], trace, question.get("grup"), "uji", choice)
    stages = {r["tahap"]: r for r in trace.records}
    expected = question["harapan"]
    if answer["status"] == "gagal":
        verdict = "gangguan"
    elif problem or (question.get("ulang_memory") and answer.get("sumber") != "memory personal"):
        verdict = "salah"
        answer = answer | {"pesan": problem or "jawaban kedua bukan dari memory"}
    elif expected not in ("ok", "klarifikasi"):
        verdict = "benar" if answer["status"] == expected else "salah"
    else:
        same = answer["status"] == "ok" and actual_rows(answer["tabel"]) == answer_key(db_path, question["sql"])
        graph = answer.get("grafik", {}).get("tipe")
        if same and question.get("grafik") not in (None, graph):
            same, answer = False, answer | {"pesan": f"grafik {graph}, seharusnya {question['grafik']}"}
        verdict = "benar" if same else "salah"
    llm = stages[5]["detail"]
    ranked = list(stages[3]["detail"].get("kandidat (skor)", {}))
    return {
        "nomor": question["nomor"], "jenis": question["jenis"], "tanya": question["tanya"], "opsi": question["opsi"], "harapan": expected,
        "status": answer["status"], "pesan": answer.get("rincian", answer["pesan"]), "verdict": verdict,
        "peringkat_metrik": ranked.index(question["metrik"]) + 1 if question.get("metrik") in ranked else None,
        "llm_dipanggil": stages[5]["status"] in ("OK", "GAGAL"), "spec_sah": stages[6]["status"] == "OK",
        "spec": answer.get("spec"), "balasan": llm.get("balasan mentah"),
        "ms_llm": stages[5]["ms"], "ms_query": stages[8]["ms"], "ms_lokal": round(sum(r["ms"] for r in trace.records) - stages[5]["ms"], 1),
        "panggilan": llm.get("jumlah panggilan", 1), "token_masuk": llm.get("token masuk"), "token_keluar": llm.get("token keluar"),
    }


def summarize(runs, price):
    def share(part, whole):
        return round(100 * part / whole, 1) if whole else None

    answerable = [r for r in runs if r["harapan"] in ("ok", "klarifikasi")]
    replied = [r for r in answerable if r["verdict"] != "gangguan"]
    refusals = [r for r in runs if r["harapan"] not in ("ok", "klarifikasi")]
    called = [r for r in runs if r["llm_dipanggil"]]
    answered = [r for r in called if r["status"] != "gagal"]
    first = list({(r["nomor"], r["opsi"]): r for r in answerable}.values())
    billed = [r for r in called if r["token_masuk"]]
    # Panggilan cadangan ikut ditagih walau jawabannya tidak terpakai.
    units = [r["panggilan"] * (r["token_masuk"] * price["pengali_masuk"] + r["token_keluar"] * price["pengali_keluar"])
             for r in billed]
    by_question = {}
    for r in answered:
        by_question.setdefault((r["nomor"], r["opsi"]), []).append(json.dumps(r["spec"], sort_keys=True))
    repeated = [v for v in by_question.values() if len(v) > 1]
    llm_ms = [r["ms_llm"] for r in called]
    return {
        "akurasi_persen": share(sum(r["verdict"] == "benar" for r in replied), len(replied)),
        "akurasi_termasuk_gangguan_persen": share(sum(r["verdict"] == "benar" for r in answerable), len(answerable)),
        "penolakan_benar_persen": share(sum(r["verdict"] == "benar" for r in refusals), len(refusals)),
        "spec_sah_persen": share(sum(r["spec_sah"] for r in answered), len(answered)),
        "soal_dengan_spec_konsisten": f"{sum(len(set(v)) == 1 for v in repeated)}/{len(repeated)}",
        "recall_30_persen": share(sum(bool(r["peringkat_metrik"]) for r in first), len(first)),
        "recall_1_persen": share(sum(r["peringkat_metrik"] == 1 for r in first), len(first)),
        "pertanyaan_lewat_llm": len(called), "pakai_panggilan_cadangan": sum(r["panggilan"] > 1 for r in called),
        "gangguan_teknis": sum(r["verdict"] == "gangguan" for r in runs),
        "llm_p50_ms": round(statistics.median(llm_ms)) if llm_ms else None,
        "llm_p95_ms": percentile(llm_ms, 0.95), "llm_maks_ms": max(llm_ms, default=None),
        "lokal_p50_ms": round(statistics.median(r["ms_lokal"] for r in runs), 1),
        "lokal_p95_ms": percentile([r["ms_lokal"] for r in runs], 0.95),
        "query_p95_ms": percentile([r["ms_query"] for r in runs if r["status"] == "ok"], 0.95),
        "query_maks_ms": max((r["ms_query"] for r in runs if r["status"] == "ok"), default=None),
        "token_masuk_rata": round(statistics.mean(r["token_masuk"] for r in billed)) if billed else None,
        "token_keluar_rata": round(statistics.mean(r["token_keluar"] for r in billed)) if billed else None,
        "unit_token_per_pertanyaan": round(statistics.mean(units)) if units else None,
        "rupiah_per_pertanyaan": round(statistics.mean(units) * price["rupiah_per_juta_unit"] / 1e6, 2)
        if units and price["rupiah_per_juta_unit"] else None,
        "per_jenis": {kind: dict(Counter(r["verdict"] for r in runs if r["jenis"] == kind))
                      for kind in dict.fromkeys(r["jenis"] for r in runs)},
    }


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Evaluasi soal uji")
    parser.add_argument("--ulang", type=int, default=3, help="berapa kali soal yang butuh LLM dijalankan")
    parser.add_argument("--data", choices=["mini", "kecil", "besar"], default="kecil", help="set data yang dipakai")
    parser.add_argument("--balasan", help="pakai balasan LLM dari berkas hasil_*.json, tanpa memanggil LLM")
    args = parser.parse_args()

    config = load_config()
    if args.data != "mini":
        config["database"]["path"] = config["data_uji"]["set"][args.data]["path"]
    replies = {}
    if args.balasan:
        saved = json.loads(Path(args.balasan).read_text(encoding="utf-8"))["rincian"]
        replies = {(r["nomor"], r["opsi"]): r["balasan"] for r in saved if r["balasan"]}
    config["cache"]["pola_aktif"] = False   # kecepatan yang diukur harus kecepatan LLM sebenarnya
    config["cache"]["jawaban_detik"] = 0
    runner, db_path = Runner(config), config["database"]["path"]
    folder = tempfile.mkdtemp()
    questions = list(expand(load_yaml("tests/questions_30.yaml") + load_yaml("tests/questions_v2.yaml")))
    runs, start = [], time.time()
    for number in range(1, args.ulang + 1):
        print(f"\n== Putaran {number}/{args.ulang} ==", flush=True)
        for question in questions:
            if number > 1 and question["harapan"] not in ("ok", "klarifikasi"):
                continue  # ditolak secara lokal, hasilnya pasti sama
            if args.balasan and question.get("ulang_memory"):
                continue  # butuh LLM di percobaan pertama
            # Memory baru tiap soal, supaya hanya soal memory yang memakainya.
            path = f"{folder}/{question['nomor']}_{number}.db"
            runner.memory = Memory(config["memory"] | {"path": path}, load_registry()) \
                if question.get("ulang_memory") else None
            if args.balasan:
                # Payload tidak memuat data, jadi balasan yang sama sah untuk set data mana pun.
                runner.llm = lambda payload, cfg, meta=None, q=question: replies[q["nomor"], q["opsi"]]
            result = run_once(runner, question, db_path) | {"putaran": number}
            runs.append(result)
            note = "" if result["verdict"] == "benar" else f"  -> {result['status']}: {result['pesan'][:110]}"
            print(f"[{question['nomor']:>2}/{questions[-1]['nomor']}] {result['verdict']:<8} {result['ms_llm'] + result['ms_lokal']:>7.0f} ms"
                  f"  {question['tanya']}{' -> ' + question['opsi'] if question['opsi'] else ''}{note}", flush=True)

    summary = summarize(runs, config["biaya"])
    model = config["llm"]["model"]
    path = ROOT / "eval" / f"hasil_{datetime.now():%Y-%m-%d_%H%M}_{args.data}_{'balasan-tersimpan' if args.balasan else model}.json"
    path.write_text(json.dumps({
        "waktu": datetime.now().isoformat(timespec="seconds"), "penyedia": config["llm"]["penyedia"],
        "model": model, "data": args.data, "balasan_dari": args.balasan, "pengaturan": {k: config["llm"][k] for k in ("reasoning_effort", "temperature",
                                                                     "cadangan_detik", "timeout_detik")},
        "ulang": args.ulang, "ringkasan": summary, "rincian": runs}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n== Ringkasan ({time.time() - start:.0f} detik) ==")
    for key, value in summary.items():
        print(f"  {key:<34} {value}")
    print(f"Disimpan: {path}")


if __name__ == "__main__":
    main()
