#!/bin/bash
# The runner calls this before the first step of every job (ACTIONS_RUNNER_HOOK_JOB_STARTED).
# A runner that was already waiting when its repository became public still gets the next job.
if [ "$(/usr/bin/jq -r .repository.private "$GITHUB_EVENT_PATH")" = true ]; then
	exit 0
fi
# Failing is not enough: the runner still runs the steps marked `if: always()`. Kill the runner,
# and the container ends with it. Only in the container does this user own process 1, so a trial
# run on the server does not end that user's other processes.
echo "This job's event does not say that the repository is private: stopping the runner" >&2
if [ -O /proc/1 ]; then
	kill -KILL -1
fi
exit 1
