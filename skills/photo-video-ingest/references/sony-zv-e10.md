# Sony ZV-E10 and other Sony cameras

Checked on ZV-E10 files. Other recent Sony cameras use the same tags, but look at the result of `index.py` before you trust it.

## Files on the card

- Photos: `DCIM/100MSDCF/DSC00001.JPG`, and `.ARW` next to it when RAW is on. A RAW file follows its JPEG in every move.
- Clips: `PRIVATE/M4ROOT/CLIP/C0001.MP4` with a small `C0001M01.XML`. The XML moves with its clip. `THMBNL` holds previews only and is skipped.
- Numbers restart after 9999 and after a format, so a second card can hold the same names. `copy_card.py` then asks for `--prefix`.

## Brackets

- The maker note holds `ReleaseMode` (tag 0xB049; 5 = exposure bracket, 2 = normal burst) and `SequenceNumber` (tag 0xB04A). `index.py` reads both without exiftool.
- Sequence 1 is the base exposure, 2 the darker one, 3 the brighter one. A new set starts at 1, even when two sets follow each other within a second. Time gaps alone join or split sets wrongly.
- The menu step says 0.3 EV or 0.7 EV; that is small, and it is still enough for a clearly better photo.
- The exposure bias in EXIF is exact, while the shutter time is rounded. In dim light the camera changes ISO instead of the shutter time within a set. The scripts handle both.
- A set that lost a frame, also the middle one, stays together and is reported as incomplete with the missing frame. A set of three then gets no HDR.

## Times, lenses and clips

- Photos carry local time with an offset (`OffsetTimeOriginal`). Clips carry UTC in the container. `index.py` converts clips with the offset of the photos. If the camera clock was wrong, tell the owner; do not change files.
- A manual lens or a telescope adapter shows as lens `----` with aperture 0. `index.py` counts these photos per session, and `cull.py` judges them with the telescope limits.
- Clips contain gyro data that Gyroflow reads directly, together with the lens profile. Active SteadyShot works too, but the camera has already cropped the picture.
- Sound is PCM. Stabilised clips get AAC.
