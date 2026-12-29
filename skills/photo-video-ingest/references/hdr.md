# HDR from brackets

## What good looks like

The default is `natural`: a bright foreground, readable faces, visible clouds, and detail even in the brightest strip of sky. The photo should look like the place felt, not like an effect. `dramatic` has stronger contrast and clouds; offer it only as a second version of a few photos.

Even a bracket of only 0.3-0.7 EV gives a clearly better photo. The gain comes from the real merge plus careful local tone. Averaging the frames alone gives almost nothing, so never judge a bracket as useless from a quick fusion test.

## First photo

`hdr.py list` sorts the sets by contrast. Take one near the top with a bright sky, a dark foreground and, if possible, a face. Render it, open the sheet, then show the owner the full-size file. If they want a change, render a new version (`hdr-v2`) and keep the first.

## Looking at the batch

One sheet per set shows the base frame next to the result. Check:

- **Ghosts:** double edges on people, branches, waves and flags.
- **Halos:** a bright or dark band where roofs, hills or heads meet the sky.
- **Sky:** clouds have shape, and the brightest strip is not flat white or grey.
- **Faces:** no darker than before, natural skin colour. A backlit face must never get darker. Look at every face at 100 %: orange, pink or yellow patches do not show on a thumbnail. If skin is damaged, keep the original.
- **White areas:** white clothes, fur and boats stay white, without grey or coloured patches.
- **Mood:** a sunset still looks like a sunset, night still looks like night.

The scripts check the mean brightness and the darkest faces, but only a look finds ghosts and halos.

The left side of the sheet is the reference frame, which gave the photo its shape. It is the base frame unless another one is clearly sharper; tell the owner when it is not the base.

## Skin

Tone mapping damaged sunlit skin on 3 of 32 merged photos. Every look therefore gives skin the colour of the reference frame back; its lightness may rise a little but not fall. On 25 of 26 photos with people this was enough. It works around the faces the detector finds, and less strongly on other skin in the same photo. A photo without a detected face is not touched, because sand, wood and sunsets have skin colours too. So look closely at people who are turned away.

## Refused sets

`hdr.py` prints a reason: the scene moved too much, no frame is sharp, the exposures do not match EXIF, a face would get darker, or the result came out too dark. This is correct and can be common: on a moving boat with people close to the camera, 23 of 56 sets were refused. Never pass off one frame as an HDR, and never loosen the limits to get a result.

Offer the owner a tone edit instead, one photo per set:

1. `hdr.py edit --sets ID --version edit-v1` takes the reference frame alone (the base, or a clearly sharper one) and gives it the same look and skin protection. It accepts only sets that `render` refused, and it can refuse too, for example when no frame is sharp.
2. Call it an edit when you show it. The file name ends in `_edit`, and the sheet and the EXIF software field say so as well. Burnt-out areas stay burnt out: one frame holds no more light.
3. After the owner's yes: `--all --owner-said "..."`, look at every sheet, then `moves.py accept`. All three frames go to review 4.

Without an edit the set keeps its three frames, and culling later treats it as one unit.

## Time and memory

About 40 s and up to 3 GB of memory per 24-megapixel set. `--jobs 2` is safe with 8 GB free. A stopped batch continues when you run the same command again; a photo that was not finished is made again.

If culling will remove many sets anyway and time matters, run step 6 first and `hdr.py render --all` afterwards: only sets that are still in the albums are rendered.
