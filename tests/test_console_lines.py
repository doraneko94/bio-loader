"""Interactive console tests using the same chunks a serial driver can return."""
import contextlib
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bio-loader"))
import bio_loader as loader


class Port:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.writes = []
        self.closed = False

    @property
    def in_waiting(self):
        return len(self.chunks[0]) if self.chunks else 0

    def read(self, size):
        chunk = self.chunks.pop(0)
        if len(chunk) > size:
            self.chunks.insert(0, chunk[size:])
        return chunk[:size]

    def write(self, command):
        self.writes.append(command)

    def close(self):
        self.closed = True


def session(port, out, command):
    with patch.object(loader, "open_port", return_value=port), \
         patch.object(loader, "CONSOLE_DRAIN_TIMEOUT", 0.01), \
         patch("builtins.input", side_effect=[command, EOFError]), \
         contextlib.redirect_stdout(out):
        loader.console_mode("same-port")
    assert port.closed


class ConsoleLines(unittest.TestCase):
    def test_echo_and_response_in_one_read(self):
        port = Port([b"[console] test counter capture\r\nCounter signal sequence complete\r\n"])
        out = StringIO()
        session(port, out, "test counter capture")
        self.assertEqual(out.getvalue().splitlines().count("Counter signal sequence complete"), 1)
        self.assertNotIn("[console]", out.getvalue())
        self.assertEqual(port.writes, [b"test counter capture\n"])

    def test_several_lines_and_split_crlf(self):
        port = Port([b"one\ntw", b"o\r", b"\n\nthree\nfour", b"!\n"])
        out = StringIO()
        session(port, out, "test")
        self.assertEqual([line for line in out.getvalue().splitlines()
                          if line and not line.startswith("[")], ["one", "two", "three", "four!"])

    def test_silent_timeout_and_partial_line(self):
        for chunks, expected in [([], []), ([b"partial"], ["partial"])]:
            with self.subTest(chunks=chunks):
                port = Port(chunks)
                out = StringIO()
                with patch.object(loader.time, "sleep", wraps=loader.time.sleep) as idle:
                    session(port, out, "test")
                self.assertTrue(idle.called)
                self.assertEqual([line for line in out.getvalue().splitlines()
                                  if line and not line.startswith("[")], expected)
                self.assertEqual(port.writes, [b"test\n"])

    def test_device_reply_without_optional_readline(self):
        output = StringIO()
        with patch.dict(sys.modules, {"readline": None}):
            session(Port([b"board reply\r\n"]), output, "test")
        lines = output.getvalue().splitlines()
        self.assertTrue(any(line.startswith("[WARN]") and "pyreadline3" in line for line in lines))
        self.assertEqual([line for line in lines if line and not line.startswith("[")], ["board reply"])

    def test_reopen_after_interrupted_drain(self):
        class Interrupt(StringIO):
            def write(self, text):
                if text == "first":
                    raise KeyboardInterrupt
                return super().write(text)

        session(Port([b"first\nstale\n"]), Interrupt(), "test")
        out = StringIO()
        session(Port([b"fresh\n"]), out, "test")
        self.assertNotIn("stale", out.getvalue())
        self.assertEqual(out.getvalue().splitlines().count("fresh"), 1)


if __name__ == "__main__":
    unittest.main()
