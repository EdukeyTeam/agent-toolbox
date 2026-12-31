import asyncio
import io
import shutil
import socket
import threading

import pytest
from mcp import Client
from PIL import Image
from pocket_printer import cli, mcp_server, protocol, render, roll, transport


@pytest.fixture(autouse=True)
def own_state(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def test_job_has_activation_bands_and_stop():
    job = protocol.raster_job(bytes(48 * 60), "dark")
    assert job[0] == bytes.fromhex("10fff103") and job[1] == bytes(12)
    bands = [c for c in job if c.startswith(b"\x1dv0")]
    assert [b[6] for b in bands] == [24, 24, 12]
    assert bands[0][:8] == bytes([0x1D, 0x76, 0x30, 0, 48, 0, 24, 0]) and len(bands[0]) == 8 + 24 * 48
    assert job[-1] == bytes.fromhex("10fff145")


def test_raster_is_msb_first_and_black_is_one():
    image = Image.new("L", (384, 1), 255)
    image.putpixel((0, 0), 0)
    image.putpixel((9, 0), 0)
    assert render.to_raster(image)[:2] == b"\x80\x40"


def test_scan_picks_the_classic_entry():
    scan = (
        "[NEW] Device 5E:00:00:00:00:01 Mini Pocket Printer_BLE\n[NEW] Device 55:00:00:00:00:01 Mini Pocket Printer\n"
    )
    assert transport.parse_scan(scan) == "55:00:00:00:00:01"
    assert transport.parse_scan(scan.splitlines()[0]) is None
    assert transport.parse_scan("[CHG] Device 55:00:00:00:00:01 Name: Mini Pocket Printer\n") == "55:00:00:00:00:01"


def test_long_words_wrap_without_losing_text():
    font = render._font(26)
    lines = render._wrap("see https://example.com/" + "a" * 90 + " end", font, 370)
    assert all(font.getlength(line) <= 370 for line in lines)
    assert "".join(lines).replace(" ", "") == "seehttps://example.com/" + "a" * 90 + "end"


def test_limits_protect_the_paper():
    with pytest.raises(ValueError, match="Too long"):
        render.text("line\n" * 500)
    with pytest.raises(ValueError):
        render.text("  ")
    with pytest.raises(ValueError, match="Too long"):
        render.text("x" * 200_000)
    with pytest.raises(ValueError, match="Too much data"):
        render.qr("x" * 1500)
    assert render.text("hello" + "\n" * 100).height == render.text("hello").height


def fake_printer(reply: bytes, *paper: bytes):
    """Answer print jobs with `reply` and paper queries with each `paper` value in turn, then with "ok"."""
    states = iter(paper)
    ours, theirs = socket.socketpair()
    received = bytearray()

    def serve():
        seen = 0
        while data := theirs.recv(4096):
            received.extend(data)
            if received.endswith(protocol.STOP):
                job, seen = received[seen:], len(received)
                query = protocol.QUERIES["paper"] in job
                theirs.sendall(next(states, b"\0") + protocol.SERVICE_FRAME if query else reply)

    threading.Thread(target=serve, daemon=True).start()
    return transport.Printer(ours), received


def test_print_waits_for_ok():
    printer, received = fake_printer(b"OK\xaa\r\n")
    printer.print_raster(bytes(48 * 30))
    paper = protocol.query_job(protocol.QUERIES["paper"])
    assert bytes(received) == b"".join([*paper, *protocol.raster_job(bytes(48 * 30)), *paper])


def test_nothing_is_sent_without_paper():
    printer, received = fake_printer(b"OK\xaa\r\n", b"\4")
    with pytest.raises(transport.PrinterError, match="no paper. Nothing was printed"):
        printer.print_raster(bytes(48))
    assert b"\x1dv0" not in received


def test_print_waits_until_the_paper_stops():
    printer, received = fake_printer(b"OK\xaa\r\n", b"\0", b"\1", b"\1", b"\0")
    printer.print_raster(bytes(48))
    assert received.count(protocol.QUERIES["paper"]) == 4


@pytest.mark.parametrize("late", [b"\1", protocol.SERVICE_FRAME + b"\1", b""])
@pytest.mark.parametrize("out", [b"\4", b"\5"])
def test_paper_that_runs_out_is_reported(late, out):
    printer, _ = fake_printer(b"OK", b"\0", late, out)
    with pytest.raises(transport.PrinterError, match="run out of paper.*may be on paper"):
        printer.print_raster(bytes(48))


def test_unknown_end_of_a_job_warns_about_paper():
    printer, _ = fake_printer(b"OK", b"\0", b"\2")
    with pytest.raises(transport.PrinterError, match=r"unknown state \(02\).*may be on paper"):
        printer.print_raster(bytes(48))
    printer, _ = fake_printer(b"", *[b"\1"] * 50)
    with pytest.raises(transport.PrinterError, match="did not report the end.*may be on paper"):
        printer._wait_until_printed(0.3)
    ours, theirs = socket.socketpair()
    theirs.close()
    with pytest.raises(transport.PrinterError, match="Lost the connection.*may be on paper"):
        transport.Printer(ours)._wait_until_printed(1)


def test_print_without_ok_is_an_error():
    printer, _ = fake_printer(b"\x04\xaa\r\n")
    with pytest.raises(transport.PrinterError, match="No confirmation.*may be on paper"):
        printer._run(protocol.raster_job(bytes(48)), 0.5)


def test_mcp_tools_reach_the_printer(monkeypatch):
    from contextlib import contextmanager

    printer, received = fake_printer(b"OK\xaa\r\n")
    monkeypatch.setattr(transport, "connect", contextmanager(lambda *_: iter([printer])))

    async def run():
        async with Client(mcp_server.mcp) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            return names, await client.call_tool("print_todo", {"title": "Dziś", "items": ["żółw", "maçã"]})

    names, result = asyncio.run(run())
    assert names == {"printer_status", "set_roll_metres", "print_text", "print_todo", "print_image", "print_qr"}
    assert not result.is_error and received.endswith(protocol.STOP)


def test_reset_right_after_connecting_is_retried(monkeypatch):
    class FakeSocket:
        made = 0

        def __init__(self, *_):
            FakeSocket.made += 1
            self.fails = FakeSocket.made < 3

        def connect(self, _): ...
        def settimeout(self, _): ...
        def close(self): ...

        def sendall(self, _):
            if self.fails:
                raise ConnectionResetError(104, "Connection reset by peer")

        def recv(self, _):
            return b"\0\xaa\r\n"

    monkeypatch.setattr(transport.socket, "socket", FakeSocket)
    monkeypatch.setattr(transport.time, "sleep", lambda _: None)
    monkeypatch.setattr(transport, "_wait_until_disconnected", lambda *_: None)
    assert transport._open("55:00:00:00:00:01", transport.time.monotonic() + 30).ask("paper") == b"\0"
    assert FakeSocket.made == 3


def test_other_frames_before_ok_are_skipped():
    printer, _ = fake_printer(b"\x01\x04\xaa\r\nOK\xaa\r\n")
    printer.print_raster(bytes(48))


def test_link_lost_mid_job_warns_about_paper():
    ours, theirs = socket.socketpair()
    theirs.close()
    with pytest.raises(transport.PrinterError, match="may be on paper"):
        transport.Printer(ours)._run(protocol.raster_job(bytes(48)), 1)


def test_agent_sees_why_a_print_failed(monkeypatch):
    def offline(*_):
        raise transport.PrinterError(f"Cannot connect. {transport.HINT}")

    monkeypatch.setattr(transport, "connect", offline)

    async def run():
        async with Client(mcp_server.mcp) as client:
            return [
                (await client.call_tool("print_text", args)).content[0].text
                for args in ({"text": "hi"}, {"text": "hi", "size": 5})
            ]

    offline_text, size_text = asyncio.run(run())
    assert "Switch it on" in offline_text and "Nothing was printed" in offline_text
    assert "12-120" in size_text


def test_second_client_waits_then_gives_up(monkeypatch, tmp_path):
    monkeypatch.setattr(transport, "LOCK", tmp_path / "lock")
    monkeypatch.setenv("POCKET_PRINTER_ADDRESS", "55:00:00:00:00:01")
    printer, _ = fake_printer(b"OK\xaa\r\n")
    monkeypatch.setattr(transport, "_open", lambda *_: printer)
    with transport.connect(), pytest.raises(transport.PrinterError, match="Another program"):
        with transport.connect(wait=0.3):
            pass


def test_photo_styles_keep_the_average_brightness():
    grey = Image.new("L", (384, 60), 150)
    for dithered in (render.STYLES["photo"](grey), render.STYLES["contrast"](grey)):
        assert set(dithered.tobytes()) <= {0, 255}
        assert abs(sum(dithered.tobytes()) / (384 * 60) - render.tone(grey, 1.3).getpixel((0, 0))) < 20


def test_picture_is_scaled_and_transparent_areas_stay_white(tmp_path):
    path = tmp_path / "drawing.png"
    Image.new("RGBA", (768, 200), (0, 0, 0, 0)).save(path)
    page = render.picture(path, "line-art")
    assert page.size == (384, 100) and set(render.to_raster(page)) == {0}


def test_ok_counts_even_if_the_link_drops_right_after():
    ours, theirs = socket.socketpair()
    theirs.sendall(b"OK")
    printer = transport.Printer(ours)
    threading.Thread(target=lambda: (theirs.recv(9999), theirs.close()), daemon=True).start()
    printer.sock.settimeout(1)
    printer._run([protocol.STOP], 1)


def test_connecting_stops_at_the_deadline(monkeypatch):
    with pytest.raises(transport.PrinterError, match="Nothing was printed"):
        transport._open("55:00:00:00:00:01", transport.time.monotonic() - 1)


def test_stuck_bluetooth_is_explained(monkeypatch):
    def stuck(*_, **__):
        raise transport.subprocess.TimeoutExpired("bluetoothctl", 5)

    monkeypatch.setattr(transport.subprocess, "run", stuck)
    with pytest.raises(transport.PrinterError, match="does not respond. Nothing was printed"):
        transport._open("55:00:00:00:00:01", transport.time.monotonic() + 5)


def test_auto_off_is_big_endian_and_read_back():
    assert protocol.auto_off_job(240)[2] == bytes.fromhex("10ff1200f0")
    with pytest.raises(ValueError):
        protocol.auto_off_job(256)
    printer, received = fake_printer(b"\x00\xf0\xaa\r\n")
    assert printer.set_auto_off(240) == 240
    assert bytes.fromhex("10ff1200f0") in received


def test_photo_becomes_strokes_without_specks(tmp_path):
    path = tmp_path / "photo.png"
    scene = Image.new("L", (384, 200), 200)
    scene.paste(90, (100, 50, 280, 150))
    scene.putpixel((20, 20), 0)
    scene.save(path)
    sketch, ink = render.picture(path, "sketch"), render.picture(path, "ink")
    for page in (sketch, ink):
        assert set(page.tobytes()) == {0, 255}
        assert page.getpixel((20, 20)) == 255
    assert ink.getpixel((190, 100)) == 0  # ink keeps dark areas black
    assert sketch.getpixel((190, 100)) == 255  # the inside of a shape stays white
    assert 0 in [sketch.getpixel((x, 100)) for x in range(95, 106)]


def test_nearly_black_pages_are_refused(tmp_path):
    path = tmp_path / "dark.png"
    Image.new("L", (384, 100), 40).save(path)
    with pytest.raises(ValueError, match="would be black"):
        render.picture(path, "line-art")


def test_dark_qr_codes_are_refused(monkeypatch):
    monkeypatch.setattr("sys.argv", ["pocket-printer", "qr", "https://example.com", "--density", "dark"])
    with pytest.raises(SystemExit, match="do not scan.*Nothing was printed"):
        cli.main()


def test_long_text_wraps_every_word_inside_the_margins():
    words = ("Zażółć gęślą jaźń, a coração não pára de imprimir. " * 12).split()
    font = render._font(26)
    lines = render._wrap(" ".join(words), font, 372)
    assert " ".join(lines).split() == words and len(lines) > 10
    page = render.black_and_white(render.text(" ".join(words)))
    assert page.convert("L").crop((380, 0, 384, page.height)).getextrema() == (255, 255)


@pytest.mark.skipif(not any(map(shutil.which, render.BROWSERS)), reason="needs Chrome or Chromium")
def test_html_and_svg_become_pages_cut_to_their_content(tmp_path):
    html = tmp_path / "my card.html"
    html.write_text('<body style="margin:0"><div style="height:100px;border:4px solid;box-sizing:border-box">')
    svg = tmp_path / "box.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 50">'
        '<rect x="2" y="2" width="92" height="46" fill="none" stroke="black" stroke-width="4"/></svg>'
    )
    assert render.picture(html).size == (384, 100)
    assert render.picture(svg).size == (384, 200)
    html.write_text(
        '<!doctype html><body style="margin:0"><img src="box.svg" style="display:block;width:192px">'
        '<svg width="96" height="50" style="display:block"><defs><path id="a" d="M0 0H96V50H0Z"/></defs>'
        '<use href="#a"/></svg>'
    )
    assert render.picture(html).size == (384, 150)  # files beside the page and inline symbols both load
    html.write_text("<body>")
    with pytest.raises(ValueError, match="nothing dark enough"):
        render.picture(html)
    html.write_text('<div style="height:9000px;border:4px solid">')
    with pytest.raises(ValueError, match="Too long"):
        render.picture(html)


