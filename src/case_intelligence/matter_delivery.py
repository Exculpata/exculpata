"""Refresh matter authority at the outer ASGI send, after HTTP buffering."""
import anyio
from fastapi.responses import Response


def guarded_matter_send(scope, receive, send, delivery):
    denied = False

    async def outer_send(message):
        nonlocal denied
        if denied:
            return
        observer = delivery()
        state = scope.get("state", {})
        recheck = state.get("matter_delivery_allowed")
        starting = "status" in message
        if recheck is not None and (starting or message.get("body") or "path" in message):
            # A recorded denial is final for this request. Do not re-resolve
            # the identity or create another audit receipt while sending it.
            if state.get("matter_access_denied") or not await anyio.to_thread.run_sync(recheck):
                if observer is not None:
                    observer.failed = True
                if "event_sent" in state:
                    # Event streams have no promised length. Close cleanly
                    # without forwarding the queued event or polling again.
                    state["event_stream_closed"] = True
                    state["event_sent"].set()
                    if not starting:
                        denied = True
                        await send({"type": message["type"], "body": b"", "more_body": False})
                        return
                if not starting:
                    # A status already went out. Never complete a truncated
                    # export as a successful response or send further bytes.
                    raise ConnectionAbortedError("Matter access ended during delivery.")
                denied = True
                await Response(status_code=404, headers={"Cache-Control": "no-store"})(scope, receive, send)
                if gate := state.get("ledger_headers"):
                    gate.set()
                return
        if observer is None:
            await send(message)
        else:
            if scope.get("method") != "GET":
                observer.failed = True
            await observer.send(message, send)
        if message.get("body") and (event := state.get("event_sent")):
            event.set()
        if starting and (gate := state.get("ledger_headers")):
            state["ledger_admitted"] = True
            gate.set()

    return outer_send
