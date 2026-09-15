#!/bin/bash

tail -f Deathworld/studio-operations.jsonl | jq -r '"\(.timestamp)  \(.operation)  \(.event)/\(.status)" + (if .duration_seconds then "  \(.duration_seconds)s" else "" end) + (if .output then "\n  \(.output | gsub("\n"; "\n  "))" else "" end) '