def test_missing_browser_or_page_is_explained(monkeypatch, tmp_path):
    monkeypatch.setattr(render.shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match="Chrome"):
        render.picture(tmp_path / "card.html")
    monkeypatch.setattr(render.shutil, "which", lambda name: name)
    with pytest.raises(ValueError, match="No such file"):
        render.picture(tmp_path / "card.html")


def test_tone_brightens_and_never_reaches_full_black():
    ramp = Image.linear_gradient("L")
    toned = render.tone(ramp, 1.3)
    assert toned.getextrema() == (38, 255)
    assert toned.getpixel((0, 128)) > ramp.getpixel((0, 128))


@pytest.mark.skipif(not any(map(shutil.which, render.BROWSERS)), reason="needs Chrome or Chromium")
def test_pages_are_measured_by_the_dots_that_print(tmp_path):
    page = tmp_path / "card.html"
    page.write_text(
        '<body style="margin:0;background:#fafafa"><div style="height:80px;background:repeating-linear-gradient(90deg,#000 0 4px,#fff 4px 12px)">'
    )
    assert render.picture(page).size == (384, 80)
    page.write_text('<body style="color:#ccc">too pale')
    with pytest.raises(ValueError, match="nothing dark enough"):
        render.picture(page)
    page.write_text('<body>top<div style="height:4500px"></div>bottom')  # white where 50 cm ends
    with pytest.raises(ValueError, match="Too long"):
        render.picture(page)


