# Firmware: a receive-only extension of ESP-SDR

[ListenToSpace.com](https://listentospace.com/#get) offers firmware downloads and a WebSerial flasher that checks the image and chip. The C6 and S3 release images ran on real boards; a write using the site’s flasher has not yet been tried on physical hardware. The command-line instructions below are the tested route.

**The foundation is [ESP-SDR](https://github.com/ESPARGOS/esp-sdr) by Florian Euchner / ESPARGOS (GPL-3.0).** They found the undocumented debug path that hands the raw ADC samples of an ESP32 to its CPU, and wrote the receiver, tuning, gain, filter and serial code. Without it there is nothing here. This folder holds our additions as four headers and one patch against commit `3ab3b65b`.

| | from ESP-SDR `3ab3b65b` | added here |
|---|---|---|
| Raw 10-bit I/Q from the dump engine at 80, 40, 16 MS/s | yes | |
| Tuning 1842 to 2209 MHz through the 5/6 LO divider | yes | measured limits: 1777 to 2929 MHz on the C6, 1831 to 2799 on the S3, 1784 to 2910 on the ESP32 |
| Manual gain, analog filter, recalibration | yes | |
| Start | through the Wi-Fi driver in `WIFI_MODE_NULL` | without the Wi-Fi driver: no MAC, no network stack in the image |
| Transmit interlock | receive-only by design | tone generator refused after boot and counted, `TXAUDIT` |
| `TB`: snapshots that start on an exact CPU cycle, `FSB1` frames with CRC-32 | | yes |
| `PN`: on-chip FFT panorama with 76 us retuning (cached synthesiser registers) | | yes |
| `PL`: on-chip phase logger for up to 16 tones | | yes |
| `ANT 0/1/2`: board antenna, external antenna, **switch released** as a negative control (XIAO ESP32-C6; other boards have no switch and say so) | | yes |

**Which board?** The Seeed XIAO ESP32-C6 is the one everything was made for and tested with. An ESP32-S3 works too, with less: read [ESP32-S3](#esp32-s3) first, then use the same two options.

## Option A: ready-made file, 2 minutes, no ESP-IDF
For the **Seeed XIAO ESP32-C6**; for an ESP32-S3 the file and the command are [below](#flash-an-esp32-s3). Download **[`esp32c6-space-observatory-v1.2.0-rx-only-merged.bin`](https://github.com/Keven-Crick/esp32-space-observatory/releases/download/v1.4.0/esp32c6-space-observatory-v1.2.0-rx-only-merged.bin)** from the v1.4.0 release. Check it against [FIRMWARE-SHA256SUMS.txt](https://github.com/Keven-Crick/esp32-space-observatory/releases/download/v1.4.0/FIRMWARE-SHA256SUMS.txt). It is one file with everything in it, and it goes to address **`0x0`**. Flashing replaces what was on the board.

**In the browser**, with Chrome or Edge on a computer:
1. Close everything else that uses the board: `server.py`, serial monitors, other browser pages.
2. Open https://espressif.github.io/esptool-js/, press **Connect** and choose the board (`USB JTAG/serial debug unit`).
3. **Change Flash Address from `0x1000`, which the page fills in, to `0x0`.** Choose the file. Press **Program**.
4. When it is done, press **Disconnect**, unplug the board and plug it in again.

**Or on the command line.** `esptool` can be called in two ways. They do the same thing, so pick the one that fits your terminal, and run it in the folder with the downloaded file. Put your own port in place of `/dev/ttyACM0`.

**In a normal terminal,** without ESP-IDF. Install `esptool` once, in a virtual environment such as the `.venv` of the main README:
```bash
python3 -m pip install esptool
esptool --chip esp32c6 --port /dev/ttyACM0 write-flash 0x0 esp32c6-space-observatory-v1.2.0-rx-only-merged.bin
```

**In a terminal with ESP-IDF loaded** (option B, step 2). `esptool` is already installed there, but the short command may not be found, so call it through Python:
```bash
python3 -m esptool --chip esp32c6 --port /dev/ttyACM0 write-flash 0x0 esp32c6-space-observatory-v1.2.0-rx-only-merged.bin
```

Not sure which one you have? The second form works in both, as long as `esptool` is installed. `esptool` 4 and older spell the command `write_flash`, and call the short form `esptool.py`.

If the board does not answer, hold BOOT, tap RESET, release BOOT, and try again.

Then run the two checks of [step 5](#5-check-the-board-optional), or go straight to [With a board](../README.md#with-a-board).

**Did you flash before and get `no answer on /dev/ttyACM0`?** A build makes three files, and each has its own address. `esp_sdr.bin` at `0x0` or `0x1000`, or without the other two, usually leaves a board that does not start, although the flash tool reports no error. The merged file has only one address, `0x0`. For completeness, the parts, which are on the [release page](https://github.com/Keven-Crick/esp32-space-observatory/releases/tag/v1.2.0) as well:

| File | Address |
|---|---|
| **`esp32c6-space-observatory-v1.2.0-rx-only-merged.bin`** | **`0x0`**, nothing else needed |
| `bootloader.bin` | `0x0` |
| `partition-table.bin` | `0x8000` |
| `esp_sdr.bin` | `0x10000` |

**Check the download:** `sha256sum --ignore-missing -c FIRMWARE-SHA256SUMS.txt`, with that file from the release page. **What is in it:** ESP-SDR `3ab3b65b` by Florian Euchner / ESPARGOS with the patch in this folder, GPL-3.0, built with option B and passed by `scripts/firmware_tx_audit.py`. The source is this repository at the tag of the release.

## Option B: build from source
**You need**
- a Seeed XIAO ESP32-C6 (or an [ESP32-S3](#esp32-s3)), and a 2.4 GHz antenna on its small round U.FL connector (you can change antennas later, this is just for getting started)
- a USB cable that carries data (some cables only charge)
- a computer with Linux or macOS, and several GB of free disk space for ESP-IDF, Espressif's toolkit for building ESP32 firmware

Read this full section before starting. Steps 2 to 5 share one terminal window. The first time takes a while, mostly for downloads; after that, a rebuild only needs steps 2 to 5.


### 1. Install ESP-IDF, once
On Debian, Ubuntu or Raspberry Pi OS, install what it needs first. On macOS: `brew install cmake ninja dfu-util`.
```bash
sudo apt install git wget flex bison gperf python3 python3-pip python3-venv cmake ninja-build ccache libffi-dev libssl-dev dfu-util libusb-1.0-0
```
Then download ESP-IDF, switch to the right version, and install the compiler for the C6 (for an S3 write `./install.sh esp32s3`):
```bash
mkdir -p ~/esp && cd ~/esp
git clone https://github.com/espressif/esp-idf.git && cd esp-idf
git checkout 25fe69f946311abdaf9ad56591f25fedbc20ac98
git submodule update --init --recursive
./install.sh esp32c6
```
The version matters: ESP-SDR pins this commit for the C6 and the S3, because the firmware depends on undocumented registers and on the inside of Espressif's radio library. `git checkout` prints a note about a "detached HEAD", which is normal. The last two commands take the longest.

To check the version, run `git rev-parse HEAD` in that folder. It should print `25fe69f946311abdaf9ad56591f25fedbc20ac98`.

### 2. Load the tools
```bash
. ~/esp/esp-idf/export.sh
```
The dot and the space at the start are part of the command. If you installed ESP-IDF somewhere else, change the path to yours. It ends with:
```
Done! You can now compile ESP-IDF projects.
```
This only lasts for the terminal window you are in. If you close it, run this step again in the new one.

### 3. Build
Stay in the same window. If you do not have **esp32-space-observatory** (this repository) yet, download it:
```bash
git clone https://github.com/Keven-Crick/esp32-space-observatory.git ~/esp32-space-observatory
```
Go to its top folder, not the one of ESP-IDF, and build. Change the path if yours is somewhere else:
```bash
cd ~/esp32-space-observatory
firmware/build.sh            # for an ESP32-S3: firmware/build.sh esp32s3
```
The script downloads ESP-SDR at `3ab3b65b` into `build/`, applies the patch, compiles, and then checks the finished image for anything that could transmit. The end looks like this, shortened:
```
esp_wifi_80211_tx                  not in the image
esp_wifi_connect                   not in the image
...
ram_start_tx_tone_step             called by __wrap_ram_start_tx_tone_step
__wrap_ram_start_tx_tone_step      called by nobody directly (through the PHY library's table)
PASS
```
**Go on only if the last line is `PASS`.** The build also prints `python -m esptool ...` commands. You can ignore them, step 4 does the same job. The very last line names the one file for address `0x0` that it made.

### 4. Flash
Plug in the board and find its port:
```bash
ls /dev/ttyACM*            # Linux, usually /dev/ttyACM0
ls /dev/cu.usbmodem*       # macOS
```
Only one program can use the port. If `observatory/server.py` is running, stop it with Ctrl+C, or press Pause on its page and wait until it says `serial port released`. Disconnect any browser page that uses the board.

Then, still in the top folder of esp32-space-observatory, with your port in place of `/dev/ttyACM0`:
```bash
idf.py -C build/esp-sdr -B build/esp-sdr/build-c6 -p /dev/ttyACM0 erase-flash flash
```
**This erases everything that was on the board.** It should finish without an error, and the board restarts by itself. You normally do not need the BOOT button.

### 5. Check the board, optional
Two small scripts ask the new firmware whether all is well. They change nothing except the antenna switch, which they put back. Unplug the board, plug it in again, and use the same terminal window. After option A, any terminal with `pyserial` will do: `python3 -m pip install pyserial`.

**Does the firmware answer correctly?**
```bash
python3 scripts/check_board.py /dev/ttyACM0
```
```
PASS  SYNC           the board answers
PASS  INFO           C6SDR 6 burst 16380
PASS  FSID           FSID chip=esp32c6 cpu_mhz=160 gain_max=79 mhz=2412 temp=43.8 uptime_us=8932762 cyc=1467300039 reset=1
PASS  VERSION?       revision 3ab3b65b-dirty, built 2026-12-26T17:42:10Z
PASS  TXAUDIT        TXAUDIT rx_only=1 boot_cal_tones=54 after_boot_blocked=0 slots=1
PASS  TEMP           TEMP 43.8 C
PASS  P3ID           P3ID rx_only=1 cpu_mhz=160 heap=112640 temp=43.8 tones_after=0
PASS  ANT 2          OK ANT 2
PASS  ANT 1          OK ANT 1
PASS  ANT 0          OK ANT 0
PASS  TXAUDIT again  TXAUDIT rx_only=1 boot_cal_tones=54 after_boot_blocked=0 slots=1

PASS: 11 passed, 0 warnings, 0 failed
```
Temperatures, times and the number of `boot_cal_tones` will differ. `-dirty` is right: it means ESP-SDR with this patch on top. `after_boot_blocked` must be 0. If it is not, unplug the board and [report it](../SECURITY.md).

**Does the antenna work?**
```bash
python3 scripts/antenna_check.py /dev/ttyACM0
```
Leave the antenna plugged in: the firmware connects and releases it with a switch on the board. Press Enter at least four times, each press flips the switch and measures. Press `b` to measure the small antenna on the board for comparison, and `q` to finish. If the antenna receives, the level goes up with ON and down with OFF:
```
[next: OFF] >
antenna OFF, measuring...
  Wi-Fi / Bluetooth  ########################......  24.4 dB lost against the last ON
  Cellular 1.9 GHz   #######################.......  22.7 dB lost against the last ON
  Cellular 2.1 GHz   ############################..  28.3 dB lost against the last ON
[next: ON] >
antenna ON, measuring...
  Wi-Fi / Bluetooth  #############.................  12.8 dB over OFF
  Cellular 1.9 GHz   ############################..  28.5 dB over OFF
  Cellular 2.1 GHz   ##########################....  26.1 dB over OFF
```
and `q` ends with:
```
PASS: signals follow the switch, so the antenna is receiving.
Antenna switch: board antenna (ANT 0), as after power-up.
```
Your numbers depend on what is on the air near you. One clear band is enough for a PASS. The summary also names frequencies, which can hint at the networks near you, so look it over before you post it.

### 6. Start the observatory
Follow [With a board](../README.md#with-a-board) in the main README, from the table of tools on. **It includes one step that is easy to miss:** create `.env` with `cp .env.example .env`, and set `LAT` and `LON` in it.

### If something goes wrong
| You see | Try |
|---|---|
| `activate ESP-IDF first`, or `idf.py: command not found` | step 2 again, in this window, or use [option A](#option-a-ready-made-file-2-minutes-no-esp-idf) |
| `firmware/build.sh: No such file or directory` | you are in another folder: `cd` to the top folder of esp32-space-observatory |
| `Project directory ... build/esp-sdr does not exist` | step 3 has not run, stopped early, or ran in another folder |
| No port in the list | another USB cable (it must carry data), then another USB socket |
| Permission denied on the port | Linux: `sudo usermod -aG dialout $USER`, then log out and in again |
| The port is busy | something else uses it: `server.py`, a browser page, a serial monitor |
| `no answer on /dev/ttyACM0` from `server.py`, although flashing went well | the file went to the wrong address, or only one of three was flashed: use the merged file at `0x0`, [option A](#option-a-ready-made-file-2-minutes-no-esp-idf). Then unplug the board and plug it in again |
| `esptool` is not found | in a terminal with ESP-IDF loaded, write `python3 -m esptool`. In a normal one, activate your virtual environment, or install it: `python3 -m pip install esptool` |
| `check_board.py` gets no answer right after you plugged in the board | close other programs and browser pages that use the port, plug the board in again, and check once more before you flash |
| `LAT and LON are not set (.env)` | [create your settings file](../README.md#with-a-board), step 2 |
| The board does not answer while flashing | hold BOOT, tap RESET, release BOOT, then flash again |
| `module 'schema' has no attribute 'to_grid'` | fixed in v1.2.0: update this repository |
| `build/esp-sdr was made with another version of the patch` | delete the folder `build/esp-sdr` and build again |
| `Could not exclusively lock port` | another program has the board: a second `server.py`, or a serial monitor |

### Tested
- The build of the release: `esp_sdr.bin` 258,560 bytes, 0 errors, 0 warnings; audited, not flashed at that time. The same code with one command more (see below) ran for days.
- 26 December 2026: this patch, built on Linux as above, audited, and flashed twice on one XIAO ESP32-C6 without the BOOT button. All replies were right after the flash and after a cold start, with 54 and 55 calibration tones at boot and 0 blocked after it.
- The ready-made file of v1.2.0 (option A): built the same way at the pinned ESP-IDF commit, `esp_sdr.bin` again 258,560 bytes, transmit audit passed, and byte for byte the three files at their addresses. The same file is in v1.3.0. Written to `0x0` of one XIAO ESP32-C6 on 26 December 2026: `check_board.py` 11 passed, 0 failed, with 55 calibration tones at boot and 0 blocked. In 12 minutes of `observatory/server.py`, 8 of 10 looks heard Direct to Cell, with 7 SIB1, and the MIB of LTE towers came in on three frequencies.
- **ESP32-S3,** 26 December 2026: `esp32s3-space-observatory-rx-only-merged.bin`, 323,920 bytes, built at the pinned ESP-IDF commit without errors or warnings, audited, and written to address `0x0` of one real board. `check_board.py`: 9 passed, 0 failed; 45 and 46 calibration tones at boot, 0 blocked after it. All commands answered, also `SPEC`, `RING` and `IQS`. `observatory/server.py` ran five rounds without an error, indoors: 24 Bluetooth LE packets, no satellite, no tower, and none claimed. Its crystal was about 30 ppm off, three times what is usual for the C6, which is why the first start searches further on an S3.
- The antenna on the U.FL connector, on the C6 board of the first two points: at the frequency where it stood out most, the level was 13 dB (2.4 GHz), 25 dB (1.9 GHz) and 27 dB (2.1 GHz) higher than with the switch released.
- `observatory/server.py` on that board, first 8 minutes: Bluetooth LE packets, the MIB of an LTE tower, and Direct to Cell signals in 6 of 10 looks, one of them with SIB1.

## ESP32-S3
Any board with an ESP32-S3, 4 MB of flash or more, and a USB socket, for example an ESP32-S3-DevKitC-1 (N8R2, N16R8) or a XIAO ESP32-S3. The released image v1.3.0 answers on native USB only and does not use PSRAM. What follows is about firmware built from this branch.

**Both sockets work:** native USB, and UART0 (GPIO 43 and 44) behind a USB bridge. UART0 starts at 921600 baud; the observatory goes to 2,000,000 (`BAUD 2000000`) and back if the bridge cannot follow.

**PSRAM is used if it is there.** The firmware looks for octal PSRAM (such as R8) at every start and tests all of it. Snapshots then wait there while earlier ones are still being sent, so a slow line leaves no gaps in what is heard. A snapshot is taken at most every 35 ms, the pace of a C6. Without PSRAM, or if the test fails, snapshots are meant to be sent one by one as before. `PSRAM` tells what was found. The 2 MB quad PSRAM of R2 modules is not found by this build.

Measured on 27 December 2026 on one ESP32-S3 revision 0.2 (8 MB PSRAM, 16 MB flash, printed antenna), over its UART socket at 2,000,000 baud, 16380 samples of 4 bit, all snapshots whole:

| | sent one by one | with PSRAM |
|---|---|---|
| Blind search, 110 snapshots: from one to the next | 131 ms | **36 ms** |
| the same: until all have arrived | 14.6 s | 10.2 s |
| 40 ms raster, 280 snapshots: from one to the next | 160 ms | **40 ms** |
| the same: until all have arrived | 45.0 s | 26.8 s |

In 280 s with only the antenna printed on the board, `observatory/receiver.py` found a crystal error of 12.6 ppm and decoded the MIB of one LTE tower on 1845.0 MHz. No satellite was heard on 1992.5 MHz, in Germany. More, and which window antenna to buy: [port report](../docs/esp32-s3-port.pdf).

PSRAM test: 0 errors, write 35 MB/s, read 49 MB/s. Whether the memory's clock adds lines to the spectrum has not been measured, and a board without PSRAM has not been tried with this build.

**Tested on one board:** ESP32-S3 revision 0.2, 16 MB of flash and 8 MB of PSRAM (as on N16R8 modules), 26 December 2026. A board without PSRAM, and boards whose *flash* is octal (such as N32R8V), have not been tried. Reports are welcome.

### Flash an ESP32-S3
Download [`esp32s3-space-observatory-v1.3.0-rx-only-merged.bin`](https://github.com/Keven-Crick/esp32-space-observatory/releases/download/v1.4.0/esp32s3-space-observatory-v1.3.0-rx-only-merged.bin) from the v1.4.0 release and check its [SHA-256](https://github.com/Keven-Crick/esp32-space-observatory/releases/download/v1.4.0/FIRMWARE-SHA256SUMS.txt). The local build (`firmware/build.sh esp32s3`) instead names its output `esp32s3-space-observatory-rx-only-merged.bin`. Use whichever merged filename you actually have. **The address is `0x0`**, like on the C6. Flashing replaces what was on the board.

- **In the browser,** Chrome or Edge: as in [option A](#option-a-ready-made-file-2-minutes-no-esp-idf), with this file. Remember to change the address to `0x0`.
- **On the command line, in a normal terminal,** with `esptool` installed as in option A:
  ```bash
  esptool --chip esp32s3 --port /dev/ttyACM0 write-flash 0x0 esp32s3-space-observatory-v1.3.0-rx-only-merged.bin
  ```
- **On the command line, in a terminal with ESP-IDF loaded:**
  ```bash
  python3 -m esptool --chip esp32s3 --port /dev/ttyACM0 write-flash 0x0 esp32s3-space-observatory-v1.3.0-rx-only-merged.bin
  ```

Many S3 boards have **two USB sockets. For the released image use the one marked `USB`,** not `UART` or `COM`: it answers on the chip's own USB (`USB JTAG/serial debug unit`) only. Firmware built from this branch answers on both. If the board does not answer the flash tool, hold BOOT, tap RESET, release BOOT. Afterwards unplug it, plug it in again, and run `python3 scripts/check_board.py`. `antenna_check.py` needs an antenna switch and says so.

### S3 and C6 compared
| | ESP32-C6 (XIAO) | ESP32-S3 |
|---|---|---|
| Tuning, measured | 1777 to 2929 MHz | 1831 to 2799 MHz (again on 26 December 2026: 1830 to 2799) |
| 5.8 GHz through the third harmonic | Wi-Fi frames decoded | nothing in 90 snapshots, so the band is not offered |
| Antenna switch | yes: board, external, **released** as a control | **none.** Every panorama is without a control, and the page says so |
| CPU clock, and unit of all cycle counts | 160 MHz | 240 MHz. The receiver converts; recordings are in cycles of 160 MHz from either chip |
| Gain index | 0 to 79 | 0 to 82, read back from the analog part |
| Snapshot of 1 ms, 4 bit, over USB | every 36 ms | every 77 ms. On another computer, so this compares USB hosts as much as chips |
| Observatory pauses at a chip temperature of | 53 C | 68 C. The S3 runs at 240 MHz without a rest: 55 C on a desk |
| Panorama FFT | up to 4096 points | up to 4096 points |
| Continuous modes of ESP-SDR (`SPEC`, `RING`, `IQS`) | `SPEC` with 256 points | all of them; the second core is started by the first such command |

### I/Q orientation: the same on both chips
The samples on the wire are **(I, -Q)**: the true signal is `I - jQ`, and bin `+f` of a plain FFT is the radio frequency `LO - f`. This is the format of [ESP-SDR](https://github.com/ESPARGOS/esp-sdr/blob/main/docs/protocol.md) for all its chips. It is not a fault of the S3, and `FSID` says it: `iq_invert=1`. Every decoder and panorama here undoes it already. For your own program: negate Q first.

Checked on a real S3 with Bluetooth LE off the air, 12 recordings on the three advertising channels: `decoders/c6_band_det ble` found **82 packets with a correct CRC-24, and 0** in the same recordings with the sign of Q flipped.

### Lines that are not in the sky
Measured on one S3 on a desk, close to a Wi-Fi access point:
- **A comb with a tooth on every whole MHz from the tuning,** up to 30 dB high, at every tuning, but only at high gain (index 75, not 40) and only now and then. It comes from outside: 1 Mb/s Wi-Fi beacons repeat their spreading code every microsecond, and the mixer rectifies a strong one. Most bursts fell on two fixed places in a raster of 102.4 ms, the beacon interval, and they repeated themselves after exactly 1 us (correlation 0.7 to 0.95 in 34 of 35 bursts; after half a microsecond 0.04 to 0.63), and lay on one line of the I/Q plane. On a board without a switch `decoders/bands.py` therefore sweeps twice, the second time 0.5 MHz higher, so that the teeth do not pile up. In 16 rounds over six bands this left 91 unexplained lines; two sweeps with the same tuning left 444. Reduced, not gone.
- **Harmonics of the board's clocks:** steady lines on multiples of 8 MHz, for example 1872, 2000, 2080, 2160, 2256, 2320, 2352, 2448 and 2640 MHz. They stay where they are when the tuning moves.
- **Wi-Fi itself lifts the whole spectrum** in short bursts. Distance to the access point helps against all of it.

Without a switch there is no way to prove from one sweep that a line comes through the antenna. Take a decoded message as proof, not a hump.

## What "receive only" means here
- No command transmits. There is no frame-sending code in the image: `scripts/firmware_tx_audit.py` disassembles it, for the C6 and the S3, and fails if there is.
- `TXAUDIT` answers `rx_only=1 boot_cal_tones=N after_boot_blocked=M`. The observatory reads it before and after every recording and stops for good if `M` is not 0.
- **The limit:** Espressif's closed PHY library calibrates itself at every boot and makes a few dozen short test tones inside the chip while doing so (44 to 77 seen), as in every ESP-IDF image that uses the radio. If you need silence even then, cover the antenna port during boot.
- A command of our own test version switched the antenna port in a pattern (backscatter). That is not a transmitter, but it does put a modulated reflection on the air, so it is not in this release.

## Commands
Text lines over USB. Everything is described in the headers: `fs_ext.h` (`FSID TEMP TXAUDIT PLLD ANT TB`), `p3a_ext.h` (`PF PL PB PN SY RR RW CC P3ID`; `P3ID` wants a number after it, as in `P3ID 0`). `RW` writes only in the synthesiser and clock blocks.

The `ANT` command drives GPIO3 and GPIO14, the antenna switch of the Seeed XIAO ESP32-C6. On another C6 board, remove `fs_antenna()` or adapt the pins. On the S3 and the ESP32 no pin is touched: `ANT 0` answers `OK ANT 0 no_rf_switch`, `ANT 1` and `ANT 2` answer `ERR no_rf_switch`. `FSID` ends with `has_rf_switch=0` or `1`.