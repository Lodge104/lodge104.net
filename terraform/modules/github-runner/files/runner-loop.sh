#!/bin/bash
# Registers a just-in-time runner, runs exactly one job, then exits; systemd
# restarts it with a clean runner home.
set -euo pipefail

source /etc/github-runner.conf
export AWS_DEFAULT_REGION="$REGION"
cache=/var/cache/github-runner

# Remove anything a previous job left behind.
pkill -KILL -u runner || true
crontab -r -u runner 2>/dev/null || true
find /tmp /var/tmp /dev/shm -mindepth 1 -user runner -delete
rm -rf /home/runner
install -d -o runner -g runner -m 0700 /home/runner /home/runner/actions-runner

b64url() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }

param() {
  aws ssm get-parameter --name "$SSM_PREFIX/$1" --with-decryption \
    --query Parameter.Value --output text
}

# api METHOD PATH TOKEN [BODY]; the token is passed on stdin to keep it out of `ps`.
api() {
  curl -fsS -X "$1" -H @- -H 'Accept: application/vnd.github+json' \
    "https://api.github.com$2" ${4:+-d "$4"} <<<"Authorization: Bearer $3"
}

app_id=$(param app-id)
now=$(date +%s)
unsigned="$(printf '{"alg":"RS256","typ":"JWT"}' | b64url).$(printf '{"iat":%d,"exp":%d,"iss":"%s"}' "$((now - 60))" "$((now + 540))" "$app_id" | b64url)"
signature=$(printf '%s' "$unsigned" | openssl dgst -sha256 -sign <(param app-private-key) | b64url)
jwt="$unsigned.$signature"

installation_id=$(api GET "/orgs/$GITHUB_ORG/installation" "$jwt" | jq -er .id)
token=$(api POST "/app/installations/$installation_id/access_tokens" "$jwt" | jq -er .token)

# GitHub stops sending jobs to outdated runners, so track the latest release.
release=$(api GET /repos/actions/runner/releases/latest "$token")
asset=$(jq -er '.assets[] | select(.name | test("^actions-runner-linux-x64-[0-9.]+\\.tar\\.gz$"))' <<<"$release")
name=$(jq -er .name <<<"$asset")
digest=$(jq -er '.digest | ltrimstr("sha256:")' <<<"$asset")
install -d "$cache"
if [[ ! -f "$cache/$name" ]]; then
  rm -f "$cache"/*
  curl -fsSL -o "$cache/$name.part" "$(jq -er .browser_download_url <<<"$asset")"
  echo "$digest  $cache/$name.part" | sha256sum -c -
  mv "$cache/$name.part" "$cache/$name"
fi
tar -xzf "$cache/$name" --no-same-owner -C /home/runner/actions-runner
chown -R runner:runner /home/runner/actions-runner

group_id=$(api GET "/orgs/$GITHUB_ORG/actions/runner-groups?per_page=100" "$token" |
  jq -er --arg name "$RUNNER_GROUP" '.runner_groups[] | select(.name == $name) | .id')
body=$(jq -n --arg name "aws-${HOSTNAME%%.*}-$now" --argjson group "$group_id" --argjson labels "$RUNNER_LABELS" \
  '{name: $name, runner_group_id: $group, labels: $labels, work_folder: "_work"}')
jitconfig=$(api POST "/orgs/$GITHUB_ORG/actions/runners/generate-jitconfig" "$token" "$body" |
  jq -er .encoded_jit_config)
unset jwt token

set -a
source /etc/github-runner.env
set +a

cd /home/runner/actions-runner
exec setpriv --reuid=runner --regid=runner --init-groups \
  env HOME=/home/runner USER=runner LOGNAME=runner SHELL=/bin/bash \
  ./run.sh --jitconfig "$jitconfig"
