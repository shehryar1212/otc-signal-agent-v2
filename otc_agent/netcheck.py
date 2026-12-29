"""Connectivity test for Deriv's public endpoint. No login and no private data are sent."""
from __future__ import annotations

import asyncio
import json
import re
import socket
import ssl
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
import websockets

NEW = "wss://api.derivws.com/trading/v1/options/ws/public"
LEGACY = "wss://ws.derivws.com/websockets/v3?app_id=1089"


async def probe(url: str, route: str, country: str) -> dict:
    u = urlparse(url)
    r = {"endpoint": url, "route": route, "country": country,
         "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"), "dns": None, "tls": None,
         "http_status": None, "cloudflare_error": None, "latency_ms": None, "websocket": None}
    try:
        info = await asyncio.get_running_loop().getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)
        r["dns"] = sorted({i[4][0] for i in info})
        _, w = await asyncio.wait_for(asyncio.open_connection(u.hostname, 443, ssl=ssl.create_default_context()), 10)
        r["tls"] = w.get_extra_info("ssl_object").version()
        w.close()
    except Exception as e:
        r["direct_error"] = f"{type(e).__name__}: {e}"
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            h = await c.get(url.replace("wss://", "https://"))
        r["http_status"] = h.status_code
        if m := re.search(r"(?:Error|error code:?)\s*(1\d{3})", h.text):
            r["cloudflare_error"] = int(m[1])
    except Exception as e:
        r["http_status"] = f"{type(e).__name__}"
    try:
        async with websockets.connect(url, open_timeout=10) as ws:
            t = time.perf_counter()
            await ws.send(json.dumps({"time": 1}))
            msg = json.loads(await asyncio.wait_for(ws.recv(), 10))
            r["latency_ms"] = round((time.perf_counter() - t) * 1000, 1)
            r["websocket"] = "OK" if "time" in msg else f"unexpected reply: {str(msg)[:120]}"
    except Exception as e:
        r["websocket"] = f"FAILED {type(e).__name__}: {e}"[:200]
    return r


async def check(route: str, country: str, repeats: int = 3) -> list[dict]:
    out = []
    for url in (NEW, LEGACY):
        for i in range(repeats if url == NEW else 1):
            r = await probe(url, route, country)
            out.append(r)
            print(f"{'NEW   ' if url == NEW else 'LEGACY'} run {i + 1}: websocket={r['websocket']} "
                  f"http={r['http_status']} cf={r['cloudflare_error']} latency={r['latency_ms']}ms")
            await asyncio.sleep(1)
    return out
