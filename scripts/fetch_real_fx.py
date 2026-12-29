"""Download recorded ordinary-forex data for backtesting, pinned to one commit.

Source: nautilus_trader test data (TrueFX ticks, FXCM one-minute bars).
This is ordinary forex from 2012-2020. It is NOT OTC data and is not redistributed here.
"""
from pathlib import Path

import httpx

BASE = "https://raw.githubusercontent.com/nautechsystems/nautilus_trader/32da20f640e4b52829265c56e9db6e7b46fa488f/test_data/"
FILES = ["truefx/audusd-ticks.csv", "fxcm/gbpusd-m1-bid-2012.csv", "fxcm/gbpusd-m1-ask-2012.csv",
         "fxcm/usdjpy-m1-bid-2013.csv", "fxcm/usdjpy-m1-ask-2013.csv"]

if __name__ == "__main__":
    out = Path("data")
    out.mkdir(exist_ok=True)
    for f in FILES:
        r = httpx.get(BASE + f, timeout=60, follow_redirects=True)
        r.raise_for_status()
        (out / Path(f).name).write_bytes(r.content)
        print("saved", out / Path(f).name)
