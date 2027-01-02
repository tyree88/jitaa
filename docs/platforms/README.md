# Use JITAA with your agent platform

Each guide sets up a real agent, puts JITAA around one of its tools, and then approves, watches and cuts its access.

| Platform | Who runs the agent | Where JITAA runs | Guide |
| --- | --- | --- | --- |
| LangGraph and LangChain | Your own program | The dashboard on your machine | [LangGraph](langgraph.md) |
| A lead agent with helpers, in Python or LangGraph | Your own programs | The container on your machine | [Lead and helpers](orchestrator.md) |
| Claude Managed Agents | Anthropic. The tool stays in your program | The dashboard on your machine. Anthropic never connects to it | [Claude Managed Agents](claude-managed-agents.md) |
| OpenAI Agents API | OpenAI. The tool stays in your program | The dashboard on your machine. OpenAI never connects to it | [OpenAI Agents API](openai-agents-api.md) |

**The pattern is the same in all of them.** The agent gets an ordinary tool. The body of that tool asks JITAA instead of your database:

```text
agent  →  tool function in your program  →  JITAA: may it still read this?  →  your data
```

## Your platform is not in the list

- **It can call a function in your own program:** follow the LangGraph guide and register the same function there.
- **Your program runs on another machine or in a cloud:** the function stays the same, but your program needs a dashboard that it can reach. [Run the dashboard for your team](../deploy.md) behind HTTPS and use a lasting key.
- **It can only call MCP servers by itself, from its own cloud:** it needs that HTTPS dashboard too. We have not tested this with any platform. Each new MCP session is a new process that asks for approval again, and the platform must wait at least 45 seconds for an answer.
