"""Memilih metrik kandidat dari kamus secara lokal, tanpa AI.

Skor = 10 x jumlah kata pada frasa nama/sinonim yang cocok utuh
       + bobot kelangkaan tiap kata yang cocok (kata yang dipakai banyak metrik bernilai kecil).
"""
import re
from collections import Counter
from dataclasses import dataclass, field

from common import StageStop, words

NO_DEFINITION = "Belum ada definisi untuk pertanyaan ini."
AMBIGUOUS = "pertanyaan bisa berarti beberapa metrik"
MULTIPLE = "pertanyaan menyebut lebih dari satu metrik"
CLOSE = "dua metrik sama kuat"
MIN_SCORE = 0.5  # di bawah ini hanya kata umum yang cocok, misalnya "pinjaman" saja


@dataclass
class FilterResult:
    total: int = 0
    after_draft: int = 0
    after_access: int = 0
    candidates: list = field(default_factory=list)   # [(metrik, skor)]
    dimensions: list = field(default_factory=list)
    unsure: list = field(default_factory=list)        # metrik yang harus dipilih user
    unsure_reason: str = ""
    blocked_by: str = ""                              # hanya untuk log lokal


def _contains(tokens, phrase):
    size = len(phrase)
    return any(tokens[i:i + size] == phrase for i in range(len(tokens) - size + 1))


