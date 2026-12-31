# Video

## Tools

`ffmpeg` and `ffprobe` from the system. Gyroflow 1.7 or newer from its [official releases](https://github.com/gyroflow/gyroflow/releases); pass the program with `--gyroflow PATH` or the environment variable `GYROFLOW`. On Linux it may need the system library `libc++`. The scripts run it without a window.

## Choose the method

| Clip | Method |
| --- | --- |
| Filmed on land, walking or standing | `gyro` |
| Filmed from a boat, towards the shore | `gyro`, and `optical` as a second version |
| People on the same boat, moving with it | none; it rarely helps |
| Movement is wanted: dancing, a pan with a runner | none |
| Tilted, or a sea or far horizon is visible | `lock` and `gyro`; the owner preferred `lock` |

`gyro` uses the camera's motion data with a gentle zoom limit of 112 %. It improved almost every land clip. `optical` follows the picture only; it won on 2 of 8 boat clips. `lock` also keeps the horizon level, with a zoom limit of 118 %.

## Decide

```bash
$PY "$S/video.py" measure --lib "$LIB" --clip C0001.MP4 --versions a.mp4 b.mp4    # smaller is steadier
$PY "$S/video.py" compare --lib "$LIB" --clip C0001.MP4 --versions a.mp4 b.mp4 --out grid.mp4
```

The number only sorts the versions. Look at frames from the start, middle, end and any jump first: a steadier version that cuts off a head or a person loses to the original. The owner watches the comparison and decides, because a steadier clip can still wobble at the edges or feel wrong. Use `--long-edge 1920` for a quick trial and render the chosen version at full size under a new version name.

## Lost focus

`video.py focus` lists times where the picture gets soft. It is only a proposal: fast pans look the same to it. If the owner wants a clip cut, keep every sharp part, not only the longest.

## Dark figures against a bright sky

A shadow curve can rescue such a clip: `curves=all='0/0 0.08/0.17 0.25/0.40 0.6/0.68 1/1'` in ffmpeg. Check that sky and skin stay natural, and offer it as a second version. In your own shell loops set `LC_ALL=C`: with a decimal comma, times from `awk` or `bc` break ffmpeg.

## After accept

The stabilised clip takes the place of the original, which goes to `_review/4`. Look at the date of the first uploaded clip online; if it is wrong, tell the owner before you upload the rest.
