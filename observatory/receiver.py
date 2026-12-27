"""receiver.py: the live receiver. Talks to an ESP32-C6 or ESP32-S3 with the firmware of this repository, records, runs the decoders and hands records to a store.

One round, about 40 s: temperature and transmit audit; 16 s on the satellite frequency, 1992.5 MHz unless SAT_FREQ_MHZ says otherwise (4 s blind, then one snapshot every 40 ms exactly on SIB1 of the best cell);
panoramas of 2.4 GHz and three other bands, each with the antenna and with the antenna switch released (a board without a switch has no such control, see decoders/bands.py); one 6 s look for LTE and 5G cells; 3 s of Bluetooth LE advertising.
Which panoramas and cell frequencies: REGION, tables REGIONS in decoders/bands.py and SEARCH here.
Receive only: the firmware has no command that transmits, and this program stops for good if its audit counters ever move.
Needs pyserial and the compiled decoders (make -C decoders). Copyright (C) 2026 Keven Crick. SPDX-License-Identifier: GPL-3.0-only"""
import datetime, json, math, os, pathlib, re, struct, subprocess, sys, threading, time, zlib
DEC = pathlib.Path(__file__).resolve().parent.parent / "decoders"; sys.path.insert(0, str(DEC))
import bands, rrc, sched_sib1, sib1_check                                # noqa: E402
HDR = struct.Struct("<IIQQIIHHBBBBhhII"); MAGIC = struct.pack("<I", 0x31425346)
MAX_DIE_C = dict(esp32c6=53.0, esp32s3=68.0)                               # the S3 runs at 240 MHz and is warmer from the start (about 55 C on a desk); its firmware ends a recording at 73
FRAMES, BLIND, LOCKED = 450, 110, 280; TB = [16380, 6, 4, 15]            # samples, 16 MS/s, 4 bit, automatic scale
# where cells are looked for, 6.9 MHz to both sides; from which MHz on the 5G synchronisation signal has 30 kHz spacing (TS 38.104 table 5.4.3.3-1: Bands 40 and 41, not Band 7); names of the bands
SEARCH = dict(US=[*range(1936, 1990, 12), *range(2116, 2180, 12), 2355, *range(2502, 2684, 12)], EU=[*range(1811, 1880, 12), *range(2116, 2170, 12), *range(2626, 2690, 12)], APAC=[*range(1811, 1880, 12), *range(2116, 2170, 12), *range(2307, 2400, 12), *range(2502, 2684, 12)])
SCS30 = dict(US=2490, EU=9999, APAC=2290); B1, B3, B41 = (2110, 2170, "2.1 GHz (1)"), (1805, 1880, "1.8 GHz (3)"), (2496, 2690, "2.5 GHz (41)")
CELLULAR = dict(US=((1930, 1995, "PCS (2/25)"), (2110, 2200, "AWS (4/66)"), (2350, 2360, "WCS (30)"), B41), EU=(B3, B1, (2620, 2690, "2.6 GHz (7)")), APAC=(B3, B1, (2300, 2400, "2.3 GHz (40)"), B41))
BLE = ((37, 2404), (38, 2428), (39, 2478))


