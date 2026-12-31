"""Byte sequences for the Lidl Tronic 5890 (model A2Y, firmware V1.06LY).

Protocol facts come from github.com/dimer47/PocketPrinter5890 (docs/PROTOCOL_SPEC.md).
Factory reset and firmware update commands are left out on purpose.
"""

WIDTH = 384
WIDTH_BYTES = WIDTH // 8
BAND_LINES = 24  # one large raster command is dropped by the printer
TEAR_OFF_DOTS = 80  # moves the end of the ticket past the lid

ENABLE = bytes.fromhex("10fff103")
WAKE = bytes(12)
INIT = bytes.fromhex("1b40")
STOP = bytes.fromhex("10fff145")
SERVICE_FRAME = bytes.fromhex("aa0d0a")

QUERIES = {
    "model": bytes.fromhex("10ff20f0"),
    "firmware": bytes.fromhex("10ff20f1"),
    "battery": bytes.fromhex("10ff50f1"),
    "paper": bytes.fromhex("10ff40"),
    "auto_off": bytes.fromhex("10ff13"),
}
PRINTING, NO_PAPER = 1, 4  # bits in the reply to the paper query; 0 means ready
DENSITY = {"light": 0, "medium": 1, "dark": 2}


def feed(dots: int) -> bytes:
    if not 1 <= dots <= 255:
        raise ValueError("feed must be 1-255 dots")
    return bytes([0x1B, 0x4A, dots])


def auto_off_job(minutes: int) -> list[bytes]:
    if not 0 <= minutes <= 255:  # the command carries two bytes, but the printer keeps one
        raise ValueError("Auto-off must be 0-255 minutes")
    return [ENABLE, WAKE, bytes.fromhex("10ff12") + minutes.to_bytes(2, "big"), STOP]


def query_job(query: bytes) -> list[bytes]:
    return [ENABLE, WAKE, query, STOP]


def feed_job(dots: int) -> list[bytes]:
    return [ENABLE, WAKE, INIT, feed(dots), STOP]


def raster_job(raster: bytes, density: str = "medium") -> list[bytes]:
    """Turn packed rows (MSB first, 1 = black) into the commands of one print job."""
    if not raster or len(raster) % WIDTH_BYTES:
        raise ValueError(f"raster must be whole rows of {WIDTH_BYTES} bytes")
    commands = [ENABLE, WAKE, INIT, bytes([0x10, 0xFF, 0x10, 0x00, DENSITY[density]])]
    band = BAND_LINES * WIDTH_BYTES
    for start in range(0, len(raster), band):
        rows = raster[start : start + band]
        header = bytes([0x1D, 0x76, 0x30, 0, WIDTH_BYTES, 0, len(rows) // WIDTH_BYTES, 0])
        commands.append(header + rows)
    return [*commands, feed(TEAR_OFF_DOTS), STOP]


def strip_service_frame(reply: bytes) -> bytes:
    return reply.removesuffix(SERVICE_FRAME)
