#!/usr/bin/env bash
set -euo pipefail
phase=$1; job=$2; vm=$3; label=$4
case "$phase" in
  register)
    trap 'rm -f /root/ea-ci-token' EXIT
    # Configuration cannot accept jobs until run.sh starts. Only a custom label.
    sudo -u ea-ci -H bash -c 'set -euo pipefail; read -r token; test -n "$token"; cd ~/runner; ./config.sh --unattended --ephemeral --disableupdate --no-default-labels --url https://github.com/tyree88/ephemeral-agents --token "$token" --name "$1" --labels "$2" --work _work; unset token' bash "$vm" "$label" < /root/ea-ci-token
    ;;
  run)
    test ! -e /root/ea-ci-token
    sudo -u ea-ci -H bash -c 'cd ~/runner; export PATH="$HOME/.cargo/bin:$PATH" AGENT_TOOLSDIRECTORY=/opt/hostedtoolcache RUNNER_TOOL_CACHE=/opt/hostedtoolcache ACTIONS_RUNNER_HOOK_JOB_STARTED=/usr/local/bin/ea-ci-prejob.sh; if [[ "$1" == postgres || "$1" == dev-docker || "$1" == dev-spire ]]; then export DOCKER_HOST="unix:///run/user/$(id -u)/docker.sock"; fi; exec ./run.sh' bash "$job"
    ;;
  *) exit 1 ;;
esac
