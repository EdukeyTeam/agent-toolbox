# Horizon

## Why a person or a vision model decides

Code finds lines, but it cannot know which line is level in reality. Alone it solved only 6 of 158 photos correctly. With a vision model that named the right line, the owner accepted all 36 levelled photos. So the script proposes, you decide, and the owner confirms.

## How to decide

`propose` draws candidate lines A, B, C and the verticals V on the photos. Fill `decision` in `_ingest/horizon.csv` and set `by` to `model`:

| What the line is | Decision |
| --- | --- |
| Open sea against the sky, a far straight waterline seen from the front | its letter |
| True verticals near the middle of the photo: building edges, posts | `V` |
| Ship hull, deck, handrail, wave, wake | `none` |
| Shore that runs away from the camera, road, slope, roof edge in perspective | `none` |
| Tilt that belongs to the photo, such as a dance or a selfie | `none` |
| No line fits, but you clearly see the tilt | an angle such as `-1.4`; positive turns clockwise |

If two trusted lines disagree by more than half a degree, write `none`. Also look at the `proposed-*.jpg` sheets: the script is confident there, and it is still sometimes wrong. Overwrite its decision with `none` when the line is bad.

Some tilts are missed without a message. Look through the albums with `sheet.py folder`; for a tilted photo you find there, fill the decision in its row even if the row says `leave`.

`render` leaves tilts under 0.4 degrees alone, refuses more than 5 degrees without `by` = `owner`, and skips a photo when the crop would cut a head. Bracket frames wait for their HDR version: accept the HDR photos first.

## Cheaper deciders (untested)

The vision agent is the proven way. Jev from TypeSafe and GPT-6 Luna accept images and could be much cheaper, but nobody has tested them for this. Jev's image support is experimental and needs an opt-in header; read its current documentation first. Both are outside services, so the owner must agree before any photo is sent.

Test before you switch: take 30 photos with angles the owner has accepted, plus 10 where the right answer is `none`. Give the candidate only the sheets, without the answers. Switch only if it never levels a `none` photo and names the right line in at least 27 of 30.
