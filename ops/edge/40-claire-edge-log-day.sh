#!/bin/sh
# One error log file for each UTC day (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8).
# nginx does not rotate its error log. The entrypoint of the base image runs this script before nginx starts.
# - At the start: when /logs/error.log is from an earlier UTC day (its modification time), the script gives it the date of that day.
# - Then a loop in the background compares the UTC date each 60 seconds. After 00:00 UTC it renames /logs/error.log to /logs/error.log.<YYYY-MM-DD> (the day that ended) and tells nginx to open a new file (nginx -s reopen).
# The process has the user of the Claire services and no root rights. It can rename files in /logs (the owner of the directory is the same user) and send a signal to the nginx master of the same user (/tmp/nginx.pid).
# A line that nginx writes in the first 60 seconds of a day can be in the file of the day before.
set -u

LOG_FILE=/logs/error.log

# Give the current file the date $1. When a file of that date is there already (a restart on the same day after a change of the clock), add the lines to it.
dated_move() {
	target="$LOG_FILE.$1"
	if [ -e "$target" ]; then
		cat "$LOG_FILE" >>"$target" && rm -f "$LOG_FILE"
	else
		mv "$LOG_FILE" "$target"
	fi
}

if [ -s "$LOG_FILE" ]; then
	file_day="$(date -u -r "$LOG_FILE" +%Y-%m-%d)"
	if [ "$file_day" != "$(date -u +%Y-%m-%d)" ]; then
		dated_move "$file_day"
	fi
fi

(
	day="$(date -u +%Y-%m-%d)"
	while sleep 60; do
		now="$(date -u +%Y-%m-%d)"
		if [ "$now" = "$day" ]; then
			continue
		fi
		if [ -e "$LOG_FILE" ]; then
			if dated_move "$day"; then
				nginx -s reopen || echo "$0: nginx -s reopen failed" >&2
			else
				echo "$0: cannot rename $LOG_FILE to $LOG_FILE.$day" >&2
			fi
		fi
		day="$now"
	done
) </dev/null &

echo "$0: the daily file of $LOG_FILE is active (UTC)"
