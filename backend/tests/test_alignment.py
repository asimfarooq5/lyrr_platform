import os
import struct
import tempfile
import unittest

from app.services.alignment import mp3_duration_seconds


def mp3(header: bytes, frames: int) -> str:
    """An MP3 whose Info header, as LAME and ffmpeg write it, counts the frames."""
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as fh:
        fh.write(header + bytes(17) + b"Info" + struct.pack(">II", 1, frames) + bytes(400))
    return fh.name


class TestMp3Duration(unittest.TestCase):
    def check(self, header, frames, seconds):
        path = mp3(header, frames)
        self.addCleanup(os.unlink, path)
        self.assertAlmostEqual(mp3_duration_seconds(path), seconds, places=2)

    def test_mpeg1_layer3(self):
        # 44.1 kHz, 1152 samples a frame.
        self.check(bytes([0xFF, 0xFB, 0x50, 0xC0]), 766, 766 * 1152 / 44100)

    def test_mpeg2_layer3(self):
        # 22.05 kHz, 576 samples a frame.
        self.check(bytes([0xFF, 0xF3, 0x50, 0xC0]), 766, 766 * 576 / 22050)


if __name__ == "__main__":
    unittest.main()
