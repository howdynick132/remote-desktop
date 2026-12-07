#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="/opt/homebrew/bin:$PATH"
mkdir -p logs dist config
chmod 700 logs config
bash script/build_display_helper.sh
swift build -c release
APP="$PWD/dist/Mac Remote Desktop Next.app"
mkdir -p "$APP/Contents/MacOS"
cp .build/release/MacRemoteHost "$APP/Contents/MacOS/MacRemoteHost"
cp native/Info.plist "$APP/Contents/Info.plist"
# Stable ad-hoc identity and bundle location. Rebuilds may require macOS to re-approve TCC.
codesign --force --sign - --identifier dev.local.remotedesktop.mac.next "$APP"
if [[ "${1:-}" == "--build-only" ]]; then exit 0; fi
if [[ "${1:-}" == "--verify" ]]; then
    swift test
    PROBE="$(mktemp -t mac-remote-next-codec)"
    trap 'rm -f -- "$PROBE"' EXIT
    .build/release/CodecProbe "$PROBE"
    exit 0
fi
if [[ ! -f config/host-token ]]; then
    /usr/bin/openssl rand -hex 32 > config/host-token
    chmod 600 config/host-token
fi
/usr/bin/open -gj "$APP"
if [[ "${1:-}" == "--logs" ]]; then exec /usr/bin/log stream --style compact --predicate 'process == "MacRemoteHost"'; fi
if [[ "${1:-}" == "--debug" ]]; then
    echo "Attach with: lldb -n MacRemoteHost"
fi
if [[ "${1:-}" == "--telemetry" ]]; then
    echo "Passive status: python3 \"$PWD/launch.py\" --check"
fi
