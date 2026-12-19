# Tiny Specan on Pirate Audio

Use a Pi Zero 2 W with a soldered header, the [Pirate Audio 3W Stereo Amp](https://shop.pimoroni.com/products/pirate-audio-3w-stereo-amp), compatible passive speakers, and an RTL-SDR with an antenna on the USB data port via OTG. Power off before connecting the boards. Wire each speaker to its own + and − pair. Keep the amplifier outputs isolated from ground and from each other.

Start with a stable USB supply. For portable use, the optional PiSugar S mounts underneath and supplies up to 5 V at 2.5 A. Check clearance and power stability with the SDR plugged in before raising the volume. If the Pi resets or USB drops out, check `vcgencmd get_throttled` and test with a powered USB hub.

## Set up Raspberry Pi OS Lite 64-bit (Trixie)

Run these commands from the extracted project directory. Leave the original Adafruit scanner service stopped during use. Both programs need exclusive access to the dongle.

```sh
sudo apt update
sudo apt install -y rtl-sdr alsa-utils python3-venv python3-numpy python3-scipy python3-pil python3-gpiozero python3-lgpio python3-spidev fonts-dejavu-core
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install st7789==1.0.1 pyrtlsdr==0.5.2
sudo nano /boot/firmware/config.txt
```

Under `[all]`, enable these settings once. Change any existing `dtparam=audio=on` to off.

```ini
dtparam=spi=on
dtparam=audio=off
dtoverlay=hifiberry-dac
gpio=25=op,dh
```

Reboot. The [Pimoroni examples](https://github.com/pimoroni/pirate-audio) use SPI0 CE1, DC 9, backlight 13 and 90° rotation. BCM 25 enables the DAC. A/B/X/Y are active low on BCM 5/6/16/24. For pre-January 23, 2020 boards use `--y-pin 20`.

## First reception

1. Run `aplay -l` and find the HiFiBerry card. With speakers at a distance, try the quiet tone below. Substitute your ALSA card ID if different.
   ```sh
   .venv/bin/python -c 'import numpy as n, sys; sys.stdout.buffer.write((500*n.sin(2*n.pi*440*n.arange(48000)/48000)).astype("<i2").repeat(2).tobytes())' | aplay -D plughw:CARD=sndrpihifiberry,DEV=0 -t raw -f S16_LE -r 48000 -c 2
   ```
2. Run `rtl_test -s 1200000` for a few seconds and stop with Ctrl+C. If DVB has claimed the dongle, temporarily unload its driver with `sudo modprobe -r dvb_usb_rtl28xxu` when no TV application is using it. For permissions errors check the RTL-SDR udev rules and membership in the audio, spi, gpio and plugdev groups.
3. Start `.venv/bin/python pirate_radio.py`. Use e.g. `--device plughw:1,0` if the DAC is card 1 and the default name fails. Ctrl+C exits. Tune from 99.5 MHz to a strong local FM station. For faster startup tuning, edit the first entry in `PRESETS` (Hz).

| Button | Tap | Hold ≥0.65 s and release |
| --- | --- | --- |
| A | Tune down | Volume down |
| B | Tune up | Volume up |
| X | Cycle step | Next preset and demodulator |
| Y | Mute / unmute | Cycle display span |

The white line marks the tuned frequency. Gold dots show recent peaks. Span changes only the view. The display uses relative levels. Tuning stays in the selected mode until you switch presets. Broadcast FM uses 75 µs de-emphasis. NOAA, FRS/GMRS and 2 m use narrow FM, and airband uses AM. Mono audio goes to both speakers at 48 kHz. There is no squelch, so empty channels can be loud. Keep volume low while tuning.

## PiSugar S power indicator

The [PiSugar S](https://docs.pisugar.com/docs/product-wiki/battery/pisugar-s-series) supplies power without software. It cannot report remaining charge or charging status. Skip the PiSugar power manager. By default the receiver leaves GPIO 3 alone and hides the indicator.

To show the power source, disable I²C-1 (set `dtparam=i2c_arm=off` in the boot configuration), shut down and power off, then set the PiSugar S AUTO switch to ON. Boot and run

```sh
.venv/bin/python pirate_radio.py --pisugar-s
```

Connect the charger to the PiSugar S. The upper right should show EXT (external power present, GPIO 3 low). Unplug the charger and check for BAT (battery power, GPIO 3 high). The wake button shares this line and can briefly trigger EXT. AUTO also allows startup when external power returns.

If you use I²C-1, keep AUTO off and omit the flag. AUTO holds the I²C clock low while plugged in. Shut the Pi down before the battery runs flat because the S can cut power without warning.

## Verification

Run `.venv/bin/python -m unittest -v` without attached hardware to check synthetic reception, stereo PCM, mute, zoom, buttons and simulated power source changes. Physical pin behavior, sustained real-time throughput, RF sensitivity, speaker output and battery runtime still need bench testing.
