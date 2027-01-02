"""The billing agent: another agent asks it over A2A, and it reads through JITAA."""
import asyncio

import uvicorn
from a2a.helpers import new_text_message
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from jitaa_client import Agent
from starlette.applications import Starlette

URL = "http://127.0.0.1:3196/"


def failed_payments(caller):
    with Agent(purpose="Answer " + caller) as agent:  # Each request is a process of its own on the board.
        tool = next(t["name"] for t in agent.list_tools() if t.get("title") == "failed_payments")
        try:
            return f"{agent.call_tool(tool)['failed']} payments failed."
        except PermissionError:
            return "The owner of the payments did not allow this."


class Billing(AgentExecutor):
    async def execute(self, context, event_queue):
        caller = dict(context.message.metadata).get("caller", "unknown")
        await event_queue.enqueue_event(new_text_message(await asyncio.to_thread(failed_payments, caller)))

    async def cancel(self, context, event_queue):
        raise NotImplementedError


card = AgentCard(
    name="Billing agent", description="Answers questions about payments", version="1",
    supported_interfaces=[AgentInterface(url=URL, protocol_binding="JSONRPC", protocol_version="1.0")],
    capabilities=AgentCapabilities(), default_input_modes=["text/plain"], default_output_modes=["text/plain"],
    skills=[AgentSkill(id="failed-payments", name="Failed payments", description="How many payments failed", tags=["billing"])])
handler = DefaultRequestHandler(agent_executor=Billing(), task_store=InMemoryTaskStore(), agent_card=card)
routes = [*create_agent_card_routes(card), *create_jsonrpc_routes(handler, "/")]
uvicorn.run(Starlette(routes=routes), host="127.0.0.1", port=3196, log_level="warning")
