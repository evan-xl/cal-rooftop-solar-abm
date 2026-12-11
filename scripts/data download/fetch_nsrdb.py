"""Download NSRDB GOES v4 solar resource data for a list of California locations.

Input CSV columns: site_id, lat, lon   (e.g. one row per ZIP code)

Credentials come from NSRDB_API_KEY and NSRDB_EMAIL; --api-key and --email override them.

    python fetch_nsrdb.py sites.csv --test              # one site, direct CSV, run this first
    python fetch_nsrdb.py sites.csv                     # typical year (TMY), all sites
    python fetch_nsrdb.py sites.csv --names 2019 2020   # specific years, all sites (from GOES Aggregated v4.0.0)
"""

import argparse
import os
import time
from pathlib import Path
from dotenv import load_dotenv

import pandas as pd
import requests

BASE = "https://developer.nlr.gov/api/nsrdb/v2/solar/"
TMY = "nsrdb-GOES-tmy-v4-0-0-download"
AGGREGATED = "nsrdb-GOES-aggregated-v4-0-0-download"

ATTRIBUTES = ["ghi", "dni", "dhi", "air_temperature", "wind_speed"]
INTERVAL = 60                      # minutes
MAX_WEIGHT = 175_000_100           # sites x attributes x years x intervals per year
MAX_SITES = 1_000                  # extra cap of our own, keeps each archive manageable


def params_for(name, wkt, email):
    return {
        "wkt": wkt,
        "names": name,
        "interval": INTERVAL,
        "attributes": ",".join(ATTRIBUTES),
        "utc": "false",            # local STANDARD time (no daylight saving)
        "leap_day": "false",       # always 8760 rows
        "email": email,
    }


def endpoint(name, fmt):
    dataset = TMY if name.startswith("tmy") else AGGREGATED
    return f"{BASE}{dataset}.{fmt}"


def fetch_one(site, name, key, email, out):
    """Direct CSV download for a single point."""
    wkt = f"POINT({site.lon} {site.lat})"            # WKT order is lon lat
    r = requests.get(endpoint(name, "csv"),
                     params={"api_key": key, **params_for(name, wkt, email)},
                     timeout=120)
    if not r.ok:
        raise SystemExit(f"HTTP {r.status_code}: {r.text}")
    path = out / f"test_{site.site_id}_{name}.csv"
    path.write_text(r.text)
    # Rows 1-2 are site metadata, row 3 starts the time series
    data = pd.read_csv(path, skiprows=2)
    print(f"Saved {path}: {len(data)} rows")
    print(data.head(15).to_string(index=False))
    print(f"Annual GHI: {data['GHI'].sum() * INTERVAL / 60 / 1000:.0f} kWh/m^2")


def request_archive(sites, name, key, email):
    """Ask the server to build a zip for many points. Returns its URL."""
    wkt = "MULTIPOINT(" + ",".join(f"{s.lon} {s.lat}" for s in sites.itertuples()) + ")"
    r = requests.post(endpoint(name, "json"), params={"api_key": key},
                      data=params_for(name, wkt, email), timeout=300)
    if not r.ok:
        raise SystemExit(f"HTTP {r.status_code}: {r.text}")
    body = r.json()
    if body.get("errors"):
        raise SystemExit(f"API errors: {body['errors']}")
    return body["outputs"]["downloadUrl"]


def download_when_ready(url, path, wait=60, max_wait=3 * 3600):
    """Poll until the archive exists. The same link is also emailed to you."""
    start = time.time()
    while time.time() - start < max_wait:
        with requests.get(url, stream=True, timeout=300) as r:
            if r.ok:
                tmp = path.with_suffix(".part")
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
                tmp.rename(path)
                print(f"Saved {path}")
                return
        time.sleep(wait)
    print(f"Still not ready; download later from {url}")


def main():
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("sites", help="CSV with site_id, lat, lon")
    ap.add_argument("--api-key", default=os.environ.get("NSRDB_API_KEY"),
                    help="overrides NSRDB_API_KEY")
    ap.add_argument("--email", default=os.environ.get("NSRDB_EMAIL"),
                    help="overrides NSRDB_EMAIL; download links are sent here")
    ap.add_argument("--names", nargs="+", default=["tmy-2024"],
                    help="'tmy-2024' (pinned for reproducibility) or years such as 2019 2020")
    ap.add_argument("--out", default="data/raw/insolation")
    ap.add_argument("--test", action="store_true")
    args = ap.parse_args()
    if not args.api_key:
        ap.error("set NSRDB_API_KEY or pass --api-key")
    if not args.email:
        ap.error("set NSRDB_EMAIL or pass --email")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    sites = pd.read_csv(args.sites, dtype={"site_id": str})
    sites = sites.dropna(subset=["lat", "lon"]).reset_index(drop=True)

    if args.test:
        fetch_one(next(sites.itertuples()), args.names[0], args.api_key, args.email, out)
        return

    per_site = len(ATTRIBUTES) * (8760 * 60 // INTERVAL)
    size = min(MAX_SITES, MAX_WEIGHT // per_site)

    for name in args.names:                           # one year per request
        for part, i in enumerate(range(0, len(sites), size)):
            path = out / f"nsrdb_{name}_part{part:02d}.zip"
            if path.exists():
                print(f"Skipping {path}, already downloaded")
                continue
            url = request_archive(sites.iloc[i:i + size], name, args.api_key, args.email)
            print(f"Requested {name} part {part}: {url}")
            download_when_ready(url, path)
            time.sleep(2)                             # rate limit


if __name__ == "__main__":
    main()
