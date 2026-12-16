"""Menyusun SQL dari query spec yang sudah sah, memakai rumus di kamus metrik.

Teks SQL hanya berasal dari kamus. Semua nilai dari user masuk lewat parameter terikat.
"""


class SqlCompiler:
    def __init__(self, registry, max_rows):
        self.dimensions = {d["id"]: d for d in registry["dimensi"]}
        self.metrics = {m["id"]: m for m in registry["metrik"]}
        self.max_rows = max_rows

    def compile(self, spec, placeholders):
        """Kembalikan (sql, parameter). Baris diambil satu lebih banyak untuk tahu bila terpotong."""
        metric = self.metrics[spec["metric"]]
        params, joins, where, period = {}, {}, [], "1 = 1"
        date_column = metric.get("kolom_tanggal", "tgl")

        def column(dim_id):
            dim = self.dimensions[dim_id]
            table = dim["tabel"]
            joins[table] = f"JOIN {table} ON {table}.{dim['kunci']} = f.{dim['kunci']}"
            return f"{table}.{dim['kolom']}"

        for item in spec["filters"]:
            names = [value.strip("{}") for value in item["values"]]
            if item["dim"] == "periode":
                for name in names:
                    params[f"{name}_awal"] = placeholders[name]["awal"]
                    params[f"{name}_akhir"] = placeholders[name]["akhir"]
                period = "(" + " OR ".join(f"{{col}} BETWEEN :{n}_awal AND :{n}_akhir" for n in names) + ")"
            else:
                params.update({name: placeholders[name] for name in names})
                where.append(f"{column(item['dim'])} IN ({', '.join(':' + n for n in names)})")

        groups = [(dim, column(dim)) for dim in spec["group_by"]]
        grain = spec["time_grain"]
        if grain:
            joins["dim_tanggal"] = f"JOIN dim_tanggal ON dim_tanggal.tgl = f.{date_column}"
            groups.insert(0, (grain, f"dim_tanggal.{grain}_kode"))

        where.insert(0, period.format(col=f"f.{date_column}"))
        select = [f"{col} AS {name}" for name, col in groups] + [f"{metric['rumus']} AS nilai"]
        if metric["sifat_waktu"] == "saldo_akhir":
            # Saldo: hanya potret terakhir dalam periode (atau terakhir di tiap minggu/bulan/dst.).
            # Tanggal potret dicari dari seluruh tabel, supaya cabang tanpa pinjaman aktif
            # tidak memakai saldo lama.
            by = f" GROUP BY d.{grain}_kode" if grain else ""
            # Dicari lewat dim_tanggal (ratusan baris), bukan tabel fakta (bisa jutaan baris).
            where.append(f"f.tgl IN (SELECT MAX(d.tgl) FROM dim_tanggal d WHERE {period.format(col='d.tgl')} "
                         f"AND EXISTS (SELECT 1 FROM {metric['tabel_fakta']} s WHERE s.tgl = d.tgl){by})")
            select.append("MAX(f.tgl) AS posisi_tanggal")

        lines = ["SELECT " + ", ".join(select), f"FROM {metric['tabel_fakta']} f", *joins.values(),
                 "WHERE " + "\n  AND ".join(where)]
        if groups:
            columns = ", ".join(col for _, col in groups)
            lines += [f"GROUP BY {columns}", f"ORDER BY {columns}"]
        params["batas_baris"] = self.max_rows + 1
        lines.append("LIMIT :batas_baris")
        return "\n".join(lines), params
