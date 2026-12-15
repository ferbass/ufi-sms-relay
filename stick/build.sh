#!/bin/sh
# Builds the stick program for the sticks' 32-bit ARM processor.
set -e
cd "$(dirname "$0")"
CGO_ENABLED=0 GOOS=linux GOARCH=arm GOARM=7 \
    go build -trimpath -ldflags "-s -w -X main.version=$(date -u +%Y%m%d-%H%M)" -o smsstick .
ls -la smsstick
