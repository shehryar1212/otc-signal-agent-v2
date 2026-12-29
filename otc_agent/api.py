"""HTTP/WebSocket API and dashboard host."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import replay
from .config import INTERVALS, Settings
from .engine import Agent
from .strategies import DEFAULTS

STATIC = Path(__file__).parent / "static"


class InstrumentIn(BaseModel):
    id: str


class SessionIn(BaseModel):
    profile: str = Field(min_length=1, max_length=60)


class TestIn(BaseModel):
    send: bool


class FaultIn(BaseModel):
    fault: str


def create_app(settings: Settings | None = None, agent: Agent | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def life(app):
        app.state.agent = agent or Agent(settings)
        await app.state.agent.start()
        yield
        await app.state.agent.stop()

    app = FastAPI(title="OTC Signal Agent", lifespan=life)

    def ag() -> Agent:
        return app.state.agent

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    async def state():
        return ag().state()

    @app.get("/api/instruments")
    async def instruments():
        return ag().instruments()

    @app.post("/api/instrument")
    async def switch(body: InstrumentIn):
        try:
            await ag().switch(body.id)
        except KeyError:
            raise HTTPException(404, "Unknown instrument")
        except PermissionError as e:
            raise HTTPException(409, str(e))
        return {"ok": True}

    @app.get("/api/candles")
    async def candles(interval: int = settings.candle_seconds, limit: int = 120):
        if interval not in INTERVALS:
            raise HTTPException(400, f"interval must be one of {INTERVALS}")
        e = ag().engines[interval]
        return {"interval": interval, "late_ticks": e.late, "forming": e.forming.dict() if e.forming else None,
                "candles": [c.dict() for c in list(e.closed)[-max(1, min(limit, 400)):]]}

    @app.get("/api/signals")
    async def signals(limit: int = 50, session_only: bool = False):
        rows = ag().store.signals(max(1, min(limit, 1000)), ag().session_id if session_only else None)
        for r in rows:
            r.pop("features")
        return rows

    @app.get("/api/performance")
    async def performance():
        return ag().store.performance(ag().session_id)

    @app.get("/api/leaderboard")
    async def leaderboard():
        return ag().store.leaderboard(settings.min_ranked_trades)

    @app.get("/api/model")
    async def model():
        return ag().model_view()

    @app.get("/api/strategies")
    async def strategies():
        return DEFAULTS

    @app.get("/api/replays")
    async def replays(limit: int = 20):
        return ag().store.replays(max(1, min(limit, 200)))

    @app.get("/api/replays/{rid}")
    async def one_replay(rid: int):
        found = ag().store.replay(rid)
        if not found:
            raise HTTPException(404, "Unknown replay")
        return found[0] | {"rerunnable": found[1] is not None}

    @app.post("/api/replays/{rid}/verify")
    async def verify_replay(rid: int):
        try:
            return await asyncio.to_thread(replay.verify, ag().store, rid)
        except KeyError:
            raise HTTPException(404, "Unknown replay")

    @app.get("/api/deliveries")
    async def deliveries(limit: int = 20):
        return ag().store.deliveries(max(1, min(limit, 200)))

    @app.post("/api/test-alert")
    async def test_alert(body: TestIn):
        n = ag().notifier
        if not n.enabled:
            raise HTTPException(409, "No alert channel is set up. See docs/ALERTS.md")
        got = await n.deliver("OTC Signal Agent: test message\nAlerts from the dashboard are working.") if body.send else []
        return [{"channel": r.channel, "ok": r.ok, "receipt": r.receipt, "error": r.error,
                 "latency_ms": r.latency_ms} for r in got]

    @app.post("/api/session")
    async def session(body: SessionIn):
        return {"id": ag().new_session(body.profile.strip() or "Unnamed")}

    @app.post("/api/simulate-fault")
    async def fault(body: FaultIn):
        a = ag().adapter
        if not hasattr(a, "inject"):
            raise HTTPException(409, "Only available on simulated feeds")
        try:
            a.inject(body.fault)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        origin, host = sock.headers.get("origin"), sock.headers.get("host")
        if origin and origin.split("//")[-1] != host:
            return await sock.close(1008)
        await sock.accept()
        q: asyncio.Queue = asyncio.Queue()
        ag().listeners.add(q)
        try:
            await sock.send_json({"events": ["hello"], "state": ag().state()})
            while True:
                events = []
                try:                                # push at once on events, otherwise twice a second
                    events.append(await asyncio.wait_for(q.get(), 0.5))
                    while not q.empty():
                        events.append(q.get_nowait())
                except asyncio.TimeoutError:
                    pass
                await sock.send_json({"events": events, "state": ag().state()})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            ag().listeners.discard(q)

    return app
