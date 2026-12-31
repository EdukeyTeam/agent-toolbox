"""Classic Bluetooth (RFCOMM channel 1) link to the printer.

BLE is avoided: the printer's advert does not say "BR/EDR not supported", so BlueZ tries
classic Bluetooth on the BLE address and fails with "No more profiles to connect to".
"""

import errno
import fcntl
import os
import re
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import protocol, roll

NAME = "Mini Pocket Printer"
CHANNEL = 1
LOCK = Path.home() / ".cache" / "pocket-printer.lock"  # not configurable: all programs must share it
MAC = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", re.IGNORECASE)
NOT_PRINTED = "Nothing was printed."
HINT = f"{NOT_PRINTED} Switch it on, keep it close, and turn Bluetooth off on phones that use it."
MAYBE_PRINTED = "Part or all of it may be on paper: ask someone to check before printing again."


class PrinterError(RuntimeError):
    pass


def config_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "pocket-printer" / "address"


def parse_scan(output: str) -> str | None:
    """Address of the classic entry; the "_BLE" one is a different address."""
    found = re.search(rf"Device ({MAC.pattern}) (?:Name: |Alias: )?{NAME}\s*$", output, re.MULTILINE | re.IGNORECASE)
    return found[1].upper() if found else None


def discover(seconds: int = 12) -> str:
    output = ""
    for command in (["--timeout", str(seconds), "scan", "on"], ["devices"]):
        try:
            result = subprocess.run(["bluetoothctl", *command], capture_output=True, text=True, timeout=seconds + 10)
        except subprocess.TimeoutExpired as error:
            raise PrinterError(f"The Bluetooth scan got stuck. {NOT_PRINTED}") from error
        output += result.stdout
    address = parse_scan(re.sub(r"\x1b\[[0-9;]*[mK]|\r", "", output))
    if not address:
        raise PrinterError(f"Printer not found. {HINT}")
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(address + "\n")
    return address


def address() -> str:
    value = os.environ.get("POCKET_PRINTER_ADDRESS", "").strip()
    if not value and config_file().exists():
        value = config_file().read_text().strip()
    if not value:
        return discover()
    if not MAC.fullmatch(value):
        raise PrinterError(f"Invalid printer address: {value!r}. {NOT_PRINTED}")
    return value


