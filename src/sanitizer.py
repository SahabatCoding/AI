"""Mengganti nilai asli dengan placeholder dan menolak kata di luar allowlist.

Urutan: panjang & karakter -> NIK/nama orang -> singkatan & typo -> periode
        -> nilai dimensi -> cek allowlist.
"""
import re
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta
from difflib import SequenceMatcher

from common import StageStop, words
from lexicon import HELD_STOP, apply_lexicon, unknown_phrases, usable_entries

SUGGEST_STOP = ("Kata '{word}' belum dikenal. Apakah maksudmu salah satu metrik di bawah? "
                "Pilihanmu hanya berlaku untuk pertanyaan ini.")

MAX_LENGTH = 300
TYPO_CUTOFF = 0.8
MONTHS = {name: number for number, names in enumerate(
    ("januari jan", "februari feb pebruari", "maret mar", "april apr", "mei", "juni jun", "juli jul",
     "agustus agu agt", "september sep sept", "oktober okt", "november nov nopember", "desember des"), 1)
    for name in names.split()}
_MONTH = "(?:" + "|".join(sorted(MONTHS, key=len, reverse=True)) + ")"
_YEAR = r"20\d\d"
PERIOD_RE = re.compile("|".join([
    rf"(?P<range>\b(?:bulan )?(?P<m1>{_MONTH})(?: (?P<y1>{_YEAR}))?(?: ?- ?| sampai | hingga | s/d )"
    rf"(?:bulan )?(?P<m2>{_MONTH})(?: (?P<y2>{_YEAR}))?\b)",
    rf"(?P<month>\b(?:bulan )?(?P<m>{_MONTH})\b(?: (?:tahun )?(?P<my>{_YEAR})\b)?)",
    rf"(?P<quarter>\b(?:kuartal |q)(?P<q>[1-4])\b(?: (?:tahun )?(?P<qy>{_YEAR})\b)?)",
    rf"(?P<iso>(?<![\w-])(?P<iy>{_YEAR})-(?P<im>0[1-9]|1[0-2])(?![\w-]))",
    r"(?P<relative>\b(?P<unit>minggu|bulan|kuartal|tahun) (?P<when>ini|lalu|kemarin)\b)",
    rf"(?P<year>(?<![\w-])(?:tahun )?(?P<y>{_YEAR})(?![\w-]))",
]))
_SINCE = r"\b(?:dari|sejak|mulai) (?:dari |awal )?\{(?P<name>periode_\d+)\}"
UNTIL_NOW_RE = re.compile(_SINCE + r" (?:sampai|hingga) (?:dengan )?(?:sekarang|saat ini)\b")
OPEN_RE = re.compile(_SINCE)
_KIND = r"(?:garis|batang|kolom|tegak|mendatar|bertumpuk|berdampingan|pie|donat|donut|lingkaran)"
CHART_RE = re.compile(rf"\b(?:(?:dalam|pakai|dengan|sebagai) )?(?:(?:bentuk )?(?:{_KIND} )*(?:grafik|graph|grafis|chart"
                      rf"|diagram)(?:nya)?(?: {_KIND})*|bentuk {_KIND}(?: {_KIND})*)\b ?")
# Kata tipe grafik -> tipe yang cocok, urut prioritas. Yang lebih khusus ditulis lebih dulu.
CHART_KINDS = [("bertumpuk", ("bertumpuk",)), ("berdampingan", ("berdampingan",)),
               ("pie|donat|donut|lingkaran", ("donat",)), ("tegak|kolom", ("tegak",)), ("garis", ("garis",)),
               ("batang|mendatar", ("batang", "tegak", "bertumpuk", "berdampingan"))]
_ASK = r"(?:arti|artinya|maksud|maksudnya|definisi|definisinya|pengertian)"
DEFINITION_RE = re.compile(
    rf"^(?:(?:tolong|coba|jelaskan) )*(?:apa (?:sih )?(?:itu|yang dimaksud|{_ASK})|{_ASK}(?= dari\b)|(?:definisi|pengertian)|"
    rf"(?<=jelaskan ){_ASK})(?: (?:dari|dengan))? (?P<after>.+)$"
    rf"|^(?P<before>.+?) (?:itu apa|(?:itu )?{_ASK} apa|apa {_ASK})$")