class MetricFilter:
    def __init__(self, registry, allowlist, max_candidates=30, score_ratio=0.0, close_gap=0.0):
        self.metrics = registry["metrik"]
        self.dimensions = registry["dimensi"]
        self.max_candidates = max_candidates
        self.score_ratio = score_ratio
        self.close_gap = close_gap
        common = set(words(allowlist["umum"]))
        self.phrases = {m["id"]: [words(p) for p in (m["nama"], *m["sinonim"])] for m in self.metrics}
        self.name_words = {key: {w for phrase in phrases for w in phrase} - common
                           for key, phrases in self.phrases.items()}
        self.desc_words = {m["id"]: set(words(m["deskripsi"])) - common - self.name_words[m["id"]]
                           for m in self.metrics}
        self.name_frequency = Counter(w for s in self.name_words.values() for w in s)
        self.desc_frequency = Counter(w for s in self.desc_words.values() for w in s)
        self.undefined_terms = set(words(allowlist["istilah_bisnis"])) - set().union(*self.name_words.values())

    def _matched_phrase(self, metric, tokens):
        """Frasa nama/sinonim terpanjang yang muncul utuh di pertanyaan."""
        return max((p for p in self.phrases[metric["id"]] if _contains(tokens, p)), key=len, default=[])

    def _score(self, metric, tokens):
        present, key = set(tokens), metric["id"]
        return round(10 * len(self._matched_phrase(metric, tokens))
                     + sum(1 / self.name_frequency[w] for w in self.name_words[key] & present)
                     + sum(0.2 / self.desc_frequency[w] for w in self.desc_words[key] & present), 2)

    def rewrite(self, question, metric_id):
        """Ganti kata-kata metrik di pertanyaan dengan istilah resmi metrik pilihan user."""
        drop = set().union(*self.name_words.values()) | self.undefined_terms
        keep = {p for d in self.dimensions for p in d["sinonim"] if " " in p}  # mis. "jenis pinjaman"
        chosen = next(m for m in self.metrics if m["id"] == metric_id)["sinonim"][0].lower()
        mark = "\0"
        pattern = "|".join([*map(re.escape, keep), r"\{\w+\}", r"[a-z]+(?:-[a-z]+)*"])
        text = re.sub(pattern, lambda m: mark if m[0] not in keep and m[0][0] != "{" and set(words(m[0])) & drop
                      else m[0], question)
        if mark not in text:
            return f"{chosen} {text}"
        # Deretan kata yang dibuang beserta kata sambung di antaranya menjadi satu istilah.
        text = re.sub(rf"{mark}(?:(?: (?:dan|atau|serta|dengan|per|jumlah|nilai|total))* {mark})*", mark, text)
        text = text.replace(mark, chosen, 1).replace(mark, "")
        return " ".join(text.split())

    def metric(self, metric_id):
        return next(m for m in self.metrics if m["id"] == metric_id)

    def foreign(self, metric, tokens):
        """Kata nama metrik LAIN di token yang bukan milik metrik ini (mis. 'aktif' untuk outstanding)."""
        return (set(tokens) & set().union(*self.name_words.values())) - self.name_words[metric["id"]]

    def named(self, metric, tokens):
        """True bila salah satu nama/sinonim metrik ini muncul utuh di token."""
        return bool(self._matched_phrase(metric, tokens))

    def visible(self, group):
        """Metrik yang boleh dipakai grup ini: tervalidasi dan dalam hak akses."""
        return [m for m in self.metrics if m["status"] == "tervalidasi" and group in m["grup_akses"]]

    def context_weight(self, context):
        """Seberapa khas kata-kata ini untuk nama metrik: kata yang dipakai satu metrik bernilai 1,
        dipakai dua metrik 0,5, dst. Kata umum (mis. 'pinjaman' di banyak metrik) bernilai kecil."""
        return sum(1 / self.name_frequency[w] for w in set(context) if self.name_frequency.get(w))

    def canonical(self, question, found):
        """Samakan sinonim: "sisa pinjaman per cabang" -> "outstanding per cabang", supaya memory dan cache sama.

        Hanya bila tepat satu metrik disebut utuh dan tidak ada kata milik metrik lain.
        """
        tokens = words(question)
        named = [m for m, _ in found.candidates if self._matched_phrase(m, tokens)]
        if found.unsure or len(named) != 1:
            return question
        mine = self.name_words[named[0]["id"]]
        foreign = (set(tokens) & set().union(*self.name_words.values())) - mine
        return question if foreign else self.rewrite(question, named[0]["id"])

    def define(self, term, group):
        """(metrik atau dimensi, saran). Metrik di luar hak grup dianggap tidak ada."""
        tokens = words(term)
        visible = [m for m in self.metrics if group in m["grup_akses"]]
        best = max(visible, key=lambda m: len(self._matched_phrase(m, tokens)), default=None)
        if best and self._matched_phrase(best, tokens):
            return best, []
        for dimension in self.dimensions:
            if any(_contains(tokens, words(p)) for p in (dimension["nama"], *dimension["sinonim"])):
                return dimension, []
        ready = [m for m in visible if m["status"] == "tervalidasi"]
        return None, [m for m, _ in self._rank(ready, tokens)[:3]]

    def _rank(self, metrics, tokens, bonus=None):
        scored = ((m, self._score(m, tokens)) for m in metrics)
        if bonus:
            scored = ((m, round(score + bonus.get(m["id"], 0), 2) if score else 0) for m, score in scored)
        return sorted((x for x in scored if x[1] > 0), key=lambda x: (-x[1], x[0]["id"]))

    def filter(self, question, group, result=None, bonus=None):
        result = result if result is not None else FilterResult()
        tokens = words(question)
        valid = [m for m in self.metrics if m["status"] == "tervalidasi"]
        allowed = [m for m in valid if group in m["grup_akses"]]
        result.total, result.after_draft, result.after_access = len(self.metrics), len(valid), len(allowed)

        undefined = [t for t in tokens if t in self.undefined_terms]
        if undefined:
            raise StageStop(f"{NO_DEFINITION} Istilah di luar kamus: {', '.join(undefined)}.",
                            "belum_ada_definisi")

        # Bila user menyebut metrik draf atau di luar haknya, berhenti di sini. Jangan dijawab
        # dengan metrik lain yang hanya mirip (contoh: "outstanding pinjaman menunggak").
        allowed_phrases = [set(self._matched_phrase(m, tokens)) for m in allowed]
        for metric in self.metrics:
            phrase = set(self._matched_phrase(metric, tokens))
            if metric in allowed or not phrase or any(phrase <= other for other in allowed_phrases):
                continue
            why = "masih draf" if metric["status"] == "draf" else f"di luar hak grup {group}"
            result.blocked_by = f"{metric['id']} ({why})"
            nearest = []
            if metric["status"] == "draf":
                context = tokens + words(" ".join([metric["nama"], *metric["sinonim"], metric["deskripsi"]]))
                nearest = [m["nama"] for m, _ in self._rank(allowed, context)[:3]]
            raise StageStop(NO_DEFINITION, "belum_ada_definisi", nearest)

        ranked = self._rank(allowed, tokens, bonus)
        if not ranked:
            raise StageStop(NO_DEFINITION, "belum_ada_definisi")
        if ranked[0][1] < MIN_SCORE:  # jangan serahkan tebakan ke LLM, jawabannya tidak konsisten
            result.unsure, result.unsure_reason = [m for m, _ in ranked[:3]], AMBIGUOUS
        named = [(m, set(self._matched_phrase(m, tokens))) for m, _ in ranked]
        separate = [m for m, phrase in named if phrase and not any(phrase < other for _, other in named)]
        if len(separate) > 1:  # satu query spec = satu metrik; jangan dijawab separuh
            result.unsure, result.unsure_reason = separate[:4], MULTIPLE
        close = len(ranked) > 1 and ranked[0][1] - ranked[1][1] < self.close_gap * ranked[0][1]
        if close and not result.unsure and not separate:
            result.unsure, result.unsure_reason = [m for m, _ in ranked[:2]], CLOSE
        if len(result.unsure) == 1:  # satu pilihan bukan pertanyaan
            raise StageStop(NO_DEFINITION, "belum_ada_definisi", [result.unsure[0]["nama"]])
        minimum = ranked[0][1] * self.score_ratio
        result.candidates = [x for x in ranked if x[1] >= minimum][:self.max_candidates]
        used = {d for m, _ in result.candidates for d in m["dimensi_berlaku"]}
        result.dimensions = [d for d in self.dimensions if d["id"] in used]
        return result
