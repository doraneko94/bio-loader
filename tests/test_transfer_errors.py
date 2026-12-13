"""Exercise real upload commands and data chunks with scripted device replies."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bio-loader"))
import bio_loader as loader


class SerialPeer:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.lines = []
        self.writes = []
        self.timeouts = 0
        self.closed = False

    def write(self, data):
        self.writes.append(data)
        self.lines.extend(next(self.replies, []))

    def readline(self):
        if self.lines:
            return (self.lines.pop(0) + "\r\n").encode()
        self.timeouts += 1
        return b""

    def close(self):
        self.closed = True


class TransferErrors(unittest.TestCase):
    def upload(self, peer):
        with TemporaryDirectory() as work, patch.object(loader, "open_port", return_value=peer), \
             patch.object(loader, "wait_for_ready"):
            image = Path(work, "program.bin")
            image.write_bytes(b"abcd")
            loader.send_bio("test", str(image), [1, 2], 50_000, 0)

    def test_permanent_error_stops_at_each_upload_stage(self):
        for demo in ("counter", "serialpdm"):
            reason = f"ERR run test {demo} close before changing the BIO"
            for stage in range(5):  # pin, clk, binary chunk, pad, reload
                with self.subTest(demo=demo, stage=stage):
                    replies = [["OK"], ["OK"], ["OK"], ["SUCCESS"], ["BIO load successful"]]
                    replies[stage] = ["[console] bio ...", "ERRATA informational log", reason]
                    peer = SerialPeer(replies[:stage + 1])
                    output = StringIO()
                    with patch.object(loader.time, "sleep") as sleep, redirect_stdout(output), \
                         self.assertRaises(SystemExit) as exit_status:
                        self.upload(peer)
                    self.assertIn(reason, str(exit_status.exception.code))
                    self.assertNotIn("Reload complete", output.getvalue())
                    self.assertEqual(len(peer.writes), stage + 1)
                    self.assertEqual(peer.timeouts, 0)
                    sleep.assert_not_called()
                    self.assertTrue(peer.closed)

    def test_bare_err_retries_command_and_identical_chunk(self):
        peer = SerialPeer([["ERR"], ["OK"], ["OK"], ["ERR"], ["OK"], ["SUCCESS"], ["BIO load successful"]])
        with patch.object(loader.time, "sleep") as sleep:
            self.upload(peer)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(peer.writes[0], peer.writes[1])
        self.assertEqual(peer.writes[3], peer.writes[4])
        self.assertEqual(peer.writes[-1], b"bio reload\n")
        self.assertEqual(peer.timeouts, 0)

    def test_repeated_bare_err_stops_at_retry_limit(self):
        peer = SerialPeer([["ERR"]] * (loader.MAX_RETRIES + 1))
        with patch.object(loader.time, "sleep"), self.assertRaises(SystemExit):
            self.upload(peer)
        self.assertEqual(len(peer.writes), loader.MAX_RETRIES + 1)
        self.assertTrue(peer.closed)
