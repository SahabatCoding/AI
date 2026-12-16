"""Menjalankan SQL lewat koneksi read-only, dengan batas waktu dan batas baris."""
import sqlite3
import time

from common import connect_readonly


class QueryError(Exception):
    """Query gagal, pesannya aman ditampilkan ke user."""


def run_query(db_path, sql, params, timeout, max_rows):
    """Kembalikan (kolom, baris, terpotong)."""
    con = connect_readonly(db_path)
    deadline = time.monotonic() + timeout
    try:
        con.execute("PRAGMA query_only = ON")  # lapis kedua selain mode=ro
        con.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
        cursor = con.execute(sql, params)
        rows = [list(r) for r in cursor.fetchmany(max_rows + 1)]
        return [c[0] for c in cursor.description], rows[:max_rows], len(rows) > max_rows
    except sqlite3.OperationalError as error:
        if "interrupted" in str(error):
            raise QueryError(f"Query dihentikan karena melewati {timeout} detik.") from error
        raise QueryError(f"Query gagal dijalankan: {error}") from error
    finally:
        con.close()


def data_range(db_path, table):
    # Dua subquery terpisah supaya memakai indeks; MIN dan MAX sekaligus memindai seluruh tabel.
    con = connect_readonly(db_path)
    try:
        return con.execute(f"SELECT (SELECT MIN(tgl) FROM {table}), (SELECT MAX(tgl) FROM {table})").fetchone()
    finally:
        con.close()
