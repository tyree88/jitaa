"""A support agent that asks the billing agent over A2A. It has no key, no token and no password."""
import asyncio
import sys

import httpx
from a2a.client import ClientConfig, create_client
from a2a.helpers import get_stream_response_text, new_text_message
from a2a.types import Role, SendMessageRequest


async def main(caller):
    message = new_text_message("How many payments failed?", role=Role.ROLE_USER)
    message.metadata["caller"] = caller
    async with httpx.AsyncClient(timeout=90) as http:  # The owner has 45 seconds to approve.
        client = await create_client("http://127.0.0.1:3196", client_config=ClientConfig(httpx_client=http, streaming=False))
        async for reply in client.send_message(SendMessageRequest(message=message)):
            print(get_stream_response_text(reply))


asyncio.run(main(sys.argv[1]))
