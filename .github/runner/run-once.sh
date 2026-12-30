#!/bin/bash
# Run one GitHub Actions job of one private repository in a throwaway container.
# review-runner@REPO.service starts it again after every job.
#
# Install on the server, from this directory, as a user who can use docker and gh:
#   docker build -t review-runner .
#   install -Dm755 run-once.sh ~/.local/share/review-runner/run-once.sh
#   install -Dm644 review-runner@.service ~/.config/systemd/user/review-runner@.service
#   systemctl --user daemon-reload && systemctl --user enable --now review-runner@REPO
# Then set the repository variable REVIEW_RUNNER to review-runner-REPO.
#
# With `loginctl enable-linger`, run once, the service starts again after a restart of the server.
# If gh keeps its login in the user's keyring, no runner registers until the keyring is unlocked:
# run `jhw-control-host unlock` in a terminal.
set -euo pipefail
umask 077

REPO=${1-}
if ! [[ $REPO =~ ^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$ ]]; then
	echo "usage: run-once.sh OWNER/REPO" >&2
	exit 2
fi
# The first is also the runner's label. Two prefixes keep one owner's repositories apart.
NAME=review-runner-${REPO#*/}
NET=review-net-${REPO#*/}
HOOK=/opt/review-runner/require-private.sh
LIMITS=(--cap-drop ALL --security-opt no-new-privileges)

# A run that was killed leaves its runner waiting. Remove it even if this run stops below.
docker rm -f "$NAME" "$NET" >/dev/null 2>&1 || true

# Without a login GitHub answers as if a private repository did not exist.
if ! gh auth token >/dev/null; then
	echo "gh has no login it can read: not starting a runner. After a restart of the server," \
		"unlock the keyring (jhw-control-host unlock) and this service starts by itself" >&2
	exit 1
fi

# In a public repository anyone's pull request could run code on this server.
if [ "$(gh api "repos/$REPO" --jq .private)" != true ]; then
	echo "$REPO is not known to be private: not starting a runner" >&2
	exit 1
fi

DIR=$(mktemp -d)
ID=
cleanup() {
	docker rm -f "$NAME" "$NET" >/dev/null 2>&1 || true
	rm -rf "$DIR"
	# Already gone after a job. If stopped while idle, GitHub would still offer it the next job.
	[ -z "$ID" ] || gh api -X DELETE "repos/$REPO/actions/runners/$ID" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# The job shares this container's network but not its right to change the rules. They let out
# only name lookups to two servers and HTTPS to addresses outside the local network. A list of
# refused addresses is not enough: the server also answers broadcast and multicast.
# If the rules cannot be loaded, nothing is started.
# Two companies run the name servers: when the first does not answer, the second is asked after
# one second. Give a server here and in the rules, or its lookups are refused.
docker run -d --name "$NET" "${LIMITS[@]}" --cap-add NET_ADMIN --user root \
	--dns 1.1.1.1 --dns 8.8.8.8 --dns-option timeout:1 \
	--sysctl net.ipv6.conf.all.disable_ipv6=1 --entrypoint sleep review-runner infinity >/dev/null
docker exec -i "$NET" iptables-restore <<'EOF'
*filter
:OUTPUT DROP
-A OUTPUT -o lo -j ACCEPT
-A OUTPUT -d 1.1.1.1 -p udp --dport 53 -j ACCEPT
-A OUTPUT -d 1.1.1.1 -p tcp --dport 53 -j ACCEPT
-A OUTPUT -d 8.8.8.8 -p udp --dport 53 -j ACCEPT
-A OUTPUT -d 8.8.8.8 -p tcp --dport 53 -j ACCEPT
-A OUTPUT -d 10.0.0.0/8 -j REJECT
-A OUTPUT -d 100.64.0.0/10 -j REJECT
-A OUTPUT -d 169.254.0.0/16 -j REJECT
-A OUTPUT -d 172.16.0.0/12 -j REJECT
-A OUTPUT -d 192.168.0.0/16 -j REJECT
-A OUTPUT -p tcp --dport 443 -j ACCEPT
-A OUTPUT -j REJECT
COMMIT
EOF

# Without the hook the runner only fails the job, and still runs its `if: always()` steps.
if ! docker exec "$NET" test -x "$HOOK"; then
	echo "The image has no $HOOK: build it again" >&2
	exit 1
fi

# This registration is good for one job.
gh api -X POST "repos/$REPO/actions/runners/generate-jitconfig" \
	-f name="$NAME-$(date +%s)" -F runner_group_id=1 -f "labels[]=$NAME" \
	--jq '.runner.id, "ACTIONS_RUNNER_INPUT_JITCONFIG=" + .encoded_jit_config' >"$DIR/jit"
ID=$(head -n 1 "$DIR/jit")
tail -n 1 "$DIR/jit" >"$DIR/env"

docker run --rm --name "$NAME" --network "container:$NET" --env-file "$DIR/env" \
	--env ACTIONS_RUNNER_HOOK_JOB_STARTED="$HOOK" \
	--env ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT=0 "${LIMITS[@]}" --cpus 6 --memory 8g --pids-limit 1024 review-runner ./run.sh
