# Datavault v16.65.0 audit evidence

Date: 2026-12-18
Scope: Data Import, native/list/report/legacy exports, custom search exports, permission boundaries, and the Propan `BadZipFile` investigation.

## Evidence labels

- **verified by source**: inspected in the local v16.65.0 source mirror or the exact upstream source; this is not a deployed-site execution result.
- **verified by test**: passed in the local isolated/standalone test environment; this is not a real Frappe/Bench integration result.
- **needs Bench evidence**: requires the Propan/deployed site, its File records, and/or a real Desk upload.

## Framework source and local test result

**verified by source** — Exact Frappe source was cloned from tag `v16.65.0`, commit `314dec450f578db4f4cd1987b152563648b32010`, into `/tmp/frappe-v16.65.0` for this audit. The clone is an inspection copy only; it is not part of the Datavault repository or a Bench site.

**verified by test** — From `/home/user/Datavault`, using an isolated Python 3.11 virtual environment with pytest, Ruff, and openpyxl installed (the app declares Python `>=3.14`; Frappe/site integration was unavailable):

```text
.venv/bin/python -m pytest datavault/tests -q
114 passed, 25 skipped, 68 subtests passed

.venv/bin/python -m unittest discover -s datavault/tests -t .
Ran 139 tests
OK (skipped=25)

.venv/bin/ruff check datavault
All checks passed!

.venv/bin/python -m compileall -q datavault
exit 0
```

The skipped tests require a configured Frappe site; they are not evidence of deployed behavior. `git diff --check` is also required after the final edits.

**verified by test** — Confirmed fixes and regressions in this pass:

- `datavault/import_runtime.py`: local console files are read as bytes; XLS/XLSX integral numeric cells are normalized before Frappe stringification; CSV delimiter handling follows Frappe's candidates; the internal CLI `import_file` is no longer exposed as a new HTTP endpoint.
- `datavault/import_utils.py`: CSV whitespace is preserved, numeric spreadsheet cells do not acquire a spurious `.0`, generic `ID/name` is distinguished from explicit `Entry ID`, and Frappe's internal `__unsaved` marker is ignored rather than rejected as an unsupported spreadsheet column.
- `datavault/native_report_export.py`: serialized `ignore_permissions`, `ignore_user_permissions`, `user`, and `join` parameters are removed at the query boundary; unrecognized specialized link/target projections are dropped instead of reaching the native query.
- `datavault/api/values.py`: public raw-value lookup remains fail-closed for field read permission even with `return_value=False`; the separate internal Entry-save name-only lookup remains available without returning plaintext.
- `datavault/export_utils.py`: CSV uses the same formula-trigger escaping and nonnumeric quoting as Frappe's `UnicodeWriter`; XLSX string cells are forced to literal strings and illegal XML controls are removed. XLSX sheet XML stores carriage returns as numeric character references so the parser round-trip does not normalize a leading `\r` formula trigger to `\n`.

**verified by source** — Frappe v16.65.0 automatically maps its generic `ID`/`name` header to `name` even when a custom import provider supplies a schema. Datavault therefore requires an explicit `Entry ID` for updates/upserts. Matching `ID` and `Entry ID` values remain valid for native template round trips; generic-only or conflicting IDs produce a row error.

**verified by source** — Frappe's native `make_xlsx` uses `write_string` for formula-trigger strings. No additional native XLSX writer patch was made.

## v16.65.0 import/export path audit

**verified by source** — In the exact source checkout:

- `File.get_content()` returns in-memory content for new File docs or reads the file URL path as bytes. `handler.upload_file()` writes request stream bytes into a temporary file, reassembles chunks using supplied offsets/size, then passes the bytes into a `File` doc. `File.save_file()` hashes those bytes and may reuse an existing `File.file_url` only when the stored content hash and private/public scope match and the target file exists. A hash matching the DB therefore confirms internal consistency of persisted bytes, not whether the original file or upload/reuse path first supplied them.
- `ImportFile.get_data_from_template_file()` gets extension from the attached File name and reads `File.get_content()`. `read_content()` selects CSV, XLSX, or XLS parsing by extension; Google Sheets is downloaded as CSV. XLSX parsing passes those bytes to openpyxl, so `BadZipFile` is consistent with malformed bytes but does not identify their provenance. Datavault provider validation runs after the parser.
- Frappe's generic ID field has fieldname `name` and label `ID`; the custom provider separately exposes Entry ID. Datavault rejects a generic-only ID as an update target and requires explicit Entry ID for update/upsert, avoiding ambiguity.
- Datavault's import adapter routes XLS/XLSX through Frappe's native readers, Google Sheets through its native CSV fetch, and CSV through a reader that preserves whitespace and reverses Frappe's apostrophe formula marker. The console-file override reads local files in binary mode. Integral spreadsheet floats are normalized before row stringification.
- Template exports use the overridden native Import Exporter; list CSV uses Frappe's `UnicodeWriter`; report exports use the reportview override; the legacy Data Export endpoint uses the legacy exporter; custom search JSON/CSV/XLSX serialization uses the app's export utilities. The native/list/legacy and custom paths preserve opaque Entry ID separately from resolved value columns and resolve values only after read permissions. Report projections and raw SQL search use both Entry Link field permission and specialized value field permission; inaccessible values fail closed/are omitted.
- Frappe's CLI `data_import.export_csv()` imports the legacy export function directly instead of dispatching through the whitelisted-method override. It is not the browser Data Import template or list/report export endpoint. No monkeypatch was added; only a real-Frappe CLI fixture/import round trip can confirm whether that separate command is relevant to the user's workflow.

