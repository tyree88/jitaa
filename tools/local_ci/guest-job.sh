#!/usr/bin/env bash
set -euo pipefail
job=$1; vm=$2; label=$3
trap 'rm -f /root/ea-ci-token' EXIT
/bin/bash /root/ea-ci-provision.sh "$job"
# Token is copied to guest root only for registration. No candidate code has started.
sudo -u ea-ci -H bash -c 'set -euo pipefail; read -r token; test -n "$token"; cd ~/runner; ./config.sh --unattended --ephemeral --disableupdate --url https://github.com/tyree88/ephemeral-agents --token "$token" --name "$1" --labels "$2" --work _work; unset token' bash "$vm" "$label" < /root/ea-ci-token
rm -f /root/ea-ci-token
sudo -u ea-ci -H bash -c 'cd ~/runner; export PATH="$HOME/.cargo/bin:$PATH" AGENT_TOOLSDIRECTORY=/opt/hostedtoolcache RUNNER_TOOL_CACHE=/opt/hostedtoolcache; if [[ "$1" == postgres ]]; then export DOCKER_HOST="unix:///run/user/$(id -u)/docker.sock"; fi; exec ./run.sh' bash "$job"
