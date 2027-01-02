# 6. Control what an agent answers over A2A

**Value:** a support agent asks your billing agent a question over A2A, the protocol that agents use to talk to each other. The billing agent reads only after you approve, and the support agent never gets a key, a token or the password.

Do the [set-up](README.md#set-up-once) first.

## The programs

[`billing_agent.py`](../../examples/tutorials/billing_agent.py) answers over A2A. For each question it opens a process of its own on the board and reads through JITAA:

```python
    with Agent(purpose="Answer " + caller) as agent:  # Each request is a process of its own on the board.
```

[`ask_billing.py`](../../examples/tutorials/ask_billing.py) is the support agent. It has no key, no token and no password.

## Run it

1. Connect an agent named `billing` with **Payments** ticked. Paste its two lines and run `python3 billing_agent.py`.
2. In **Connections**, connect a source of the type **A2A** named `Billing agent` with the address `http://127.0.0.1:3196/.well-known/agent-card.json`. The dashboard now lists what this agent can do.
3. In a new terminal, without a key, run `python3 ask_billing.py support`. The request on the board says **Answer support**. Approve `failed`. The support agent gets `2 payments failed.`

![The request of the billing agent: it says Answer support, and only the field failed is chosen](img/a2a.jpg)

*The billing agent asks you before it answers support.*

4. Run `python3 ask_billing.py marketing` and choose **Deny request**. The answer is `The owner of the payments did not allow this.`

## Limits

- JITAA controls the read behind the answer, not the A2A messages.
- The name of the caller is what the caller says. In production, sign callers in at the billing agent and use that name.

**Next:** [use it on your own data](README.md#use-it-on-your-own-data), or [run the dashboard for your team](../deploy.md).
