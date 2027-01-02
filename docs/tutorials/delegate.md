# 1. Pass on a smaller share of access

**Value:** your lead agent starts helpers, but they do not get its full access. Each helper gets fewer calls and less time, it cannot pass the read on, and you can end it alone.

Do the [set-up](README.md#set-up-once) first.

## Start the dashboard with the Rust engine

Only the Rust engine can pass access on. Install [Rust](https://rustup.rs) 1.97 or later and stop the dashboard with Ctrl+C. Then, in `examples/tutorials` with `.venv` active:

```sh
python3 -m pip install ../../rust/python
cd ../../dashboard
EPHEMERAL_ENGINE=rust npm run dev
```

Your connections and keys stay after the restart. The [container](../deploy.md) has this engine already.

## The programs

[`lead.py`](../../examples/tutorials/lead.py) reads with your approval and starts two helpers. When you allow it, the lead gets a tool named *Delegate read* and gives each helper a share:

```python
        lead.call_tool(share["name"], {"allowance": allowance, "worker": process, "reads": 15, "seconds": 60})
```

[`helper.py`](../../examples/tutorials/helper.py) is a helper. Its key gives no access. It reads only what the lead passed on.

## Run it

1. Connect an agent named `helpers` with **Payments** ticked. Open **Show connection key** and copy the key. In a new terminal, run `export HELPER_KEY=` followed by the key.
2. Connect an agent named `lead` with **Payments** ticked, and paste its two lines in the same terminal.
3. Run `python3 lead.py`. In the request, choose `failed` and `total_cents`, and leave `customers` out. Tick the box and choose **Approve access**.
4. When the terminal says `now let me pass the read on`, choose **lead** on the board. Open **Let lead · process 1 pass on**.
5. Tick both helpers. Set **Grants** to 2, **Calls together** to 30 and **Seconds** to 120. Choose **Allow delegation**.

Both helpers now read without a request to you, with 15 calls and 60 seconds each. The lead had 20 calls and 5 minutes. Helpers see only the fields that you approved for the lead.

![The board: lead with 19 of 20 calls and 4:55 left, and its helpers count and amount with 14 of 15 calls and 0:59 left, all reading Payments](img/delegate.jpg)

*The lead has 4:55 and 19 calls left. Each helper has 59 seconds and 14 calls.*

6. Within 30 seconds, choose **Cut** on the line of `count`. The terminal shows that `amount` and the lead go on:

```text
count has no access
amount {'failed': 2, 'total_cents': 17800}
lead {'failed': 2, 'total_cents': 17800}
```

## Limits

- The share is smaller in calls and time. It cannot show fewer fields than the lead has.
- A helper cannot pass its share on again.

**Next:** use this [with LangGraph or a model as the lead](../platforms/orchestrator.md), or go to [2. Revoke access to an MCP server](revoke.md).
