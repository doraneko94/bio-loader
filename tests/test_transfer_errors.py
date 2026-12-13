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
    def upload(self, peer, image_bytes=b"abcd"):
        with TemporaryDirectory() as work, patch.object(loader, "open_port", return_value=peer), \
             patch.object(loader, "wait_for_ready"):
            image = Path(work, "program.bin")
            image.write_bytes(image_bytes)
            loader.send_bio("test", str(image), [1, 2], 50_000, 0)

    def test_permanent_error_stops_at_each_upload_stage(self):
        for reason in ("ERR pin unavailable", "ERR cannot write program"):
            for stage in range(5):  # pin, clk, binary chunk, pad, reload
                with self.subTest(reason=reason, stage=stage):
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

    def test_lost_completion_ack_does_not_repeat_a_destructive_command(self):
        for size, before_commit in [(4, 1), (loader.MAX_CODE_BYTES, loader.NUM_CHUNKS - 1)]:
            with self.subTest(size=size):
                peer = SerialPeer([["OK"]] * (2 + before_commit) + [[]])
                with self.assertRaisesRegex(SystemExit, "repeat the entire upload"):
                    self.upload(peer, bytes(size))
                self.assertEqual(len(peer.writes), 3 + before_commit)
                self.assertNotIn(b"bio reload\n", peer.writes)

    def test_premature_success_cannot_start_a_partial_image(self):
        peer = SerialPeer([["OK"], ["OK"], ["SUCCESS"]])
        with self.assertRaisesRegex(SystemExit, "unexpected SUCCESS"):
            self.upload(peer, bytes(128))
        self.assertEqual(len(peer.writes), 3)

    def test_silent_nonterminal_chunk_and_bare_err_on_pad_can_retry(self):
        peer = SerialPeer([["OK"], ["OK"], [], ["OK"], ["ERR"], ["SUCCESS"], ["BIO load successful"]])
        with patch.object(loader.time, "sleep"):
            self.upload(peer)
        self.assertEqual(peer.writes[2], peer.writes[3])
        self.assertEqual(peer.writes[4:6], [b"bio pad\n"] * 2)
