# Google Photos with rclone

Facts checked in 2026. If something looks different, read the [rclone page for Google Photos](https://rclone.org/googlephotos/).

The connection is set up once per computer: [one-time setup](google-photos-setup.md).

## Upload

`upload_plan.py plan` writes one file list per album and prints all commands. Run the test with 3 files first. The owner looks at them in the browser: date, rotation, sharpness, sound. Then run the album commands one after the other. 36 photos took about 5 minutes.

- **Never pipe an upload** (`| tail`, `| grep`, `| tee`). A pipe into a missing command killed rclone, hid its exit code and left an empty album. The printed commands write a log to `_ingest/upload` and show rclone's own exit code: run them unchanged, and read the log when the code is not 0.
- After the upload, list the albums and run `check`. An exit code alone does not prove that every file is there.
- Use `rclone copy`, never `rclone sync`: `sync` deletes.
- Upload only final files. rclone can take its own uploads out of an album, but they stay in the photo library, and only the owner can delete them there. A wrong upload means work by hand.
- rclone creates the albums itself, one per folder, and can only add to those. It cannot rename or delete an album; the owner does that in the browser.
- A folder with fewer than 5 files goes into the photo library without an album (`gphotos:upload`), because the owner does not want albums with one photo. Change the limit with `--min-album`.
- Files are stored in original quality and count against the storage of the account.
- Limits: 200 MB per photo, 20 GB per clip, 10,000 requests per day. If a run stops at the limit, run the same command the next day; finished files are skipped.
- The listing shows names, not sizes or hashes. `upload_plan.py check` therefore proves that every file is there, not that every byte is right.
- Google merges identical files and keeps the first name, so one of two identical photos can be reported as missing.

Google Photos is not a backup. `archive.py` puts the albums on another disk before the computer and the card are cleared.
