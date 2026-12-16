"""Angka turunan yang dihitung lokal dari tabel hasil: perbandingan dua periode dan baris total.

Tabel asli tidak diubah. Rumusnya ditulis di kamus metrik (`kolom_turunan`).
"""
from datetime import date

from clarify import show_date

MONTHS = "Januari Februari Maret April Mei Juni Juli Agustus September Oktober November Desember".split()


def _value_index(columns):
    return next(i for i, name in enumerate(columns) if name.startswith("nilai"))


def total(table, grain, additive, truncated):
    """Jumlah semua baris, atau None. Tidak pernah menjumlah antar waktu atau metrik rata-rata."""
    value = _value_index(table["kolom"])
    numbers = [row[value] for row in table["baris"] if row[value] is not None]
    return sum(numbers) if additive and not grain and not truncated and len(table["baris"]) > 1 else None


def period_code(day, grain):
    """Kode periode yang memuat tanggal ini, sama dengan isi dim_tanggal."""
    day = date.fromisoformat(day)
    if grain == "minggu":
        year, week, _ = day.isocalendar()
        return f"{year}-W{week:02d}"
    return {"bulan": f"{day:%Y-%m}", "kuartal": f"{day.year}-Q{(day.month + 2) // 3}", "tahun": str(day.year)}[grain]


def period_name(code):
    if "-W" in code:
        return f"Minggu {int(code[6:])} {code[:4]}"
    if "-Q" in code:
        return f"Kuartal {code[6:]} {code[:4]}"
    return f"{MONTHS[int(code[5:]) - 1]} {code[:4]}" if "-" in code else code


def compare(table, spec, periods, additive, truncated, last_day):
    """Satu kolom per periode, plus selisih dan persen. None bila bentuk hasilnya bukan dua periode.

    Periode lebih awal selalu di kiri, jadi selisih positif = naik.
    """
    grain, columns = spec["time_grain"], table["kolom"]
    if not grain or len(periods) != 2 or len(spec["group_by"]) > 1 or truncated:
        return None
    periods = sorted(periods, key=lambda p: p["awal"])
    codes = [period_code(p["awal"], grain) for p in periods]
    when, value = columns.index(grain), _value_index(columns)
    if codes[0] == codes[1] or any(row[when] not in codes for row in table["baris"]):
        return None
    group = columns.index(spec["group_by"][0]) if spec["group_by"] else None
    position = columns.index("posisi_tanggal") if "posisi_tanggal" in columns else None
    values, dates = {}, {}
    for row in table["baris"]:
        values.setdefault(row[group] if group is not None else "semua", {})[row[when]] = row[value]
        if position is not None:
            dates[row[when]] = max(dates.get(row[when], ""), row[position])

    def line(name, numbers):
        first, second = numbers
        gap = second - first if None not in numbers else None
        return [name, first, second, gap, round(100 * gap / abs(first), 1) if gap is not None and first else None]

    rows = [line(name, [found.get(code) for code in codes]) for name, found in values.items()]
    names = [period_name(code) + (" (parsial)" if p["akhir"] > last_day else "") for code, p in zip(codes, periods)]
    unit = columns[value].removeprefix("nilai (").removesuffix(")")
    sums = [sum(found.get(code) or 0 for found in values.values()) for code in codes]
    return {"kolom": [spec["group_by"][0] if group is not None else "cakupan", *(f"{n} ({unit})" for n in names),
                      f"selisih ({unit})", "selisih (%)"],
            "baris": rows, "total": line("total", sums)[1:] if additive and len(rows) > 1 else None,
            "posisi": [f"{name}: {show_date(dates[code])}" for name, code in zip(names, codes) if code in dates]}
