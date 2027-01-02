"""One lead and 12 workers. Half read payments, half read orders, for three people."""
import time
from concurrent.futures import ThreadPoolExecutor

from jitaa_client import Agent


def work(number, parent):
    title = ("failed_payments", "late_orders")[number % 2]
    with Agent(purpose=f"{title} {number}", user=("ana", "ben", "cleo")[number % 3], parent=parent) as agent:
        tool = next(t["name"] for t in agent.list_tools() if t.get("title") == title)
        for _ in range(18):
            try:
                agent.call_tool(tool)
            except PermissionError:
                return print("worker", number, "has no access", flush=True)
            time.sleep(8)


with Agent(purpose="Lead") as lead, ThreadPoolExecutor(12) as pool:
    for number in range(12):
        pool.submit(work, number, lead.process)
