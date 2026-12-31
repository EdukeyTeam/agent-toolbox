---
name: photo-video-ingest
description: Use when photos and videos from a camera memory card must be copied, sorted into albums, culled, improved and uploaded, or when one of these steps is needed for an existing photo folder - merging exposure brackets into natural HDR photos, removing blurred and near-duplicate photos, straightening horizons, stabilising clips with Gyroflow, uploading albums to Google Photos with rclone, or archiving finished albums on a hard disk and then freeing the computer and the card. Works with JPEG files from any camera and knows the Sony ZV-E10 in detail.
---

# Photo and video ingest
Turn a full memory card into finished albums: the best photo of every scene, natural HDR, level horizons, steady clips. The scripts carry the judgment. Follow the steps in order, and do not pass a gate before it is met. `<skill-dir>` is the folder containing this file. `LIB` is the library folder that the skill creates. The owner is the person whose photos these are.

## Rules for every step
1. **The card is the master** until step 11 has archived everything. Before that, never write to it or delete from it. Never format it.
2. **Move files only with the scripts.** Never use `mv`, `cp` or `rm` in the library. Every move is logged; `moves.py undo` takes it back. Commands that move or delete are a dry run until you add `--apply`: read the dry run first.
3. **Never answer for the owner.** `--owner-said` takes their own words about results they have seen. If you cannot ask now, stop at the gate, finish what does not depend on it, and report what is waiting.
4. **Look at the photos before you trust a number.** Open the sheets the scripts write. Judge sharpness at full size, everything else at normal viewing size.
5. **A bracket is one unit.** Three exposures of one scene are not duplicates, even when they look almost the same. The scripts refuse to split them; do not work around that.
6. **Results wait in `_preview`** until the owner accepts them. A changed setting gets a new version name. Do not delete earlier versions.
7. **Photos stay on this computer.** Ask the owner before you send any photo to another service or model than the one you already run on.
8. **Look at contact sheets, not single photos,** and tell the owner the number of sheets and the expected cost before you look at more than about 20.
9. **A refusal from a script is an answer,** not an obstacle: read its reason. Why these rules exist: [lessons](references/lessons.md). Read them once before the first run.

## Set up
Needs Python 3.10 to 3.12 and `uv`. Video also needs `ffmpeg`, and Gyroflow for stabilising. Tested on Linux; the scripts avoid Linux-only calls, but macOS and Windows are untested. The last line is often lost between tool calls: repeat it at the start of every call. Every script explains itself with `--help`.
```bash
uv venv --python 3.12 ~/.cache/photo-video-ingest/venv
uv pip install --python ~/.cache/photo-video-ingest/venv/bin/python -r "<skill-dir>/scripts/requirements.txt"
S="<skill-dir>/scripts"; PY=~/.cache/photo-video-ingest/venv/bin/python; LIB="/path/to/library"; CARD="/path/to/card"; ARCHIVE="/path/to/archive/2026"
```
In the library, `_ingest` holds logs, tables and sheets, `_inbox` new files, `_review` photos that left the albums, `_preview` new versions. All other folders are albums.

## The steps
### 1. Ask first
Ask everything in one message: where the library goes; which places and events are on the card, with dates; folders they want for special things such as telescope photos; which series they have already culled; where earlier copies of these photos are; what to leave out; whether and where to upload.

**Gate:** the owner answered. Write the answers to `LIB/_ingest/notes.md` after step 2 has created the folder.

### 2. Copy and verify
```bash
$PY "$S/copy_card.py" --lib "$LIB" --card "$CARD"            # plan: size, free space, gaps. Add --existing DIR for earlier copies
$PY "$S/copy_card.py" --lib "$LIB" --card "$CARD" --apply    # copy; run again to resume. On a short disk add --batch-gib 20
$PY "$S/copy_card.py" --lib "$LIB" --verify
```
**Gate:** `--verify` exits with 0; a failed copy counts as an error. If the plan listed files the owner seems to have deleted before, you asked and added `--owner-deleted skip` or `--owner-deleted copy`. With batches, take each batch through steps 3 and 4, then copy the next one, until `--verify` lists no waiting files. A verified batch says nothing about the rest of the card.

