"""Run with python3 -B quickstart.py. All identities and provider data are synthetic."""
from pathlib import Path
import sys
from time import monotonic

sys.path.append(str(Path(__file__).resolve().parent / "src"))

from authorization import Authority


def protect(verify, provider):
    authority = Authority({("owner", worker, "alpha") for worker in ("a", "b")}, monotonic)

    def approve(worker, key):
        return authority.approve_read("owner", worker=worker, resource="alpha", duration=60, request_key=key)

    def read(channel, handle, resource):
        try:
            with authority.reading(lambda: verify(channel), handle, resource) as request:
                data = provider(resource, request)
                if type(data["region"]) is not str:
                    raise ValueError("Invalid region")
                return {"region": data["region"]}
        except Exception:
            raise PermissionError("Access denied") from None

    def cancel(handle):
        return authority.close("owner", handle, "cancelled")

    return approve, read, cancel


def demo():
    # The trusted host owns the channels and the provider. Model inputs cannot select identity.
    a, b = object(), object()
    channels = {a: "a", b: "b"}
    calls = []

    def provider(resource, request):
        calls.append((resource, request))
        if len(calls) == 1:
            cancel(first)  # Deterministic cancellation inside the admitted read.
        return {"region": "east", "private": "withhold"}

    approve, read, cancel = protect(channels.get, provider)
    first, second = approve("a", "review-a"), approve("b", "review-b")
    for label, channel, handle, expected in (
        ("A during cancellation", a, first, (None, 1)),
        ("A retry", a, first, (None, 0)),
        ("B independent", b, second, ({"region": "east"}, 1)),
    ):
        before = len(calls)
        try:
            result = read(channel, handle, "alpha")
        except PermissionError:
            result = None
        delta = len(calls) - before
        if (result, delta) != expected:
            raise AssertionError(label)
        print(label, result or "withheld", "provider calls", delta)


if __name__ == "__main__":
    demo()
