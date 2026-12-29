# GitHub's runner image (Ubuntu 24.04, runner 2.339.1) with what the review and the audit use,
# and what a repository's own tests need to open a Tk window, compile C and check shell scripts.
# A job cannot install packages.
FROM ghcr.io/actions/actions-runner@sha256:c42d2486c3e48af611257202bf1616cceaa916d5b56d5a1c84a5a138d206e84f
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc gh iptables libc6-dev libtk8.6 make ripgrep ruby shellcheck xauth xvfb \
 && rm -rf /var/lib/apt/lists/*
COPY --chmod=755 require-private.sh /opt/review-runner/require-private.sh
# As on GitHub's machines. Without it Bash cuts Korean text between bytes.
ENV LANG=C.UTF-8
USER runner
