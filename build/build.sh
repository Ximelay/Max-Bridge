#!/bin/bash
# Собирает MAX Bridge.app из исходника. Нужны Command Line Tools (xcode-select --install).
set -e
cd "$(dirname "$0")"

APP="MAX Bridge.app"
MIN_MACOS=$(/usr/libexec/PlistBuddy -c 'Print :LSMinimumSystemVersion' ../macos/Info.plist)
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

echo "Компилирую…"
swiftc -target "$(uname -m)-apple-macosx$MIN_MACOS" -O -parse-as-library \
    -o "$APP/Contents/MacOS/MAXBridge" ../macos/MAXBridge.swift
cp ../macos/Info.plist "$APP/Contents/Info.plist"
cp ../icons/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
codesign --force --sign - "$APP"

echo "Готово: $(pwd)/$APP"
echo "Перенесите его в «Программы» и запустите."
