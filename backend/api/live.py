"""`WS /ws/live` (docs/12 §3): the messages of the bus relayed to the browser, read-only.

With a password (docs/18 A2), the session token comes in `?jeton=` (a browser sets no
header on a WebSocket); without a valid one the socket is closed with the code `UNAUTHORIZED`.
With `--mqtt sim`, a client that connects after the simulation died gets `sim_arrete` first
(docs/18 A7).
"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..live.bridge import sim_arrete

router = APIRouter(tags=["live"])
UNAUTHORIZED = 4401  # application close code: the client asks for a login, not a retry


@router.websocket("/ws/live")
async def live(ws: WebSocket) -> None:
    await ws.accept()  # accepted first, so that the browser sees the close code
    auth = ws.app.state.auth
    if auth.required and auth.user(ws.query_params.get("jeton"), ws.app.state.clock()) is None:
        await ws.close(UNAUTHORIZED, "authentification requise")
        return
    hub = ws.app.state.live
    if hub is None:  # no bus (--mqtt none): nothing will come
        await ws.send_json(dict(kind="info", zone=None, subject=None,
                                payload={"message": "pas de connexion MQTT"}))  # fmt: skip
    async with _subscription(hub) as queue:
        sim = ws.app.state.sim
        if sim is not None and sim.erreur is not None:  # stopped before this client came
            await ws.send_json(sim_arrete(sim.erreur))
        closed = asyncio.create_task(_until_closed(ws))
        try:
            while True:
                get = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait({get, closed}, return_when=asyncio.FIRST_COMPLETED)
                if closed in done:
                    get.cancel()
                    return
                await ws.send_json(get.result())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            closed.cancel()


async def _until_closed(ws: WebSocket) -> None:
    """Reads (and ignores) what the client sends, until it leaves."""
    try:
        while True:
            await ws.receive_text()
    except (WebSocketDisconnect, RuntimeError):
        return


@asynccontextmanager
async def _subscription(hub):
    if hub is None:
        yield asyncio.Queue()
        return
    async with hub.subscription() as queue:
        yield queue
