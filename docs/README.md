# JITAA documentation

**JITAA gives an AI agent temporary access to one read, shows you every call, and ends that access while the agent keeps running.**

```text
your agent  →  JITAA: may this agent still read this?  →  your tool or database
```

## Start here

| You want to | Go to |
| --- | --- |
| See it work in the dashboard, without an agent of your own | [Try the sample agent](../README.md#try-it-in-the-dashboard) |
| Follow a full example with a real database | [Tutorials](tutorials/README.md) |
| Connect LangGraph, Claude Managed Agents or the OpenAI Agents API | [Platform guides](platforms/README.md) |
| Protect a Python function, without the dashboard | [Python guide](python.md) |
| Run the dashboard for a team | [Deployment guide](deploy.md) |

## Tutorials

Set up once. After that, each tutorial stands alone.

1. [Pass on a smaller share of access](tutorials/delegate.md) from a lead agent to its helpers.
2. [Revoke an agent's access to an MCP server](tutorials/revoke.md) while the others keep reading.
3. [See a swarm](tutorials/swarm.md) and the data that it works on.
4. [Use your MCP gateway](tutorials/gateway.md) with approval and a stop for each agent.
5. [Connect any MCP client](tutorials/mcp-client.md), such as Claude Code.
6. [Control what an agent answers over A2A](tutorials/a2a.md).

## Before you rely on it

This is version `0.1.0`, built from source. JITAA approves reads, not actions that change something. It controls only the calls that go through it, and it cannot take back data that an agent already received. Read [how JITAA decides](reference.md#how-jitaa-decides) and its [limits](reference.md#limits-in-detail). Report a vulnerability as the [security policy](../SECURITY.md) describes.
