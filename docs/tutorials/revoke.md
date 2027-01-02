# 2. Revoke an agent's access to an MCP server

**Value:** you end the access of one agent in one click. You do not change the token of the server, and the other agents keep working.

Do the [set-up](README.md#set-up-once) first.

## The program

[`watch.py`](../../examples/tutorials/watch.py) reads the same number every 5 seconds. When you end its access, it gets a `PermissionError` and goes on without the data:

```python
        try:
            print("Read:", agent.call_tool(tool), flush=True)
        except PermissionError:
            print("No access. I keep running without the data.", flush=True)
```

## Run it

1. Connect an agent named `watcher` with **Payments** ticked. Paste its two lines in two terminals.
2. Run `python3 watch.py ana failed_payments` in one and `python3 watch.py ben failed_payments` in the other. Approve both.
3. Choose **Cut** on the line of ana. That agent prints `No access. I keep running without the data.` The agent of ben keeps reading.

![The board after the cut: the line of ana's agent is broken with 1 call blocked, and the line of ben's agent still reaches Payments](img/revoke.jpg)

*The agent of ana is cut and one call was blocked. The agent of ben still reads.*

4. Now revoke the server for everyone. Open **Connections**, open the details of Payments, choose **Disconnect**, then **Disconnect source**. The agent of ben loses access too.

Connect Payments again, as in [step 5 of the set-up](README.md#5-connect-both-servers-to-jitaa), before you go on.

## Which button ends what

| You choose | What ends |
| --- | --- |
| **Cut** | One read of one agent |
| **End** | Everything that one process can read |
| **End all** | Every process of that app, or of one user |
| **Disconnect** in Connections | The access of every agent to that server |

**Next:** [3. See a swarm](swarm.md).
