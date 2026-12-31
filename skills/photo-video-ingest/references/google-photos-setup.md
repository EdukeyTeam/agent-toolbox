# Google Photos: one-time setup

Needed once per computer. First run `bash scripts/setup_google_photos.sh --check`. If it says OK, skip this file.

Needs **rclone 1.70 or newer**. The packages of many Linux distributions are older (Ubuntu had 1.60) and cannot log in to Google Photos any more; use the [official download](https://rclone.org/install/). The script checks this first.

## Warn the owner first

Tell the owner this, before they start:

> Never paste the client secret, the login token, or the output of `rclone config` into this chat. `rclone config` prints both in its last summary ("Configuration complete"). When you finish, write only "done".

The script below hides them, also from the process list. Prefer it to plain `rclone config`. Only an encrypted rclone config needs plain `rclone config`; the script stops and says so.

## Who does what

| Step | Who |
|---|---|
| Google Cloud project, Photos Library API | Agent or script, with `gcloud`, after the owner agrees |
| Login screen, scopes, publishing, Desktop client | Owner, in the browser: Google offers no command for these |
| Client secret and Google login | Owner only, in their own terminal |
| Connection check, albums, upload, count check | Agent |

The project is only an access key for the upload tool. It does not appear in Google Photos.

## Steps

The owner runs `bash scripts/setup_google_photos.sh` in a normal terminal. It opens nothing by itself except the login; it prints each link and waits. If the agent already made the project, add `--project ID`. Allow about 5 minutes.

Without the script (for example on Windows), follow the four browser steps that it prints, then run `rclone config`: `n`, name `gphotos`, storage `google photos`, paste ID and secret, read only `false`, advanced `n`, web browser `y`.

## What the owner will see, and the answer

| On screen | Answer |
|---|---|
| Publishing asks for a homepage and privacy policy | Any site the owner controls that has both pages |
| "App requires verification" | Do not submit. For personal use, publishing without verification is enough |
| "Google hasn't verified this app" at login | It is their own app: Advanced, continue |
| "Use this client for an AI-powered agent" | Leave empty |
| rclone: uploads count towards storage | Expected, `y` |
| rclone: can only download photos it uploaded | Expected, `y` |

**Testing or In production?** In Testing, the login ends after 7 days. Publish before the first login. A login made during Testing needs `rclone config reconnect gphotos:` after publishing.

## If a secret or token was pasted or logged

1. Say so at once. Do not repeat the values.
2. The owner opens Clients, adds a new secret to the same client and **deletes** the old one. No new client is needed.
3. The owner runs `bash scripts/setup_google_photos.sh --replace-secret`.
4. The old token cannot be renewed without the deleted secret; its last access ends within an hour. Do not remove the app under Google account > Connections after the new login: that also ends the new one.
5. Run `--check`.
