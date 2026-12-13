"""
Edit data lewat chat: terapkan rumus gaya Excel ke satu kolom / beberapa kolom.

Perintah (dibuat AI, diperlakukan sebagai input TIDAK tepercaya):
  {"sheet": "Data", "edits": [
      {"formula": "=UPPER(B{row})", "column": "B"},                       # timpa kolom B
      {"formula": "=C{row}*D{row}", "column": null, "header": "Total"}    # kolom baru
  ]}
{row} = nomor baris Excel (1-based). Fungsi yang didukung mengikuti lib/cell_formula.py.

  preview(file_id, command) -> ringkasan + contoh sebelum/sesudah, TIDAK mengubah data
  apply(file_id, command)   -> simpan ke working copy (file asli tetap utuh)
"""
import time

import pandas as pd

from lib import cell_formula, db
from lib.data_readme import _find_header
from lib.excel_engine import _get_columns, _idx_to_letters, _letters_to_idx, _user_formulas

MAX_EDITS = 10
MAX_SECONDS = 25          # fungsi Vercel dibatasi 60 detik
SAMPLE_SIZE = 5
ERROR_CODES = ("#DIV/0!", "#N/A", "#NAME?", "#NUM!", "#REF!", "#VALUE!")


def _blank(v):
    return v is None or v == "" or v != v


def _load(file_id, command):
    if not isinstance(command, dict):
        raise ValueError("Perintah edit tidak valid.")
    sheet = str(command.get("sheet") or "")
    edits = command.get("edits")
    if not isinstance(edits, list) or not 0 < len(edits) <= MAX_EDITS:
        raise ValueError(f"Perintah edit harus berisi 1 sampai {MAX_EDITS} perubahan.")
    records = db.get_sheet(file_id, sheet, version="working")
    if records is None:
        raise ValueError("Sheet tidak ditemukan")
    return sheet, edits, records, list(_get_columns(file_id, sheet))


def _compute(records, columns, edits):
    """Hitung semua perubahan dari data SEBELUM diubah. Return daftar rencana per kolom."""
    head = pd.DataFrame(records[:10]).replace(r"^\s*$", None, regex=True)
    header = _find_header(head)
    first = 0 if header is None else header + 1
    source = cell_formula.Sheet(records, {})
    started, plans, used, new_count = time.time(), [], set(), 0

    for edit in edits:
        template = str((edit or {}).get("formula") or "").strip()
        letter = str(edit.get("column") or "").strip().upper()
        if letter:
            if letter not in columns:
                raise ValueError(f"Kolom {letter} tidak ada di sheet ini")
            col = _letters_to_idx(letter)
        else:
            col = len(columns) + new_count
            new_count += 1
            letter = _idx_to_letters(col)
        if col in used:
            raise ValueError(f"Kolom {letter} diubah dua kali dalam satu perintah.")
        used.add(col)

        try:  # cek sintaks, fungsi, dan jumlah argumen sebelum memproses semua baris
            cell_formula.check(template.replace("{row}", str(first + 1)), records, {}, len(records))
        except cell_formula.FormulaSyntaxError as e:
            raise ValueError(str(e))

        values, errors = {}, 0
        for r in range(first, len(records)):
            if r % 200 == 0 and time.time() - started > MAX_SECONDS:
                raise ValueError("Rumus terlalu berat untuk data sebesar ini. Hindari rumus yang membaca seluruh kolom di tiap baris.")
            if all(_blank(v) for v in records[r]):
                continue
            ast = cell_formula.parse(template.replace("{row}", str(r + 1)))
            try:
                value = cell_formula._clean(cell_formula._scalar(cell_formula._eval(ast, source)))
            except cell_formula.XlError as e:
                value = e.code
            except RecursionError:
                value = "#REF!"
            old = records[r][col] if col < len(records[r]) else None
            if _blank(value) and _blank(old):
                continue
            if not _blank(old) and str(value) == str(old):
                continue  # tidak berubah: pertahankan tipe aslinya
            errors += value in ERROR_CODES
            values[r] = value

        if values and errors == len(values):
            raise ValueError(f"Semua hasil rumus {template} galat ({next(iter(values.values()))}). Rumus tidak cocok untuk data ini.")
        is_new = col >= len(columns)
        title = str(edit.get("header") or "").strip()[:100]
        if is_new and header is not None:
            values[header] = title or f"Kolom {letter}"
        changed = [r for r in values if r != header]
        plans.append({
            "col": col, "column": letter, "formula": template, "new": is_new, "values": values,
            "title": title or (str(records[header][col]) if header is not None and col < len(records[header]) else letter),
            "changed": len(changed), "errors": errors,
            "samples": [
                {"row": r + 1,
                 "before": "" if col >= len(records[r]) or _blank(records[r][col]) else str(records[r][col])[:80],
                 "after": "" if _blank(values[r]) else str(values[r])[:80]}
                for r in changed[:SAMPLE_SIZE]
            ],
        })
    return plans


def _summary(sheet, plans):
    keys = ("column", "title", "formula", "new", "changed", "errors", "samples")
    return {"sheet": sheet, "edits": [{k: p[k] for k in keys} for p in plans]}


def preview(file_id, command):
    sheet, edits, records, columns = _load(file_id, command)
    return _summary(sheet, _compute(records, columns, edits))


def apply(file_id, command):
    sheet, edits, records, columns = _load(file_id, command)
    plans = _compute(records, columns, edits)

    width = max([len(columns)] + [p["col"] + 1 for p in plans])
    columns = [_idx_to_letters(i) for i in range(width)]
    for row in records:
        row.extend([None] * (width - len(row)))

    formula_cells = db.get_formula_info(file_id, sheet)[1]
    for plan in plans:
        for r, value in plan["values"].items():
            records[r][plan["col"]] = value
            # sel yang ditimpa tidak lagi punya rumus
            cells = formula_cells.get(str(r))
            if cells is not None:
                cells.pop(plan["column"], None)
                if not cells:
                    del formula_cells[str(r)]

    # rumus isian user di sel lain dihitung ulang
    for (r, c), v in cell_formula.evaluate_all(records, _user_formulas(formula_cells)).items():
        records[r][c] = v

    db.update_working_data(file_id, sheet, records, columns)
    db.update_formula_cells(file_id, sheet, formula_cells)
    return {**_summary(sheet, plans), "columns": columns, "row_count": len(records)}
