# Lessons from the first card

Each of these cost real time once. They explain the rules in SKILL.md.

## Look first

- **Numbers without a look are worth nothing.** The first attempt reported good scores for photos the owner rejected at once. Open the photos: at full size for sharpness, at normal size for everything else. A reviewer who read only code and plans approved bad photos.
- **Nothing is done before the owner likes a result.** Show one real photo early. A finished pipeline that makes photos nobody wants is a failure.
- **Contact sheets save most of the cost.** Finding methods was expensive: with Claude Opus, horizon research and labels for 158 photos took 18 minutes and 13 points of a 5-hour limit; culling took 16 minutes and 8 points. With finished scripts only the unsure sheets need a model.

## Brackets and HDR

- **Small brackets are worth merging.** Steps of 0.3-0.7 EV were first called useless and nearly deleted as duplicates. The merged photos were clearly better.
- **Check the scale of the input.** OpenCV `MergeMertens` divides by 255 itself. With 0-1 floats the output is nearly black, and automatic levels hide the mistake. Look at the mean of intermediate images. `hdr.py` stops when a plain merge is more than half an EV off.
- **Do not fake it.** One frame with lifted shadows is not an HDR. When people move too much between the frames, keep the frames or offer a tone edit that is labelled as an edit.
- **Never darken a backlit face** to save the sky.
- **Skin breaks where nobody looks.** Orange and pink patches on sunlit faces were invisible on thumbnails. Check every face at 100 % before originals are replaced.

## Culling

- **Unusable beats unique.** "When in doubt keep" and "unique moment" kept a photo with a 6-second motion blur.
- **Strict thinning was right.** 1,060 photos became about 160 scenes, and the owner agreed.
- **Do not judge again what the owner has judged.** Look for earlier deletions before you cull, and put survivors into `owner-kept.txt`.
- **Some photos need other limits.** Moon and telescope photos are always soft, and night lights show short streaks.

## Horizon and video

- **A line is only level if it is level in reality.** Hulls, handrails, waves and shores in perspective fooled the code again and again.
- **Skip instead of cutting a head.**
- **Steadier is not always better.** Stabilising did not help people on a moving boat and would ruin a dance. Measure, then let the owner watch side by side.

## Files

- **Accepted versions replace their sources** in the album, and the sources go to review. Test results never sit in the album.
- **Never delete a test result before the owner has seen it.** Each new version gets a new folder.
- **Under WSL the free space is wrong:** Linux reports the limit of the virtual disk. Check the free space of the Windows drive before a large copy, and set `--batch-gib`.
- **Never pipe an upload, and warn before a secret can leak.** A broken pipe left an empty album and no error; a pasted `rclone config` summary contained the secret and the token.
- **Run one heavy job at a time.** HDR, video and culling together filled the memory and made everything slower.
- **Turn a new lesson into a script check** or one line here, not into a longer SKILL.md.
- **Look at the whole card before you clear it.** The first card also held 103 clips of an event three months older, with no other copy. The owner had said "clear the card" and did not remember them.
- **The end of the job is free space.** Without an archive step the working disk stayed 96 % full with files that were already in the cloud.
