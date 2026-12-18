#!/usr/bin/env bash
# Long LiveStream cho Ubuntu: sudo bash install.sh
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/app/scripts/install.sh" "$@"
