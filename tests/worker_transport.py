"""The spawned pipe relay needs neither the test suite nor the host authorization engine."""


def run_worker(control, channel):
    """The test drives this process over a separate, test-only control pipe."""
    with control, channel:
        try:
            while True:
                channel.send_bytes(control.recv_bytes())
                control.send_bytes(channel.recv_bytes())
        except EOFError:
            return
