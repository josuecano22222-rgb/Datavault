# Release verification

What is on `main` is what was tested, tagged, released, and installed. This page is the evidence, and
every line of it can be re-run on any checkout — nothing here is a claim that only the author can
check. It exists because a released import change is trusted for its numbers, and a number nobody can
reproduce is a rumour.

## 2.6.1 — the release this page was written for

| fact | value |
| --- | --- |
| pull request | #24, state `MERGED` |
| merged by | `josuecano22222-rgb`, into `main` |
| merge commit | `e6739f3f1187508071410445895d523bb44f8b8e` |
| tag | `v2.6.1`, pointing at that commit |
| release | `v2.6.1` on GitHub, notes attached |
| CI on the merge commit | 10 of 10 checks `SUCCESS` — MariaDB 10.11, 11.4, 11.8; PostgreSQL 14, 16, 18; linter, source and JavaScript, dependency check, database compatibility |
| version in the tree | `datavault/__init__.py` → `__version__ = "2.6.1"` |
| head branch | deleted after the merge; its tree is `main`'s tree, file for file |

## Re-run the proof

```bash
# The pull request, its merge commit, and the checks that concluded on it.
gh pr view 24 --json state,mergedAt,mergeCommit,statusCheckRollup

# The tag and the branch are the same commit.
git rev-list -n 1 v2.6.1 && git rev-parse origin/main

# The merge lost nothing: the released tree is the branch's tree.
git diff --name-only e6739f3 <the branch head>        # prints nothing

# The suites on exactly that tree.
pytest datavault/tests -q           # 454 passed, 102 skipped, 1,133 subtests
node --test datavault/tests/js/*.test.mjs   # 66 passed
ruff check . && ruff format --check .        # clean
python3 scripts/build_arabic_catalog.py --check   # in sync, 741 rows
```

## On the site

```bash
bench --site <site> migrate          # 2.6.1 document, index, catalogue and Studio checks
bench --site <site> execute datavault.db_import.job_timeout_seconds --kwargs "{'rows': 1203022}"
# 172800 — the 48-hour budget for the artifact that died at 74%
```

`migrate` prints the app's own install report; on the reference site it read:

```
Datavault 2.6.1 on site1.local:
  standard documents: 19/19 present
  Studio app vault (/vault): installed
    page Import Cockpit (/import): published
    page Vault Home (/home): published
  search indexes: 12/12 present
  Arabic catalogue: present
```

## What would make this page wrong

A `MERGED` pull request whose tree differs from `main` would mean the merge dropped commits — the
`git diff` above is the check. A tag that does not point at the merge commit would mean the release
is not the code that was tested. A CI conclusion other than `SUCCESS` on that commit would mean the
badge is decorative. Each is one command, and each has been run for 2.6.0 and 2.6.1.

## Earlier releases in this line

- **2.6.0** — PR #23, merge commit `4a08fd8`, tag `v2.6.0`: the lane lookup cache, the light save, and
  the `Queued` artifact state.
- **2.5.3** — PR #22, merge commit `720752f`, tag `v2.5.3`: folder discovery that opens an artifact
  once, and a scan that stays inside one request.