class Printer:
    def __init__(self, sock: socket.socket):
        self.sock = sock

    def send(self, commands: list[bytes]) -> None:
        self.sock.settimeout(20)  # read() leaves a short one behind
        for command in commands:
            self.sock.sendall(command)
            if len(command) <= 12:  # the wake-up must stay a separate packet
                time.sleep(0.05)

    def read(self, timeout: float) -> bytes:
        """Collect a reply until the service frame that ends every exchange."""
        reply, deadline = b"", time.monotonic() + timeout
        while not reply.endswith(protocol.SERVICE_FRAME):
            left = deadline - time.monotonic()
            if left <= 0:
                break
            self.sock.settimeout(left)
            try:
                chunk = self.sock.recv(1024)
            except TimeoutError:
                break
            if not chunk:
                raise PrinterError(f"The printer closed the connection. {NOT_PRINTED}")
            reply += chunk
        if not reply.endswith(protocol.SERVICE_FRAME):
            return b""  # half a reply would be read as a wrong value
        return protocol.strip_service_frame(reply)

    def ask(self, name: str) -> bytes:
        self.send(protocol.query_job(protocol.QUERIES[name]))
        return self.read(3)

    def status(self) -> dict:
        raw = {}
        for name in protocol.QUERIES:
            raw[name] = self.ask(name)
            if not raw[name]:  # a late reply would be read as the next answer
                raise PrinterError(f"The printer did not answer the {name} query. {NOT_PRINTED}")
        paper = "out" if raw["paper"][-1] & protocol.NO_PAPER else "ok" if raw["paper"] in (b"\0", b"\1") else None
        return {
            "model": raw["model"].decode("ascii", "replace"),
            "firmware": raw["firmware"].decode("ascii", "replace"),
            "battery_percent": raw["battery"][1] if len(raw["battery"]) == 2 else None,
            "paper": paper or f"unknown ({raw['paper'].hex()})",
            "paper_left_metres": roll.left(),
            "auto_off_minutes": int.from_bytes(raw["auto_off"], "big"),
        }

    def print_raster(self, raster: bytes, density: str = "medium") -> None:
        """Print and wait for the end. The printer's OK only means that it received the job, even without paper."""
        job = protocol.raster_job(raster, density)
        timeout = 10 + len(raster) / protocol.WIDTH_BYTES / 100
        if (self.ask("paper") or b"\0")[-1] & protocol.NO_PAPER:
            raise PrinterError(f"The printer has no paper. {NOT_PRINTED} Ask someone to put a roll in.")
        self._run(job, timeout)
        roll.use(len(raster) // protocol.WIDTH_BYTES + protocol.TEAR_OFF_DOTS)
        self._wait_until_printed(timeout)

    def _wait_until_printed(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                reply = self.ask("paper")
            except (OSError, PrinterError) as error:
                raise PrinterError(f"Lost the connection while printing. {MAYBE_PRINTED}") from error
            # The end of the OK frame may arrive late: alone (an empty reply) or in front of the answer
            state = reply[-1] if reply else protocol.PRINTING
            if state & protocol.NO_PAPER:
                raise PrinterError(f"The printer has run out of paper. {MAYBE_PRINTED}")
            if state == 0:
                return
            if not state & protocol.PRINTING:
                raise PrinterError(f"The printer reports an unknown state ({state:02x}). {MAYBE_PRINTED}")
            time.sleep(0.1)
        raise PrinterError(f"The printer did not report the end of the job. {MAYBE_PRINTED}")

    def feed(self, dots: int) -> None:
        """Advance the paper. The printer sends no OK for this, so it cannot be confirmed."""
        job = protocol.feed_job(dots)
        try:
            self.send(job)
            roll.use(dots)
            self.read(1)
        except (OSError, PrinterError) as error:
            raise PrinterError("Lost the connection to the printer. The paper may have moved.") from error

    def set_auto_off(self, minutes: int) -> int:
        """Change the idle time before the printer switches off; return what it stored."""
        self.send(protocol.auto_off_job(minutes))
        self.read(1)
        reply = self.ask("auto_off")
        if not reply:
            raise PrinterError(f"The printer did not confirm the auto-off time. {NOT_PRINTED}")
        return int.from_bytes(reply, "big")

    def _run(self, job: list[bytes], timeout: float) -> None:
        """Send a job and wait for the printer's OK, skipping other frames."""
        replies = b""
        try:
            self.send(job)
            deadline = time.monotonic() + timeout
            while b"OK" not in replies:
                self.sock.settimeout(max(0.01, deadline - time.monotonic()))
                chunk = self.sock.recv(1024)
                if not chunk:
                    raise ConnectionError("the printer closed the connection")
                replies += chunk
        except OSError as error:
            raise PrinterError(
                f"No confirmation from the printer ({error}; reply: {replies.hex() or 'none'}). {MAYBE_PRINTED}"
            ) from error


def _wait_until_disconnected(target: str, deadline: float) -> None:
    """Let the previous link close; it lingers about 2 s and resets whatever reuses it."""
    deadline = min(deadline, time.monotonic() + 6)
    while time.monotonic() < deadline:
        try:
            info = subprocess.run(["bluetoothctl", "info", target], capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired as error:
            raise PrinterError(f"Bluetooth on this computer does not respond. {NOT_PRINTED}") from error
        if "Connected: yes" not in info.stdout:
            return
        time.sleep(0.2)


def _open(target: str, deadline: float) -> Printer:
    """Connect and check that the printer answers.

    Retrying is safe here: no print data has been sent yet, so nothing prints twice.
    """
    retry = (errno.EBUSY, errno.ECONNREFUSED, errno.ECONNRESET, errno.EPIPE, errno.ENOTCONN)
    reason = "no time left to connect"
    while time.monotonic() < deadline:
        _wait_until_disconnected(target, deadline)
        if (left := deadline - time.monotonic()) <= 0:
            break
        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        sock.settimeout(min(12, left))
        printer = Printer(sock)
        try:
            sock.connect((target, CHANNEL))
            answered = printer.ask("paper")
            if answered and time.monotonic() < deadline:
                return printer
            reason = "it answered too late" if answered else "it does not answer"
        except PrinterError:
            reason = "it closed the connection"
        except OSError as error:
            reason = str(error)
            if error.errno not in retry:
                sock.close()
                raise PrinterError(f"Cannot connect to the printer ({reason}). {HINT}") from error
        sock.close()
        time.sleep(1)
    raise PrinterError(f"Cannot connect to the printer ({reason}). {HINT}")


@contextmanager
def connect(wait: float = 60) -> Iterator[Printer]:
    """Open the printer within `wait` seconds, or fail before anything is printed.

    Other programs wait their turn, as the printer takes one client at a time.
    """
    if not hasattr(socket, "AF_BLUETOOTH"):
        raise PrinterError("This Python has no Bluetooth sockets; use the system /usr/bin/python3. " + NOT_PRINTED)
    LOCK.parent.mkdir(exist_ok=True)
    with LOCK.open("w") as lock:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise PrinterError(f"Another program is using the printer. {NOT_PRINTED}") from None
                time.sleep(0.2)
        printer = _open(address(), deadline)
        try:
            yield printer
        except OSError as error:
            raise PrinterError(f"Lost the connection to the printer ({error}). {NOT_PRINTED}") from error
        finally:
            printer.sock.close()
