---
name: pocket-printer
description: Print small paper tickets on a Lidl Tronic 5890 "Mini Pocket Printer" (57 mm thermal paper, no ink). Use when the user asks to print or "put on paper" a to-do or shopping list, checklist, note, label, sticker, QR code, flashcard, drawing, coloring page or photo and does not name another printer; mentions the small, pocket, thermal or Lidl printer, including its battery, auto-off, paper refills, sticky rolls and where to buy them, setup, MCP server or a failed connection; wants a photo or idea turned into a picture for it; or has a finished result they must carry away from the screen, such as a list for a shop. Not for A4 or color printing, PDF export, or other label and receipt printers (Zebra, Brother, Dymo, Phomemo).
---

# Pocket printer

Prints 48 mm (384 dots) wide at 203 dpi, black only, through the `pocket-printer` command. If the command is missing, or you run on a phone or a remote server, read [setup](references/setup.md) first.

## When to print

- **Asked to print:** print once, without asking again. Ask only if the content is unclear or the ticket is longer than 30 cm.
- **On your own initiative:** at most one ticket of up to 10 cm per task, between 08:00 and 21:00 local time, and only when paper helps more than chat: a list to take to a shop, a label, a code to scan. Say in your reply that you printed it.
- **Scheduled jobs:** only ones the user set up.
- **Never print** passwords, keys, client or personal data of others, logs or long reports. Tickets lie around where anyone can read them.

## Print

```bash
pocket-printer status
pocket-printer text "Milk, bread" --size 36 --bold
pocket-printer todo "Call the bank" "Send the invoice" --title "Today"
pocket-printer qr "https://example.com" --caption "Course materials"
pocket-printer image drawing.png --style line-art
pocket-printer image card.html
```

`text -` reads standard input. Print commands take `--density light|medium|dark` and `--preview file.png`, which saves the exact dots and shows the paper length instead of printing.

1. For a picture, a QR code or a new layout, use `--preview` and look at the file first. Paper is the last step, not the test.
2. Print once and read the result:

| Result | Meaning | Do |
|---|---|---|
| `Printed N cm` | The printer had paper and finished the job | Report it. You cannot see the paper, so do not claim it looks good |
| `Nothing was printed` | Safe to repeat | Fix the cause, then try once more |
| `no paper` | The light on the printer is red | Ask the user to put a roll in, [restart the paper count](#paper), then print once more. If they have none, give the link from [paper](references/paper.md) |
| `may be on paper` | Unknown | Do not repeat. Ask the user to look |

**Battery:** when `status` shows under 25%, ask the user to charge the printer. Its manual forbids use while charging, so print only after they unplug it.

**Density:** keep `medium`, the best on paper. `dark` thickens lines and closes narrow gaps, so use it only for sparse, bold drawings. QR codes do not scan when dark, and the tool refuses them.

## Make a picture

| You have or need | Do |
|---|---|
| List, note, label, code | `todo`, `text` or `qr` |
| Card, table, form, icons with text | Write HTML with inline SVG, print the `.html` file |
| Simple drawing, diagram, maze | Write an SVG with 3-4 px strokes on a 384-wide `viewBox` |
| Free illustration, colouring page | Image model with the prompt below, crop the white margins, then `--style line-art` |
| Photo | Crop to one subject, then `photo`, or preview other styles for a special look |

**Styles for `image`:**

- `photo` (default): fine grey dots. The best choice for most photos.
- `contrast`: almost the same on paper, but very light areas stay pure white.
- `ink`: redraws the photo as bold pen strokes and keeps dark areas black. Looks like a comic.
- `sketch`: quick outlines of a photo. They have gaps, so for a real colouring page use an image model.
- `line-art`: for ready black and white drawings, logos and screenshots of text. On a photo it gives black blobs.

`ink` and `sketch` need a sharp subject on a calm background; fur, grass and wood grain turn into short dashes.

**Rules**

- Only 384 dots fit across, so one subject should fill the width. Turn wide pictures by 90 degrees.
- Do not resize or dither the picture yourself. The tool scales, corrects brightness and converts in the right order; resizing a dithered picture makes noise.
- Outlines 3-4 dots, details at least 2, white gaps at least 3. In a 1024 px source, strokes of 8-11 px.
- Avoid large black areas: they heat the head and drain the battery. The tool refuses pictures that are over 60% black.
- Add text with HTML or `text`, never inside a generated picture.

**HTML:** set `body { margin: 0; width: 384px; background: #fff; color: #000 }`, use a sans-serif font of at least 20 px, bold only for emphasis, and borders of at least 3 px. Use no greys, shadows or gradients. Scripts, frames and web addresses do not load; local pictures do. The page is cut below its last black dot, up to 50 cm.

**Prompt for an image model**

> Black and white colouring page of [ONE SUBJECT], filling the frame, full figure, plain white background. Very thick uniform black outlines, about 1% of image width. Large simple closed shapes, wide gaps between lines, few details. No shading, grey, gradients, hatching, texture, solid black fills or text.

## Text and codes

- Sizes: keep the default 24, which saves paper. 36-40 looks sharper, so use it for titles, children and lists read at a distance. 20 is the smallest.
- Polish and Portuguese letters print well. So do simple symbols (★ ✔ → € °). Most emoji (✅ 🎉 👍 🛒) print as empty boxes, so check them with `--preview`.
- QR codes: keep links under 84 characters for the largest dots, and remove tracking parameters. The tool refuses codes that would be too dense to scan.

## Paper

When a print message says the roll is low, or the user asks about paper, stickers, colours, refills or health, read [paper](references/paper.md): which rolls fit, links with prices and reviews, and safer choices for children. After a new roll, run `pocket-printer roll METRES` (MCP: `set_roll_metres`).

Prints fade with heat, light and alcohol, so suggest a photo of anything worth keeping.

## If it does not connect

1. It switches itself off when idle, and you cannot wake it. Ask the user to switch it on. If this happens often, suggest `pocket-printer auto-off 0` and regular charging; see [auto-off](references/setup.md#auto-off).
2. It accepts one device at a time. Ask the user to turn Bluetooth off on phones that use it.
3. Run `pocket-printer discover` to find it again after a reset or for a new unit.

Do not pair it in the system settings and do not use its `_BLE` entry, Web Bluetooth demos or BLE apps on Linux; [setup](references/setup.md#why-not-bluetooth-le) explains why. Never send factory reset (`10 FF 04`) or firmware update commands.
