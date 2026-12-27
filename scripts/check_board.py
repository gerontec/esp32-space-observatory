#!/usr/bin/env python3
"""check_board.py [PORT]: does this board run the observatory firmware, and does it answer as it should?

Knows the ESP32-C6 and the ESP32-S3. Sends a few questions over USB and prints PASS, WARN or FAIL for each. Default port: /dev/ttyACM0. Needs pyserial (an activated ESP-IDF has it).
Receives and flashes nothing. The only thing it changes is the antenna switch of the C6 board, which it leaves on the board antenna (ANT 0), as after power-up.
The output holds no serial number, hardware address or location. Exit code: 0 nothing failed, 1 something failed, 2 the port could not be opened.
SPDX-License-Identifier: GPL-3.0-only"""
import json, re, sys, time

PIN = "3ab3b65b"            # the ESP-SDR commit the firmware is built from
CHIPS = {"esp32c6": ("C6SDR", 53.0), "esp32s3": ("S3SDR", 68.0)}      # name in INFO, and the temperature at which the observatory pauses
RESETS = {4: "a crash (panic)", 5: "the interrupt watchdog", 6: "the task watchdog", 7: "a watchdog", 9: "a brownout: try another cable or USB port"}


class Board:
    def __init__(self, port):
        import serial
        p = serial.Serial(); p.port, p.baudrate, p.timeout, p.rts, p.exclusive = port, 921600, 0.1, False, True
        p.open()
        try: p.dtr = False
        except OSError: pass
        self.p = p; time.sleep(0.5); p.reset_input_buffer()

    def ask(self, cmd, want, timeout=2.0):
        """the first reply line that starts with want (one text or several) or ERR; None if there is none"""
        self.p.reset_input_buffer(); self.p.write(cmd.encode() + b"\n"); buf = b""; end = time.time() + timeout
        while time.time() < end:
            buf += self.p.read(max(1, self.p.in_waiting))
            *lines, buf = buf.split(b"\n")
            for l in lines:
                l = l.decode("latin1").strip()
                if l.startswith((want if isinstance(want, tuple) else (want,)) + ("ERR",)): return l
        return None


def check(board):
    """-> [(level, name, text)]"""
    out = []; add = lambda *a: out.append(a)
    for i in range(4):
        board.p.baudrate = (921600, 2000000)[i % 2]      # for a UART socket, which the observatory leaves at the higher rate; native USB ignores it
        n = "SYNC %d" % (int(time.time() * 1000) % 10 ** 9); board.p.write(b"\n")
        if board.ask(n, n) == n: break
    else:
        add("FAIL", "SYNC", "no answer. Replug the board and check that nothing else uses the port; otherwise flash again"); return out
    add("PASS", "SYNC", "the board answers")
    info = board.ask("INFO", ("C6SDR", "S3SDR")); r = board.ask("FSID", "FSID")
    if not r or not r.startswith("FSID"):
        add("FAIL", "FSID", "%s. This is not the observatory firmware (plain ESP-SDR?)" % (r or "no answer")); return out
    m = re.search(r"chip=(\w+)", r); chip = m[1] if m else "?"; name, hot = CHIPS.get(chip, ("?", 53.0)); switch = "has_rf_switch=0" not in r      # v1.2.0 and older, C6 only, does not mention its switch
    add("PASS" if info and info.startswith(name) else "FAIL", "INFO", info or "not an ESP32-C6 or ESP32-S3 receiver, or no answer")
    add("PASS" if chip in CHIPS else "FAIL", "FSID", r)
    m = re.search(r"reset=(\d+)", r)
    if m and int(m[1]) in RESETS: add("WARN", "last reset", "caused by " + RESETS[int(m[1])])
    r = board.ask("VERSION?", "VERSION")
    try: v = json.loads(r[len("VERSION "):]); rev = str(v["revision"])
    except (TypeError, ValueError, KeyError): add("FAIL", "VERSION?", r or "no answer")
    else:
        ok = rev.startswith(PIN) and rev.endswith("-dirty")
        add("PASS" if ok else "WARN", "VERSION?", "revision %s, built %s%s" % (rev[:8] + ("-dirty" if rev.endswith("-dirty") else ""), v.get("build_timestamp", "?"), "" if ok else " (expected %s...-dirty)" % PIN))
    def audit(name):
        r = board.ask("TXAUDIT", "TXAUDIT"); m = re.search(r"rx_only=1 boot_cal_tones=(\d+) after_boot_blocked=(\d+)", r or "")
        if m and not int(m[2]): add("PASS", name, r)
        else: add("FAIL", name, (r or "no answer") + (". UNPLUG THE BOARD: something tried to transmit after boot" if m else ""))
    audit("TXAUDIT")
    r = board.ask("TEMP", "TEMP"); m = re.fullmatch(r"TEMP (-?[\d.]+)", r or "")
    if not m: add("FAIL", "TEMP", r or "no answer")
    elif not -20 <= float(m[1]) <= 100: add("WARN", "TEMP", r + ": not believable, the sensor may not have started")
    else: add("PASS" if float(m[1]) < hot else "WARN", "TEMP", r + (" C" if float(m[1]) < hot else " C: the observatory pauses at %.0f C" % hot))
    r = board.ask("P3ID 0", "P3ID"); add("PASS" if r and r.startswith("P3ID rx_only=1") else "FAIL", "P3ID", r or "no answer")
    if switch:
        for a in (2, 1, 0): r = board.ask("ANT %d" % a, "OK ANT"); add("PASS" if r == "OK ANT %d" % a else "FAIL", "ANT %d" % a, r or "no answer")
    else: r = board.ask("ANT 2", "OK ANT"); add("PASS" if r == "ERR no_rf_switch" else "FAIL", "no switch", (r or "no answer") + " (right: this board has one fixed antenna, and says so)")
    r = board.ask("PSRAM", "PSRAM")
    if r and r.startswith("PSRAM"): m = re.search(r"test_errors=(\d+)", r); add("WARN" if m and int(m[1]) else "PASS", "PSRAM", r)      # firmware that does not know the question answers ERR: nothing to report
    audit("TXAUDIT again")
    return out


def main():
    port = sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyACM0"
    if port in ("-h", "--help"): print(__doc__); return 0
    try: board = Board(port)
    except ImportError: print("pyserial is missing: activate ESP-IDF first, or pip install pyserial"); return 2
    except OSError as e:
        print("cannot open %s: %s\nIs the board plugged in, are you allowed to use the port, and are the browser page and server.py disconnected from it?" % (port, e)); return 2
    try: R = check(board)
    except OSError as e: print("FAIL  the port went away during the check: %s" % e); return 1
    finally: board.p.close()
    for level, name, text in R: print("%-5s %-14s %s" % (level, name, text))
    n = [sum(r[0] == l for r in R) for l in ("PASS", "WARN", "FAIL")]
    print("\n%s: %d passed, %d warnings, %d failed" % ("FAIL" if n[2] else "PASS", *n)); return int(bool(n[2]))


if __name__ == "__main__": sys.exit(main())
