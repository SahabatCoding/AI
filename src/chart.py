"""Memilih bentuk grafik dari bentuk hasil query. Aturannya tetap, LLM tidak terlibat.

Yang dikembalikan hanya nomor kolom, urutan baris, dan label, bukan salinan angka, jadi nilai di grafik
selalu berasal dari tabel. Satu-satunya angka turunan adalah "Lainnya": jumlah baris yang digabung,
dan hanya untuk metrik yang di kamus ditandai `bisa_dijumlah`.
"""
from datetime import date, timedelta

MAX_POINTS = 24
MAX_SERIES = 6  # warna yang masih mudah dibedakan; sisanya digabung
MAX_SLICES = 5


def choose(table, grain, truncated=False, additive=False, wanted=(), compare=False):
    """Kembalikan {"tipe", "aturan", "pilihan", ...}. `wanted` = tipe yang disebut user, urut prioritas."""
    result = _shape(table, grain, truncated, additive, compare)
    if wanted and result["pilihan"]:
        match = next((kind for kind in wanted if kind in result["pilihan"]), None)
        if match:
            result |= {"tipe": match, "aturan": result["aturan"] + "; tipe diminta user"}
        else:
            result["catatan"].append("Tipe grafik yang diminta tidak cocok untuk hasil ini.")
    return result


def _shape(table, grain, truncated, additive, compare):
    columns, rows = table["kolom"], table["baris"]
    value = next(i for i, name in enumerate(columns) if name.startswith("nilai"))
    keys = [i for i, name in enumerate(columns) if i != value and name != "posisi_tanggal"]

    def only_table(rule):
        return {"tipe": None, "aturan": f"{rule}: tabel saja", "titik": len(rows), "pilihan": [], "catatan": []}

    if truncated:
        return only_table("hasil lebih dari batas baris")
    if not keys:
        return {"tipe": "angka", "aturan": "satu angka: tanpa grafik", "titik": 1, "nilai": value,
                "pilihan": [], "catatan": []}
    if len(keys) > 2:
        return only_table("lebih dari dua rincian")
    filled = [i for i, row in enumerate(rows) if row[value] is not None]
    if len(filled) < 2:
        return only_table("kurang dari dua titik")
    if len(keys) == 2 and compare and len(filled) <= MAX_POINTS and len({rows[i][keys[0]] for i in filled}) == 2:
        return _side_by_side([rows[i] for i in filled], keys, value)
    if len(keys) == 2:
        return _two_keys([rows[i] for i in filled], keys, value, grain, additive, only_table)

    shape = {"label": keys[0], "nilai": value, "catatan": []}
    if grain:
        if len(rows) > MAX_POINTS:
            return only_table(f"lebih dari {MAX_POINTS} titik waktu")
        return shape | _gaps([row[keys[0]] for row in rows], shape["catatan"]) | {
            "tipe": "garis", "aturan": "satu metrik per waktu: garis", "pilihan": ["garis", "tegak"],
            "titik": len(rows), "urutan": list(range(len(rows)))}

    order = sorted(filled, key=lambda i: -rows[i][value])
    shape |= {"tipe": "batang", "aturan": "satu metrik per kategori: batang, urut turun",
              "pilihan": ["batang", "tegak"]}
    if len(order) > MAX_POINTS:
        shown = MAX_POINTS - 1 if additive else MAX_POINTS
        rest, order = order[shown:], order[:shown]
        shape |= {"lainnya": rest if additive else [], "top_n": f"Top {shown}" + (" + Lainnya" if additive else "")}
        shape["catatan"].append(f"Grafik menampilkan {shown} teratas, {len(rest)} sisanya " + (
            "digabung jadi Lainnya." if additive else "hanya ada di tabel karena metrik ini tidak bisa dijumlah."))
    elif additive and len(order) <= MAX_SLICES and rows[order[-1]][value] >= 0 < rows[order[0]][value]:
        shape["pilihan"].append("donat")
    return shape | {"titik": len(order) + bool(shape.get("lainnya")), "urutan": order}


