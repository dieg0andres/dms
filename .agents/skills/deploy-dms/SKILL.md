---
name: deploy-dms
description: Review, publish or deploy DMS from Mac master through GitHub to the Hostinger VPS. Use for DMS release readiness, production pushes, migration approval, SQLite backups during release and post-deploy checks.
---

# Deploy DMS to Hostinger

Follow [AGENTS.md](../../../AGENTS.md) and the [release instructions](../../../README.md#release).
For an existing-code start or restart use [restart-dms](../restart-dms/SKILL.md).

## Decide what the request authorizes

- A review, plan or skill edit authorizes no release. Keep a local review local.
- A GitHub-only push ends after verifying the remote commit. Skip the VPS.
- A request to push to production covers the normal GitHub publication of
  the approved DMS changes and the application restart within the deployment.
  Respect narrower instructions, including deployment of an already published SHA.
- Migrations and one-time data changes need specific approval. Installed unit,
  Nginx, OS, access and private configuration changes are separate work.
  A tool permission prompt grants no extra release scope.

Coordinate one integration or deployment at a time. Check each command's
result. Stop on an unexpected target, dirty checkout, divergence, unapproved
changes or failed check. Never auto-stash, force-push, reset, change remotes
or edit code on the VPS.

## 1. Identify and test the candidate on the Mac

From the main DMS checkout on `master`, verify the machine, clean status
(including untracked files) and `github` fetch and push URLs for
`dieg0andres/dms`. Keep credentials out of output.

```sh
./tools/task
git fetch github master
git rev-list --left-right --count master...github/master
git log --oneline github/master..master
```

Review **all** outgoing commits for scope. Report divergence. For an
authorized local merge or fast-forward use [integrate-dms](../integrate-dms/SKILL.md)
first and restart this review against the verified result. Leave other
tasks alone.

Activate `.venv`, unset `SQLITE_PATH` and run [./tools/check](../../../tools/check)
on the clean integrated commit. Reuse a passing result for the exact same
commit. Fix failures locally and retest. Record the full 40-character
`git rev-parse HEAD` as `sha`. Check any intended home page changes also
update the tests and [verification markers](../../../ops/verify-webapp).

For GitHub-only publication, review the outgoing diff for migration and
operational changes, report them as pending production review and go to
the Mac portion of step 3. Never claim a local check proved VPS readiness.

## 2. Assess the whole production release before publishing

From the MacBook Pro use [SSH over Tailscale](references/hostinger.md#routine-releases-from-the-macbook-pro)
for routine releases. Run `ssh -T dms-hostinger status` and verify the
target and baseline. Record the full VPS `HEAD` as `before`, `APP_PID` as
`app_pid` and `NGINX_PID` as `nginx_pid`. Keep these values for this release.
On the Mac require `git merge-base --is-ancestor "$before" "$sha"` to
succeed. Review `git diff "$before" "$sha"`, including already published
changes absent from production. Inspect deployment scripts, dependencies,
units and access changes. A fast-forward does not install service files.
If installation, imports or checks can write production data, stop before
those steps. Remove the side effects on the Mac or arrange a separately
approved plan with a verified backup before any such write.

Run `ssh -T dms-hostinger preflight` from the Mac. Check the entire result
against the recorded baseline. It includes the following read-only queries
on the current VPS code. Run them manually only for a verified console session.

```sh
./ops/manage showmigrations --list
./ops/manage migrate --plan
```

Compare that history with the candidate's models, migration dependencies,
replacements, SQL, data conversions, imports and backfills. Consider dependency
migrations and new writes at startup. The current plan cannot see unreleased
files. Determine the impact yourself. Never ask the user to classify it.

- **No database work.** Continue without a database question, manual
  backup or migration command that applies changes.
- **Migration or one-time data work.** Before publishing for deployment,
  explain the operations, affected data, risks, downtime, writers to pause,
  verification, recovery and whether step 5 will remove the backups.
  Obtain explicit approval for the database work.
  Honor approval already given for the same release and work.
- **Unclear or unexpected results.** Investigate before publishing or
  deploying. Stop if unresolved, including unrelated pending migrations.
  Approval cannot replace a reliable assessment.

## 3. Publish the tested commit

Run `./tools/integrate start-release` in the main checkout. If another
agent holds the reservation, wait for its owner. Keep the returned token
as `token` through verification. Reconfirm the clean branch, remote,
approved range and that the reserved master SHA equals the tested `sha`.
Stop and reassess on drift. Only for requested publication of unpublished
commits, use the full tested SHA as the source so a concurrent commit
cannot slip into the push.

```sh
test "$(git rev-parse HEAD)" = "${sha:?missing tested SHA}" &&
  git push github "${sha:?}:refs/heads/master"
```

Verify GitHub's SHA independently.

```sh
git ls-remote github refs/heads/master
```

Require the remote hash to equal `sha`. For a GitHub-only request, finish
the reservation, report the result and stop. For a deployment recheck the
VPS identity, branch, remote, clean tree, starting hash and live services
with `ssh -T dms-hostinger status`. Stop if anything drifted. If the VPS
is already at the tested SHA, verify the running release and investigate
any uncertainty about an interrupted deployment before considering a restart.

## 4. Deploy once and verify

**For a routine release without database work**, run once from the Mac
using the original baseline and the full tested SHA. Require success at
each step. Confirm the new HEAD, a changed app PID and unchanged proxy PID.

```sh
ssh -T dms-hostinger deploy "${before:?}" "${sha:?}" "${app_pid:?}" "${nginx_pid:?}" &&
  ssh -T dms-hostinger verify
```

**For approved database work**, use a verified Hostinger console session
throughout staging, backup, migration and verification. Set `before` and
`sha` to the recorded full hashes there. Complete the
[database procedure](references/database.md) first. It stages the code
without a restart. Run `./ops/deploy "$sha"` once in that checkout when
ready. Never run both deployment paths.

[ops/deploy](../../../ops/deploy) checks GitHub, fast-forwards to that SHA,
installs requirements, checks Django and pending migrations, collects static
files, restarts only `dms` and runs [ops/verify-webapp](../../../ops/verify-webapp).
Do not add a second restart. A migration check failure can leave code and
dependencies updated. Inspect the actual plan and use the database approval
process before any write. Never infer a pending migration from exit status alone.

Require a clean VPS `master` at the tested SHA. Confirm the
[service, page and asset checks](references/hostinger.md#verify-the-result),
plus changed behavior and permissions with read-only requests. Resume any
other paused writers only as agreed. Finish any client-side checks before
closing the VPS session. A successful `ops/deploy` alone is insufficient.

## 5. Finish the verified release

DMS is currently in development with test data on Hostinger. After **all**
database and deployment checks pass, automatically
[remove this run's pre-migration backups](references/database.md#clean-up-after-verification)
before releasing the reservation. Include any verified pre-staging copy
from this migration run. Honor requests to keep backups and any required
tool confirmations.

Keep backups if the release failed, was interrupted, or verification is
uncertain. Skip cleanup for releases without migrations, including data-only
work. Before real data enters DMS, disable `DEVELOPMENT_CLEANUP` in the
[snapshot helper](scripts/sqlite_snapshot.py). If real data is present or
the project phase is unclear, retain backups even if the switch is still on.

Report Mac, GitHub and VPS hashes, database work, each backup path and
whether it was removed or retained, dependencies, static collection,
restart, checks and remaining work. Finish your reservation on the Mac
with `./tools/integrate finish "$token"`.

## If interrupted or unsuccessful

Stop and preserve remaining snapshots. Inspect actual state before any retry.
Maintain the reservation while release work is in flight. At a safe stop
finish your own reservation.
For an interrupted session follow [coordination recovery](../integrate-dms/SKILL.md#interrupted-coordination).
Reconnect through the same verified route. Compare HEAD, dependencies,
migration history, data work, static files, service PIDs and page results.
Report partial changes and
paused writers. A running old process can coexist with updated files.
Never repeat a data operation blindly. For code recovery propose a tested
forward fix or revert commit through the same workflow. Database recovery
requires its own approval and a verified, compatible snapshot.
