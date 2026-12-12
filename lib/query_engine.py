"""
Jalankan SQL buatan AI pada SELURUH baris data memakai DuckDB (in-memory).

SQL dari AI dianggap TIDAK tepercaya:
- hanya satu pernyataan SELECT (termasuk WITH ... SELECT)
- akses file & jaringan DuckDB dimatikan dan konfigurasi dikunci
- ada batas waktu, memori, jumlah baris hasil, dan panjang teks per sel

Pemakaian:
  with DataQuery({"Nama Sheet": (records, columns)}) as dq:
      print(dq.schema_text())          # untuk prompt AI
      result = dq.run(sql)             # {"columns", "rows", "truncated"}
"""
import os
import re
import threading

import duckdb

from lib.data_readme import to_table

MAX_RESULT_ROWS = 100
MAX_RESULT_CHARS = 6000
MAX_CELL_CHARS = 200
MAX_SQL_CHARS = 5000
TIMEOUT_SECONDS = float(os.environ.get("QUERY_TIMEOUT_SECONDS", "10") or 10)
MEMORY_LIMIT = os.environ.get("QUERY_MEMORY_LIMIT", "512MB")

_FENCE = re.compile(r"```(?:sql)?\s*(.*?)```", re.S | re.I)


class QueryError(ValueError):
    """Pesannya aman dikirim balik ke AI supaya query bisa diperbaiki."""


def extract_sql(text):
    """Ambil SQL dari jawaban AI (blok ```sql``` atau teks polos). None kalau tidak ada."""
    text = str(text or "")
    found = _FENCE.search(text)
    sql = (found.group(1) if found else text).strip()
    return sql if re.match(r"(?i)^(select|with)\b", sql) else None


def _table_name(sheet_name, used):
    base = re.sub(r"[^a-z0-9]+", "_", str(sheet_name).lower()).strip("_") or "sheet"
    if base[0].isdigit():
        base = "t_" + base
    name, n = base, 2
    while name in used:
        name, n = f"{base}_{n}", n + 1
    used.add(name)
    return name


def _quote(identifier):
    return '"' + str(identifier).replace('"', '""') + '"'


class DataQuery:
    def __init__(self, sheets):
        """sheets: {nama_sheet: (records, columns)}"""
        self.con = duckdb.connect(
            ":memory:",
            config={"enable_external_access": False, "memory_limit": MEMORY_LIMIT, "threads": 2},
        )
        self.con.execute("SET python_enable_replacements=false")
        self.tables = {}  # nama tabel -> {"sheet", "columns": [(nama, tipe)], "rows"}
        used = set()
        for sheet, (records, columns) in sheets.items():
            df, info = to_table(records, columns)
            if df.shape[1] == 0:
                continue
            for col, kind in info["types"].items():
                if kind == "teks":  # kolom campuran (angka + teks) disamakan jadi teks
                    df[col] = df[col].map(lambda v: None if v is None or v != v else str(v)).astype("string")
            name = _table_name(sheet, used)
            self.con.register("_src", df)
            self.con.execute(f"CREATE TABLE {_quote(name)} AS SELECT * FROM _src")
            self.con.unregister("_src")
            self.tables[name] = {
                "sheet": sheet,
                "columns": [(c, info["types"][c]) for c in df.columns],
                "rows": len(df),
            }
        self.con.execute("SET lock_configuration=true")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.con.close()
        return False

    def schema_text(self):
        kinds = {"angka": "numeric", "tanggal": "timestamp", "teks": "text"}
        lines = []
        for name, t in self.tables.items():
            cols = ", ".join(f"{_quote(c)} {kinds[k]}" for c, k in t["columns"])
            lines.append(f'Tabel {_quote(name)} (sheet "{t["sheet"]}", {t["rows"]} baris): {cols}')
        return "\n".join(lines)

    def _check(self, sql):
        if not sql or len(sql) > MAX_SQL_CHARS:
            raise QueryError("SQL kosong atau terlalu panjang.")
        try:
            statements = self.con.extract_statements(sql)
        except duckdb.Error as e:
            raise QueryError(f"Sintaks SQL salah: {str(e)[:300]}")
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise QueryError("Hanya boleh satu pernyataan SELECT.")

    def run(self, sql):
        self._check(sql)
        timer = threading.Timer(TIMEOUT_SECONDS, self.con.interrupt)
        timer.start()
        try:
            cur = self.con.execute(sql)
            columns = [d[0] for d in cur.description]
            fetched = cur.fetchmany(MAX_RESULT_ROWS + 1)
        except duckdb.InterruptException:
            raise QueryError("Query terlalu lama. Sederhanakan (kurangi join atau pakai agregasi).")
        except duckdb.Error as e:
            raise QueryError(str(e)[:500])
        finally:
            timer.cancel()

        truncated = len(fetched) > MAX_RESULT_ROWS
        rows, size = [], 0
        for raw in fetched[:MAX_RESULT_ROWS]:
            row = ["" if v is None else str(v)[:MAX_CELL_CHARS] for v in raw]
            size += sum(len(v) + 1 for v in row)
            if size > MAX_RESULT_CHARS and rows:
                truncated = True
                break
            rows.append(row)
        return {"columns": columns, "rows": rows, "truncated": truncated}
