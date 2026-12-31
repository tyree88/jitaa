# JITAA with a lead agent and helpers

A lead agent reads an order with your approval. You then let it pass a smaller share of that read on to two helpers, which read without asking you. You end one helper, and the other one and the lead keep reading. First the lead is a plain Python program, then a LangGraph agent whose model decides when to share.

You need Docker with Compose, Python 3.10 or newer and a checkout of this repository. Passing access on needs the Rust engine. The container has it, and you need no Rust on your machine.

## 1. Start the dashboard and get a tool

From the repository root, with your own name in place of `ada`:

```sh
docker compose build
docker compose run --rm dashboard node owner-key.mjs ada
docker compose up -d
```

The second command prints your owner key once. Open <http://localhost:3100/operations?view=access>, sign in with that key and choose *Add sample agent*. This also adds *Sample orders*, a made-up MCP tool named `order_status`, which your agents use below. Ignore the request of the sample agent.

If another program uses port 3100, put `PORT=3110` into a file `.env` in the repository root, run `docker compose up -d` again and open port 3110 instead.

## 2. Get one key for the lead and one for the helpers

1. Choose *Connect agent* and name it `lead`.
2. Under *Connection key*, choose *Lasting key*.
3. Under *What this agent can find*, tick *Sample orders*.
4. Choose *Create connection key*, then *Copy environment*. Keep the two `export` lines for step 3.
5. Do the same for a second agent named `helpers`. Here, open *Show connection key* and copy only the key.

**Give each role that you trust differently a key of its own.** The board then shows who is who, and you can disconnect the helpers without the lead. What a program says about itself, such as its purpose or its parent, is only a label. Everything that holds the same key counts as the same agent.

The helpers' key must find the tool too: JITAA passes a read on only to an agent that you let find that tool. The key alone still reads nothing.

## 3. Start the lead

In a second terminal, from the repository root:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install ./sdk/python
```

Paste the two `export` lines of the lead, set the key of the helpers and start the lead:

```sh
export HELPER_KEY=ea_app_...
python3 examples/orchestrator/lead.py
```

The lead asks for `order_status` and waits. In the dashboard, choose the field `status`, tick the box and choose *Approve access* within 45 seconds. The lead prints the order and starts two helpers, `stock` and `refunds`. They are now on the board and wait.

## 4. Let the lead pass its read on

You have 4 minutes for this. The helpers must be on the board before you do it, because you choose among the agents that are connected.

1. Select the lead on the board and open *Let … pass on*.
2. Tick *helpers · process 1* and *helpers · process 2*. The board shows that they are `stock` and `refunds`. At a later start, the numbers go on from there.
3. Set *Grants* to `2`, one for each helper. Set *Calls together* to `30`, because each helper gets 15. Leave *Seconds* at `120`.
4. Choose *Allow delegation*.

The lead now finds one more tool, *Delegate read*, and gives each helper 15 calls for 60 seconds. Both helpers read every 3 seconds, and you got no request from them. They see only `status`, because the lead cannot pass on more than you gave it.

## 5. End one helper

Select `stock` on the board and choose *End assignment* within 45 seconds. Its next read fails, and `refunds` reads on:

```text
stock {'status': 'packed'}
refunds {'status': 'packed'}
stock has no access
refunds {'status': 'packed'}
```

When `refunds` has finished, the lead reads once more and stops. Start it again to try the wider ends:

| You choose | What ends |
| --- | --- |
| *End assignment* on one helper | That helper |
| *End allowance* on the lead | Both helpers. The lead keeps its own read |
| *End execution* on the lead | The lead and both helpers |

## 6. Let a model lead

[`langgraph_lead.py`](../../examples/orchestrator/langgraph_lead.py) is the same lead as a LangGraph agent. Its model gets three tools: `order_status`, `start` for one helper and `share_order`, which calls *Delegate read*. Install LangChain in the same terminal, set the model and start it:

```sh
python3 -m pip install langchain langchain-anthropic
export AGENT_MODEL=anthropic:...
export ANTHROPIC_API_KEY=...
python3 examples/orchestrator/langgraph_lead.py
```

Then do steps 3 to 5 in the dashboard again. Pick a helper by its name on the board: the model starts both at once, so `refunds` can be process 1. For another provider, see the [LangGraph guide](langgraph.md#4-approve-it).

The model decides when to share and with which helper. It cannot share more calls, more time or other fields than you allowed, or choose an agent that you did not tick. That holds also when a text that it reads tells it to.

We ran this lead once with `anthropic:claude-sonnet-5-6`. It started both helpers, shared with each and reported correctly which one had lost its access. One run does not show how reliably a model leads.

## Use it in your own lead

[`lead.py`](../../examples/orchestrator/lead.py) and [`helper.py`](../../examples/orchestrator/helper.py) show the order that matters:

1. The lead gets its own read approved.
2. It starts the helpers. Each one opens an `Agent` with its own purpose and tells the lead its `process`.
3. You allow the lead to pass the read on.
4. The lead calls *Delegate read* with the `allowance` from the schema of that tool, the `process` of a helper as `worker`, and `reads` and `seconds`.
5. The helper reads.

- **A helper cannot pass the read on**, and each approved read has one allowance. For a new one, the lead needs a new approval.
- **A share ends** at its own time, with the allowance, with the lead's own approval (5 minutes) or with the lead.
- **Take every other way to the data from the helpers**, such as a database URL. JITAA controls only the calls that go through it.
- **For your team and your own tool**, [run the dashboard behind HTTPS](../deploy.md). The code stays the same.

To stop the dashboard, run `docker compose down`. It keeps your data.
