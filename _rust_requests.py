"""Requests, cases and offers, decided by the compiled host. The authority that uses this holds the native host."""

from types import MappingProxyType


class RustRequests:
    """Passes each call on. No Python check stands behind these answers.

    Expects `_native_host`, `_lock` and `_sample()`, as `Authority` has them."""

    _preapproved = MappingProxyType({})

    @property
    def preapproved(self):
        return self._preapproved

    @preapproved.setter
    def preapproved(self, policy):
        policy = dict(policy or {})
        with self._lock:
            try:
                self._native_host.preapprove(policy)
            except TypeError:
                raise ValueError("Invalid preapproval") from None
            self._preapproved = policy  # For the host's own reading. Rust decides from its copy.

    def request(self, worker, resource, request_key, request_id):
        """The verified worker asks for access under preapproved policy. Eligibility is not a grant."""
        with self._lock:
            return {"handle": self._native_host.request(worker, resource, request_key, request_id, self._sample())}

    def escalate(self, worker, resource, question, request_id):
        """The verified worker makes its case for broader authority. The reply never shows the outcome."""
        with self._lock:
            return {"reference": self._native_host.escalate(worker, resource, question, request_id, self._sample())}

    def escalations(self, owner):
        """The open cases this owner could grant. Workers never see this list."""
        with self._lock:
            return [dict(zip(("reference", "worker", "resource", "question"), case))
                    for case in self._native_host.escalations(owner)]

    def offer(self, owner, reference, *, duration, reads):
        """An owner who could grant the case answers it with terms of its choosing. Still no grant."""
        with self._lock:
            self._native_host.offer(owner, reference, duration, reads, self._sample())

    def decline(self, owner, reference):
        """An owner who could grant the case declines it, or withdraws its own offer. The worker is not told."""
        with self._lock:
            self._native_host.decline(owner, reference, self._sample())

    def take(self, worker, reference, request_key, request_id):
        """The worker takes an offer. A fresh approval under current policy decides."""
        with self._lock:
            return {"handle": self._native_host.take(worker, reference, request_key, request_id, self._sample())}