**verified by test** — Two existing XLSX round-trip regressions initially failed because XML parsers normalize a literal carriage return to line feed; the serializer now emits `&#13;` in worksheet XML. Both tests pass with the remaining suite.

**verified by source — remaining integration boundary** — Frappe's internal `data_import.export_csv` imports `frappe.core.doctype.data_export.exporter.export_data` directly. The HTTP whitelist override does not intercept that direct internal call. No speculative global monkeypatch was added; this path needs real-Frappe integration review.

## Additional Bench findings: known-good Desk import and `__unsaved`

**verified by test** — The exact known-good control workbook (`Datavault Entry known-good 20261217-96a51890.xlsx`) was copied to Bench Downloads and uploaded through Desk. File `b02fb983c3` was created at `/private/files/Datavault Entry known-good 20261217-96a51890.xlsx`, size 5,027 bytes, with the expected MD5 `c385a74dac55164deb44a1b7d5044bc6`. The Desk preview parsed its three data rows and displayed the inferred combination types. This confirms that the tested Desk upload and XLSX parser path accepts this valid workbook; it does not prove the provenance of the earlier invalid files.

**verified by test** — Starting that sample import produced 3 failures, 0 inserts, with each row rejected for `Unsupported column: __unsaved`. The traceback shows Frappe's import pipeline passed this framework metadata key into the Datavault provider row mapping. The previous analyzer ignored `__islocal` but not `__unsaved`.

**verified by test** — Fixed by adding `__unsaved` to the known non-importable framework metadata headers in `datavault/import_utils.py`. Added standalone row-analysis regression coverage and a Bench integration regression for `DatavaultEntryImportProvider.import_row`. The local standalone test passes; the real Bench integration regression still needs a rerun on the site.

**needs Bench evidence** — Re-run `bench --site site1.local run-tests --app datavault` and retry the three-row control import only if you want to verify the new provider integration behavior on the deployed site. The user previously reported 0 inserted, 0 skipped, 3 failed before this fix; do not treat that run as evidence the fix has been deployed.

## Propan `BadZipFile`: current conclusion

**verified by test** — On the user's Frappe 16.65.0 site, File `b206ac4597` (`propan.xlsx`) is 6,184 bytes; the on-disk SHA-256 is `7c17e47b9503876dda5d61aa35109bb4c9d4be973ce2a5e70fc84ea995fec4db`, and its on-disk MD5 matches the File record (`bdecd4b85cf55dbd42925963f7ed952d`). `File.get_content()` matches disk, the prefix begins `PK`, and `unzip -t` exits 9 with no end-of-central-directory record. The stored file is invalid XLSX data.

**verified by test** — The separate invalid `Datavault Entry.xlsx` is 10,123 bytes; its disk bytes match `File.get_content()` and its current File hash, but `unzip -t` also exits 9. Four File records share that file URL and the records contain two different historical content hashes; the current bytes match the newer hash. A previously named known-good File record (`6a97cbe374`) pointed to a missing disk path.

**verified by test** — The 5,027-byte control workbook uploaded through Desk with its expected content hash and successfully parsed in preview. This demonstrates that the tested Desk upload and parser path handled that valid control file.

**needs Bench evidence** — The original `propan.xlsx` source bytes are not available for comparison. Therefore the specific cause of its invalid contents (invalid before upload versus changed during its historical upload/storage) remains undetermined. The successful control upload does not prove the historical upload route never failed; it shows the route worked for this fresh valid control.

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

**verified by test** — The 5,027-byte control was uploaded through Desk as File `b02fb983c3` with the expected MD5, and the preview parsed three data rows. The subsequent import attempt failed all three rows because Frappe supplied `__unsaved`, which the provider originally classified as unsupported. The current branch now ignores that framework marker and has both standalone and Frappe integration regression tests.

**needs Bench evidence** — After pulling the fix to the site, rerun the app tests and retry the control import if you want to verify the integration fix in Bench. Check the resulting values (phone `123`, literal password `"123.0"`, preserved password whitespace, and literal `=1+1`). The sample workbook adds test entries if the Import button completes; only run it if those sample records are acceptable on that site.

## Remaining Bench checks

- Pull the latest `arena/192e74e9-datavault` branch to the Bench app checkout, then rerun `bench --site site1.local run-tests --app datavault`. Confirm the new `__unsaved` provider integration test passes.
- If appropriate for the site, retry the 3-row known-good import and confirm values and successful Insert count.
- The original Propan workbook is unavailable on the Bench host. If it becomes available on the original client machine, compare its size/SHA/ZIP validity with the stored copy; otherwise provenance of those historical bytes remains unknown.
- Run real-Frappe integration tests for XLSX/XLS/CSV/Google Sheets imports, native/list/report/legacy exports, and restricted DocType/permlevel/record permissions; local stubs do not prove deployed behavior.
- Review the direct internal `data_import.export_csv` path separately; the HTTP override does not cover it.
