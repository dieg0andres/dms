---
name: integrate-dms
description: Coordinate parallel DMS development on the Mac. Review task handoffs, reconcile Git and Django migration conflicts, merge a selected worktree into local master, verify the result and clean up finished tasks. Use for local integration, including before a requested release.
---

# Integrate one DMS task

Follow [AGENTS.md](../../../AGENTS.md) for task ownership and handoff. Keep
the main checkout on `master`. A status or review request ends with findings.
A local integration grants no permission to publish, deploy, restart or change
production data. Use [deploy-dms](../deploy-dms/SKILL.md) for those releases.

Treat the Mac master's `db.sqlite3` and `case-documents/` as one persistent
set of synthetic development data. New tasks normally start from a verified
copy of both. `./tools/task --empty short-name` is for fresh-install work.
The copies diverge immediately. Only code and migration files go through
Git. Never replace master with a task's database or documents.

## 1. Review the handoff

In the main Mac checkout activate `.venv`, unset `SQLITE_PATH`, and use the
short name from the handoff as `task`. Inspect only the selected task and
main checkout. Use the owner's reported commit, tests and migration notes.
Confirm ownership has passed to you before editing or retiring a task.

```sh
./tools/task
./tools/integrate status
git status --short --branch --untracked-files=all
folder=".worktrees/$task"
git -C "$folder" status --short --branch --untracked-files=all
base=$(git rev-parse HEAD)
tip=$(git -C "$folder" rev-parse HEAD)
git log --oneline "$base..$tip"
git diff --stat "$base...$tip"
```

Confirm `codex/$task`, the exact tip and the full diff are in scope.
A branch can contain unrelated commits. Exclude secrets, local databases
and private settings even if added explicitly. Never auto-stash, reset, force
cleanup or take over another agent's unfinished changes. For a local-only
review report the limits of cached remote information and stop here.
If a reservation is active, defer integration before fetching or editing.
Require both checkouts clean, on the expected branches, at the reviewed
hashes and free of pending Git operations before any merge.

## 2. Reconcile before advancing master

For integration verify the `github` remote is `dieg0andres/dms`. Fetch
`git fetch github master` and inspect `git rev-list --left-right --count
master...github/master`. Local-only commits can stay. Report divergence
before resolving it. If only behind, review incoming commits and
use `./tools/integrate start-release` to reserve an authorized update.
Review its database impact as below. With writes paused, require
`python tools/dev_data.py check` to pass on the current master. Reconfirm
both heads, then `git merge --ff-only --no-overwrite-ignore "$remote_sha"`
for the reviewed remote SHA. Recheck HEAD, run `python tools/dev_data.py migrate`
for the protected local migration step below and verify with `./tools/check`.
Finish the reservation and restart the review. Never merge a remote branch blindly.

- If the tip is already in master, report that and skip the merge. Do not
  infer the worktree is abandoned.
- Run `git merge-tree --write-tree "$base" "$tip"`. Inspect conflicts
  before editing and show overlapping changes to the user where a decision
  is needed. Keep conflict resolution in the task folder.
- If the task lacks newer master commits, integrate the reviewed base into
  the handed-off task after resolving any scope concerns. Use
  `git -C "$folder" merge --no-edit --no-overwrite-ignore "$base"`.
  Never rebase another agent's work. Review
  the resulting diff, record the new tip and rerun the task checks.

### Check Django dependencies as well as Git conflicts

Inspect changes on both sides since their common ancestor, including models,
migration files, dependencies, constraints and data conversions. Git can
merge two files cleanly while Django sees two leaf migrations for one app.

In the task folder activate its environment and unset `SQLITE_PATH`.
Verify the effective database is this folder's own SQLite file before
running any migration command. Run
`python manage.py makemigrations --check --dry-run` and
`python manage.py migrate --plan`. Resolve conflicts in the task on the Mac.
For independent branches a reviewed merge migration can join the leaves.
For overlapping schema or data operations decide the correct order first.
Never blindly run `makemigrations --merge`, fake migration history or rewrite
a migration already in use. Commit any fixes and repeat both checks until
the graph is consistent. Review and apply intended changes only to the
task's own disposable database. Test the combined result with `./tools/check`.
An up-to-date task can report an empty plan while master still needs the
new migrations. Review all incoming operations, including data conversions.
Test both populated and empty databases. Migrations must be safe to run
on separate copies without external effects. Resolve any risk of losing
records, fields or files before advancing master. Report local database
impact separately from production approval.

## 3. Reserve and merge

Return to the main checkout and recheck both hashes. Use the
[coordinator](../../../tools/integrate) one task at a time.

```sh
./tools/integrate start "$task"
```

Compare the printed master and task hashes with the reviewed pair. Keep the
printed token for this operation as `token`. If the reservation is busy, leave
it alone. If the hashes changed, finish your reservation and review again.
Pause edits to master's data while migrating. Allow space for a backup
and a temporary rehearsal copy. Only for the intended local integration run

```sh
./tools/integrate merge "$token"
```

The helper refuses stale or dirty checkouts, checks the task, refreshes
GitHub and checks the current master for invalid data or pending migrations.
It rechecks both heads, fast-forwards to the reviewed commit, confirms the
SHA and runs the [local migration helper](../../../tools/dev_data.py).

- With no pending operations it skips the backup and migration.
- With pending operations it prints the plan and retains a verified
  `prechange-*` backup of both parts. It rehearses on a temporary copy,
  then applies the migrations to master's existing database. It checks
  migration status, existing DMS record IDs, SQLite integrity, foreign
  keys and document references on both runs. Check expected field values
  and file behavior separately, especially after a data migration.
- Require `./tools/check` to pass on clean master at the reserved SHA.
  Record that hash, applied migrations and any retained backup path.

If a check fails, inspect HEAD first. Before a fast-forward, leave master
alone. After a fast-forward, do **not** merge again. A failed rehearsal
leaves the database unmigrated. A failed live migration can leave partial
changes. Preserve the backup, worktree and live pair. Keep writes paused,
verify local paths, review `python manage.py migrate --plan` and inspect
what actually ran. Never restore, reset, fake history or retry blindly.
For a reviewed recovery with pending operations, use
`python tools/dev_data.py migrate` under the reservation. Verify the
result against the original backup and rerun `./tools/check` on that SHA.
For code corrections use an isolated task. Never publish, clean up or
claim success after a failed check.

## 4. Retire only completed work and release the reservation

After verifying the merge, clean up the selected task only if finished and
handed off. Reconfirm branch, exact tip, ancestry, no active preview or owner,
and clean tracked and untracked state. Inspect ignored paths with
`git -C "$folder" status --short --ignored`. Git can remove ignored files.
Confirm the task copy and its experiments are disposable. Preserve wanted
fixtures, files and paired backups outside the retiring worktree first.
Any requested import into master is separate work. Leave uncertain or
active worktrees for review. Never sweep every merged branch.

```sh
git worktree remove "$folder" && git branch -d "codex/$task"
```

Release your own reservation with `./tools/integrate finish "$token"`
on completion or a safe stop, including a failed check. Check
`./tools/integrate status`. Report the task, starting and resulting hashes,
tests, migrations, cleanup and any follow-up. For another task start over
against the new master. Hand off to deployment only if requested.

### Interrupted coordination

Reservations in the main checkout's `.git/dms-integration` persist across
shells. Check status, owner activity, Git state and any in-flight release
before proceeding. Time alone never proves a reservation stale. If its owner
confirms the operation ended or it is demonstrably abandoned, recover its
token from that local file and use `finish`. Never delete or overwrite the
lock. It coordinates participating agents and cannot prevent manual Git use.
