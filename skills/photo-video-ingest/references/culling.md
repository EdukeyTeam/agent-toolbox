# Culling

## What the script does

`cull.py` measures sharpness in tiles, motion direction, streaks of lights at night, exposure and faces. Then it groups photos of the same scene and keeps the best: 1 of up to 5 similar photos, 2 of up to 12, 3 of up to 19, 4 of up to 35, then 5. This is meant to be strict. On the card it was made for, 1,060 photos became about 160 scenes, and the owner agreed that the best ones stayed.

The result is `_ingest/cull.csv`; nothing moves before `moves.py stage`. Album photos have three verdicts: `keep`, `look` (goes to "3 not sure" unless decided) and `reject` (goes to "1 blurred" or "2 near-duplicates").

## Your part

1. Look at every `look-*.jpg` sheet. It shows the whole photo and a crop at 100 %.
2. Write one line per decision to `_ingest/overrides.csv`:

```text
name,verdict,by,why
DSC00012.JPG,reject,model,hand moved in front of the lens
DSC00031.JPG,keep,model,soft background but the face is sharp
```

3. Look at the `groups-*.jpg` sheets: is a kept photo worse than a rejected one, for example with closed eyes? You may only send a rejected photo back to `look`. Only the owner can turn a reject into a keep (`by` = `owner`).
4. Run `cull.py` again and look at the numbers.

## Rules

- **Unusable beats unique.** Blurred by movement means out, even if it is the only photo of the moment. "When in doubt keep" is wrong; doubtful photos go to "not sure".
- **Telescope and moon photos** are always soft at 100 %. The script knows them by the missing lens data and rejects only defocused ones. Judge them at normal viewing size.
- **Night:** short streaks on lights are normal. Judge at normal viewing size.
- **A bracket** gets one verdict. If its HDR is already in the album, the HDR moves for all three frames.
- **Photos the owner has culled** are in `owner-kept.txt` and are never judged. Ask before step 6 whether the list is complete, and look for earlier deletions first: files on the card that are missing in the owner's earlier copy, and the Trash. `copy_card.py --existing DIR` finds them.

## Limits

The limits were tuned on 24-megapixel photos from one camera. With another camera, try one album first with `--folder`, and compare the sheets with your own look. The script does not see closed eyes, bad gestures or a finger at the edge. Blur along one direction can be missed when the scene has strong lines in the same direction.
