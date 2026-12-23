#!/bin/sh
# Run Ash: ./ash [file.ash]  or  ./ash -c '1 2 + .'
exec python3 "$(dirname "$0")/ash.py" "$@"
