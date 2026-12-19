"""Single-dongle receiver for Pirate Audio on Raspberry Pi Zero 2 W."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass, replace
from queue import SimpleQueue
import socket
import subprocess
import threading
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import signal

RATE = 1_200_000
BLOCK = 38400  # 32 ms, multiple of USB packet size and both decimation factors
PRESETS = (
    ("FM radio", 99_500_000, "WFM", 100_000),
    ("NOAA WX", 162_550_000, "NFM", 25_000),
    ("FRS/GMRS", 462_562_500, "NFM", 12_500),
    ("2m Ham", 146_520_000, "NFM", 5_000),
    ("Airband", 121_500_000, "AM", 25_000),
)
STEPS = (1000, 5000, 12500, 25000, 100000, 1000000)
SPANS = (480, 240, 60)


class Decimator:
    """Carry FIR history across blocks aligned to the divide-by-five clock."""

    def __init__(self, rate, cutoff, taps, dtype):
        self.h = signal.firwin(taps, cutoff, fs=rate).astype("f")
        self.history = np.zeros(taps - 1, dtype=dtype)

    def __call__(self, data):
        joined = np.concatenate((self.history, data))
        n = self.history.size
        self.history[:] = joined[-n:]
        out = signal.upfirdn(self.h, joined, down=5)
        return out[n // 5 : (n + len(data)) // 5]


class Receiver:
    def __init__(self, mode):
        self.mode = mode
        wide = mode == "WFM"
        self.channel = Decimator(RATE, 100000, 101, "F")
        self.second = Decimator(
            RATE // 5, 15000 if wide else 7000, 161, "f" if wide else "F"
        )
        self.previous = np.complex64(0)
        self.level = 0.1
        self.sos = signal.butter(
            2, (60, 15000) if wide else (250, 3300), "bandpass", fs=48000, output="sos"
        )
        if wide:
            # North American FM broadcast de-emphasis, 75 microseconds.
            pole = np.exp(-1 / (48000 * 75e-6))
            self.sos = np.vstack((self.sos, [1 - pole, 0, 0, 1, -pole, 0]))
        self.state = np.zeros((len(self.sos), 2))

    def fm(self, iq):
        prev = np.roll(iq, 1)
        prev[0], self.previous = self.previous, iq[-1]
        return np.angle(iq * prev.conj())

    def decode(self, iq):
        # LO is RATE/4 above station. Mixing moves the RTL DC spike out of band.
        shifted = iq.copy()
        shifted.reshape(-1, 4)[:] *= np.array([1, 1j, -1, -1j], "F")
        base = self.channel(shifted)
        if self.mode == "WFM":
            audio = self.second(self.fm(base))
        else:
            narrow = self.second(base)
            audio = np.abs(narrow) if self.mode == "AM" else self.fm(narrow)
        audio, self.state = signal.sosfilt(self.sos, audio, zi=self.state)
        self.level = max(0.0001, self.level * 0.96, np.max(np.abs(audio)))
        return audio / self.level


def battery():
    try:
        with socket.create_connection(("127.0.0.1", 8423), timeout=0.25) as sock:
            sock.sendall(b"get battery\n")
            with sock.makefile("rb") as stream:
                key, value = stream.readline(64).split(b":", 1)
            level = float(value)
            if key == b"battery" and 0 <= level <= 100:
                return round(level)
    except (OSError, ValueError):
        pass
    return None


@dataclass(frozen=True)
class Settings:
    preset: int = 0
    freq: int = PRESETS[0][1]
    step: int = PRESETS[0][3]
    volume: int = 2
    muted: bool = False
    zoom: int = 0

    def press(self, key, long):
        if key in "AB":
            delta = -1 if key == "A" else 1
            if long:
                return replace(self, volume=np.clip(self.volume + delta, 0, 10))
            return replace(
                self,
                freq=max(24_000_000, min(1_700_000_000, self.freq + delta * self.step)),
            )
        if key == "X":
            if long:
                i = (self.preset + 1) % len(PRESETS)
                return replace(self, preset=i, freq=PRESETS[i][1], step=PRESETS[i][3])
            return replace(self, step=STEPS[(STEPS.index(self.step) + 1) % len(STEPS)])
        if long:
            return replace(self, zoom=(self.zoom + 1) % len(SPANS))
        return replace(self, muted=not self.muted)


def spectrum(iq, zoom):
    # Station at -Fs/4, 50 Hz per FFT bin. Peak per display column.
    n = 24000
    half = SPANS[zoom] * 10
    fft = np.fft.fft(iq[:n] * np.hanning(n))
    bins = np.abs(fft[18000 - half : 18000 + half]).reshape(240, -1)
    return 20 * np.log10(bins.max(axis=1) / 12000 + 1e-6)


class Screen:
    def __init__(self):
        path = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
        self.small = ImageFont.truetype(path, 13)
        self.large = ImageFont.truetype(path, 30)
        self.last = None

    def render(self, cfg, db, charge):
        tuning = cfg.freq, cfg.zoom, cfg.preset
        if self.last != tuning:
            self.water = Image.new("RGB", (240, 82))
            self.peak = db.copy()
            self.last = tuning
        self.peak = np.maximum(self.peak - 0.35, db)
        floor = np.median(db) - 6
        intensity = np.clip((db - floor) / 45, 0, 1)
        colors = np.array(
            [[5, 12, 31], [19, 62, 145], [13, 210, 202], [255, 225, 98], [255, 80, 42]]
        )
        row = np.stack(
            [np.interp(intensity * 4, range(5), c) for c in colors.T], axis=1
        )
        self.water.paste(self.water.crop((0, 0, 240, 81)), (0, 1))
        self.water.paste(Image.fromarray(row.astype("uint8")[None]), (0, 0))
        img = Image.new("RGB", (240, 240), "#070f20")
        img.paste(self.water, (0, 136))
        d = ImageDraw.Draw(img)
        name, _, mode, _ = PRESETS[cfg.preset]
        cyan = "#58ead7"
        gold = "#ffca61"
        d.text((6, 2), f"{name} / {mode}", cyan, self.small)
        pct = "--%" if charge is None else f"{charge}%"
        d.text((207, 2), pct, "white", self.small, anchor="ra")
        d.rectangle((212, 6, 233, 15), outline="white")
        d.rectangle((234, 9, 235, 12), fill="white")
        if charge:
            d.rectangle(
                (214, 8, 214 + round(17 * charge / 100), 13),
                fill=cyan if charge > 15 else "#ff584a",
            )
        d.text((4, 17), f"{cfg.freq/1e6:.4f}", "white", self.large)
        d.text((179, 29), "MHz", cyan, self.small)
        d.text(
            (6, 55),
            f"Step {cfg.step/1000:g}k  Span {SPANS[cfg.zoom]}k",
            gold,
            self.small,
        )
        peak_height = (58 * np.clip((self.peak - floor) / 45, 0, 1)).astype(int)
        for x, value in enumerate(intensity):
            d.line((x, 135, x, 135 - int(58 * value)), fill="#248fbb")
            d.point((x, 135 - peak_height[x]), gold)
        d.line((120, 74, 120, 217), fill="white")
        vol = "MUTE" if cfg.muted or not cfg.volume else f"V{cfg.volume}"
        d.text((5, 221), f"A- B+   X Step  Y Mute  {vol}", cyan, self.small)
        return img


def receive(radio, player, controls, frames, stop):
    cfg = Settings()
    tuning = None
    next_frame = 0
    while not stop.is_set():
        while not controls.empty():
            cfg = cfg.press(*controls.get())
        if tuning != (cfg.freq, cfg.preset):
            tuning = cfg.freq, cfg.preset
            radio.center_freq = cfg.freq + RATE // 4
            decoder = Receiver(PRESETS[cfg.preset][2])
            radio.read_bytes(2 * BLOCK)  # discard tuning transient
        raw = np.frombuffer(radio.read_bytes(2 * BLOCK), dtype=np.uint8)
        iq = ((raw.astype("f") - 127.5) / 128).view("F")
        samples = decoder.decode(iq)
        gain = 0 if cfg.muted else (cfg.volume / 10) ** 2
        pcm = (samples * gain * 30000).astype("<i2")
        player.stdin.write(pcm.repeat(2).tobytes())
        player.stdin.flush()
        if time.monotonic() >= next_frame and frames.empty():
            frames.put((cfg, spectrum(iq, cfg.zoom)))
            next_frame = time.monotonic() + 0.12


def bind(btn, name, controls):
    def pressed():
        nonlocal start
        start = time.monotonic()

    def released():
        controls.put((name, time.monotonic() - start >= 0.65))

    start = time.monotonic()
    btn.when_pressed = pressed
    btn.when_released = released


def main():
    import st7789
    from gpiozero import Button
    from rtlsdr import RtlSdr

    parser = argparse.ArgumentParser()
    parser.add_argument("--device", default="plughw:CARD=sndrpihifiberry,DEV=0")
    parser.add_argument("--y-pin", type=int, choices=[20, 24], default=24)
    args = parser.parse_args()
    lcd = st7789.ST7789(
        port=0, cs=1, dc=9, backlight=13, rotation=90, spi_speed_hz=40_000_000
    )
    controls, frames = SimpleQueue(), SimpleQueue()
    stop = threading.Event()
    screen = Screen()
    with ExitStack() as stack:
        stack.callback(lcd.set_backlight, False)
        for key, pin in zip("ABXY", (5, 6, 16, args.y_pin)):
            button = Button(pin, pull_up=True, bounce_time=0.03)
            stack.callback(button.close)
            bind(button, key, controls)
        radio = RtlSdr()
        stack.callback(radio.close)
        radio.sample_rate = RATE
        radio.gain = "auto"
        player = subprocess.Popen(
            [
                "aplay",
                "-q",
                "-D",
                args.device,
                "-t",
                "raw",
                "-f",
                "S16_LE",
                "-r",
                "48000",
                "-c",
                "2",
                "--buffer-time=160000",
            ],
            stdin=subprocess.PIPE,
            bufsize=6144,
        )
        stack.callback(player.wait)
        stack.callback(player.stdin.close)
        stack.callback(player.terminate)

        def display():
            next_poll = 0
            try:
                while not stop.is_set():
                    cfg, db = frames.get()
                    if cfg is None:
                        break
                    if time.monotonic() >= next_poll:
                        charge = battery()
                        next_poll = time.monotonic() + 5
                    lcd.display(screen.render(cfg, db, charge))
            finally:
                stop.set()

        thread = threading.Thread(target=display)
        thread.start()
        try:
            receive(radio, player, controls, frames, stop)
        finally:
            stop.set()
            frames.put((None, None))
            thread.join()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
