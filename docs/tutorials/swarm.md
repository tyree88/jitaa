# 3. See a swarm and the data it works on

**Value:** with 12 agents running at once, you see on one board who runs, for which user, and which data each one reads.

Do the [set-up](README.md#set-up-once) first.

## The program

[`swarm.py`](../../examples/tutorials/swarm.py) starts one lead and 12 workers. Half read payments, half read orders, for three people. Each worker says what it does, for whom, and who started it:

```python
    with Agent(purpose=f"{title} {number}", user=("ana", "ben", "cleo")[number % 3], parent=parent) as agent:
```

## Run it

1. Connect an agent named `swarm` with **Payments** and **Orders** ticked. Paste its two lines and run `python3 swarm.py`.
2. The board groups the 12 requests into two. Choose **Review** on one of them.
3. For `failed_payments`, choose `failed` and `total_cents`, tick the box, and set **Approve for** to every process for 1 hour. Approve. Do the same for `late_orders` with `late`.
4. If the group is closed, choose the arrow next to **swarm**. The workers appear in groups for ana, ben and cleo, with a line to each source that they read.

![The swarm on the board: a lead without access, and 12 workers in groups for ana, ben and cleo, with lines to Payments and Orders](img/swarm.jpg)

*12 workers for three users, and the data that each group reads.*

5. Choose **End all** next to ben. The 4 workers of ben stop, and the other 8 keep reading.

The approval for every process stays for the hour, also for new workers. To end it, choose **Stop** under the board, then **Stop for every process**.

**Live graph** in the menu shows each call as it happens.

## Limits

The names of users and parents come from your own program. JITAA shows them but does not prove them, and they give no access.

**Next:** [4. Use your MCP gateway](gateway.md).
