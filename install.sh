#!/bin/bash

# Running with 'source' would make 'exit' kill your terminal — block it early
if [[ "${BASH_SOURCE[0]}" != "${0}" ]]; then
    echo "Error: do not source this script. Run: sudo bash install.sh"
    return 1
fi

set -e

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
INSTALL_PATH="/usr/local/bin/fanctl"

echo "Installing fanctl..."

if [ "$EUID" -ne 0 ]; then
    echo "Run with sudo: sudo bash install.sh"
    exit 1
fi

# backup if exists
if [ -f "$INSTALL_PATH" ]; then
    cp "$INSTALL_PATH" "$INSTALL_PATH.bak"
    echo "Backup created: fanctl.bak"
fi

cp "$SCRIPT_DIR/fanctl" "$INSTALL_PATH"
chmod 755 "$INSTALL_PATH"

echo "Installed ✔️"
