"""Alur ujung ke ujung, dari pertanyaan sampai tabel hasil (8 tahap)."""
import json
import re
import time
from datetime import date

import chart
import clarify
import derived
from access import Access
from cache import AnswerCache, PatternCache
from common import StageStop, load_config, load_registry, load_yaml, words
from dictionary import BusinessDictionary
from executor import data_range, run_query
import synonym
from lexicon import TermPolicy, apply_lexicon
from llm_adapter import billed, call_llm
from metric_filter import NO_DEFINITION, FilterResult, MetricFilter
from payload import PayloadBuilder
from sanitizer import Sanitized, Sanitizer
from spec_validator import SpecValidator
from sql_compiler import SqlCompiler


CANNOT_ANSWER = "Sistem tidak bisa menjawab saat ini. Coba lagi beberapa saat lagi."
QUERY_RESERVE = 0.5  # detik yang disisakan untuk tahap setelah LLM
STILL_UNSURE = "Sistem tidak bisa menjawab karena pertanyaannya masih ambigu. Tulis ulang dengan lebih jelas."


class Runner:
    def __init__(self, config=None, llm=call_llm, memory=None):
        self.llm = llm  # bisa diganti LLM palsu di tes
        self.config = config or load_config()
        self.memory = memory  # None = tanpa memory (CLI, evaluasi)
        self.registry = load_registry()
        self.access = Access(self.config)
        self.metric_index = {m["id"]: m for m in self.registry["metrik"]}
        allowlist = load_yaml("data/allowlist.yaml")
        # Kamus bisnis lokal (cache + sinkron berkala), bukan baca database tiap pertanyaan.
        self.dictionary = BusinessDictionary.get(self.config)
        values = {d["id"]: [] for d in self.registry["dimensi"]} | self.dictionary.dimension_values()
        today = self.today = date.fromisoformat(str(self.config["tanggal_acuan"]))
        self.sanitizer = Sanitizer(self.registry, allowlist, values, today, self.dictionary.blocked(),
                                   self.config["kamus_bisnis"].get("pola_id"))
        self.filter = MetricFilter(self.registry, allowlist, self.config["filter"]["maks_kandidat"],
                                   self.config["filter"]["rasio_skor"],
                                   self.config["klarifikasi"]["selisih_skor"])
        self.instructions = dict(allowlist.get("instruksi") or {})
        # Kata yang boleh dipakai LLM sebagai arti: kata umum dan instruksi saja, tanpa nilai bisnis dan tanpa
        # istilah metrik. SATU himpunan dipakai payload (allowed_words) dan validator, supaya keduanya sama.
        plain = ((set(words(allowlist["umum"])) | set(self.instructions)) & self.sanitizer.allowed) \
            - self.sanitizer.value_words - set(self.sanitizer.blocked) - self.sanitizer.unsupported
        self.plain_words = frozenset(plain)
        self.payload = PayloadBuilder(self.registry, values, self.config["database"]["path"],
                                      self.dictionary.all_values(), plain, self.instructions)
        self.terms_config = self.config.get("istilah_baru") or {}
        self.mart = (self.config.get("datamart") or {}).get("nama", "")
        self.validator = SpecValidator()
        self.compiler = SqlCompiler(self.registry, self.config["database"]["maks_baris"])
        cache = self.config["cache"]
        self.answers = AnswerCache(cache["jawaban_detik"])
        self.patterns = PatternCache(cache["pola_path"], cache["pola_hari"]) if cache["pola_aktif"] else None

    def run(self, question, trace, group=None, user="lokal", choice=None):
        """Selalu mengembalikan dict {status, pesan, alternatif, ...}, tidak pernah melempar error.

        `choice` = jawaban user atas pertanyaan balik: {"jenis", "pilihan", "label", "sumber", "tunggu_ms"}.
        """
        try:
            answer = self._run(question, trace, group or self.config["grup_user"], user, choice)
        except StageStop as stop:
            trace.skip_rest("alur berhenti di tahap sebelumnya")
            answer = {"status": stop.outcome, "pesan": str(stop), "alternatif": stop.alternatives}
        except Exception as error:
            trace.skip_rest("tahap sebelumnya gagal")
            # Rincian teknis hanya di log, user mendapat pesan umum.
            answer = {"status": "gagal", "pesan": CANNOT_ANSWER, "alternatif": [], "rincian": str(error)}
        ids = {m["nama"]: m["id"] for m in self.registry["metrik"]}
        answer["alternatif_id"] = [ids[name] for name in answer["alternatif"]]
        return answer

    def _run(self, question, trace, group, user, choice):
        start = time.perf_counter()

        def remaining():
            return self.config["batas_total_detik"] - (time.perf_counter() - start)

        with trace.stage(1) as log:
            # Teks yang tampak memuat informasi sensitif tidak dicatat sama sekali, bahkan di log lokal.
            shown = "[tidak dicatat: memuat kata belum dikenal atau kemungkinan informasi sensitif]" \
                if self.sanitizer.looks_sensitive(question) else question
            log.update({"pertanyaan asli": shown, "pengguna": user, "grup user": group,
                        "catatan": "teks asli hanya ada di laptop ini, tidak dikirim ke LLM"})
            self.access.authorize(user, group)  # sebelum cache dan sebelum sanitizer
            log["akses"] = "lolos: pengguna, grup, dan data mart"

        cache_key = (user, group, " ".join(question.lower().split()), choice and choice["pilihan"])
        answer = self.answers.get(cache_key)
        if answer and not self.access.recheck_answer(answer, group, self.metric_index):
            self.answers.drop(cache_key)  # hak akses atau status metrik berubah sejak jawaban disimpan
            answer = None
        if answer:
            trace.skip_before(8, "pertanyaan sama baru saja dijawab, hasil diambil dari cache")
            with trace.stage(8) as log:
                log.update({"sumber": "cache jawaban", "tabel hasil": answer["tabel"]})
            return answer

        clean = Sanitized()
        with trace.stage(2) as log:
            personal = self.memory.terms(user) if self.memory else {}
            # 1a: hanya pemetaan yang sudah disetujui penyetuju (termasuk sinonim metrik).
            lexicon = self.memory.lexicon(user, group, self.mart, self.terms_config.get("kedaluwarsa_hari", 180)) \
                if self.memory else {}
            # Pilihan user atas saran sinonim: hanya berlaku untuk pertanyaan ini, tidak disimpan sebagai pemetaan.
            accepted = self._accepted_hint(question, choice, user, group, personal, lexicon)
            terms = personal | accepted
            policy = TermPolicy(self.terms_config, stale=self.dictionary.stale())
            suggester = self._suggester(group)
            try:
                self.sanitizer.sanitize(question, clean, terms, lexicon, policy, suggester)
            except StageStop as stop:
                # Satu kata asing sudah diputuskan pencari lokal (dengan konteks kalimat); daftar lama tanpa
                # konteks hanya untuk beberapa kata asing sekaligus, atau bila pencari lokal dimatikan.
                if not stop.alternatives and not (suggester and len(clean.rejected) == 1):
                    stop.alternatives = self._hints(clean.rejected, group)
                raise
            finally:
                log.update({"pertanyaan berplaceholder": clean.question,
                            "peta placeholder (lokal, TIDAK dikirim)": dict(clean.placeholders),
                            "typo dikoreksi": clean.corrections, "kata ditolak": clean.rejected,
                            "kamus bisnis": self.dictionary.info()})
                if clean.sensitive:
                    log["informasi sensitif (jenis saja)"] = clean.sensitive
                if clean.lexicon_used:
                    log["istilah dari memory"] = dict(clean.lexicon_used)
                if clean.unresolved:
                    log["istilah baru (lolos bukti positif, dikirim ke LLM)"] = list(clean.unresolved)
                if clean.held:
                    log["istilah ditahan (nilainya tidak dicatat)"] = clean.held
                if clean.suggested:
                    log["calon sinonim (lokal, menunggu pilihan user)"] = dict(clean.suggested)
                if accepted:
                    log["sinonim dipilih user (hanya untuk pertanyaan ini)"] = dict(accepted)
                log["istilah baru ke LLM"] = "aktif" if policy.enabled else \
                    "mati (nilai istilah_baru.aktif bukan boolean true)" if policy.invalid else \
                    "mati (kamus usang)" if policy.stale and self.terms_config.get("aktif") is True else "mati"
                if clean.terms_used:
                    log["istilah pribadi diganti"] = list(clean.terms_used)
        if clean.terms_used and self.memory:
            self.memory.count_terms(user, clean.terms_used)
        if clean.lexicon_used and self.memory:
            self.memory.count_lexicon(clean.lexicon_used, group, self.mart)
        if clean.definition:
            return self._define(clean, trace, group, choice)

        asked_question = clean.question  # sebelum pilihan user diterapkan; kunci untuk mengingat pilihan
        remembered = None
        if self.memory and not choice:
            remembered = self.memory.usual_choice(user, asked_question)
            choice = remembered and remembered | {"sumber": "kebiasaan user"}
        if choice:
            clarify.apply(choice, clean, self.filter, self.today)
            trace.clarification({
                "pilihan user": choice.get("label") or choice["pilihan"], "sumber pilihan": choice["sumber"],
                "waktu tunggu user": f"{choice.get('tunggu_ms', 0) / 1000:.1f} detik, tidak dihitung waktu sistem",
                "pertanyaan setelah dipilih": clean.question})

        found = FilterResult()
        bonus = self.memory.bonus(user) if self.memory else {}
        with trace.stage(3) as log:
            try:
                self.filter.filter(clean.question, group, found, bonus)
            finally:
                log.update({
                    "jumlah metrik": f"{found.total} di kamus -> {found.after_draft} setelah buang draf"
                                     f" -> {found.after_access} sesuai hak grup",
                    "kandidat (skor)": {m["id"]: score for m, score in found.candidates},
                    "metrik penghalang": found.blocked_by,
                    "dimensi yang ikut": ", ".join(d["id"] for d in found.dimensions)})
                if bonus:
                    log["bonus dari memory"] = bonus

        question_back = clarify.detect(clean, found, self.today)
        if question_back and not (choice and question_back.kind == "rentang"):  # rentang boleh dilewati
            return self._ask(question_back, trace, choice, 4)

        pattern_key, tokens, original = None, (0, 0), clean.question
        clean.question = self.filter.canonical(clean.question, found)
        # Pola lama tersimpan sebelum sinonim disamakan, jadi bentuk aslinya juga dicari.
        # Pertanyaan yang masih memuat istilah baru tidak pernah dijawab dari memory spec.
        saved = self.memory and not clean.unresolved and (self.memory.find(user, clean.question, group)
                                                          or self.memory.find(user, original, group))
        if saved:
            raw, source = saved
            trace.skip_before(6, f"sumber: {source}, LLM tidak dipanggil")
        else:
            with trace.stage(4) as log:
                payload_json = self.payload.build(clean, found)
                if clean.question != original:
                    log["pertanyaan setelah sinonim disamakan"] = clean.question
                log.update({"JSON persis yang dikirim": payload_json, "ukuran": f"{len(payload_json)} karakter",
                            "cek kebocoran": "DIBLOKIR"})
                self.payload.check(payload_json, clean.placeholders)
                log["cek kebocoran"] = "lolos: tanpa rumus, nama tabel/kolom, dan nilai asli"

            with trace.stage(5) as log:
                pattern_key = self.patterns and self.patterns.key(payload_json, self.config["llm"])
                raw = self.patterns and self.patterns.get(pattern_key)
                source = "cache pola" if raw else "LLM"
                if raw:
                    log.update({"sumber": "cache pola pertanyaan, LLM tidak dipanggil", "balasan mentah": raw})
                else:
                    raw = self.llm(payload_json, self.config["llm"] | {"sisa_detik": remaining() - QUERY_RESERVE,
                                                                       "susulan": trace.late_call}, log)
                    tokens = billed(log)
                    log["rumus biaya"] = self._cost_formula(*tokens)

        checks, mapped = [], {}
        sent_terms = list(clean.unresolved) if source != "memory personal" and source != "memory global" else []
        with trace.stage(6) as log:
            try:
                terms = {"sent": sent_terms, "sanitizer": self.sanitizer, "instructions": self.instructions,
                         "allowed": self.plain_words} if sent_terms else None
                spec = self.validator.validate(raw, found, clean.placeholders, checks, terms)
                mapped = spec.pop("istilah", None) or {}
                if mapped:
                    log["pemetaan istilah (lolos validasi)"] = {k: {"arti": a, "jenis": j} for k, (a, j) in mapped.items()}
                    found = self._normalize(clean, mapped, found, group, bonus, spec, checks)
                    log["pertanyaan setelah normalisasi"] = clean.question
                log["query spec"] = spec
            finally:
                log["cek yang lolos"] = ", ".join(checks)
        if self.patterns and source == "LLM":
            self.patterns.put(pattern_key, raw)  # hanya balasan yang lolos validasi
        if spec["status"] == "clarify":
            return self._ask(clarify.from_llm(spec["clarify"], found, clean.placeholders), trace, choice, 7)

        metric = self.compiler.metrics[spec["metric"]]
        database = self.config["database"]
        with trace.stage(7) as log:
            note = self._check_period(metric, clean.placeholders)
            sql, params = self.compiler.compile(spec, clean.placeholders)
            log.update({"SQL dari template": sql, "parameter terikat (lokal)": params})

        with trace.stage(8) as log:
            query_start = time.perf_counter()
            columns, rows, truncated = run_query(database["path"], sql, params,
                                                 min(database["timeout_detik"], max(remaining(), 0.1)),
                                                 database["maks_baris"])
            query_ms = (time.perf_counter() - query_start) * 1000
            value = columns.index("nilai")
            if all(row[value] is None for row in rows):
                raise StageStop("Tidak ada data untuk pertanyaan ini.", "tidak_ada_data")
            columns[value] = f"nilai ({metric['satuan']})"
            table = {"kolom": columns, "baris": rows}
            if truncated:
                note = f"{note} Hanya {database['maks_baris']} baris pertama yang ditampilkan.".strip()
            log.update({"tabel hasil": table, "jumlah baris": len(rows), "catatan": note,
                        "waktu query": f"{query_ms:.1f} ms",
                        "total waktu": f"{(time.perf_counter() - start) * 1000:.0f} ms",
                        "perkiraan biaya": self._cost(*tokens)})

        additive = metric.get("bisa_dijumlah", False)
        periods = [p for name, p in clean.placeholders.items() if name.startswith("periode_")]
        last_day = min(str(self.today), data_range(database["path"], metric["tabel_fakta"])[1])
        compared = derived.compare(table, spec, periods, additive, truncated, last_day)
        graph = chart.choose(table, spec["time_grain"], truncated, additive, clean.chart, bool(compared))
        trace.chart({"tipe": graph["tipe"] or "tabel saja", "aturan": graph["aturan"],
                     "pilihan tipe": ", ".join(graph["pilihan"]) or "-", "jumlah titik": graph["titik"],
                     "Top N": graph.get("top_n", "tidak dipakai")})
        note = " ".join([note, *graph["catatan"]]).strip()

        # Istilah yang belum dikonfirmasi penyetuju: query berhasil BUKAN bukti interpretasinya benar.
        lexicon_status = self.memory.statuses(clean.lexicon_used, user, group, self.mart) \
            if self.memory and clean.lexicon_used else {}
        unconfirmed = bool(mapped) or "kandidat" in lexicon_status.values()
        if self.memory and mapped:
            for term, (meaning, kind) in mapped.items():
                # Arti dari LLM hanya kata umum (allowed_words), jadi lingkupnya selalu umum.
                self.memory.add_candidate(term, meaning, kind, "umum", user, group, self.mart, self.dictionary.version)
        if self.memory and not unconfirmed:
            origin = "llm_ok" if not choice else \
                "alternatif_diklik" if choice["sumber"] == "alternatif_diklik" else "klarifikasi"
            self.memory.save(user, clean.question, spec, origin)
            if origin == "klarifikasi" and not remembered:
                self.memory.remember_choice(user, asked_question, choice["jenis"], choice["pilihan"],
                                            choice.get("label", ""))

        position = columns.index("posisi_tanggal") if "posisi_tanggal" in columns else None
        dates = [] if position is None else sorted({row[position] for row in rows if row[position]})
        answer = {"status": "ok", "pesan": self._title(metric, clean.placeholders, dates), "alternatif": [],
                  "metrik": metric["id"], "versi_metrik": metric["versi"], "periode": self._periods(clean.placeholders),
                  "posisi_data": [clarify.show_date(d) for d in dates], "sumber": source,
                  "definisi": metric["cara_hitung"] if metric.get("tampilkan_definisi") else "",
                  "kebiasaan": remembered["label"] if remembered else "",
                  # Dipakai tombol "jawaban salah" untuk menghapus pola yang keliru.
                  "kunci": {"memory": clean.question, "memory_lama": original, "pilihan": asked_question, "pola": pattern_key},
                  "catatan": note, "spec": spec, "tabel": table, "grafik": graph,
                  "banding": compared, "total": derived.total(table, spec["time_grain"], additive, truncated),
                  "koreksi": clean.corrections,
                  "istilah": [{"kata": k, "arti": a, "status": "kandidat"} for k, (a, _) in mapped.items()]
                  + [{"kata": k, "arti": a, "status": lexicon_status.get(k, "terkonfirmasi")}
                     for k, a in clean.lexicon_used.items()],
                  "nilai": [row[value] for row in rows]}
        answer["kunci"]["istilah"] = [*mapped, *clean.lexicon_used]
        if accepted:  # tombol "jawaban salah" menghapus klik ini dari bukti calon sinonim
            answer["kunci"]["sinonim"] = [[word, choice["pilihan"]] for word in accepted]
            chosen = self.filter.metric(choice["pilihan"])["nama"]
            answer["sinonim_dipilih"] = [{"kata": word, "metrik": chosen} for word in accepted]
        self.answers.put(cache_key, answer)
        return answer

    def _normalize(self, clean, mapped, found, group, bonus, spec, checks):
        """Terapkan pemetaan LLM, lalu ulangi allowlist, filter metrik, dan validasi spec dengan hasilnya."""
        question, _ = apply_lexicon(clean.question, {k: a for k, (a, _) in mapped.items()})
        tokens = re.findall(r"[a-z]+|\d+", re.sub(r"\{[a-z]+_\d+\}", " ", question))
        if any(t not in self.sanitizer.allowed for t in tokens):
            raise StageStop("Balasan AI ditolak: pertanyaan setelah normalisasi masih memuat kata di luar "
                            "allowlist. Coba tulis ulang pertanyaannya.", "spec_tidak_valid")
        checks.append("allowlist setelah normalisasi")
        clean.question = question
        again = FilterResult()
        self.filter.filter(question, group, again, bonus)  # hak akses dan status metrik diperiksa ulang
        self.validator.validate(json.dumps(spec), again, clean.placeholders)
        checks.append("filter dan validasi ulang setelah normalisasi")
        return again

    def _hints(self, rejected, group):
        """Saran metrik untuk kata yang belum resmi. Hanya bila SEMUA kata yang ditolak ada di daftar calon."""
        hints = self.sanitizer.hints
        if not rejected or any(word not in hints for word in rejected):
            return []
        ids = dict.fromkeys(key for word in rejected for key in hints[word])
        metrics = [self.filter.metric(key) for key in ids]
        return [m["nama"] for m in metrics if m["status"] == "tervalidasi" and group in m["grup_akses"]][:3]

    def _suggester(self, group):
        """Pencari calon sinonim lokal (1b + 1c) untuk sanitizer, atau None bila dimatikan di config."""
        settings = self.config.get("sinonim_lokal") or {}
        if settings.get("aktif", True) is not True:  # hanya boolean true yang mengaktifkan
            return None
        limit = settings.get("maks_saran", 3)

        def find(text, word):
            if not synonym.eligible(word, self.sanitizer):
                return []
            return synonym.suggest(text, word, self.filter, group, self.sanitizer.hints, limit)
        return find

    def _accepted_hint(self, question, choice, user, group, personal, lexicon):
        """Kata belum resmi yang baru saja dikonfirmasi user lewat tombol saran -> istilah resmi metriknya.

        Pilihan diperiksa ulang di server: metriknya harus ada di saran untuk kalimat ini (dihitung ulang
        dengan aturan yang sama) dan dalam hak grup. Hasilnya hanya berlaku untuk pertanyaan ini; kliknya
        dicatat sebagai bukti untuk penyetuju, bukan sebagai pemetaan yang berlaku.
        """
        if not choice or choice["sumber"] != "alternatif_diklik" or choice["jenis"] != "metrik":
            return {}
        if choice["pilihan"] not in {m["id"] for m in self.filter.visible(group)}:
            return {}
        scratch = Sanitized()
        try:
            self.sanitizer.sanitize(question, scratch, personal, lexicon, None, self._suggester(group))
        except StageStop:
            pass
        accepted = [w for w, ids in scratch.suggested.items() if choice["pilihan"] in ids]
        if not accepted:  # beberapa kata asing sekaligus: hanya lewat daftar calon_sinonim
            accepted = [w for w in words(question) if choice["pilihan"] in self.sanitizer.hints.get(w, [])]
        accepted = [w for w in dict.fromkeys(accepted) if synonym.eligible(w, self.sanitizer)]
        if self.memory:
            for word in accepted:
                self.memory.count_synonym(user, word, choice["pilihan"])
        return {word: self.filter.metric(choice["pilihan"])["sinonim"][0].lower() for word in accepted}

    def _define(self, clean, trace, group, choice):
        """Jawab arti istilah dari kamus, tanpa LLM dan tanpa query."""
        with trace.stage(3) as log:
            item, nearest = self.filter.define(clean.definition, group)
            if choice and choice["jenis"] == "metrik":
                item = self.filter.metric(choice["pilihan"])
            log.update({"istilah yang ditanyakan": clean.definition, "ditemukan di kamus": item["id"] if item else "-"})
            if item is None:
                raise StageStop(NO_DEFINITION, "belum_ada_definisi", [m["nama"] for m in nearest])
            if item.get("status") == "draf":
                raise StageStop(f"Belum ada definisi final untuk {item['nama']}.", "belum_ada_definisi")
        trace.skip_rest("dijawab dari kamus, tanpa LLM dan tanpa query")
        return {"status": "definisi", "pesan": f"{item['nama']}: {item['deskripsi']}.", "alternatif": [],
                "metrik": item["id"] if "rumus" in item else None, "sumber": "kamus lokal",
                "koreksi": clean.corrections}

    def _ask(self, ask, trace, choice, next_stage):
        """Kembalikan pertanyaan balik. Hanya satu putaran: bila masih ragu setelah memilih, berhenti."""
        if choice:
            names = [label for _, label in ask.options] if ask.kind == "metrik" else []
            trace.skip_rest("masih ambigu setelah satu kali konfirmasi")
            return {"status": "tidak_bisa_menjawab", "pesan": STILL_UNSURE, "alternatif": names}
        trace.clarification({"pemicu": ask.trigger, "pilihan yang ditawarkan": [label for _, label in ask.options]})
        trace.skip_before(next_stage, "menunggu pilihan user")
        trace.skip_rest("menunggu pilihan user")
        return {"status": "klarifikasi", "pesan": clarify.TEXT[ask.kind], "alternatif": [],
                "klarifikasi": ask.public()}

    def _check_period(self, metric, placeholders):
        """Tanpa cek ini, COUNT untuk tahun yang tidak punya data akan tampil sebagai 0."""
        first, last = data_range(self.config["database"]["path"], metric["tabel_fakta"])
        periods = [p for name, p in placeholders.items() if name.startswith("periode_")]
        available = f"Data tersedia {first} s/d {last}."
        if any(p["akhir"] < first or p["awal"] > last for p in periods):
            raise StageStop(f"Tidak ada data untuk periode yang diminta. {available}", "tidak_ada_data")
        # Awal data wajar sedikit setelah awal periode, jadi yang dicatat hanya akhir periode.
        return f"Periode belum lengkap. {available}" if any(p["akhir"] > last for p in periods) else ""

    def _periods(self, placeholders):
        return [f"{clarify.show_date(p['awal'])} - {clarify.show_date(p['akhir'])}"
                for name, p in placeholders.items() if name.startswith("periode_")]

    def _title(self, metric, placeholders, dates):
        """Keterangan tetap dari kamus dan filter, bukan kalimat buatan AI."""
        parts = [metric["nama"]]
        parts += [f"{name.rsplit('_', 1)[0]}: {value}" for name, value in placeholders.items()
                  if not name.startswith("periode_")]
        parts.append("periode: " + (", ".join(self._periods(placeholders)) or "tidak disebut"))
        if dates:
            parts.append("posisi data: " + (clarify.show_date(dates[0]) if len(dates) == 1 else
                                            f"{len(dates)} tanggal, lihat tabel"))
        return " | ".join(parts)

    def _cost_formula(self, tokens_in, tokens_out):
        price = self.config["biaya"]
        return (f"({tokens_in} masuk x {price['pengali_masuk']} + {tokens_out} keluar x {price['pengali_keluar']})"
                f" x Rp{price['rupiah_per_juta_unit'] or 0} / 1.000.000 = {self._cost(tokens_in, tokens_out)}")

    def _cost(self, tokens_in, tokens_out):
        price = self.config["biaya"]
        units = tokens_in * price["pengali_masuk"] + tokens_out * price["pengali_keluar"]
        if not price["rupiah_per_juta_unit"]:
            return f"{units} unit token (harga rupiah belum diisi di config.yaml)"
        return f"Rp{units * price['rupiah_per_juta_unit'] / 1e6:.2f} ({units} unit token)"