_PERIOD = r"\{periode_\d+\}"
VERSUS_RE = re.compile(rf"({_PERIOD}) (?:vs|versus|lawan|dengan|(?:dibanding|dibandingkan|bandingkan)(?: dengan)?) (?={_PERIOD})")
PERSON_RE = re.compile(
    r"\b(?P<title>pak|bapak|bu|ibu|sdr|sdri|saudara|saudari|atas nama|a\.n\.?|bernama|nasabah)\s+"
    r"(?P<name>[a-z']+(?:\s+[a-z']+){0,2})", re.IGNORECASE)
# Pola sensitif tetap. Pola ID khusus perusahaan ada di config.yaml (kamus_bisnis.pola_id).
FIXED_PATTERNS = {
    "email": r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+",
    "url": r"\bhttps?://|\bwww\.",
    "telepon": r"(?<!\d)(?:\+?62|0)8\d{7,12}(?!\d)",
}
SENSITIVE_STOP = ("Pertanyaan memuat data yang mirip informasi sensitif ({kinds}). Hapus bagian itu, lalu "
                  "tanyakan angka per cabang, wilayah, atau produk.")
# Kata perintah grafik yang dibuang sanitizer sebelum cek allowlist; aman dicatat di log.
LOG_SAFE_WORDS = set(words("grafik graph grafis chart diagram bentuk garis batang kolom tegak mendatar bertumpuk "
                           "berdampingan pie donat donut lingkaran sebagai pakai grafiknya diagramnya"))
CAPITAL_STOP = ("Ada kata berhuruf kapital yang belum dikenal, mungkin nama orang atau organisasi. "
                "Tulis ulang tanpa nama tersebut, atau tulis istilahnya dengan huruf kecil bila itu istilah umum.")


@dataclass
class Sanitized:
    question: str = ""
    placeholders: dict = field(default_factory=dict)  # {"cabang_1": nilai asli}; LOKAL saja
    corrections: dict = field(default_factory=dict)
    rejected: list = field(default_factory=list)
    open_periods: list = field(default_factory=list)  # "dari Juli 2026" tanpa akhir: perlu ditanyakan
    terms_used: list = field(default_factory=list)    # istilah pribadi yang diganti
    definition: str = ""                              # istilah yang ditanyakan artinya; dijawab lokal
    chart: tuple = ()                                 # tipe grafik yang disebut user; LOKAL saja
    sensitive: list = field(default_factory=list)     # JENIS informasi sensitif yang ditemukan, tanpa nilainya
    lexicon_used: dict = field(default_factory=dict)  # istilah dari memory -> arti baku
    unresolved: list = field(default_factory=list)    # istilah baru yang lolos bukti positif; boleh ke LLM
    held: int = 0                                     # banyaknya istilah yang ditahan (nilainya tidak dicatat)
    suggested: dict = field(default_factory=dict)     # {kata asing: [id metrik]} calon sinonim lokal


def _month_range(year, month):
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def _quarter_range(year, quarter):
    return date(year, quarter * 3 - 2, 1), _month_range(year, quarter * 3)[1]


