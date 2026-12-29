#!/usr/bin/env bash
# One-time Google Photos connection for rclone. The OWNER runs this in their own terminal.
# It never prints the client secret or the login token, and never puts the secret into the arguments of a command.
set -euo pipefail
REMOTE=gphotos; PROJECT=""; MODE=setup; ID=""
usage() { cat <<'U'
Usage: setup_google_photos.sh [--project ID] [--remote NAME] [--replace-secret] [--check]
  (no option)        full guided setup; creates the Google Cloud project if gcloud is logged in
  --project ID       use this existing Google Cloud project
  --remote NAME      rclone remote name (default: gphotos)
  --replace-secret   enter a new client secret and log in again (after a leak)
  --check            only test the connection; prints no secrets
U
}
while [ $# -gt 0 ]; do case $1 in
  --project) PROJECT=${2:?missing ID}; shift 2;; --remote) REMOTE=${2:?missing name}; shift 2;;
  --replace-secret) MODE=replace; shift;; --check) MODE=check; shift;;
  -h|--help) usage; exit 0;; *) usage >&2; exit 2;; esac; done
die() { echo "ERROR: $*" >&2; exit 1; }
command -v rclone >/dev/null || die "rclone is not installed: https://rclone.org/install/"
# 1.70 is the first version with the permissions Google accepts since 2025, and with --no-output
read -r MAJOR MINOR <<<"$(rclone version 2>/dev/null | sed -n 's/^rclone v\([0-9]*\)\.\([0-9]*\).*/\1 \2/p')"
[ "${MAJOR:-0}" -gt 1 ] || { [ "${MAJOR:-0}" -eq 1 ] && [ "${MINOR:-0}" -ge 70 ]; } ||
  die "Google Photos needs rclone 1.70 or newer, this is ${MAJOR:-?}.${MINOR:-?}. Install the current one: https://rclone.org/install/"
# no pipe: grep -q stops reading early, and pipefail would turn that into "no such remote"
have() { grep -qx "$REMOTE:" <<<"$(rclone listremotes)"; }
check() {
  have || die "rclone has no remote called $REMOTE"
  if rclone lsd "$REMOTE:album" >/dev/null 2>&1; then echo "OK: Google Photos answers through $REMOTE:"
  else die "the login does not work. Run: rclone config reconnect $REMOTE:"; fi
}
pause() { read -r -p "    Press Enter when this is done... " _ || true; }
# Other users can read the arguments of a command, so shell builtins write the secret straight into the config file.
save_secret() {
  local new line in="" found=""
  mkdir -p "$(dirname "$CONF")"; [ -e "$CONF" ] || (umask 077; : >"$CONF")
  new=$(mktemp "$CONF.XXXXXX") || die "cannot write next to $CONF"         # mktemp gives mode 600
  while IFS= read -r line || [ -n "$line" ]; do
    case $line in
      "[$REMOTE]") in=1; found=1; printf '%s\nclient_secret = %s\n' "$line" "$SECRET"; continue;;
      "["*) in="";;
    esac
    if [ -z "$in" ] || ! [[ $line =~ ^[[:space:]]*client_secret[[:space:]]*= ]]; then printf '%s\n' "$line"; fi
  done <"$CONF" >"$new"
  if [ -z "$found" ]; then
    [ $MODE = setup ] || { rm -f "$new"; die "$REMOTE is not in $CONF"; }
    printf '\n[%s]\ntype = google photos\nclient_id = %s\nclient_secret = %s\n' "$REMOTE" "$ID" "$SECRET" >>"$new"
  fi
  mv -f "$new" "$CONF"; SECRET=""
}
log_in() { rclone config update "$REMOTE" config_refresh_token=true --no-output >/dev/null; }
[ $MODE = check ] && { check; exit 0; }
[ -t 0 ] || [ -n "${SETUP_TEST:-}" ] || die "run this yourself in a normal terminal, not through an agent"
CONF=$(rclone config file | tail -n 1)
case $CONF in /*|[A-Za-z]:*) ;; *) die "rclone does not use a config file here";; esac
while [ -L "$CONF" ]; do                                 # keep a linked config file a link
  L=$(readlink "$CONF"); case $L in /*) CONF=$L;; *) CONF=$(dirname "$CONF")/$L;; esac
done
if [ -e "$CONF" ] && grep -q '^RCLONE_ENCRYPT_V' "$CONF"; then
  die "your rclone config is encrypted, and this script cannot edit it. Run rclone config yourself in this terminal; never paste its output into a chat"
fi
if [ $MODE = replace ]; then
  have || die "rclone has no remote called $REMOTE"
  echo "In Google Cloud > Clients > your client: add a new secret, then delete the old one."
  read -rs -p "New client secret (hidden): " SECRET || true; echo; [ -n "$SECRET" ] || die "empty secret"
  save_secret
  echo "A browser opens. Log in and tick all permission boxes."
  log_in || die "rclone could not log in. The new secret is saved; run --replace-secret again"
  check; exit 0
fi
have && die "$REMOTE already exists. Use --check or --replace-secret."
if [ -z "$PROJECT" ] && command -v gcloud >/dev/null; then
  ACC=$(gcloud config get-value account 2>/dev/null) || true
  if [ -n "$ACC" ]; then
    read -r -p "Create a Google Cloud project as $ACC? [y/N] " A || true
    if [ "$A" = y ]; then
      PROJECT="rclone-photos-$((RANDOM % 90000 + 10000))"
      gcloud projects create "$PROJECT" --name=rclone-photos --no-enable-cloud-apis || die "project was not created"
      gcloud services enable photoslibrary.googleapis.com --project "$PROJECT" || die "Photos Library API was not enabled"
    fi
  fi
fi
if [ -z "$PROJECT" ]; then
  echo "Create a project at https://console.cloud.google.com/projectcreate and enable"
  echo "https://console.cloud.google.com/apis/library/photoslibrary.googleapis.com"
  read -r -p "Project ID: " PROJECT || true; [ -n "$PROJECT" ] || die "no project ID"
fi
C=https://console.cloud.google.com/auth
cat <<T

Google allows the next four steps only in the browser. Use the account that owns the photos.
1. $C/overview?project=$PROJECT
   Get started: any app name, your email twice, audience External.
T
pause; cat <<T
2. $C/scopes?project=$PROJECT
   Add or remove scopes, paste these three lines into the manual box, add, SAVE:
https://www.googleapis.com/auth/photoslibrary.appendonly
https://www.googleapis.com/auth/photoslibrary.readonly.appcreateddata
https://www.googleapis.com/auth/photoslibrary.edit.appcreateddata
T
pause; cat <<T
3. $C/branding?project=$PROJECT
   Fill in a homepage and a privacy policy address of a site you own. No logo. Save.
   $C/audience?project=$PROJECT
   Publish app. The status must be "In production", or the login ends after 7 days.
   Do NOT submit the app for verification.
T
pause; cat <<T
4. $C/clients?project=$PROJECT
   Create client > Desktop app. Leave the "AI-powered agent" box empty. Keep the window open.
T
pause
read -r -p "Client ID: " ID || true; read -rs -p "Client secret (hidden): " SECRET || true; echo
[ -n "$ID" ] && [ -n "$SECRET" ] || die "client ID or secret is empty"
echo "A browser opens. Log in, choose Advanced > continue at the warning, tick all permission boxes."
save_secret
if ! log_in; then
  rclone config delete "$REMOTE" >/dev/null || die "rclone could not log in. Run --replace-secret to try again"
  die "rclone could not log in. Nothing was saved; run the setup again"
fi
check
