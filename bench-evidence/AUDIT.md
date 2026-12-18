# Datavault v16.65.0 audit evidence

Date: 2026-12-17  
Scope: Data Import, native/list/report/legacy exports, custom search exports, permission boundaries, and the Propan `BadZipFile` investigation.

## Evidence labels

- **verified by source**: inspected in the local v16.65.0 source mirror or the exact upstream source; this is not a deployed-site execution result.
- **verified by test**: passed in the local isolated/standalone test environment; this is not a real Frappe/Bench integration result.
- **needs Bench evidence**: requires the Propan/deployed site, its File records, and/or a real Desk upload.

## Local implementation and test result

**verified by test** — From `/home/user/Datavault`:

```text
python -m pytest datavault/tests -q
114 passed, 23 skipped, 68 subtests passed

python -m unittest discover -s datavault/tests -t .
Ran 137 tests
OK (skipped=23)

ruff check datavault
python -m compileall -q datavault
git diff --check
```

All three checks completed successfully. The skipped tests are the tests that require a configured Frappe site; they are not evidence of deployed behavior.

**verified by test** — Confirmed fixes and regressions in this pass:

- `datavault/import_runtime.py`: local console files are read as bytes; XLS/XLSX integral numeric cells are normalized before Frappe stringification; CSV delimiter handling follows Frappe's candidates; the internal CLI `import_file` is no longer exposed as a new HTTP endpoint.
- `datavault/import_utils.py`: CSV whitespace is preserved, numeric spreadsheet cells do not acquire a spurious `.0`, and generic `ID/name` is distinguished from explicit `Entry ID`.
- `datavault/native_report_export.py`: serialized `ignore_permissions`, `ignore_user_permissions`, `user`, and `join` parameters are removed at the query boundary; unrecognized specialized link/target projections are dropped instead of reaching the native query.
- `datavault/api/values.py`: public raw-value lookup remains fail-closed for field read permission even with `return_value=False`; the separate internal Entry-save name-only lookup remains available without returning plaintext.
- `datavault/export_utils.py`: CSV uses the same formula-trigger escaping and nonnumeric quoting as Frappe's `UnicodeWriter`; XLSX string cells are forced to literal strings and illegal XML controls are removed.

**verified by source** — Frappe v16.65.0 automatically maps its generic `ID`/`name` header to `name` even when a custom import provider supplies a schema. Datavault therefore requires an explicit `Entry ID` for updates/upserts. Matching `ID` and `Entry ID` values remain valid for native template round trips; generic-only or conflicting IDs produce a row error.

**verified by source** — Frappe's native `make_xlsx` uses `write_string` for formula-trigger strings. No additional native XLSX writer patch was made.

**verified by source — remaining integration boundary** — Frappe's internal `data_import.export_csv` imports `frappe.core.doctype.data_export.exporter.export_data` directly. The HTTP whitelist override does not intercept that direct internal call. No speculative global monkeypatch was added; this path needs real-Frappe integration review.

## Propan `BadZipFile`: current conclusion

**needs Bench evidence — the root cause is not determined.** Prior local inspection found invalid ZIP/container bytes associated with File `b206ac4597` (`propan.xlsx`), but invalid bytes alone do not establish whether the original file, the upload route, or a reused blob introduced them. No Propan artifact or Bench executable is available in this workspace, so no deployed behavior is claimed.

The following checks are read-only with respect to the site database and File records. The byte-inspection script writes only temporary local files for `unzip -t`; it does not call `save`, `insert`, `commit`, or upload anything.

### 1. Read the File record and look for a shared blob

Replace `SITE` with the actual Propan site name. Keep `FILE_ID=b206ac4597` if that is the File ID in the traceback.

```bash
export SITE='actual-propan-site'
export FILE_ID='b206ac4597'

bench --site "$SITE" mariadb -e "
SELECT name, file_name, file_url, is_private, file_size, content_hash,
       attached_to_doctype, attached_to_name, creation
FROM tabFile
WHERE name = '$FILE_ID';
"

bench --site "$SITE" mariadb -e "
SELECT name, file_name, file_url, file_size, content_hash,
       attached_to_doctype, attached_to_name, creation
FROM tabFile
WHERE file_url = (SELECT file_url FROM tabFile WHERE name = '$FILE_ID')
   OR content_hash = (SELECT content_hash FROM tabFile WHERE name = '$FILE_ID')
ORDER BY creation;
"
```

**needs Bench evidence** — A shared `file_url` is evidence of a reused local blob; a shared non-NULL `content_hash` is a lead, not by itself proof, because identical files can have identical hashes. Inspect the File creation/copy metadata and upload logs before choosing a route.

### 2. Compare the File content, disk bytes, size, hashes, `PK`, and `unzip -t`

Run this through the Bench Python console. It uses the correct v16.65.0 `get_content_hash` import path and prints no file contents.

