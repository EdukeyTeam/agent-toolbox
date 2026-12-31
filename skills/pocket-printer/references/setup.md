# Set up the pocket printer

Tested with the Lidl Tronic 5890 (IAN 508705_2507, model A2Y, firmware V1.06LY) on Ubuntu 26.04 (BlueZ 5.85) and Arch Linux (BlueZ 5.88). Other models sold under the same name may use another protocol.

## Install on Linux

You need `uv`, `bluetoothctl`, the DejaVu fonts, and a system Python 3.12 or newer. Python builds that `uv` downloads may lack Bluetooth sockets, so use the system one. HTML and SVG printing also needs Google Chrome or Chromium.

```bash
uv tool install --python /usr/bin/python3 --editable <this skill's folder>/scripts
pocket-printer discover
pocket-printer status
```

`--editable` keeps the command in step when the skill is updated. Run the install command again with `--force` if an update changes the dependencies. No pairing and no root are needed. The address is saved in `~/.config/pocket-printer/address`; `POCKET_PRINTER_ADDRESS` overrides it.

## Phones, cloud machines, macOS and Windows

The tool needs Linux with Bluetooth. Termux on Android cannot open Bluetooth sockets, and a cloud machine is out of range. From there, print through a Linux computer near the printer:

```bash
ssh COMPUTER '~/.local/bin/pocket-printer text - --size 36' < note.txt
ssh COMPUTER 'f=$(mktemp --suffix=.png) && cat > "$f" && ~/.local/bin/pocket-printer image "$f"; rm -f "$f"' < card.png
```

Send text through standard input, because `ssh` splits quoted arguments again.

## MCP server

The command is enough for agents with a shell. For other MCP clients:

```bash
claude mcp add --scope user pocket-printer -- pocket-printer-mcp
```

Tools: `printer_status`, `set_roll_metres`, `print_text`, `print_todo`, `print_image`, `print_qr`. Set the client's tool timeout to at least 150 seconds, so it does not give up on a job that still prints.

## Auto-off

`pocket-printer auto-off MINUTES` changes the idle time and shows what the printer stored. The factory value is 20 minutes and the official app offers at most 60. 255 is the largest value it can store.

**To keep it available all the time,** run `pocket-printer auto-off 0`; the setting survives switching the printer off and on. On battery it was still on after 48 idle minutes.

**Charging:** the manual says not to use the printer while it charges, so do not leave it on the cable for agents to print. Charging takes about 2.5 hours. Switched on with a few short prints, it lost about 6% in 1 hour 45 minutes, so expect roughly a day per charge. When `status` shows under 25%, ask the user to charge it, and do not print until they unplug it.

## Why not Bluetooth LE

The printer has a BLE address and a classic Bluetooth address. Its BLE advert does not say that classic Bluetooth is unsupported there, so BlueZ tries classic Bluetooth and fails with `No more profiles to connect to`. Chrome's Web Bluetooth and other BLE apps on Linux fail for this reason. The classic address offers a serial port (RFCOMM channel 1) that takes the same commands.

## Measured behaviour

- Every query reply ends with `AA 0D 0A`. A print job also replies `OK`; a paper feed does not.
- A closed link lingers for about 2 seconds and resets a connection that reuses it. The tool waits for it to close.
- That `OK` only means the job was received; it comes even without paper. The paper query answers `00` when ready, `01` while printing and `04` without paper, so the tool checks before each job and then waits until printing ends.
- Its only sensor sits beside the print head and looks for paper, not for the lid. An open lid lifts the paper away, so it counts as no paper.
- A job sent without paper is lost: it does not print when a roll is put in.
- Light: green when on or fully charged, blue while connected, blinking red when the battery is low, steady red without paper, with the lid open, while charging or when too hot.

`pocket-printer test-strip` prints lines, text sizes, greys and a QR code, to compare densities on a new unit or paper.

The commands come from the protocol notes in [dimer47/PocketPrinter5890](https://github.com/dimer47/PocketPrinter5890). No code was copied.

Which paper fits and where to buy it: [paper](paper.md).
