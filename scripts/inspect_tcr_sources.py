from __future__ import annotations

import csv
import hashlib
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from openpyxl import load_workbook


ROOT = Path(r"D:\AAA课题")
RAW = ROOT / "data" / "raw"
EXTRACTED = ROOT / "data" / "extracted"
OUT = ROOT / "data" / "inventory"
OUT.mkdir(parents=True, exist_ok=True)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def workbook_info(path: Path) -> dict:
    workbook = load_workbook(path, read_only=True, data_only=True)
    sheets = []
    for sheet in workbook.worksheets:
        rows = sheet.iter_rows(values_only=True)
        header = next(rows, ())
        count = sum(1 for _ in rows)
        sheets.append(
            {
                "sheet": sheet.title,
                "row_count_excluding_header": count,
                "column_count": len(header),
                "columns": [str(value) if value is not None else "" for value in header],
            }
        )
    workbook.close()
    return {"path": str(path), "type": "xlsx", "sheets": sheets}


def text_info(path: Path) -> dict:
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        reader = csv.reader(handle, delimiter="\t")
        header = next(reader, [])
        count = sum(1 for _ in reader)
    return {
        "path": str(path),
        "type": "tsv",
        "row_count_excluding_header": count,
        "column_count": len(header),
        "columns": header,
    }


def zip_info(path: Path) -> dict:
    with zipfile.ZipFile(path) as archive:
        members = [item.filename for item in archive.infolist()]
    return {"path": str(path), "type": "zip", "member_count": len(members), "members": members}


records = []
for path in sorted(RAW.glob("*")):
    if path.is_file():
        entry = {
            "name": path.name,
            "path": str(path),
            "size_bytes": path.stat().st_size,
            "sha256": sha256(path),
        }
        if path.suffix.lower() == ".xlsx":
            entry.update(workbook_info(path))
        elif path.suffix.lower() == ".zip":
            entry.update(zip_info(path))
        elif path.suffix.lower() == ".json":
            entry.update({"type": "json"})
        records.append(entry)

for path in sorted(RAW.glob("TRAIT/*.zip")):
    entry = {
        "name": path.name,
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "sha256": sha256(path),
    }
    entry.update(zip_info(path))
    records.append(entry)

for path in sorted(EXTRACTED.rglob("*.xlsx")):
    entry = {
        "name": path.name,
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "sha256": sha256(path),
    }
    entry.update(workbook_info(path))
    records.append(entry)

for path in sorted(EXTRACTED.glob("TRAIT/*.txt")):
    entry = {
        "name": path.name,
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "sha256": sha256(path),
    }
    entry.update(text_info(path))
    records.append(entry)

vdjdb = next(EXTRACTED.glob("vdjdb-2026-06-03/**/vdjdb_full.txt"))
entry = {
    "name": vdjdb.name,
    "path": str(vdjdb),
    "size_bytes": vdjdb.stat().st_size,
    "sha256": sha256(vdjdb),
}
entry.update(text_info(vdjdb))
records.append(entry)

manifest = {
    "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    "sources": records,
    "collection_notes": [
        "Files in data/raw are preserved as downloaded.",
        "Counts are structural counts and do not represent unique biological observations.",
        "No binding or functional reclassification was performed in this step.",
    ],
}
(OUT / "source_inventory.json").write_text(
    json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
)

with (OUT / "source_inventory.csv").open("w", encoding="utf-8-sig", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["name", "type", "path", "size_bytes", "sha256", "row_count", "column_count", "sheet"])
    for source in records:
        if "sheets" in source:
            for sheet in source["sheets"]:
                writer.writerow(
                    [
                        source["name"],
                        source["type"],
                        source["path"],
                        source["size_bytes"],
                        source["sha256"],
                        sheet["row_count_excluding_header"],
                        sheet["column_count"],
                        sheet["sheet"],
                    ]
                )
        else:
            writer.writerow(
                [
                    source["name"],
                    source["type"],
                    source["path"],
                    source["size_bytes"],
                    source["sha256"],
                    source.get("row_count_excluding_header", ""),
                    source.get("column_count", ""),
                    "",
                ]
            )

print(json.dumps(manifest, ensure_ascii=False, indent=2))
