# Tasks

## 1. Review the adoption record

- [x] 1.1 Confirm that the six capability names in the proposal match the inventory introduced at `a9a3a60` and that each has exactly one delta.
- [x] 1.2 Trace each design decision to the documentation at `8dbdd60`. Check the distinction between ordinary recovery, migration retry, rollback and full restore.
- [x] 1.3 Confirm that the record distinguishes documented security and VM coverage from evidence of actual runtime behavior.

## 2. Establish that the baseline is already synchronized

- [x] 2.1 Compare the purposes, requirements and scenarios in all six deltas with the canonical files, allowing only the document title and the ADDED section heading to differ.
- [x] 2.2 Review the eight editorial revisions against `a9a3a60` for equivalent guarantees. Confirm the other three canonical files are unchanged. Record the reviewed canonical file hashes before archival and stop on unexpected differences.
- [x] 2.3 Require strict OpenSpec validation to pass for the change with all six deltas and for every canonical spec.

## 3. Prepare for archival

- [x] 3.1 Confirm that only the retrospective artifacts and reviewed editorial revisions are included, with no application, configuration or CI changes.
- [x] 3.2 Confirm support for archival with spec updates skipped (`--skip-specs`) and validation enabled. Stop if the archive cannot retain all six deltas without rewriting the canonical files.

After archival, compare all six canonical files with their recorded pre-archive hashes and confirm that BB lists the archived change in the intended environment. Stop before publication on any mismatch and preserve intervening edits.
