# Working on Remote Desktop

Start with [project state](PROJECT_STATE.md) and the README for the affected host. Check the current branch and recent changes before relying on an earlier handoff. Repository access alone tells you nothing about a live desktop or which build is installed.

## Scope and review

- Follow [launch.py](launch.py) to the platform launcher. Keep platform-specific changes in that platform's directory. For shared launch or access changes, check both platforms.
- Preserve explicit startup, access-key and viewer authentication checks, and the daily 2:45 PM host-local cutoff. Verify that reconnects cannot reopen a stopped session.
- Keep local configuration, keys, passwords, cookies and live connection links out of commits, test fixtures and PR descriptions. Review the diff for sensitive values before pushing.

## Verification

Run the relevant suite from the platform directory after following its README setup steps.

| Host | Working directory | Command |
| --- | --- | --- |
| Windows | `windows/` | `.\\.venv\\Scripts\\python.exe -m pytest -q` |
| macOS | `mac/` | `.venv/bin/python -m unittest discover -s Tests -v` |

For session changes, also exercise the affected path on an authorized test host. Record what ran, the observed result and any checks still pending. For documentation changes, verify links and commands against the referenced files.

## Leaving a handoff

Update [project state](PROJECT_STATE.md) when a lasting design decision, verified issue or follow-up changes. Keep one-off test results in the PR. Link to the relevant change and remove resolved items so the next contributor can see what remains.
