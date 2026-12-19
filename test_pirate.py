import io
import unittest
from unittest.mock import patch

import numpy as np
import pirate_radio as p


def station(mode):
    t = np.arange(8 * p.BLOCK) / p.RATE
    tone = np.sin(2 * np.pi * 1000 * t)
    phase = -2 * np.pi * p.RATE / 4 * t
    if mode == "AM":
        iq = (0.5 + 0.3 * tone) * np.exp(1j * phase)
    else:
        deviation = 60000 if mode == "WFM" else 2500
        iq = 0.7 * np.exp(
            1j * (phase + 2 * np.pi * deviation * np.cumsum(tone) / p.RATE)
        )
    return (iq + 0.05).astype("F")


class TestRadio(unittest.TestCase):
    def test_audio(self):
        for mode in ("WFM", "NFM", "AM"):
            with self.subTest(mode=mode):
                rx = p.Receiver(mode)
                iq = station(mode)
                audio = np.concatenate([rx.decode(x) for x in np.split(iq, 8)])
                self.assertEqual(len(audio), len(iq) // 25)
                self.assertLessEqual(np.max(np.abs(audio)), 1)
                bins = np.abs(np.fft.rfft(audio[len(audio) // 2 :]))
                self.assertEqual(np.argmax(bins), 128)
                self.assertGreater(bins[128] ** 2 / np.sum(bins**2), 0.98)

    def test_screen(self):
        screen = p.Screen()
        for i in range(3):
            db = p.spectrum(station("AM"), i)
            self.assertEqual(db.argmax(), 120)
            image = screen.render(p.Settings(zoom=i), db, None)
            self.assertEqual(image.size, (240, 240))

    def test_controls(self):
        s = p.Settings().press("X", True)
        self.assertEqual(s.freq, 162550000)
        self.assertEqual(s.press("A", False).freq, 162525000)
        self.assertEqual(s.press("B", True).volume, 3)
        self.assertTrue(s.press("Y", False).muted)
        self.assertEqual(s.press("Y", True).zoom, 1)

    @patch("pirate_radio.socket.create_connection")
    def test_battery(self, connect):
        sock = connect.return_value.__enter__.return_value
        for response, expected in [
            (b"battery: 0", 0),
            (b"battery: 87.9", 88),
            (b"battery: 101", None),
            (b"bad", None),
        ]:
            sock.makefile.return_value = io.BytesIO(response + b"\n")
            self.assertEqual(p.battery(), expected)
            sock.sendall.assert_called_with(b"get battery\n")
        connect.side_effect = TimeoutError()
        self.assertIsNone(p.battery())

    def test_button_release(self):
        from queue import SimpleQueue
        from unittest.mock import Mock

        controls = SimpleQueue()
        button = Mock()
        p.bind(button, "X", controls)
        with patch("pirate_radio.time.monotonic", side_effect=[1, 1.1, 2, 3]):
            for expected in (False, True):
                button.when_pressed()
                button.when_released()
                self.assertEqual(controls.get_nowait(), ("X", expected))

    def test_playback(self):
        import threading
        from queue import SimpleQueue
        from unittest.mock import Mock

        controls, frames = SimpleQueue(), SimpleQueue()
        stop = threading.Event()
        player, radio = Mock(), Mock()
        raw = station("WFM")[: p.BLOCK].view("f")
        radio.read_bytes.return_value = (raw * 128 + 127.5).astype("uint8").tobytes()
        chunks = []

        def write(chunk):
            chunks.append(np.frombuffer(chunk, "<i2").reshape(-1, 2))
            if len(chunks) == 1:
                controls.put(("Y", False))
            else:
                stop.set()

        player.stdin.write.side_effect = write
        p.receive(radio, player, controls, frames, stop)
        self.assertEqual(radio.center_freq, 99800000)
        self.assertEqual(chunks[0].shape, (1536, 2))
        self.assertTrue(chunks[0].any())
        np.testing.assert_array_equal(chunks[0][:, 0], chunks[0][:, 1])
        self.assertFalse(chunks[1].any())
