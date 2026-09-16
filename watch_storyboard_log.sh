#!/bin/bash

projdir="$1"

if [ -z "${projdir}" ]; then
    echo "Argument missing: <project-directory>"
    exit 1
else
    tail -f ${projdir}/studio-operations.jsonl | \
    jq -r '"\(.timestamp)  \(.operation)  \(.event)/\(.status)" + (if .duration_seconds then "  \(.duration_seconds)s" else "" end) + (if .output then "\n  \(.output | gsub("\n"; "\n  "))" else "" end) '
fi
