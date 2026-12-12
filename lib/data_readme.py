"""
"README data": peta ringkas sebuah sheet (nama kolom, tipe, rentang, kategori, contoh baris)
yang dikirim ke AI sebagai konteks. Ukurannya bergantung pada jumlah KOLOM, bukan jumlah baris.
Dibuat murni dengan pandas (tanpa AI). Statistik dihitung dari SELURUH baris.

Fungsi utama:
  to_table(records, columns) -> (DataFrame berheader & bertipe, info)   # dipakai juga oleh query engine
  build_readme(sheet_name, records, columns) -> str (Markdown)
"""
import re
import warnings

import pandas as pd

HEADER_SCAN_ROWS = 10     # header dicari di baris-baris awal
TYPE_THRESHOLD = 0.9      # porsi nilai terisi yang harus cocok agar dianggap angka/tanggal
MAX_COLUMNS = 80          # batas kolom yang dijabarkan
MAX_CATEGORIES = 12       # kolom dengan nilai unik <= ini dicantumkan semua
TOP_VALUES = 5
MAX_VALUE_CHARS = 60
SAMPLE_ROWS = 3

_DATE_HINT = re.compile(r"^\s*(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})")


def _find_header(df):
    """Indeks baris judul kolom, atau None. Syarat: sel cukup terisi, berupa teks, dan tidak dobel."""
    head = df.head(HEADER_SCAN_ROWS)
    width = int(head.notna().sum(axis=1).max()) if len(head) else 0
    for i in range(len(head)):
        vals = [str(v).strip() for v in head.iloc[i] if pd.notna(v) and str(v).strip()]
        if len(vals) < max(2, int(width * 0.8)):
            continue
        texts = [v for v in vals if not _DATE_HINT.match(v) and pd.isna(pd.to_numeric(v, errors="coerce"))]
        if len(texts) == len(vals) and len(set(v.lower() for v in vals)) == len(vals):
            return i
    return None


def _unique_names(raw_names, letters):
    seen, out = set(), []
    for name, letter in zip(raw_names, letters):
        name = str(name).strip() if pd.notna(name) else ""
        name = name or f"kolom_{letter}"
        base, n = name, 2
        while name.lower() in seen:
            name, n = f"{base}_{n}", n + 1
        seen.add(name.lower())
        out.append(name)
    return out


def _convert(series):
    """(series bertipe, 'angka' | 'tanggal' | 'teks')."""
    filled = series.dropna()
    if filled.empty:
        return series, "teks"
    # teks berawalan nol (kode, no. telepon, NIK) tetap teks
    if not filled.astype(str).str.match(r"^0\d").any():
        num = pd.to_numeric(series, errors="coerce")
        if num.notna().sum() >= len(filled) * TYPE_THRESHOLD:
            return num, "angka"
    if filled.head(50).astype(str).str.match(_DATE_HINT).mean() >= TYPE_THRESHOLD:
        iso = filled.astype(str).str.match(r"^\s*\d{4}-").mean() > 0.5
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            dates = pd.to_datetime(series, errors="coerce", format="mixed", dayfirst=not iso)
        if dates.notna().sum() >= len(filled) * TYPE_THRESHOLD:
            return dates, "tanggal"
    return series, "teks"


def to_table(records, columns):
    """Grid mentah (huruf kolom, tanpa header) -> tabel berheader dan bertipe."""
    df = pd.DataFrame(records or [], columns=columns)
    df = df.replace(r"^\s*$", None, regex=True)
    header = _find_header(df)
    if header is None:
        names, body, first_row = [f"kolom_{c}" for c in columns], df, 1
    else:
        names = _unique_names(df.iloc[header].tolist(), columns)
        body, first_row = df.iloc[header + 1:], header + 2
    body = body.dropna(how="all")

    data, types = {}, {}
    for i, name in enumerate(names):
        data[name], types[name] = _convert(body.iloc[:, i])
    table = pd.DataFrame(data, index=body.index)
    info = {
        "header_row": None if header is None else header + 1,
        "first_data_row": first_row,
        "letters": dict(zip(names, columns)),
        "types": types,
    }
    return table, info


def _short(value):
    text = " ".join(str(value).split())
    return text if len(text) <= MAX_VALUE_CHARS else text[:MAX_VALUE_CHARS] + "..."


def _fmt(num):
    return f"{num:.0f}" if float(num).is_integer() else f"{num:.2f}"


def _describe(series, kind):
    filled = series.dropna()
    empty = len(series) - len(filled)
    tail = f", kosong {empty}" if empty else ""
    if filled.empty:
        return "semua kosong"
    if kind == "angka":
        return f"angka: min {_fmt(filled.min())}, maks {_fmt(filled.max())}, rata-rata {_fmt(filled.mean())}{tail}"
    if kind == "tanggal":
        return f"tanggal: {filled.min():%Y-%m-%d} s.d. {filled.max():%Y-%m-%d}{tail}"
    text = filled.astype(str)
    unique = text.nunique()
    if unique <= MAX_CATEGORIES:
        values = ", ".join(_short(v) for v in text.value_counts().index)
        return f"kategori ({unique}): {values}{tail}"
    top = ", ".join(f"{_short(k)} ({v})" for k, v in text.value_counts().head(TOP_VALUES).items())
    return f"teks, {unique} nilai unik; tersering: {top}{tail}"


def build_readme(sheet_name, records, columns):
    table, info = to_table(records, columns)
    lines = [f"# Sheet: {sheet_name}", f"{len(table)} baris data x {len(table.columns)} kolom."]
    if info["header_row"]:
        lines.append(f"Judul kolom ada di baris Excel {info['header_row']}.")
    else:
        lines.append("Tidak ditemukan baris judul; kolom diberi nama kolom_A, kolom_B, dst.")

    lines.append("\n## Kolom")
    for name in list(table.columns)[:MAX_COLUMNS]:
        kind = info["types"][name]
        lines.append(f"- {name} [{info['letters'][name]}] {_describe(table[name], kind)}")
    if len(table.columns) > MAX_COLUMNS:
        rest = ", ".join(list(table.columns)[MAX_COLUMNS:])
        lines.append(f"- Kolom lain (tidak dijabarkan): {rest}")

    if len(table):
        lines.append(f"\n## {min(SAMPLE_ROWS, len(table))} contoh baris")
        sample = table.iloc[:SAMPLE_ROWS, :MAX_COLUMNS].apply(
            lambda col: col.map(lambda v: _short(v) if pd.notna(v) else "")
        )
        lines.append(sample.to_csv(index=False).strip())
    return "\n".join(lines)
