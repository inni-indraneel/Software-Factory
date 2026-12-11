Implement factory run `{{run_id}}` ({{request_type}}) in `{{workdir}}`.

1. If `.factory/last-gate-failure.md` exists, fix what it reports first.
2. Otherwise do the tasks in `.factory/plan.md`, writing tests that fail on
   the original code and pass on yours (not needed for a refactor).
3. Run the build, test and lint commands from `.factory/profile.json`.
4. Commit on the run branch, then close this bead with `gc.outcome=pass`.

After you close it, `factory-gates.sh` runs the gates. If any fail, this step
runs again (5 attempts in total) with the failure in
`.factory/last-gate-failure.md` and `gc.attempt_log`.