### 3. Index and lock brackets
```bash
$PY "$S/index.py" --lib "$LIB"
$PY "$S/sheet.py" sessions --lib "$LIB"
```
**Gate:** you looked at the session sheets, and the number of brackets is plausible. Ask about every bracket the summary calls incomplete or tells you to check. Camera details: [Sony ZV-E10](references/sony-zv-e10.md).

### 4. Organise by place and day
Fill the column `folder` in `LIB/_ingest/folders.csv`: one folder per place and day, for example `2026-05-01 Harbour walk`. If one session covers two places, add a row whose `what` is a range such as `DSC00010..DSC00042`. Photos after midnight may stay with the evening before. Write photos the owner has already culled into `LIB/_ingest/owner-kept.txt`, one name, range or folder per line; they are never judged again.
```bash
$PY "$S/moves.py" organise --lib "$LIB"            # dry run, then again with --apply
```
**Gate:** the owner confirmed the folder names, and `moves.py status` reports 0 missing.

### 5. HDR
```bash
$PY "$S/hdr.py" list --lib "$LIB"                                             # most contrast first
$PY "$S/hdr.py" render --lib "$LIB" --sets B00010 --version hdr-v1            # one set with a bright sky
$PY "$S/hdr.py" render --lib "$LIB" --all --version hdr-v1 --owner-said "..." # only after the owner's yes; about 40 s per set
$PY "$S/moves.py" accept --lib "$LIB" --version hdr-v1 --owner-said "..."     # dry run, then again with --apply
$PY "$S/hdr.py" edit --lib "$LIB" --sets B00020 --version edit-v1             # one refused set; then --all and accept as above
```
Show the owner the first photo at full size. After the batch, look at every sheet in `LIB/_ingest/sheets/hdr-v1` for ghosts, halos, grey skies, and dark or discoloured faces (the sheet shows the largest one at 100 %); name bad ones to the owner and accept the rest with `--names`. What to look for, and the `dramatic` option: [HDR](references/hdr.md).

**Refused sets** (people moved): never force or fake an HDR. Tell the owner how many there are and offer a tone edit of the reference frame alone, named `_edit`. Say that it is an edit, not an HDR. It needs its own version and passes the same gate; `accept` puts the edit into the album and all three frames into review 4. If the owner does not want it, the set keeps its three frames.

**Gate:** the owner said yes to the first photo before the batch, and to the batch before `accept`; for HDR and for edits separately.

### 6. Cull
```bash
$PY "$S/cull.py" --lib "$LIB"
$PY "$S/sheet.py" cull --lib "$LIB"
```
Decide the cases on the `look-*.jpg` sheets in `LIB/_ingest/overrides.csv` (`name,verdict,by,why`, with `by` = `model`), and check the winners on the `groups-*.jpg` sheets. An unusable photo goes, even of a unique moment. What you cannot decide stays `look` and goes to "not sure". Run `cull.py` again after every change, then:
```bash
$PY "$S/moves.py" stage --lib "$LIB"               # dry run, then again with --apply
```
**Gate:** you looked at all `look` sheets, and `status` reports 0 missing. Expect strong thinning. Details: [culling](references/culling.md).

### 7. Horizon
```bash
$PY "$S/horizon.py" propose --lib "$LIB"
$PY "$S/horizon.py" render --lib "$LIB" --version level-v1
$PY "$S/moves.py" accept --lib "$LIB" --version level-v1 --owner-said "..."   # dry run, then again with --apply
```
Between `propose` and `render`, look at the `ask-*.jpg` and `proposed-*.jpg` sheets and fill the column `decision` in `LIB/_ingest/horizon.csv`, with `by` = `model`. Name a line only if it is level in reality: open sea, a far waterline, or a true vertical. Otherwise write `none`. Examples: [horizon](references/horizon.md).

**Gate:** the owner saw the before/after sheets and said yes.

