#!/bin/bash
# Run on a Mac with Xcode, an available iOS simulator and Flutter on PATH.
set -euo pipefail
cd "$(dirname "$0")/.."
xcodebuild -version
flutter --version
flutter pub get --enforce-lockfile
flutter analyze --no-pub
flutter test --no-pub
flutter build ios --release --no-codesign --no-pub
test -f build/ios/iphoneos/Runner.app/Info.plist
flutter build ios --simulator --debug --no-pub

# Create an isolated device so local accounts and installed apps are never captured.
read -r model runtime < <(xcrun simctl list devices available --json | python3 -c '
import json, sys
candidates = [
    (device["deviceTypeIdentifier"], runtime)
    for runtime, devices in json.load(sys.stdin)["devices"].items()
    if ".iOS-" in runtime
    for device in devices
    if device["name"].startswith("iPhone") and "deviceTypeIdentifier" in device
]
if not candidates:
    sys.exit("Install an iPhone simulator runtime in Xcode first.")
print(*candidates[-1])
')
device=$(xcrun simctl create "Dianzhang-test-$$" "$model" "$runtime")
cleanup() {
  xcrun simctl shutdown "$device" >/dev/null 2>&1 || true
  xcrun simctl delete "$device"
}
trap cleanup EXIT
xcrun simctl bootstatus "$device" -b
app=build/ios/iphonesimulator/Runner.app
identifier=cn.aitianhui.dianzhangMobile.pilot
test "$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$app/Info.plist")" = "$identifier"
xcrun simctl install "$device" "$app"
launched=$(xcrun simctl launch "$device" "$identifier" -AppleLanguages '(zh-Hans)' -AppleLocale zh_CN)
sleep 12
kill -0 "${launched##*: }"
mkdir -p build/ios-check
xcrun simctl io "$device" screenshot build/ios-check/iPhone.png
ditto -c -k --keepParent "$app" build/ios-check/Simulator.zip
xcrun simctl terminate "$device" "$identifier"
xcodebuild test -workspace ios/Runner.xcworkspace -scheme Runner -configuration Debug \
    -destination "platform=iOS Simulator,id=$device" -parallel-testing-enabled NO \
    -only-testing:RunnerTests CODE_SIGNING_ALLOWED=NO
