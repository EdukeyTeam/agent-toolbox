"""Print to the Lidl Tronic 5890 pocket printer over classic Bluetooth."""

import argparse
import json
import sys

from . import protocol, render, roll, transport


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pocket-printer", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("discover", help="find the printer and remember its address")
    commands.add_parser("status", help="show model, battery and paper")
    commands.add_parser("feed", help="advance the paper").add_argument("dots", type=int, nargs="?", default=80)

    commands.add_parser("auto-off", help="set the idle minutes before the printer switches off").add_argument(
        "minutes", type=int
    )

    commands.add_parser(
        "roll", help="set the metres of paper on the roll, to get a reminder before it ends"
    ).add_argument("metres", type=float)

    output = argparse.ArgumentParser(add_help=False)
    output.add_argument("--preview", metavar="PNG", help="save the ticket as a picture instead of printing")
    output.add_argument("--density", choices=("light", "medium", "dark"), default="medium")

    text = commands.add_parser("text", parents=[output], help="print text ('-' reads stdin)")
    text.add_argument("content")
    text.add_argument("--size", type=int, default=24)
    text.add_argument("--bold", action="store_true")
    text.add_argument("--align", choices=("left", "center", "right"), default="left")

    todo = commands.add_parser("todo", parents=[output], help="print a checklist")
    todo.add_argument("items", nargs="+")
    todo.add_argument("--title", default="")

    image = commands.add_parser("image", parents=[output], help="print a picture, or an HTML or SVG file")
    image.add_argument("path")
    image.add_argument(
        "--style",
        choices=tuple(render.STYLES),
        default="photo",
        help="photo and contrast use dots; ink and sketch redraw a photo as strokes; line-art is for ready drawings",
    )

    commands.add_parser("test-strip", parents=[output], help="print samples to judge the settings (10 cm)")

    qr = commands.add_parser("qr", parents=[output], help="print a QR code")
    qr.add_argument("content")
    qr.add_argument("--caption", default="")
    return parser


def run(args: argparse.Namespace) -> str:
    match args.command:
        case "discover":
            return transport.discover()
        case "status":
            with transport.connect() as printer:
                return json.dumps(printer.status(), indent=2)
        case "feed":
            protocol.feed(args.dots)  # check the value before connecting
            with transport.connect() as printer:
                printer.feed(args.dots)
            return "Sent (the printer does not confirm a feed)"
        case "auto-off":
            protocol.auto_off_job(args.minutes)
            with transport.connect() as printer:
                return f"The printer now reports auto-off after {printer.set_auto_off(args.minutes)} minutes"
        case "roll":
            roll.set_left(args.metres)
            return f"Counting down from {args.metres:g} m of paper on this computer"
        case "text":
            content = sys.stdin.read() if args.content == "-" else args.content
            page = render.text(content, args.size, args.bold, args.align)
        case "todo":
            page = render.checklist(args.title, args.items)
        case "image":
            page = render.picture(args.path, args.style)
        case "qr":
            if args.density == "dark":
                raise ValueError("Dark QR codes do not scan, because the dots merge; use medium")
            page = render.qr(args.content, args.caption)
        case "test-strip":
            page = render.test_strip(f"density: {args.density}")
    if args.preview:
        render.black_and_white(page).save(args.preview)
        return f"Saved {args.preview} ({page.height / 80:.1f} cm of paper)"
    with transport.connect() as printer:
        printer.print_raster(render.to_raster(page), args.density)
    return f"Printed {page.height / 80:.1f} cm{roll.reminder()}"


def main() -> None:
    args = build_parser().parse_args()
    try:
        message = run(args)
    except transport.PrinterError as error:
        sys.exit(f"Error: {error}")
    except (ValueError, OSError) as error:
        sys.exit(f"Error: {error}. {transport.NOT_PRINTED}")
    print(message)


if __name__ == "__main__":
    main()
