#!/bin/bash

set -e

INSTALL_PATH="/usr/local/bin/fanctl"

echo "Installing fanctl..."

if [ "$EUID" -ne 0 ]; then
    echo "Run with sudo."
    exit 1
fi

# backup ancien si existe
if [ -f "$INSTALL_PATH" ]; then
    cp "$INSTALL_PATH" "$INSTALL_PATH.bak"
    echo "Backup created: fanctl.bak"
fi

cp fanctl "$INSTALL_PATH"
chmod 755 "$INSTALL_PATH"

echo "Installed ✔️"