```bash
bench --site "$SITE" console <<'PY'
import frappe
import hashlib
import json
import os
import subprocess
import tempfile
from frappe.core.doctype.file.utils import get_content_hash

file_id = "b206ac4597"  # replace only if the traceback names another File
file_doc = frappe.get_doc("File", file_id)
content = file_doc.get_content()
raw = content if isinstance(content, bytes) else content.encode("utf-8")
record_hash = frappe.db.get_value("File", file_id, "content_hash")

try:
    disk_path = file_doc.get_full_path()
except Exception as exc:
    disk_path = None
    disk_error = type(exc).__name__
else:
    disk_error = None

disk_raw = None
if disk_path and os.path.isfile(disk_path):
    with open(disk_path, "rb") as handle:
        disk_raw = handle.read()

def inspect(label, payload):
    with tempfile.NamedTemporaryFile(suffix=".xlsx") as temporary:
        temporary.write(payload)
        temporary.flush()
        result = subprocess.run(
            ["unzip", "-t", temporary.name],
            text=True,
            capture_output=True,
        )
    return {
        "label": label,
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "md5": get_content_hash(payload),
        "prefix_hex": payload[:16].hex(),
        "pk_signature": payload.startswith(b"PK"),
        "unzip_exit_code": result.returncode,
        "unzip_output": (result.stdout + result.stderr).strip(),
    }

report = {
    "file_id": file_id,
    "file_name": file_doc.file_name,
    "file_url": file_doc.file_url,
    "is_private": file_doc.is_private,
    "record_file_size": file_doc.file_size,
    "record_content_hash": record_hash,
    "api_content_type": type(content).__name__,
    "disk_path": disk_path,
    "disk_error": disk_error,
    "api_content": inspect("File.get_content()", raw),
}
if disk_raw is not None:
    report["disk_content"] = inspect("disk", disk_raw)
    report["api_and_disk_identical"] = raw == disk_raw
report["record_hash_matches_api_md5"] = record_hash == get_content_hash(raw)
print(json.dumps(report, indent=2))
PY
```

**needs Bench evidence** — Interpret the result as follows:

- Original disk bytes valid and File/API bytes invalid with different hashes: investigate the upload/chunk route; do not blame the original file.
- Original and File bytes identical and invalid: the invalid container predates or was stored by the File route; inspect the original upload source.
- File/API bytes differ from the original but share a `file_url` or hash with another File record: investigate reused-blob/copy behavior.
- `get_content()` returns text rather than bytes: do not treat a re-encoded string as proof of the original bytes; use the raw disk path or the upload request/body evidence.

## Fresh valid XLSX control

**verified by test** — A new synthetic workbook was generated at:

```text
/home/user/Datavault/bench-evidence/Datavault Entry known-good 20261217-96a51890.xlsx
```

Local metadata (`bench-evidence/known-good-metadata.json`):

```text
size:       5027 bytes
SHA256:     9fa6ec2a739b142d864a0efaa8644abe37ff0631b9fdf7def4f2855a5e2f9ac9
MD5:        c385a74dac55164deb44a1b7d5044bc6
prefix_hex: 504b0304140000000800367e925d46c7
PK:         true
unzip -t:   exit 0, no errors detected
```

The workbook has blank generic `ID` and `Entry ID` cells for an insert, three valid rows, a numeric phone cell read as `123`, a literal string password `"123.0"`, preserved password whitespace, and a literal string password `=1+1`. Openpyxl reports the last password cell as `data_type="s"`; standalone Datavault row analysis reports no errors for all three rows.

**needs Bench evidence — Desk upload/import has not been run.** On the deployed site:

1. Copy/download the workbook above to the Bench host or upload it through **Datavault Entry → Import Excel / Data Import** as an authorized user.
2. Choose **Insert New Records** and inspect the preview. Confirm blank generic ID and Entry ID are not treated as update targets, and all three rows are valid.
3. Start the import and verify the resulting values: phone `123` (not `123.0`), literal password `"123.0"`, preserved whitespace, and literal `=1+1`.
4. Record the new File ID, then run the File-record and byte/`PK`/`unzip -t` checks above for that new File. Compare its bytes with the original workbook hash.
5. If it fails, preserve the new File ID and the original workbook hash so the original/upload/reused-blob comparison can be completed without guessing.

## Remaining Bench checks

- Run the Propan File SQL, raw-byte, hash, `PK`, and `unzip -t` checks for `b206ac4597` and the original file; compare shared `file_url`/hash records and upload/chunk logs.
- Upload the fresh workbook through Desk and verify the preview, imported values, and new File record.
- Run real-Frappe integration tests for XLSX/XLS/CSV/Google Sheets imports, native/list/report/legacy exports, and restricted DocType/permlevel/record permissions; local stubs do not prove deployed behavior.
- Review the direct internal `data_import.export_csv` path separately; the HTTP override does not cover it.
