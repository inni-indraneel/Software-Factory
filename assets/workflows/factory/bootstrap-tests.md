The project in `{{workdir}}` has no working tests. Set up a test framework as
your QA role describes, commit it on the run branch, and close this bead with
`gc.outcome=pass`. A script then re-profiles the project and requires the test
command to run and pass; on a repeat attempt read `gc.attempt_log` and
`.factory/reports/analyze.md` for what failed.