### 8. Video
```bash
$PY "$S/video.py" stabilise --lib "$LIB" --clip C0001.MP4 --version video-v1 --methods gyro
$PY "$S/video.py" compare --lib "$LIB" --clip C0001.MP4 --versions "$LIB/_preview/video-v1/ALBUM/C0001_gyro.mp4" --out "$LIB/_ingest/sheets/C0001.mp4"
```
Run `video.py focus` on dark clips first, and look at a few frames: leave out a clip that never gets sharp. Ask which clips to stabilise. Leave out clips where the movement is wanted, such as dancing. Try one clip first. Boats, tilted clips and focus loss: [video](references/video.md).

**Gate:** the owner watched the comparison. Put the chosen files into the album with `moves.py accept --lib "$LIB" --version video-v1 --names C0001_gyro.mp4 --owner-said "..."`: dry run, then again with `--apply`.

### 9. Owner review
Give the owner the paths of the albums and the four `_review` folders: 1 blurred, 2 near-duplicates, 3 not sure, 4 replaced. Bring photos back with `moves.py restore --names`, move more out with `moves.py stage --names ... --bin 1`.

**Gate:** the owner says the albums are final, and "3 not sure" is decided.

### 10. Upload
First run the connection check, the first line below. If it does not say OK, **tell the owner before anything else: "Never paste the client secret, the login token or the output of `rclone config` into this chat; its last summary prints both."** Then follow the [one-time setup](references/google-photos-setup.md): the owner runs it alone, in their own terminal.
```bash
bash "$S/setup_google_photos.sh" --check
$PY "$S/upload_plan.py" plan --lib "$LIB" --remote gphotos:
$PY "$S/upload_plan.py" check --lib "$LIB" --uploaded "$LIB/_ingest/uploaded.txt"
```
`plan` prints the `rclone` commands: a test with 3 files, one album per folder (none for a folder with fewer than 5 files), then the listing that `check` reads. Run them exactly as printed and never pipe an upload. Limits: [Google Photos](references/google-photos.md).

**Gate:** every command ended with `rclone exit code: 0`, the owner saw the 3 test files online before the rest goes up, and `check` exits with 0.

### 11. Archive on another disk
Finished photos live in the cloud and on an archive disk, never on the working computer. **Remind the owner of this step yourself** and ask them to connect the disk; the job is not done before step 12. Follow the folder naming the archive already uses.
```bash
$PY "$S/archive.py" copy --lib "$LIB" --to "$ARCHIVE" --clip-originals         # dry run, then again with --apply
$PY "$S/archive.py" clear-card --lib "$LIB" --to "$ARCHIVE" --card "$CARD"     # dry run: lists what exists only on the card
$PY "$S/archive.py" copy --lib "$LIB" --to "$ARCHIVE" --card "$CARD" --day 2026-05-01 --folder "2026-05-01 Workshop"   # dry run, then --apply
```
A card often holds older events that nobody mentioned. Name them to the owner, look at some frames for the folder name, and archive them with the last command.

**Gate:** every `copy --apply` ended with 0 failed.

### 12. Free the computer and the card
Ask once, with numbers: what goes, what stays, where the copies are, and how many rejected files will exist nowhere. Then take the commands one after the other, each finished before the next starts. `list` writes the list; the other three are dry runs that print a plan hash. Run each again with `--apply --plan HASH --owner-said "..."`.
```bash
$PY "$S/delete_approved.py" list --lib "$LIB" --bins 1 2 4
$PY "$S/delete_approved.py" run --lib "$LIB" --copy-at "$CARD" --uploaded "$LIB/_ingest/uploaded.txt"
$PY "$S/archive.py" clean --lib "$LIB" --to "$ARCHIVE"
$PY "$S/archive.py" clear-card --lib "$LIB" --to "$ARCHIVE" --card "$CARD"
```
The card goes last, because it proves the copies of rejected photos. Skip the first two when review 1, 2 and 4 are empty, and skip the last when the owner wants to keep the card as it is. Without an upload, replace `--uploaded ...` with `--not-uploading`. Never delete anything another way. Remove your own test renders and copies on other machines too.

**Gate:** every command you ran with `--apply` ended with 0. Finish with a short report: counts per album, where the archive is, free space on the computer, the archive disk and the card, and the advice to format the card in the camera.
