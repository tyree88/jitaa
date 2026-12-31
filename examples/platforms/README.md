# One real tool, four kinds of agent

Every agent here reads the live state of one pull request on GitHub. Only [`pull_request_tool.py`](pull_request_tool.py) talks to GitHub. The first three agents reach it through the dashboard, the last one through the `jitaa` package alone.

| File | Who runs the agent | Follow |
| --- | --- | --- |
| [`langgraph_bot.py`](langgraph_bot.py) | Your program, with LangGraph | [Guide](../../docs/platforms/langgraph.md) |
| [`managed_agent_bot.py`](managed_agent_bot.py) | Anthropic, with Claude Managed Agents. The first start creates the agent and prints two `export` lines | [Guide](../../docs/platforms/claude-managed-agents.md) |
| [`openai_agent_bot.py`](openai_agent_bot.py) | OpenAI, with the Agents API | [Guide](../../docs/platforms/openai-agents-api.md) |
| [`library_bot.py`](library_bot.py) | Your program, without the dashboard. The model chooses the pull request, and JITAA refuses every other one | [Python functions](../../README.md#protect-a-python-function) |

From the repository root:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install . ./sdk/python 'mcp>=2' langchain langchain-anthropic anthropic 'openai>=3.77'
python3 examples/platforms/pull_request_tool.py
```

On a Mac, Python from python.org may have no certificates. The bot then says that the tool is broken, although you approved the read. Then run this before you start the tool or the last file:

```sh
export SSL_CERT_FILE="$(python3 -m certifi)"
```

Set `REPOSITORY=owner/name` to read another public repository. In the dashboard, choose *Connections*, *Connect source* and *MCP server*, and enter `http://127.0.0.1:3199/mcp`. Then connect an agent and start its file as the guide says. In the approval form, open *Arguments and identifiers* and enter `{"number":391}`: you choose the pull request, not the agent.

`record.mjs` starts one bot twice, clicks what the owner clicks and saves screenshots with the output:

```sh
INPUT='{"number":391}' SOURCE=http://127.0.0.1:3199/mcp BASE=http://127.0.0.1:3100 \
  node examples/platforms/record.mjs "LangGraph bot" .scratch/langgraph .venv/bin/python examples/platforms/langgraph_bot.py
```

The four files ran on 31 December 2026 on macOS with real models (`claude-sonnet-5-6`, `gpt-6-luna`), once each. A cut stopped one process while the other one kept reading. Not tested: an approval that ends by its time or call limit.
