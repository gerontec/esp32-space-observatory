"""One receiving run of at most 300 seconds with the ESP32 Space Observatory; sends the result to the API.

Only what is listed here leaves the computer. The place of the antenna, cell and area codes, and everything about
Bluetooth senders stay out."""
import datetime, json, os, pathlib, sys, tempfile, threading, time, urllib.request

REPO = pathlib.Path(os.environ.get("OBS_REPO", pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(REPO / "observatory"))
import receiver, settings                                          # noqa: E402

LIMIT = min(300, int(os.environ.get("OBS_SECONDS", "300")))
SAVED = pathlib.Path(__file__).parent / "unsent"
run = dict(board=os.environ.get("OBS_BOARD", "ESP32-S3 with PSRAM, printed antenna"), region=os.environ.get("OBS_REGION", "EU"),
           blocked_transmissions=0, bands=[], cells=[], bluetooth=[], satellites=[])
began = None


def keep(r):
    global began
    began = began or time.time()
    kind = r["type"]
    if kind == "health":
        if r.get("clock_ppm") is not None: run["crystal_ppm"] = round(r["clock_ppm"], 1)
        if r.get("die_temp_c") is not None: run["chip_temp_c"] = r["die_temp_c"]
        if r.get("tx_audit"): run["blocked_transmissions"] = r["tx_audit"]["after_boot_blocked"]
        print(r.get("state"), r.get("what") or "", flush=True)
    elif kind == "band":
        run["bands"].append({k: r[k] for k in ("band", "name", "f0_mhz", "step_mhz", "gain", "avg_db", "peak_db", "floor_db", "clipped")})
    elif kind == "cell":
        sib = r.get("sib1") or {}
        run["cells"].append(dict(technology="LTE" if r["tech"] == "LTE" else "NR", frequency_mhz=r["fc_mhz"], pci=r["pci"], band=r.get("band"),
                                 decoded=r.get("tier") or "SSS", snr_db=r.get("snr_db"), bandwidth_mhz=r.get("bw_mhz"), antenna_ports=r.get("ports"),
                                 plmns=list(sib.get("plmns") or [])))
        print("cell", r["tech"], r["fc_mhz"], r["pci"], r.get("tier"), flush=True)
    elif kind == "ble":
        run["bluetooth"].append(dict(channel=r["channel"], listen_ms=r["listen_ms"], packets=r["crc_ok"]))
    elif kind == "sat_dwell":
        run["satellites"].append(dict(frequency_mhz=cfg["SAT_FREQ_MHZ"], seconds=r.get("span_s"), cells=r["cells"]))


def send(data):
    req = urllib.request.Request(os.environ["OBS_URL"], data, {"Content-Type": "application/json", "X-Token": os.environ["OBS_TOKEN"]})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


with tempfile.TemporaryDirectory() as d:
    cfg = settings.load({"DATA_DIR": d, "REGION": run["region"], "CLOCK_PPM": os.environ.get("OBS_CLOCK_PPM", ""), "MAX_RECEIVE_S": str(LIMIT)}, root=pathlib.Path(d))
    cfg["SERIAL_PORT"] = os.environ.get("OBS_PORT", "/dev/ttyACM0")
    stop = threading.Event()
    watch = threading.Timer(LIMIT + 5, stop.set)                   # also if the board never answers
    watch.daemon = True
    watch.start()
    receiver.Receiver(cfg, keep, stop=stop).run()

if not (run["bands"] or run["cells"] or run["satellites"]):
    sys.exit("nothing was received: is the board on " + cfg["SERIAL_PORT"] + "?")
run["started_at"] = datetime.datetime.fromtimestamp(began, datetime.timezone.utc).isoformat()
run["seconds"] = min(LIMIT + 60, round(time.time() - began))
SAVED.mkdir(exist_ok=True)
(SAVED / ("%d.json" % began)).write_text(json.dumps(run))
for f in sorted(SAVED.glob("*.json")):                             # older ones first, if the API was away
    print("stored run", send(f.read_bytes())["id"], flush=True)
    f.unlink()