def test_unanswered_auto_off_is_an_error():
    printer, _ = fake_printer(protocol.SERVICE_FRAME)
    with pytest.raises(transport.PrinterError, match="did not confirm.*Nothing was printed"):
        printer.set_auto_off(240)


def test_status_reads_every_field_and_rejects_silence():
    replies = {"model": b"A2Y", "firmware": b"V1", "battery": b"\0\x5a", "paper": b"\0", "auto_off": b"\0\x14"}
    printer = transport.Printer(None)
    printer.ask = replies.get
    assert printer.status() == {
        "model": "A2Y",
        "firmware": "V1",
        "battery_percent": 90,
        "paper": "ok",
        "paper_left_metres": None,
        "auto_off_minutes": 20,
    }
    replies["paper"] = b"\4"
    assert printer.status()["paper"] == "out"
    replies["battery"] = b""
    with pytest.raises(transport.PrinterError, match="battery.*Nothing was printed"):
        printer.status()


def test_no_connection_attempt_after_the_deadline(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(transport.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(transport, "_wait_until_disconnected", lambda *_: clock.__setitem__(0, 26.0))
    monkeypatch.setattr(transport.socket, "socket", lambda *_: pytest.fail("connected after the deadline"))
    with pytest.raises(transport.PrinterError, match="no time left"):
        transport._open("55:00:00:00:00:01", 25)


def test_preview_reads_stdin_and_reports_the_length(monkeypatch, tmp_path, capsys):
    target = tmp_path / "ticket.png"
    monkeypatch.setattr("sys.argv", ["pocket-printer", "text", "-", "--preview", str(target)])
    monkeypatch.setattr("sys.stdin", io.StringIO("Leite\npão"))
    cli.main()
    with Image.open(target) as image:
        assert image.mode == "1" and image.width == 384
        assert f"({image.height / 80:.1f} cm of paper)" in capsys.readouterr().out


def test_empty_qr_code_is_refused():
    with pytest.raises(ValueError, match="no content"):
        render.qr(" ")


@pytest.mark.skipif(not any(map(shutil.which, render.BROWSERS)), reason="needs Chrome or Chromium")
def test_web_pages_cannot_run_scripts_or_reach_a_server(tmp_path):
    hits = []
    server = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=lambda: hits.append(server.accept()), daemon=True).start()
    address = f"http://127.0.0.1:{server.getsockname()[1]}/"
    page = tmp_path / "card.html"
    page.write_text(
        f'<body style="margin:0"><div style="height:80px;border:4px solid;box-sizing:border-box">'
        f'<img src="{address}"></div><iframe src="inner.html"></iframe><object data="inner.html"></object><script>document.body.innerHTML = "<hr><hr><hr>"</script>'
    )
    # a framed file has its own policy, so frames must not load at all
    (tmp_path / "inner.html").write_text(
        '<script>document.body.innerHTML = "<h1>ran</h1>"</script><body bgcolor="black">'
    )
    printed = render.black_and_white(render.picture(page)).convert("L")
    assert printed.histogram()[0] / (384 * printed.height) < 0.1
    assert not hits


def test_half_a_reply_is_not_a_value():
    ours, theirs = socket.socketpair()
    theirs.sendall(b"\0")
    assert transport.Printer(ours).read(0.2) == b""


def test_feed_that_loses_the_link_does_not_claim_nothing_happened():
    ours, theirs = socket.socketpair()
    threading.Thread(target=lambda: (theirs.recv(4), theirs.close()), daemon=True).start()
    with pytest.raises(transport.PrinterError, match="may have moved"):
        transport.Printer(ours).feed(80)


def test_feed_counts_paper_even_if_the_link_is_lost():
    roll.set_left(1)
    printer, _ = fake_printer(protocol.SERVICE_FRAME)
    printer.feed(80)
    assert roll.left() == pytest.approx(0.99)

    ours, theirs = socket.socketpair()
    size = len(b"".join(protocol.feed_job(80)))
    threading.Thread(target=lambda: (theirs.recv(size, socket.MSG_WAITALL), theirs.close()), daemon=True).start()
    with pytest.raises(transport.PrinterError):
        transport.Printer(ours).feed(80)
    assert roll.left() == pytest.approx(0.98)


@pytest.mark.parametrize("command", [["feed", "300"], ["auto-off", "300"]])
def test_bad_values_fail_before_connecting(monkeypatch, command):
    monkeypatch.setattr("sys.argv", ["pocket-printer", *command])
    monkeypatch.setattr(transport, "connect", lambda *_: pytest.fail("connected"))
    with pytest.raises(SystemExit, match="255.*Nothing was printed"):
        cli.main()


def test_paper_is_counted_and_a_low_roll_gives_a_reminder(monkeypatch, capsys):
    from contextlib import contextmanager

    printer, _ = fake_printer(b"OK\xaa\r\n")
    monkeypatch.setattr(transport, "connect", contextmanager(lambda *_: iter([printer])))
    printer.print_raster(bytes(48 * 80))
    assert roll.left() is None and roll.reminder() == ""

    monkeypatch.setattr("sys.argv", ["pocket-printer", "roll", "1.55"])
    cli.main()
    printer.print_raster(bytes(48 * 80))  # 1 cm and 1 cm of tear-off
    assert roll.left() == pytest.approx(1.53) and roll.reminder() == ""

    monkeypatch.setattr("sys.argv", ["pocket-printer", "text", "a\nb\nc\nd\ne\nf"])
    cli.main()
    assert "Only about 1.5 m of paper is left" in capsys.readouterr().out


@pytest.mark.parametrize("metres", [-1, 101, float("nan")])
def test_impossible_roll_lengths_are_refused(metres):
    with pytest.raises(ValueError, match="0-100"):
        roll.set_left(metres)


@pytest.mark.parametrize("content", ["150", "inf", "nan", "-2", "many"])
def test_a_broken_roll_file_does_not_fail_a_print(content):
    roll.state_file().parent.mkdir(parents=True)
    roll.state_file().write_text(content)
    printer, _ = fake_printer(b"OK\xaa\r\n")
    printer.print_raster(bytes(48 * 80))
    assert roll.left() is None


def test_mcp_can_start_the_paper_countdown():
    assert "9 m" in mcp_server.set_roll_metres(9)
    assert roll.left() == 9
