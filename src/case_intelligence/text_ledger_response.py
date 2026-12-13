"""Close the ledger reader on every ASGI exit. The outer send owns the matter lease."""
import anyio
from starlette.concurrency import iterate_in_threadpool
from starlette.responses import StreamingResponse


class TextLedgerStreamingResponse(StreamingResponse):
    def __init__(self, content, **kwargs):
        self.ledger_iterator = iter(content)
        super().__init__(self._admitted_chunks(), **kwargs)

    async def _admitted_chunks(self):
        # The response buffer can accept headers before the outer transport.
        # Do not even open a snapshot if the header send fails.
        await self.state["ledger_headers"].wait()
        if self.state.get("ledger_admitted"):
            async for chunk in iterate_in_threadpool(self.ledger_iterator):
                yield chunk

    async def __call__(self, scope, receive, send):
        self.state = scope["state"]
        self.state["ledger_headers"] = anyio.Event()
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Close the reader even if a send failed before background cleanup.
            self.ledger_iterator.close()
