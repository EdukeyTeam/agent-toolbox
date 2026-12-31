"""MCP server (stdio) for the pocket printer. Every print tool uses real paper."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image

from . import render, roll, transport

mcp = MCPServer(
    "pocket-printer",
    instructions="If a print call times out, the ticket may be on paper: ask the user to look before printing again.",
)
Density = Literal["light", "medium", "dark"]


# Short, so a job cannot start printing after the client timed out and the agent gave up
WAIT = 25


@contextmanager
def _readable_errors() -> Iterator[None]:
    """The SDK hides other exceptions, and an agent that sees no reason just prints again."""
    try:
        yield
    except transport.PrinterError as error:
        raise ToolError(str(error)) from error
    except (ValueError, OSError) as error:
        raise ToolError(f"{error}. {transport.NOT_PRINTED}") from error


def _print(page: Image.Image, density: Density) -> str:
    with transport.connect(WAIT) as printer:
        printer.print_raster(render.to_raster(page), density)
    return f"Printed {page.height / 80:.1f} cm{roll.reminder()}"


@mcp.tool()
def printer_status() -> dict:
    """Read model, firmware, battery, paper and auto-off time. Uses no paper."""
    with _readable_errors(), transport.connect(WAIT) as printer:
        return printer.status()


@mcp.tool()
def set_roll_metres(metres: float) -> str:
    """Record the length of a new paper roll, so that prints give a reminder before it ends. Uses no paper."""
    with _readable_errors():
        roll.set_left(metres)
        return f"Counting down from {metres:g} m of paper on this computer"


@mcp.tool()
def print_text(
    text: str,
    size: int = 24,
    bold: bool = False,
    align: Literal["left", "center", "right"] = "left",
    density: Density = "medium",
) -> str:
    """Print text on a 48 mm wide ticket. Wraps lines; Polish and Portuguese letters work, most emoji do not."""
    with _readable_errors():
        return _print(render.text(text, size, bold, align), density)


@mcp.tool()
def print_todo(items: list[str], title: str = "", density: Density = "medium") -> str:
    """Print a checklist with an empty box before each item."""
    with _readable_errors():
        return _print(render.checklist(title, items), density)


@mcp.tool()
def print_image(
    path: str,
    style: Literal["photo", "contrast", "ink", "sketch", "line-art"] = "photo",
    density: Density = "medium",
) -> str:
    """Print a local picture, scaled to the paper width, or an HTML or SVG file laid out 384 px wide.

    line-art: ready drawings, diagrams, text. photo or contrast: grey made of dots.
    ink: redraws a photo as bold strokes. sketch: quick outlines of a photo, with gaps.
    """
    with _readable_errors():
        return _print(render.picture(path, style), density)


@mcp.tool()
def print_qr(content: str, caption: str = "", density: Literal["light", "medium"] = "medium") -> str:
    """Print a QR code with an optional caption. Dark density is not offered: those codes do not scan."""
    with _readable_errors():
        return _print(render.qr(content, caption), density)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
