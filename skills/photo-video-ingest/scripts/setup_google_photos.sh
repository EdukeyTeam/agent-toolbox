#!/usr/bin/env bash
# One-time Google Photos connection for rclone. The OWNER runs this in their own terminal.
# It never prints the client secret or the login token.
set -u
REMOTE=gphotos; PROJECT=""; MODE=setup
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
have() { rclone listremotes | grep -qx "$REMOTE:"; }
check() {
  have || die "rclone has no remote called $REMOTE"
  if rclone lsd "$REMOTE:album" >/dev/null 2>&1; then echo "OK: Google Photos answers through $REMOTE:"
  else die "the login does not work. Run: rclone config reconnect $REMOTE:"; fi
}
pause() { read -r -p "    Press Enter when this is done... " _; }
[ $MODE = check ] && { check; exit 0; }
[ -t 0 ] || [ -n "${SETUP_TEST:-}" ] || die "run this yourself in a normal terminal, not through an agent"
if [ $MODE = replace ]; then
  have || die "rclone has no remote called $REMOTE"
  echo "In Google Cloud > Clients > your client: add a new secret, then delete the old one."
  read -rs -p "New client secret (hidden): " SECRET; echo; [ -n "$SECRET" ] || die "empty secret"
  echo "A browser opens. Log in and tick all permission boxes."
  rclone config update "$REMOTE" client_secret="$SECRET" config_refresh_token=true --no-output >/dev/null || die "rclone could not log in"
  unset SECRET; check; exit 0
fi
have && die "$REMOTE already exists. Use --check or --replace-secret."
if [ -z "$PROJECT" ] && command -v gcloud >/dev/null; then
  ACC=$(gcloud config get-value account 2>/dev/null)
  if [ -n "$ACC" ]; then
    read -r -p "Create a Google Cloud project as $ACC? [y/N] " A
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
  read -r -p "Project ID: " PROJECT; [ -n "$PROJECT" ] || die "no project ID"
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
read -r -p "Client ID: " ID; read -rs -p "Client secret (hidden): " SECRET; echo
[ -n "$ID" ] && [ -n "$SECRET" ] || die "client ID or secret is empty"
echo "A browser opens. Log in, choose Advanced > continue at the warning, tick all permission boxes."
rclone config create "$REMOTE" "google photos" client_id="$ID" client_secret="$SECRET" --no-output >/dev/null || die "rclone could not log in"
unset SECRET; check
