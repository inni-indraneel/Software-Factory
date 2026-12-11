Plan factory run `{{run_id}}` ({{request_type}}).

Workdir: `{{workdir}}`

Read `.factory/request.md` and `.factory/profile.json`, explore the code, and
write `.factory/plan.md` as your role describes. A script checks that it has
`## Tasks` and `## Acceptance criteria` with at least one bullet; on a repeat
attempt its errors are in `gc.attempt_log`. Do not change any other file.
Close this bead with `gc.outcome=pass` when the plan is written.