def _side_by_side(rows, keys, value):
    """Dua periode dibandingkan: kategori jadi sumbu, periode jadi warna."""
    names = list(dict.fromkeys(row[keys[1]] for row in sorted(rows, key=lambda r: (r[keys[0]], r[value]), reverse=True)))
    return {"tipe": "berdampingan", "aturan": "dua periode dibandingkan: batang berdampingan", "pilihan": ["berdampingan"],
            "titik": len(rows), "label": keys[1], "seri": keys[0], "nilai": value, "sumbu": names,
            "deret": sorted({row[keys[0]] for row in rows}), "deret_waktu": True, "waktu": False, "putus": [], "catatan": []}


def _two_keys(rows, keys, value, grain, additive, only_table):
    """Dua rincian: satu jadi sumbu, yang lebih sedikit isinya jadi warna. Waktu selalu jadi sumbu."""
    totals = {key: {} for key in keys}  # hanya untuk menentukan urutan dan Top N, tidak ditampilkan
    for row in rows:
        for key in keys:
            totals[key][row[key]] = totals[key].get(row[key], 0) + row[value]
    axis, series = keys if grain or len(totals[keys[0]]) >= len(totals[keys[1]]) else keys[::-1]
    names, groups = sorted(totals[axis]), sorted(totals[series])
    result = {"label": axis, "seri": series, "nilai": value, "catatan": [], "putus": []}
    top = []
    if grain:
        if len(names) > MAX_POINTS:
            return only_table(f"lebih dari {MAX_POINTS} titik waktu")
        result |= _gaps(names, result["catatan"])
    elif additive:
        names.sort(key=lambda name: -totals[axis][name])
        if len(names) > MAX_POINTS:
            top.append((len(names), MAX_POINTS - 1))
            names = names[:MAX_POINTS - 1]
            result["sumbu_lain"] = True
    if additive and len(groups) > MAX_SERIES:
        top.append((len(groups), MAX_SERIES - 1))
        kept = sorted(groups, key=lambda name: -totals[series][name])[:MAX_SERIES - 1]
        groups = [name for name in groups if name in kept]  # tetap urut abjad, warna tidak ikut peringkat
        result["deret_lain"] = True
    bars = (len(names) + bool(result.get("sumbu_lain"))) * (len(groups) + bool(result.get("deret_lain")))
    beside = ["berdampingan"] if bars <= MAX_POINTS and len(groups) <= MAX_SERIES else []
    if not additive and not beside:
        return only_table("metrik ini tidak bisa dijumlah dan batangnya terlalu banyak")
    if top:
        result["top_n"] = ", ".join(f"Top {shown} + Lainnya" for _, shown in top)
        result["catatan"] += [f"Grafik menampilkan {shown} teratas, {count - shown} sisanya digabung jadi Lainnya."
                              for count, shown in top]
    kinds = (["bertumpuk"] if additive else []) + beside
    rule = "dua rincian: batang bertumpuk" if additive else "dua rincian, metrik tidak bisa dijumlah: berdampingan"
    return result | {"tipe": kinds[0], "aturan": rule, "pilihan": kinds, "titik": bars, "sumbu": names,
                     "deret": groups, "waktu": bool(grain)}


def _gaps(labels, notes):
    gaps = [i for i in range(1, len(labels)) if following(labels[i - 1]) != labels[i]]
    if gaps:
        notes.append("Ada periode tanpa data, jadi grafiknya terputus di sana.")
    return {"putus": gaps}


def following(label):
    """Kode periode berikutnya, untuk mengenali periode tanpa data. Garis diputus di sana, tidak disambung."""
    if "-W" in label:
        year, week = map(int, label.split("-W"))
        year, week, _ = (date.fromisocalendar(year, week, 1) + timedelta(days=7)).isocalendar()
        return f"{year}-W{week:02d}"
    if "-Q" in label:
        year, quarter = map(int, label.split("-Q"))
        return f"{year + quarter // 4}-Q{quarter % 4 + 1}"
    if "-" in label:
        year, month = map(int, label.split("-"))
        return f"{year + month // 12}-{month % 12 + 1:02d}"
    return str(int(label) + 1)
