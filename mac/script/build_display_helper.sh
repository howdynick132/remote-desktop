#!/bin/bash
# This builds only the true command-line display helper, never the TCC app.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p dist
xcrun clang -fobjc-arc -O2 -framework Cocoa -framework CoreGraphics native/RemoteDisplay.m -o dist/RemoteDisplay.new
codesign --force --sign - --identifier dev.local.remotedesktop.display dist/RemoteDisplay.new
mv dist/RemoteDisplay.new dist/RemoteDisplay
