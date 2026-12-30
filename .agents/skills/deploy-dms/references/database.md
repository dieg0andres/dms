# Approved DMS database changes

Use only after the [release assessment](../SKILL.md#2-assess-the-whole-production-release-before-publishing)
and approval for this release's exact operations, including downtime when needed.
The normal [deploy script](../../../../ops/deploy) proceeds to static collection
and restart when Django sees no pending migrations. It cannot detect one-time
data work. This staging procedure requires a side-effect-free install and
Django startup.

## Track backups for one deployment

In the verified VPS Bash session, initialize `dms_snapshots=()` once per
attempt before any backup. Use the [backup command](#back-up-immediately-before-the-first-write)
for every snapshot. Take any extra online copy from the verified original
checkout before pausing DMS. Take the final one from the staged checkout.
Keep the same shell through final verification. A retry starts with an
empty array, even for the same SHA. Never recover paths by searching the
server, guessing names or copying records from a previous run.

## Stage the approved code without starting it

Record the original SHA, affected writers and which services were running.
Follow the agreed maintenance plan. Pause incompatible writers before updating
the checkout. For an approved app pause use `systemctl stop dms.service` and
verify it stopped. Leave the private proxy and unrelated services running.

Use the preparation steps from `ops/deploy` in the verified VPS checkout,
stopping before static collection and restart. Set `before` and `sha` to the
recorded full VPS and tested Mac hashes. Reconfirm the remote and inspect
any changes to the deployment script first. Require each step to succeed.

```bash
(
  set -eu
  test -f /etc/dms.env
  test "$(git branch --show-current)" = master
  changes=$(git status --porcelain --untracked-files=all)
  test -z "$changes"
  test "$(git rev-parse HEAD)" = "$before"
  git fetch github master
  test "$(git rev-parse github/master)" = "$sha"
  git merge --ff-only "$sha"
  test "$(git rev-parse HEAD)" = "$sha"
  .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt
)
```

Recheck the [effective settings](hostinger.md#check-the-production-settings-and-baseline)
with the staged code. Run `./ops/manage check` and `./ops/manage migrate --plan`.
Read the whole output. Success alone can mean pending work. Compare dependencies,
order and effects with approval. Stop on unexpected or unrelated operations,
reassess and obtain approval for any changed scope. Never generate migrations
on the VPS, fake history or infer that an empty plan covers a backfill.

## Back up immediately before the first write

Confirm the release SHA, writer state, available space for both the database
and the full case-documents folder, and the approved plan. Account for the
SQLite writer reservation during copying in the maintenance plan. Do not
modify the document folder independently while the backup is running.
Use the [snapshot helper](../scripts/sqlite_snapshot.py) through the service
environment, from the staged checkout. An earlier online copy never replaces
this final backup. Capture each verified path and file identity in memory.

```bash
record=$(./ops/manage shell -v 0 -c '
from runpy import run_path
helper = run_path(".agents/skills/deploy-dms/scripts/sqlite_snapshot.py")
path = helper["snapshot"](helper["production_database"]())
info = path.stat()
print(path, f"{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}")') &&
  test -n "$record" &&
  dms_snapshots+=("$record") &&
  printf 'Verified DMS snapshot %s\n' "$record"
```

Require exit zero and record the printed verified directory. The helper
reserves the SQLite writer slot while copying the database through the
online backup API, including committed WAL data, and copying the entire
private document tree. It verifies file checksums, Django history, database
integrity, foreign keys and document paths and sizes. The final private
`/var/lib/dms/prechange-*` directory contains both `db.sqlite3` and
`case-documents/`. Before the first upload the latter can be empty.
Only a complete verified pair is usable. Stop on a failed copy or lock
failure. Keep the snapshot private on the VPS. Losing the disk would also
lose this local snapshot.

## Apply, check and return to deployment

- Only for a **nonempty, fully approved** plan run
  `./ops/manage migrate --noinput`. Skip it for data-only changes.
  Run only the agreed data commands in their approved order.
- Verify intended schema and data effects with read-only checks and aggregate
  counts. Require `./ops/manage migrate --check` to pass and
  `./ops/manage migrate --plan` to show no pending operations. Then run

```sh
./ops/manage shell -v 0 -c '
from runpy import run_path
run_path(".agents/skills/deploy-dms/scripts/sqlite_snapshot.py")["check_live"]()'
```

On success reconfirm the same clean SHA and GitHub tip. Return to
[step 4](../SKILL.md#4-deploy-once-and-verify) at `./ops/deploy "$sha"`
to complete checks, static collection, app restart and verification.
Do not repeat preparation or database writes.

On any failure stop. Report the last successful step, current plan, paused
writers, service health and snapshot path. Keep incompatible writers paused.
Never automatically reverse a migration or overwrite the database. For
separately approved recovery, verify a private isolated copy and matching
code first. Account for newer writes and preserve the current database with
its WAL, sidecars and document folder before restoring. Restore the database
and its matching document folder as a pair. Verify references and document
downloads on the isolated copy before considering live recovery.

## Clean up after verification

Run this automatically only at [step 5](../SKILL.md#5-finish-the-verified-release)
for a fully verified development deployment that applied migrations.
The development phase is independent of Django's `DEBUG` setting, which
must stay false on the VPS. Require `DEVELOPMENT_CLEANUP = True` and the
complete, original array from this attempt. If the session or any record
was lost, retain the copies and report why.

If any snapshot contains documents, retain the whole batch and report the
paths. These records identify only SQLite. Cleanup supports a database alone
or a database with an empty private document folder.

From the same verified checkout, run the
[cleanup script](../scripts/cleanup_verified.sh). It rechecks the tested
SHA, migrations and site, then passes only the recorded snapshots to the
service account. Never pass a wildcard or a list from an earlier release.

```bash
bash .agents/skills/deploy-dms/scripts/cleanup_verified.sh "${sha:?}" "${dms_snapshots[@]}"
```

Require exit zero, one removal per recorded path and a successful live
database check. On any error, stop and check which paths remain. Report
incomplete cleanup separately from deployment health. Leave remaining
copies alone. Never repeat a migration, restart, or broaden deletion to
fix cleanup.