def parse_period(match, today):
    """Ubah potongan periode jadi (awal, akhir). Tanpa tahun = tahun dari tanggal acuan."""
    g = match.groupdict()
    if g["range"]:
        end_year = int(g["y2"] or g["y1"] or today.year)
        start_year = int(g["y1"] or end_year)
        return _month_range(start_year, MONTHS[g["m1"]])[0], _month_range(end_year, MONTHS[g["m2"]])[1]
    if g["month"]:
        return _month_range(int(g["my"] or today.year), MONTHS[g["m"]])
    if g["quarter"]:
        return _quarter_range(int(g["qy"] or today.year), int(g["q"]))
    if g["iso"]:
        return _month_range(int(g["iy"]), int(g["im"]))
    if g["year"]:
        return date(int(g["y"]), 1, 1), date(int(g["y"]), 12, 31)
    back = 0 if g["when"] == "ini" else 1
    if g["unit"] == "minggu":
        start = today - timedelta(days=today.weekday() + 7 * back)
        return start, start + timedelta(days=6)
    if g["unit"] == "tahun":
        return date(today.year - back, 1, 1), date(today.year - back, 12, 31)
    months = 1 if g["unit"] == "bulan" else 3
    per_year = 12 // months
    year, part = divmod(today.year * per_year + (today.month - 1) // months - back, per_year)
    return _month_range(year, part + 1) if months == 1 else _quarter_range(year, part + 1)


class Sanitizer:
    def __init__(self, registry, allowlist, dimension_values, today, blocked=None, id_patterns=None):
        self.today = today
        self.values = dimension_values
        self.blocked = blocked or {}  # {nilai huruf kecil: sumber}; dari kamus bisnis, perlakuan blokir
        patterns = dict(FIXED_PATTERNS) | {p["nama"]: p["regex"] for p in id_patterns or []}
        self.patterns = {name: re.compile(regex, re.IGNORECASE) for name, regex in patterns.items()}
        self.aliases = allowlist["singkatan"]
        self.unsupported = set(words(allowlist["belum_didukung"]))
        self.common = set(words(allowlist["umum"]))
        terms = []
        for item in registry["metrik"] + registry["dimensi"]:
            terms += [item["id"].replace("_", " "), item["nama"], item["deskripsi"], *item["sinonim"]]
        # Kata yang belum didukung tetap ditolak, walau kebetulan muncul di deskripsi kamus.
        self.allowed = (self.common | set(words(allowlist["istilah_bisnis"]))
                        | set(words(" ".join(terms)))) - self.unsupported
        value_words = words(" ".join(v for values in dimension_values.values() for v in values))
        self.value_words = set(value_words)
        self.months = set(MONTHS)
        self.vocabulary = self.allowed | set(value_words) | set(MONTHS)
        self.hints = allowlist["calon_sinonim"]
        self.not_typos = set(words(allowlist["bukan_typo"])) | set(self.hints)
        # Tujuan koreksi: istilah resmi dan nama, bukan kata yang hanya muncul di kalimat deskripsi.
        names = [t for item in registry["metrik"] + registry["dimensi"] for t in (item["nama"], *item["sinonim"])]
        self.targets = (self.common | set(words(allowlist["istilah_bisnis"])) | set(words(" ".join(names)))
                        | set(value_words) | set(MONTHS)) - self.unsupported

    def _closest(self, word):
        """Kata terdekat bila cukup mirip dan tidak seri; selain itu None."""
        if len(word) < 4 or word in self.unsupported or word in self.not_typos:
            return None
        best, second = sorted(((SequenceMatcher(None, word, v).ratio(), v)
                               for v in self.targets if len(v) >= 4), reverse=True)[:2]
        return best[1] if best[0] >= TYPO_CUTOFF and best[0] > second[0] else None

    def find_sensitive(self, text):
        """Jenis informasi sensitif di teks asli: pola tetap, pola ID dari config, nilai kamus berperlakuan
        blokir (persis dan mirip). Mengembalikan JENIS saja; nilainya tidak pernah disimpan."""
        kinds = [name for name, pattern in self.patterns.items() if pattern.search(text)]
        lowered = text.lower()
        for value, source in self.blocked.items():
            if re.search(rf"(?<![\w-]){re.escape(value)}(?![\w-])", lowered):
                kinds.append(f"kode {source.split('.')[-1]}")
        long_codes = [v for v in self.blocked if len(v) >= 4]
        for token in set(re.findall(r"[a-z0-9-]{4,}", lowered)) - self.vocabulary:
            near = next((v for v in long_codes if SequenceMatcher(None, token, v).ratio() >= TYPO_CUTOFF), None)
            if near:
                kinds.append(f"mirip kode {self.blocked[near].split('.')[-1]}")
        return list(dict.fromkeys(kinds))

    def unknown_capitals(self, text, known=()):
        """Banyaknya kata berhuruf kapital (bukan di awal kalimat) yang tidak dikenal sistem: kemungkinan nama.
        Kata yang dikenal, singkatan, dan typo dari istilah resmi tidak dihitung."""
        count = 0
        for match in re.finditer(r"[A-Za-z]+", text):
            word = match[0]
            before = text[:match.start()].rstrip()
            if word.islower() or len(word) < 2 or not before or before[-1] in ".?!:":
                continue
            low = word.lower()
            if low in self.vocabulary or low in self.aliases or low in self.unsupported \
                    or low in self.not_typos or low in known or self._closest(low):
                continue
            count += 1
        return count

    def _has_unknown_words(self, question, known=()):
        for word in re.findall(r"[a-z]+", question.lower()):
            if len(word) < 2 or word in self.vocabulary or word in self.aliases or word in self.not_typos \
                    or word in self.unsupported or word in known or word in LOG_SAFE_WORDS or self._closest(word):
                continue
            return True
        return False

    def looks_sensitive(self, question, known=()):
        """Untuk log tahap 1: bila True, teks asli tidak dicatat. Kata yang belum dikenal juga dianggap
        berisiko, karena informasi sensitif yang belum terdaftar tidak bisa dibedakan dari kata biasa."""
        scratch = Sanitized()
        self._mask_people(question, scratch)
        return bool(scratch.placeholders or self.find_sensitive(question) or self.unknown_capitals(question, known)
                    or self._has_unknown_words(question, known))

    def _mask_people(self, text, result):
        def add(kind, value):
            key = f"{kind}_{sum(k.startswith(kind) for k in result.placeholders) + 1}"
            result.placeholders[key] = value
            return "{" + key + "}"

        def person(match):
            # Setelah "pak/bu" kata apa pun dianggap nama. Setelah "nasabah", kata yang dikenal
            # atau typo-nya ("nasabah baru") bukan nama.
            is_customer = match["title"].lower() == "nasabah"
            known = self.vocabulary if is_customer else self.common
            parts = re.split(r"(\s+)", match["name"])
            taken = 0
            for word in (p.lower() for p in parts[::2]):
                if word in known or word in self.aliases or word in self.unsupported \
                        or (is_customer and self._closest(word)):
                    break
                taken += 1
            if not taken:
                return match[0]
            cut = 2 * taken - 1
            return f"{match['title']} {add('nama', ''.join(parts[:cut]))}{''.join(parts[cut:])}"

        text = re.sub(r"(?<!\d)\d{16}(?!\d)", lambda m: add("nik", m[0]), text)
        return PERSON_RE.sub(person, text)

    def _fix_words(self, text, result):
        def fix(match):
            word = match[0]
            if word in self.aliases:
                return self.aliases[word]
            if word in self.vocabulary or not word.isalpha():
                return word
            closest = self._closest(word)
            if closest:
                result.corrections[word] = closest
            return closest or word

        return re.sub(r"[a-z]+\d*", fix, text)

    def _mask_periods(self, text, result):
        seen, closed = {}, set()

        def replace(match):
            start, end = parse_period(match, self.today)
            if start > end:
                raise StageStop(f"Rentang periode '{match[0]}' terbalik. Tulis bulan yang lebih awal dulu.")
            key = seen.setdefault((start, end), f"periode_{len(seen) + 1}")
            result.placeholders.setdefault(
                key, {"teks": match[0], "awal": start.isoformat(), "akhir": end.isoformat()})
            if match["range"]:
                closed.add(key)
            return "{" + key + "}"

        def until_now(match):
            result.placeholders[match["name"]]["akhir"] = self.today.isoformat()
            closed.add(match["name"])
            return "dari {" + match["name"] + "}"

        def since(match):
            name = match["name"]
            ended = result.placeholders[name]["akhir"] >= self.today.isoformat()
            if name not in closed and not ended and name not in result.open_periods:
                result.open_periods.append(name)
            return "dari {" + name + "}"

        text = UNTIL_NOW_RE.sub(until_now, PERIOD_RE.sub(replace, text))
        return OPEN_RE.sub(since, text)

    def _replace_terms(self, text, terms, result):
        """Istilah pribadi user diganti istilah resmi di sini, sehingga tidak ikut ke LLM."""
        for term, official in (terms or {}).items():
            text, count = re.subn(rf"\b{re.escape(term)}\b", official, text)
            if count:
                result.terms_used.append(term)
        return text

    def _mask_values(self, text, result):
        for dimension, values in self.values.items():
            lookup = {v.lower(): v for v in values}
            seen = {}

            def replace(match):
                original = lookup[match[0]]
                key = seen.setdefault(original, f"{dimension}_{len(seen) + 1}")
                result.placeholders[key] = original
                return "{" + key + "}"

            pattern = "|".join(re.escape(v) for v in sorted(lookup, key=len, reverse=True))
            text = re.sub(rf"(?<![\w{{])(?:{pattern})(?![\w}}])", replace, text)
        return text

    def sanitize(self, question, result=None, terms=None, lexicon=None, new_terms=None, suggester=None):
        """Isi `result` bertahap, supaya log tetap lengkap walau berhenti di tengah."""
        result = result if result is not None else Sanitized()
        if not question.strip():
            raise StageStop("Pertanyaan kosong. Tulis pertanyaan tentang data yang ingin dilihat.")
        if len(question) > MAX_LENGTH:
            raise StageStop(f"Pertanyaan terlalu panjang ({len(question)} karakter, maksimal {MAX_LENGTH}). "
                            "Ringkas pertanyaannya.")
        result.sensitive = self.find_sensitive(question)
        if result.sensitive:
            raise StageStop(SENSITIVE_STOP.format(kinds=", ".join(result.sensitive)))
        odd = sorted(set(re.findall(r"[^A-Za-z0-9\s?.,!:()'\"/-]", question)))
        if odd:
            result.rejected = odd
            raise StageStop(f"Karakter tidak diizinkan: {' '.join(odd)}  Tulis ulang dengan huruf dan angka biasa.")

        text = self._mask_people(question, result)
        if result.placeholders:
            result.question = text
            raise StageStop("Pertanyaan tentang orang tertentu (nama atau NIK) tidak didukung. "
                            "Tanyakan angka per cabang, wilayah, atau produk.")
        known = {w for term in [*(terms or {}), *(lexicon or {})] for w in words(term)}
        if self.unknown_capitals(text, known):
            result.sensitive = ["kata kapital tidak dikenal"]
            raise StageStop(CAPITAL_STOP)

        text = re.sub(r"\s+", " ", text.lower()).strip()
        charts = " ".join(match[0] for match in CHART_RE.finditer(text))
        result.chart = next((kinds for pattern, kinds in CHART_KINDS if re.search(pattern, charts)), ())
        text = CHART_RE.sub("", text)
        text = self._replace_terms(text.strip(), terms, result)
        if lexicon:  # pemetaan istilah dari memory, lalu tetap wajib lolos allowlist di bawah
            text, result.lexicon_used = apply_lexicon(text, usable_entries(lexicon, self))
        asked = DEFINITION_RE.match(text.rstrip("?.! "))
        if asked:
            result.definition = self._fix_words(asked["after"] or asked["before"], result)
            result.question = f"apa arti {result.definition}"
            return result
        text = self._fix_words(text, result)
        text = VERSUS_RE.sub(r"\1 dan ", self._mask_periods(text, result))
        text = self._mask_values(text, result)
        result.question = text

        if charts and not result.placeholders and not set(words(text)) & (self.allowed - self.common):
            raise StageStop("Grafik muncul otomatis bila hasilnya dirinci per waktu atau per kategori. Tulis "
                            "pertanyaan lengkapnya, contoh: Outstanding per cabang bulan Maret 2026.")
        if re.search(r"\{periode_\d+\} ?[-/] ?\{periode_\d+\}", text):
            raise StageStop("Rentang periode hanya didukung antar bulan, contoh: Januari sampai Maret 2026.")
        tokens = re.findall(r"[a-z]+|\d+", re.sub(r"\{[a-z]+_\d+\}", " ", text))
        result.rejected = list(dict.fromkeys(t for t in tokens if t not in self.allowed))
        if result.rejected:
            unsupported = [t for t in result.rejected if t in self.unsupported]
            unknown = [t for t in result.rejected if t not in self.unsupported]
            # Calon sinonim lokal lebih dulu dari LLM. Hanya untuk satu kata asing, supaya pilihan user jelas.
            if suggester is not None and not unsupported and len(unknown) == 1:
                found = suggester(text, unknown[0])
                if found:
                    result.suggested = {unknown[0]: [metric["id"] for metric, _ in found]}
                    raise StageStop(SUGGEST_STOP.format(word=unknown[0]), "ditolak",
                                    [metric["nama"] for metric, _ in found])
            if new_terms is not None and new_terms.enabled and not unsupported:
                phrases = unknown_phrases(text, self.allowed)
                if new_terms.review(phrases, len(tokens), self):
                    result.unresolved, result.rejected = phrases, []
                    return result
                # Ditahan. Kata aslinya tidak dicatat: bisa saja informasi sensitif yang belum terdaftar.
                result.held, result.rejected, result.question = len(unknown), [], ""
                raise StageStop(HELD_STOP)
            parts = []
            if unsupported:
                parts.append(f"Belum didukung: {', '.join(unsupported)}.")
            if unknown:
                parts.append(f"Kata tidak dikenal: {', '.join(unknown)}.")
            raise StageStop(" ".join(parts) + " Ubah pertanyaan memakai istilah metrik, cabang, wilayah, "
                            "produk, dan periode (bulan, kuartal, atau tahun).")
        return result
