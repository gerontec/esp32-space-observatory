"""Receiving runs of the ESP32 Space Observatory: small API, Swagger at /docs, web page at /."""
import json, os, secrets, sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

HERE = Path(__file__).parent
DB = os.environ.get("OBS_DB", str(HERE / "observatory.db"))
TOKEN = os.environ.get("OBS_TOKEN", "")
LONGEST = 300          # seconds of receiving in one run

app = FastAPI(title="ESP32 Space Observatory", version="1.0.0",
              description="What a receive-only ESP32-S3 heard: band levels, LTE and 5G cells, Bluetooth packets, "
                          "and its searches for Direct to Cell satellites. One run lasts at most 300 seconds. "
                          "The place of the antenna is not stored.",
              docs_url=None, redoc_url=None, servers=[{"url": "./"}])


class Strict(BaseModel):
    """Refuses what it does not know, so that nothing private slips in."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Band(Strict):
    band: str = Field(max_length=30, examples=["2620-2690"])
    name: str = Field(max_length=80)
    f0_mhz: float
    step_mhz: float = Field(gt=0)
    gain: int
    avg_db: list[float] = Field(max_length=1000, description="Mean level, relative, not dBm")
    peak_db: list[float] = Field(max_length=1000)
    floor_db: float | None = Field(None, description="Median of the means")
    clipped: int | None = None

    @model_validator(mode="after")
    def same_length(self):
        if not self.avg_db or len(self.avg_db) != len(self.peak_db):
            raise ValueError("avg_db and peak_db have to be of the same length")
        return self


class Cell(Strict):
    technology: str = Field(pattern="^(LTE|NR)$")
    frequency_mhz: float
    pci: int = Field(ge=0, le=1007, description="Physical cell identity")
    band: str | None = Field(None, max_length=40)
    decoded: str = Field(max_length=10, examples=["MIB"], description="How far it was read: SSS (identity only), MIB or SIB1")
    snr_db: float | None = None
    bandwidth_mhz: float | None = None
    antenna_ports: int | None = None
    plmns: list[str] = Field([], max_length=6, description="Networks, only if SIB1 was read")


class Bluetooth(Strict):
    channel: int
    listen_ms: float
    packets: int = Field(description="With a valid checksum. Only counted: nothing about the senders is kept")


class Satellites(Strict):
    frequency_mhz: float
    seconds: float | None = None
    cells: int


class NewRun(Strict):
    board: str = Field(max_length=60, pattern=r"^[\w ,.()/+-]+$")
    region: str = Field(pattern="^(US|EU|APAC)$")
    started_at: datetime
    seconds: int = Field(ge=0, le=LONGEST + 60, description="From the first contact with the board to the end, decoding included")
    crystal_ppm: float | None = None
    chip_temp_c: float | None = None
    blocked_transmissions: int = Field(0, ge=0, description="Attempts to transmit that the firmware refused. Always 0 so far as it should be")
    bands: list[Band] = Field([], max_length=100)
    cells: list[Cell] = Field([], max_length=200)
    bluetooth: list[Bluetooth] = Field([], max_length=100)
    satellites: list[Satellites] = Field([], max_length=100)


class Run(NewRun):
    id: int


class Summary(BaseModel):
    id: int
    board: str
    started_at: datetime
    seconds: int
    bands: int
    cells: int
    bluetooth_packets: int
    satellite_cells: int


class SeenCell(Cell):
    runs: int
    boards: list[str]
    last_seen: datetime


def db():
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    return con


with closing(db()) as con, con:
    con.execute("CREATE TABLE IF NOT EXISTS run (id INTEGER PRIMARY KEY, started REAL NOT NULL, data TEXT NOT NULL)")


def run(row):
    return Run(id=row["id"], **json.loads(row["data"]))


@app.post("/api/v1/runs", status_code=201, response_model=Summary, tags=["runs"], summary="Store a run")
def add(new: NewRun, x_token: str = Header("", description="Token of the receiver")):
    if not TOKEN or not secrets.compare_digest(x_token.encode(), TOKEN.encode()):
        raise HTTPException(401, "wrong or missing X-Token")
    with closing(db()) as con, con:
        key = con.execute("INSERT INTO run (started, data) VALUES (?, ?)", (new.started_at.timestamp(), new.model_dump_json())).lastrowid
    return summary(Run(id=key, **new.model_dump()))


def summary(r):
    return Summary(id=r.id, board=r.board, started_at=r.started_at, seconds=r.seconds, bands=len({b.band for b in r.bands}),
                   cells=len({(c.technology, c.frequency_mhz, c.pci) for c in r.cells}),
                   bluetooth_packets=sum(b.packets for b in r.bluetooth), satellite_cells=sum(s.cells for s in r.satellites))


@app.get("/api/v1/runs", response_model=list[Summary], tags=["runs"], summary="Runs, newest first")
def runs(limit: int = Query(20, ge=1, le=200), offset: int = Query(0, ge=0)):
    with closing(db()) as con:
        return [summary(run(r)) for r in con.execute("SELECT * FROM run ORDER BY started DESC LIMIT ? OFFSET ?", (limit, offset))]


@app.get("/api/v1/runs/latest", response_model=Run, tags=["runs"], summary="The newest run with all its values")
def latest():
    return found("SELECT * FROM run ORDER BY started DESC LIMIT 1", ())


@app.get("/api/v1/runs/{key}", response_model=Run, tags=["runs"], summary="One run with all its values")
def one(key: int):
    return found("SELECT * FROM run WHERE id = ?", (key,))


def found(sql, args):
    with closing(db()) as con:
        row = con.execute(sql, args).fetchone()
    if not row:
        raise HTTPException(404, "no such run")
    return run(row)


@app.get("/api/v1/cells", response_model=list[SeenCell], tags=["cells"], summary="Every LTE and 5G cell of the last runs")
def cells(last: int = Query(100, ge=1, le=1000, description="How many runs to look at")):
    seen = {}
    with closing(db()) as con:
        for row in con.execute("SELECT * FROM run ORDER BY started DESC LIMIT ?", (last,)):
            r, counted = run(row), set()
            for c in r.cells:
                k = (c.technology, c.frequency_mhz, c.pci)
                e = seen.setdefault(k, dict(c.model_dump(), runs=0, boards=[], last_seen=r.started_at))
                e["runs"] += k not in counted
                counted.add(k)
                if r.board not in e["boards"]:
                    e["boards"].append(r.board)
                e["plmns"] = e["plmns"] or c.plmns
    return sorted(seen.values(), key=lambda e: (-e["runs"], e["frequency_mhz"]))


@app.get("/docs", include_in_schema=False)
def docs():
    return get_swagger_ui_html(openapi_url="openapi.json", title=app.title)


@app.get("/", include_in_schema=False)
def page():
    return FileResponse(HERE / "index.html")
