Read the newest `.factory/review.json` in the run workdir. If the verdict is
`approve`, change nothing and close this bead with `gc.outcome=pass`.
Otherwise fix every finding, keep the gates passing (run the commands in
`.factory/profile.json`), commit on the run branch, and close the bead with
`gc.outcome=pass`.
