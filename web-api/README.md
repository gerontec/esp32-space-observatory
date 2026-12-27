# Web API and page for receiving runs

Stores runs of the observatory and shows them on a public, read-only page: band levels, LTE and 5G cells, Bluetooth packet counts and the satellite search. Example: <https://ny.heissa.de/observatory/>.

| File | Runs on | Purpose |
|---|---|---|
| `observe.py` | computer with the board | one run of at most 300 s, then sends the result |
| `app.py` | API server | FastAPI service with SQLite, Swagger at `/docs` |
| `index.html` | API or web server | the page |
| `apache.conf.example` | web server | passes on GET requests only |

Start the API (needs `fastapi` and `uvicorn`):

```
cd web-api
export OBS_TOKEN=$(openssl rand -hex 24)
python3 -m uvicorn app:app --port 8096
```

Start a run with the same token (needs what `observatory/receiver.py` needs):

```
OBS_TOKEN=... OBS_URL=http://127.0.0.1:8096/api/v1/runs OBS_PORT=/dev/ttyACM0 python3 web-api/observe.py
```

Optional: `OBS_CLOCK_PPM` (crystal error, if known), `OBS_REGION` (`EU`, `US`, `APAC`; default `EU`), `OBS_SECONDS` (at most 300), `OBS_BOARD`, and `OBS_DB` for the API. If the API is away, the run is kept in `unsent/` and sent with the next one.

The place of the antenna, cell and area codes, and everything about Bluetooth senders are not sent. The physical cell identities and frequencies are, and together they can hint at the area.
