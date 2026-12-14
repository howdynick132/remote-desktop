# Project state

Remote Desktop has two independently versioned hosts and a browser viewer. The root [launcher](launch.py) selects the host and its private Python environment.

| Host | Entry point | Source version | Setup and troubleshooting |
| --- | --- | --- | --- |
| Windows 11 · UltraVNC | [Windows launcher](windows/launch.py) | [Windows manifest](windows/project.json) | [Windows guide](windows/README.md) |
| macOS · ScreenCaptureKit and VideoToolbox | [Mac launcher](mac/launch.py) | [Mac manifest](mac/project.json) | [Mac guide](mac/README.md) |

Read the version in the relevant manifest on the branch under review. A changelog heading can describe an older release. Confirm the installed version and session status separately when troubleshooting an authorized host.

## Session continuity

- Each updater follows its platform directory and shared revocations in `access/`. See [access keys](docs/ACCESS-KEYS.md) for issuance and revocation.
- TunnelRunner verifies the selected public HTTPS route before showing a link. The optional [Windows HTTPS front door](windows/README.md#share-wan-tcp-443-with-a-mac) can share WAN TCP 443 with a paired Mac by routing TLS by hostname. The [legacy direct-port example](docs/SHARED-HTTPS.md) describes direct forwards.
- Windows keeps display resources ready across brief viewer disconnects. macOS gives a same-size reconnect five seconds before restoring display settings. Both hosts stop remote access at 2:45 PM local time.

## Suggested next check on an authorized test host

Compare recovery after a brief network drop on both hosts. Record the host build, browser, outage duration, time until video and input recover, and whether windows move. Repeat across the daily cutoff and verify the session stays closed. This is a proposed check, not a confirmed defect.

## Handoff format

For each open item, record the affected platform and version, the decision or observed symptom, evidence or PR link, and the next check with its expected result. Distinguish an untested hypothesis from a reproduced problem.
