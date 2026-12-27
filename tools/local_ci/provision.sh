#!/usr/bin/env bash
set -euo pipefail
job=$1
sudo useradd --create-home --shell /bin/bash ea-ci
sudo chmod 700 /home/ea-ci
sudo install -o ea-ci -g ea-ci -d -m 0700 /home/ea-ci/runner
# setup-python binaries have an absolute loader path to the official cache; moving them mixes system and downloaded CPython.
sudo install -o ea-ci -g ea-ci -d -m 0755 /opt/hostedtoolcache
uid=$(id -u ea-ci)
for net in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10 224.0.0.0/4; do
  sudo iptables -I OUTPUT -m owner --uid-owner "$uid" -d "$net" -j REJECT
done
sudo ip6tables -I OUTPUT -m owner --uid-owner "$uid" ! -d ::1/128 -j REJECT
test -z "${SSH_AUTH_SOCK-}"
test ! -S /var/run/docker.sock
if findmnt -rn -o TARGET,SOURCE,FSTYPE | grep -E 'virtiofs|9p|sshfs|/Users/'; then echo 'Unexpected host filesystem mount'; exit 1; fi
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq build-essential pkg-config libssl-dev curl ca-certificates
sudo -u ea-ci -H bash -c '
  set -euo pipefail
  cd ~/runner
  curl -q -fsSL --retry 3 --retry-delay 2 --retry-max-time 600 --connect-timeout 15 --max-time 180 --retry-connrefused https://github.com/actions/runner/releases/download/v2.338.2/actions-runner-linux-arm64-2.338.2.tar.gz -o runner.tar.gz
  echo "670adb2f268fe21dcbb58b3db0e0aa9d5b3bddfe2c651481336e561ff86de945  runner.tar.gz" | sha256sum -c
  tar -xzf runner.tar.gz
  rm runner.tar.gz
  ./bin/Runner.Listener --version
  curl -q -fsSL --retry 3 --retry-delay 2 --retry-max-time 600 --connect-timeout 15 --max-time 180 --retry-connrefused https://static.rust-lang.org/rustup/archive/1.29.4/aarch64-unknown-linux-gnu/rustup-init -o rustup-init
  echo "62688ed6e38d7331725d3d7d6029811188350be85d74f07f6edf22929a8a9125  rustup-init" | sha256sum -c
  chmod 700 rustup-init
  ./rustup-init -y --no-modify-path --default-toolchain 1.97.0 --profile minimal --component clippy,rustfmt
  rm rustup-init
  ~/.cargo/bin/rustc --version
  ~/.cargo/bin/cargo --version
  test -z "${SSH_AUTH_SOCK-}"
  if sudo -n true 2>/dev/null; then echo "Unexpected sudo"; exit 1; fi
  if curl -fsS --connect-timeout 2 --max-time 3 http://192.168.5.2/ >/dev/null 2>&1; then echo "Host egress restriction failed"; exit 1; fi
  echo "Runner user cannot sudo; private-address egress rejected"
'
if [[ "$job" == postgres || "$job" == dev-docker || "$job" == dev-spire ]]; then
  # Use the official signed Docker apt repository in this disposable guest only.
  sudo install -m 0755 -d /etc/apt/keyrings
  curl -q -fsSL --retry 3 --retry-delay 2 --retry-max-time 600 --connect-timeout 15 --max-time 180 --retry-connrefused https://download.docker.com/linux/ubuntu/gpg -o /tmp/docker-archive.asc
  gpg --batch --show-keys --with-colons /tmp/docker-archive.asc | grep -q '9DC858229FC7DD38854AE2D88D81803C0EBFCD88'
  sudo install -m 0644 /tmp/docker-archive.asc /etc/apt/keyrings/docker.asc
  echo 'deb [arch=arm64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable' | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-ce-rootless-extras uidmap dbus-user-session slirp4netns
  if [[ "$job" == dev-spire ]]; then
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker-buildx-plugin
  fi
  sudo systemctl disable --now docker.socket docker.service containerd.service
  # Docker's disabled socket unit may leave a stale filesystem socket.
  # Remove it only after verifying no rootful daemon or socket listener exists.
  for unit in docker.socket docker.service containerd.service; do
    if sudo systemctl is-active --quiet "$unit"; then echo "Unexpected active rootful $unit"; exit 1; fi
  done
  if sudo ss -lx | grep -Fq /run/docker.sock; then echo 'Unexpected rootful Docker listener'; exit 1; fi
  if test -S /var/run/docker.sock; then sudo rm /var/run/docker.sock; fi
  test ! -S /var/run/docker.sock
  sudo loginctl enable-linger ea-ci
  for attempt in $(seq 1 30); do test -S "/run/user/$uid/bus" && break; sleep 1; done
  sudo -u ea-ci -H env XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" dockerd-rootless-setuptool.sh install
  sudo -u ea-ci -H env DOCKER_HOST="unix:///run/user/$uid/docker.sock" docker info --format '{{json .SecurityOptions}}' | grep -q rootless
  if [[ "$job" == dev-spire ]]; then
    sudo -u ea-ci -H env DOCKER_HOST="unix:///run/user/$uid/docker.sock" docker buildx version
  fi
  echo 'Guest rootless Docker verified'
fi
if [[ "$job" == playground ]]; then
  # Install browser system packages from the exact public Playwright package,
  # verified against the repository lockfile before any candidate code runs.
  p=$(mktemp -d)
  cd "$p"
  curl -q -fsSL --retry 3 --retry-delay 2 --retry-max-time 600 --connect-timeout 15 --max-time 180 --retry-connrefused https://nodejs.org/dist/v26.15.0/node-v26.15.0-linux-arm64.tar.xz -o node-v26.15.0-linux-arm64.tar.xz
  echo "9e5b85bcf94d014fa1790a3215f9d72974ad5832fa9f9b9459fa01d415fd30af  node-v26.15.0-linux-arm64.tar.xz" | sha256sum -c
  tar -xJf node-v26.15.0-linux-arm64.tar.xz
  curl -q -fsSL --retry 3 --retry-delay 2 --retry-max-time 600 --connect-timeout 15 --max-time 180 --retry-connrefused https://registry.npmjs.org/playwright-core/-/playwright-core-1.66.0.tgz -o pw.tgz
  python3 - <<'PY'
import base64,hashlib
actual=base64.b64encode(hashlib.sha512(open('pw.tgz','rb').read()).digest()).decode()
assert actual=='VjAtmvoI0E5oNYeas7l4sVNybr2Q0fW67YLQGdXQgYvG4YV2DivtSDRaKnVuJuRYhqE6lBs/Mbq7B0FELupSjA=='
print('Playwright artifact matches lockfile SHA-512')
PY
  tar -xzf pw.tgz
  sudo "$p/node-v26.15.0-linux-arm64/bin/node" "$p/package/cli.js" install-deps chromium
  echo 'Pinned Playwright Chromium system dependencies provisioned'
fi