def utc(t=None): return datetime.datetime.fromtimestamp(time.time() if t is None else t, datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
def log(*a): print(utc()[11:19], *a, flush=True)


def at_160_mhz(b, mhz):
    """a snapshot whose start time and duration were counted at another CPU clock, counted at 160 MHz (to 6 ns, a tenth of a sample)"""
    h = list(HDR.unpack_from(b)); h[2], h[4] = (h[2] * 160 + mhz // 2) // mhz, h[4] * 160 // mhz; b = HDR.pack(*h) + b[HDR.size:-4]; return b + struct.pack("<I", zlib.crc32(b))


class Audit(Exception): "the firmware reported a transmit attempt, or is not the receive-only firmware"


class Orders:
    """what the page may ask for: which band to look at. Nothing else exists, in particular nothing that transmits"""
    HOLD = 600

    def __init__(s, region="US", sat=1992.5): s.band, s.t, s.paused, s.region, s.sat = "auto", 0.0, False, region, "%.10g" % sat; s.board("esp32c6")
    def board(s, chip): s.BANDS = ("auto", s.sat, *bands.heard_by(chip, s.region)); s.band = s.band if s.band in s.BANDS else "auto"
    def focus(s, band):
        if band not in s.BANDS: raise ValueError("band: one of " + ", ".join(s.BANDS))
        s.band, s.t = band, time.time()
    def now(s): return s.band if s.band != "auto" and time.time() - s.t < s.HOLD else "auto"


RATES = 921600, 2000000                                                   # of a UART socket: after a reset, and while the observatory runs


class Limit(Exception):
    """MAX_RECEIVE_S is over"""


class Board:
    end = math.inf                                                        # when receiving has to be over

    def __init__(s, port):
        import serial                                                     # only the live receiver needs it
        p = serial.Serial(); p.port, p.baudrate, p.timeout, p.rts, p.exclusive = port, 921600, 0.2, False, True; p.open()      # exclusive: two programs on one port would take each other's bytes
        try: p.dtr = False
        except OSError: pass                                              # a pseudo terminal has no such line
        s.p, s.buf = p, bytearray(); time.sleep(0.3); p.reset_input_buffer()
        for i in range(6):
            p.baudrate = RATES[i % 2]                                     # native USB ignores this; a board on its UART socket is at the first rate after a reset, and may still be at the second
            if s.sync(): s.faster(); return s.identify()
        p.close(); raise TimeoutError("no answer on %s: is the firmware of this repository on the board?" % port)

    def sync(s):
        n = b"SYNC %d" % (int(time.time() * 1000) % 10 ** 9); s.p.write(b"\n" + n + b"\n"); e = time.time() + 1.5; b = b""
        while time.time() < e and n not in b: b += s.p.read(max(1, s.p.in_waiting))
        if n in b: time.sleep(0.05); s.p.reset_input_buffer()
        return n in b

    def faster(s):
        """on a UART socket: go to the higher rate, and back if the USB bridge cannot follow. A board on native USB answers ERR and stays as it is"""
        s.p.write(b"BAUD?\n"); r = s.line()
        if r != "BAUD %d" % RATES[0]: return
        s.p.write(b"BAUD %d\n" % RATES[1])
        if not s.line().startswith("OK BAUD"): return
        time.sleep(0.05); s.p.baudrate = RATES[1]
        if s.sync(): return
        s.p.write(b"\nBAUD %d\n" % RATES[0]); time.sleep(0.2); s.p.baudrate = RATES[0]; s.p.reset_input_buffer(); s.buf.clear()
        if not s.sync(): raise TimeoutError("the serial line does not carry %d baud: replug the board" % RATES[1])

    def identify(s):
        """which chip, how fast its cycle counter runs, and whether it has an antenna switch. Firmware v1.2.0 and older does not say, and is only for the C6, which has one"""
        s.fsid = s.cmd("FSID"); d = dict(re.findall(r"(\w+)=(\S+)", s.fsid)); s.chip, s.mhz = d.get("chip", "?"), int(d.get("cpu_mhz", 160)); s.switch = d.get("has_rf_switch", str(int(s.chip == "esp32c6"))) == "1"

    def antenna(s, n):
        if s.switch: s.cmd("ANT %d" % n)

    def line(s, timeout=20.0):
        e = time.time() + timeout
        while time.time() < e:
            i = s.buf.find(b"\n")
            if i < 0: s.buf += s.p.read(max(1, s.p.in_waiting)); continue
            l = bytes(s.buf[:i]); del s.buf[:i + 1]
            if l.strip(): return l.decode("latin1").strip()
        raise TimeoutError("no reply")

    def cmd(s, c):
        if time.time() > s.end: raise Limit
        s.p.write(c.encode() + b"\n"); r = s.line()
        if r.startswith("ERR"): raise RuntimeError("%s: %s" % (c, r))
        return r

    def temp(s): return float(s.cmd("TEMP").split()[1])

    def audit(s):
        a = s.cmd("TXAUDIT"); m = re.search(r"rx_only=1 boot_cal_tones=(\d+) after_boot_blocked=(\d+)", a)
        if not m or int(m[2]): raise Audit(a)
        return dict(rx_only=True, boot_cal_tones=int(m[1]), after_boot_blocked=int(m[2]))

    def burst(s, f, frames, timing=(800000, 0, 0, 197920)):
        """timed snapshots into file f; returns how many arrived whole. Times, here and in the file, are in cycles of 160 MHz whatever the chip: the decoders know nothing else"""
        T = ((timing[0] << 16) + timing[1]) * s.mhz // 160; s.p.write(("TB " + " ".join(map(str, [frames] + TB + [T >> 16, T & 65535] + [t * s.mhz // 160 for t in timing[2:]])) + "\n").encode()); good = 0; last = time.time()
        while True:
            d = s.p.read(4096); now = time.time()
            if now > s.end: s.p.write(b"\n"); raise Limit                 # any line has the board stop
            if d: s.buf += d; last = now
            elif now - last > 6: raise TimeoutError("capture stalled after %d frames" % good)
            while True:
                if s.buf[:4] == MAGIC:
                    if len(s.buf) < HDR.size: break
                    n = HDR.size + HDR.unpack_from(s.buf)[15] + 4
                    if n > 70000: del s.buf[:4]; continue
                    if len(s.buf) < n: break
                    b = bytes(s.buf[:n])
                    if zlib.crc32(b[:-4]) != struct.unpack("<I", b[-4:])[0]: del s.buf[:4]; continue
                    del s.buf[:n]; b = b if s.mhz == 160 else at_160_mhz(b, s.mhz); f.write(b"F" + struct.pack("<Id", n + 8, now) + b); good += 1; continue
                i, j = s.buf.find(MAGIC), s.buf.find(b"\nTBEND "); e = -1 if good else s.buf.find(b"ERR ")
                if e >= 0 and b"\n" in s.buf[e:]: raise RuntimeError(s.line())
                if j >= 0 and (i < 0 or j < i):
                    k = s.buf.find(b"\n", j + 1)
                    if k < 0: break
                    l = s.buf[j + 1:k].decode("latin1"); del s.buf[:k + 1]
                    if not l.endswith("tones_after=0"): raise Audit(l)
                    return good
                if i < 0: del s.buf[:max(0, len(s.buf) - 16)]; break
                del s.buf[:i]


def tool(name, *a, timeout=180, **env):
    r = subprocess.run([str(DEC / name), *map(str, a)], capture_output=True, text=True, timeout=timeout, env={**os.environ, **env})
    if r.returncode: raise ValueError(name + ": " + r.stderr.strip()[-200:])
    return json.loads(r.stdout)


def block(c, k):
    """the message behind c[k + "_hex"], whose CRC-24A already passed, if it parses completely with zero padding"""
    hx = c.get(k + "_hex")
    if not hx: return None
    try: m = rrc.message(hx); b = m if k == "sib1" else m["sib_TypeAndInfo"][0]; ok = m["padding_all_zero"] and b["type"] == ("SystemInformationBlockType1" if k == "sib1" else k)
    except (AssertionError, IndexError, KeyError, ValueError): ok = False
    if not ok: return None
    if k != "sib1": return b
    return dict(plmns=[p["mcc"] + "-" + p["mnc"] for p in m["plmn_IdentityList"]], tac=m["trackingAreaCode"], cell_id_hex=m["cellIdentity_hex"], enb_id=m["enb_id"], band=m["freqBandIndicator"], q_rx_lev_min_dbm=m["q_RxLevMin_dBm"], raw_hex=hx, dci_1a_confirmed=c.get("dci_1a_confirmed"))


def band_name(f, region="US"): return next((n for a, z, n in CELLULAR[region] if a <= f <= z), "?")


class Receiver:
    """emit(record): called for every result. stop: threading.Event"""
    def __init__(s, cfg, emit, orders=None, stop=None):
        s.region, s.mhz = cfg["REGION"], cfg["SAT_FREQ_MHZ"]; s.lo = math.floor(s.mhz + 4.5); s.cfg, s.emit, s.orders, s.stop = cfg, emit, orders or Orders(s.region, s.mhz), stop or threading.Event(); s.dir = pathlib.Path(cfg["DATA_DIR"]); s.dir.mkdir(mode=0o700, exist_ok=True); s.k = 0; s.homes, s.named = [], {}
        f = s.dir / "clock.json"; s.ppm = float(cfg["CLOCK_PPM"]) if cfg["CLOCK_PPM"] != "" else json.loads(f.read_text())["ppm"] if f.exists() else None
        missing = [n for n in ("c6_live_det", "c6_band_det", "nr_sync", "tower_sib1") if not (DEC / n).exists()]
        if missing: raise SystemExit("decoders not built: run  make -C decoders")

    def health(s, state, what=None, **k): s.emit(dict(type="health", ts_utc=utc(), state=state, what=what, port=s.cfg["SERIAL_PORT"], clock_ppm=s.ppm, **k))

    def suit(s, chip):
        """what this chip can tune to: the cell frequencies, and the satellite frequency or a clear message"""
        a, z = bands.reach(chip); s.search = [f for f in SEARCH[s.region] if a <= f <= z]
        if not a <= s.lo <= z: raise ValueError("SAT_FREQ_MHZ %.10g cannot be received with the %s, only %.1f to %.1f" % (s.mhz, chip, a - 4.5, z - 4.5))

    def record(s, name, frames, lo, bw=14, gain=75):
        s.b.antenna(s.cfg["ANTENNA"])
        for c in ("BANDWIDTH %d" % bw, "FREQ 2437", "GAIN MANUAL %d" % gain, "FREQ %d" % lo): s.b.cmd(c)
        p, t = s.dir / name, time.time()
        with open(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f: n = s.b.burst(f, frames)
        if n < 0.8 * frames: raise RuntimeError("short capture, %d of %d" % (n, frames))
        return str(p), t

    def release(s):
        """antenna switch as after power-up, port closed: another program may have the board"""
        if s.b: s.b.antenna(0); s.b.p.close(); s.b = None

    def calibrate(s):
        """the crystal may be off by 10 ppm, 20 kHz up here, and the satellite search covers 6 kHz. An LTE tower is an excellent clock: try every error until its MIB decodes. One ESP32-S3 board was 26 to 30 ppm off, so other chips are searched to 40"""
        far = 12 if s.b.chip == "esp32c6" else 40
        for lo in s.search:
            if s.stop.is_set() or s.orders.paused: return
            s.health("calibrating", "crystal error, LTE towers near %d MHz" % lo); p, _ = s.record("scan.bin", 60, lo); scan = lambda q: tool("c6_band_det", "lte", p, lo, q)
            z, q0 = max((scan(q)["pss_top"][0][1], q) for q in range(-far, far + 1, 4))      # synchronisation signal alone: tolerant, fast
            if z < 10: continue
            C = [c for q in range(q0 - 4, q0 + 5) for c in scan(q)["cells"] if c["tier"] == "MIB"]
            if C: c = max(C, key=lambda c: c["mib_sigma"]); s.ppm = c["clock_ppm"]; s.homes.append(lo); (s.dir / "clock.json").write_text(json.dumps(dict(ppm=s.ppm, measured_utc=utc(), mib_sigma=c["mib_sigma"]))); log("crystal error %.1f ppm" % s.ppm); return
        if s.stop.is_set() or s.orders.paused: return                     # interrupted, not finished
        s.ppm = 0.0; log("no LTE tower found, crystal error assumed 0 ppm; set CLOCK_PPM if you know it")

    def satellites(s):
        s.health("receiving", "%s MHz satellites" % s.orders.sat, **s.vital); p, t0 = s.record("sat.bin", BLIND, s.lo); mode, hits = "blind", None; first = None; env = {}; look = lambda **e: tool("c6_live_det", p, "%.3f" % s.ppm, s.orders.sat, **e)
        with open(p, "ab") as f:
            try: first = look(); plan = sched_sib1.plan(p, first, s.ppm, mhz=s.mhz)
            except ValueError: plan = None
            if plan: _, cell, timing, n = plan; s.b.burst(f, LOCKED, timing); f.flush(); w, _, m = sched_sib1.verify_hits(cell, s.ppm, sched_sib1.read_cycles(p)[n:]); mode, hits, env = "locked 40 ms", [w, m], dict(SIB_MIN="8.0")
            else: s.b.burst(f, FRAMES - BLIND)
        try: D = look(**env)
        except ValueError as e: log(e); D = dict(cells=[], span_s=None)
        by = {c["pci"]: c for c in D["cells"]}
        for c in (first or {}).get("cells", ()):                          # a beam may have ended before the second part
            if c["pci"] not in by: D["cells"].append(c)
            elif c["sib1_hex"] and not by[c["pci"]]["sib1_hex"]: by[c["pci"]].update({k: c[k] for k in ("sib1_hex", "dci_1a_confirmed", "sib2_hex", "sib3_hex")})
        s.k += 1; s.emit(dict(type="sat_dwell", ts_utc=utc(t0), dwell=s.k, mode=mode, locked_hits=hits, cells=len(D["cells"]), span_s=D["span_s"]))
        for c in D["cells"]: s.emit(dict(type="sat_detection", ts_utc=utc(c["utc_of_frame"]), dwell=s.k, fc_mhz=s.mhz, **{k: c[k] for k in ("pci", "mib_sigma", "sss_sigma", "crs_z", "doppler_hz", "drift_hz_s", "delay_us", "frame_number", "rb", "ports")}, sib1=block(c, "sib1"), sib2=block(c, "sib2"), sib3=block(c, "sib3")))
        log("satellites:", mode, hits or "", [(c["pci"], c["mib_sigma"], bool(c["sib1_hex"])) for c in D["cells"]])

    def survey(s):
        warm = lambda: s.stop.is_set() or s.orders.paused or s.b.temp() >= s.hot - 1; slow = [k for k in bands.heard_by(s.b.chip, s.region) if k != "2400-2484"]; pin = s.orders.now(); todo = ["2400-2484"] + slow[s.k % 2::2]
        if pin == s.orders.sat: return
        if pin in bands.BANDS: todo = [pin] + [k for k in todo if k != pin][:2]
        for key in todo:
            if warm(): return
            s.health("receiving", key + " MHz", **s.vital); t = time.time(); s.emit(dict(ts_utc=utc(t), **bands.measure(s.b, key, s.cfg["ANTENNA"]))); s.b.audit()
        if warm(): return
        lo = s.homes[s.k // 2 % len(s.homes)] if s.homes and s.k % 2 else s.search[s.k % len(s.search)]; s.health("receiving", "LTE and 5G cells near %d MHz" % lo, **s.vital); p, t = s.record("scan.bin", 170, lo)
        L = tool("c6_band_det", "lte", p, lo, "%.3f" % s.ppm)["cells"]; N = tool("nr_sync", p, lo, "%.3f" % s.ppm, 30 if lo > SCS30[s.region] else 15)["cells"]
        for c in L: s.emit(dict(type="cell", tech="LTE", ts_utc=utc(t), band=band_name(c["fc_mhz"], s.region), **c))
        for c in N: s.emit(dict(type="cell", tech="5G NR", ts_utc=utc(t), band=band_name(c["fc_mhz"], s.region), **c))
        if (L or N) and lo not in s.homes: s.homes.append(lo)
        if any(c["tier"] == "MIB" and c["bw_mhz"] >= 10 and time.time() - s.named.get((c["fc_mhz"], c["pci"]), 0) > 3600 for c in L):
            for c in tool("tower_sib1", p, lo, "%.3f" % s.ppm)["cells"]:
                if not c.get("raw_hex"): continue
                try: o = sib1_check.check(c["raw_hex"])
                except (AssertionError, IndexError, KeyError, ValueError): continue
                if o["complete_with_zero_padding"]: s.named[c["fc_mhz"], c["pci"]] = time.time(); s.emit(dict(type="cell_sib1", ts_utc=utc(t), **{k: c[k] for k in ("fc_mhz", "pci", "plmns", "tac", "cell_id_hex", "enb_id", "raw_hex")}))
        log("cells near", lo, [(c["fc_mhz"], c["pci"], c["tier"]) for c in L + N]); s.b.audit()
        if warm(): return
        ch, lo = BLE[s.k % 3]; s.health("receiving", "Bluetooth LE channel %d" % ch, **s.vital); p, t = s.record("scan.bin", 80, lo, gain=55); D = tool("c6_band_det", "ble", p, lo, ch); s.emit(dict(type="ble", ts_utc=utc(t), **{k: D[k] for k in ("channel", "listen_ms", "sync", "crc_ok", "types", "companies", "services")}))

    def run(s, rounds=None):
        """until stop is set, or for a number of rounds (then errors are not hidden)"""
        s.b = None; most = float(s.cfg.get("MAX_RECEIVE_S", 0)); end = None      # the clock starts with the first connection, and a pause does not stop it
        while not s.stop.is_set() and (rounds is None or s.k < rounds):
            try:
                if s.orders.paused: s.release(); s.health("paused", "serial port released"); s.stop.wait(2); continue
                if s.b is None: s.b = Board(s.cfg["SERIAL_PORT"]); end = end or (time.time() + most if most else math.inf); s.b.end = end; s.b.audit(); s.suit(s.b.chip); s.orders.board(s.b.chip); s.hardware = dict(chip=s.b.chip, antenna_switch=s.b.switch); s.hot = float(s.cfg["MAX_DIE_C"] or MAX_DIE_C.get(s.b.chip, 53.0)); log("connected:", s.b.fsid)
                s.vital = dict(die_temp_c=s.b.temp(), tx_audit=s.b.audit(), **s.hardware)
                if s.vital["die_temp_c"] >= s.hot: s.health("cooling", **s.vital); s.stop.wait(35); continue
                if s.ppm is None: s.calibrate(); continue
                s.satellites(); s.survey(); s.health("idle", die_temp_c=s.b.temp(), tx_audit=s.b.audit()); s.stop.wait(1 if rounds else 3)
            except Limit:
                try: s.b.end = math.inf; time.sleep(0.5); s.b.p.reset_input_buffer(); s.b.buf.clear(); s.release()
                except (OSError, TimeoutError, RuntimeError): s.b = None
                log("stopped after %g s of receiving (MAX_RECEIVE_S)" % most); s.health("finished", "the limit of %g s is reached; start again to go on" % most); break
            except Audit as e: s.health("stopped", "transmit audit failed: %s" % e); log("STOP:", e); raise SystemExit(7)
            except (OSError, TimeoutError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:      # serial errors are OSError
                if rounds is not None: raise
                log("error:", type(e).__name__, e); s.health("no board", str(e)[:120])
                if s.b: s.b.p.close(); s.b = None
                s.stop.wait(15)
        for n in ("sat.bin", "scan.bin"): (s.dir / n).unlink(missing_ok=True)      # raw recordings can tell where they were made: none is kept
        s.release()
