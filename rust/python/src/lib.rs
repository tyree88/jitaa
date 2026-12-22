//! Private adapter for the trusted Python host. Approvals stay in memory. No provider access.

use ephemeral_authorization::{Phase, State};
use ephemeral_host::{
    name, Denied, Ending, Event, Finding, Narrowing, Proposal, Refusal, Request, Terms, Use,
};
use pyo3::exceptions::{PyException, PyPermissionError, PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt};
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex, PoisonError};

fn refused(refusal: Refusal) -> PyErr {
    match refusal {
        Refusal::Malformed => PyValueError::new_err("Invalid request"),
        Refusal::KeyReused => {
            PyValueError::new_err("Request key already used with different inputs")
        }
        Refusal::UnknownCapability => PyValueError::new_err("Unknown capability"),
        Refusal::InvalidTime => PyValueError::new_err("Invalid authority time"),
        Refusal::Redefined => PyValueError::new_err("Capability definitions are immutable"),
        Refusal::NotPermitted | Refusal::NoRandomness => {
            PyPermissionError::new_err("Approval denied")
        }
        Refusal::Unrecorded => PyPermissionError::new_err("Access denied"),
        Refusal::Unconfirmed => {
            PyRuntimeError::new_err("Access ended, but its record is not written yet")
        }
    }
}

/// An exact Python int. A bool converts to an i64 too, so it is refused here.
fn count(value: &Bound<'_, PyAny>) -> PyResult<i64> {
    if !value.is_exact_instance_of::<PyInt>() {
        return Err(refused(Refusal::Malformed));
    }
    value.extract().map_err(|_| refused(Refusal::Malformed))
}

/// The fields of the Python `Request`, in order.
type Fields<'py> = (
    String,
    String,
    String,
    String,
    Bound<'py, PyAny>,
    String,
    Option<Bound<'py, PyAny>>,
    Option<String>,
);

/// The owner, seconds and reads of a preapproval.
type Preapproval<'py> = (String, Bound<'py, PyAny>, Bound<'py, PyAny>);

/// The first interrupt the log raised, such as Ctrl-C. The decision takes it as a refusal, then the caller gets it.
type Interrupt = Arc<Mutex<Option<PyErr>>>;

#[pyclass]
struct Host {
    host: ephemeral_host::Host,
    interrupt: Interrupt,
}

/// Give the log one record. Any error means it is not written, and none is shown to the caller.
fn write(log: &Py<PyAny>, event: &Event, interrupt: &Interrupt) -> bool {
    Python::attach(|py| {
        let written = entry(py, event).and_then(|entry| log.call1(py, (entry,)));
        let Err(error) = written else {
            return true;
        };
        if !error.is_instance_of::<PyException>(py) {
            let mut held = interrupt.lock().unwrap_or_else(PoisonError::into_inner);
            held.get_or_insert(error);
        }
        false
    })
}

/// The record with the fields and names of the Python host's own.
fn entry<'py>(py: Python<'py>, event: &Event) -> PyResult<Bound<'py, PyDict>> {
    let entry = PyDict::new(py);
    entry.set_item("time", event.time)?;
    entry.set_item("request_id", &event.request_id)?;
    entry.set_item("assignment", &event.assignment)?;
    entry.set_item("principal", &event.principal)?;
    entry.set_item("worker", &event.worker)?;
    entry.set_item("operation", &event.operation)?;
    entry.set_item("approved_resource", &event.approved_resource)?;
    entry.set_item("requested_resource", &event.requested_resource)?;
    entry.set_item("phase", event.phase)?;
    entry.set_item("decision", if event.allowed() { "allow" } else { "deny" })?;
    entry.set_item("reason", event.reason)?;
    entry.set_item("capability", &event.capability)?;
    entry.set_item("adapter", &event.adapter)?;
    entry.set_item("requester", &event.requester)?;
    Ok(entry)
}

impl Host {
    /// What the host decided, unless the log was interrupted while it did.
    fn decided<T>(&self, answer: T) -> PyResult<T> {
        let mut held = self
            .interrupt
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        held.take().map_or(Ok(answer), Err)
    }

    fn changed<T>(&self, answer: Result<T, Refusal>) -> PyResult<T> {
        self.decided(answer)?.map_err(refused)
    }

    /// What a worker is told of a refusal, whatever the reason.
    fn given<T>(&self, answer: Result<T, Refusal>) -> PyResult<T> {
        let denied = |_| PyPermissionError::new_err("Access denied");
        self.decided(answer)?.map_err(denied)
    }

    /// The restricted reason for the host, or "approved".
    fn reason(&self, answer: Result<(), Denied>) -> PyResult<&'static str> {
        self.decided(answer.map_or_else(Denied::reason, |()| "approved"))
    }

    fn told(&self, answer: Result<State, Denied>) -> PyResult<&'static str> {
        let denied = |_| PyPermissionError::new_err("Access denied");
        self.decided(answer)?.map(name).map_err(denied)
    }
}

#[pymethods]
impl Host {
    /// `log` is called with each record while the host decides, so it cannot call the host back. It refuses a
    /// record by raising. `None` is for a caller that writes every record itself, as `Authority` does until #130.
    #[new]
    fn new(permissions: HashSet<(String, String, String)>, log: Option<Py<PyAny>>) -> Self {
        let interrupt = Interrupt::default();
        let raised = Arc::clone(&interrupt);
        let log: ephemeral_host::Log = match log {
            Some(log) => Box::new(move |event| write(&log, event, &raised)),
            None => Box::new(|_| true),
        };
        let host = ephemeral_host::Host::new(permissions, log);
        Host { host, interrupt }
    }

    fn define(&mut self, definitions: Vec<(String, String)>) -> PyResult<()> {
        self.host.define(definitions).map_err(refused)
    }

    fn govern(&mut self, stewards: HashSet<(String, String, String)>) {
        self.host.govern(stewards);
    }

    fn adapt(&mut self, approved: HashSet<(String, String)>) {
        self.host.adapt(approved);
    }

    fn require_narrower(&mut self, resources: HashSet<String>) {
        self.host.require_narrower(resources);
    }

    fn require_review(&mut self, resources: HashSet<String>) {
        self.host.require_review(resources);
    }

    fn pool(
        &mut self,
        organization: Option<Bound<'_, PyAny>>,
        owners: HashMap<String, Bound<'_, PyAny>>,
    ) -> PyResult<()> {
        let organization = organization.as_ref().map(count).transpose()?;
        let owners = owners
            .into_iter()
            .map(|(owner, reads)| Ok((owner, count(&reads)?)))
            .collect::<PyResult<_>>()?;
        self.host.pool(organization, owners).map_err(refused)
    }

    fn settle(&mut self, owner: &str, resource: &str, now: Option<f64>) -> PyResult<()> {
        let settled = self.host.settle(owner, resource, now);
        self.changed(settled)
    }

    /// Decides one read and returns the restricted reason, or "approved".
    #[allow(clippy::too_many_arguments)] // The positional call Python makes.
    fn authorize(
        &mut self,
        phase: &str,
        worker: Option<&str>,
        handle: &str,
        action: &str,
        resource: &str,
        request_id: &str,
        adapter: Option<&str>,
        now: Option<f64>,
    ) -> PyResult<&'static str> {
        let ask = Use {
            phase: match phase {
                "invoke" => Phase::Invoke,
                "release" => Phase::Release,
                "launch" => Phase::Launch,
                "bind" => Phase::Bind,
                _ => return Err(PyValueError::new_err("Invalid metadata phase")),
            },
            // A missing proof cannot match any valid worker or recipient alias.
            worker: worker.unwrap_or_default(),
            action,
            resource,
            request_id,
            adapter,
        };
        let answer = self.host.authorize(handle, ask, now);
        self.reason(answer)
    }

    fn forget(&mut self, request_id: &str) {
        self.host.forget(request_id);
    }

    fn fail(&mut self, handle: &str, request_id: &str, now: Option<f64>) -> PyResult<()> {
        self.host.fail(handle, request_id, now);
        self.decided(())
    }

    fn review(&mut self, owner: &str, handle: &str, now: Option<f64>) -> PyResult<()> {
        let reviewed = self.host.review(owner, handle, now);
        self.changed(reviewed)
    }

    fn state(&self, handle: &str) -> Option<&'static str> {
        self.host.state(handle).map(name)
    }

    /// Returns the state it is left in. `now` is unused once the assignment has ended.
    fn close(
        &mut self,
        owner: &str,
        handle: &str,
        outcome: &str,
        now: Option<f64>,
    ) -> PyResult<&'static str> {
        let how = match outcome {
            "cancelled" => Ending::Cancel,
            "completed" => Ending::Complete,
            _ => return Err(PyValueError::new_err("Invalid outcome")),
        };
        let closed = self.host.close(owner, handle, how, now);
        self.changed(closed).map(name)
    }

    fn surrender(
        &mut self,
        worker: &str,
        handle: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> PyResult<&'static str> {
        let state = self.host.surrender(worker, handle, request_id, now);
        self.told(state)
    }

    fn status(
        &mut self,
        worker: &str,
        handle: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> PyResult<&'static str> {
        let state = self.host.status(worker, handle, request_id, now);
        self.told(state)
    }

    fn resume(&mut self, owner: &str, handle: &str, now: Option<f64>) -> PyResult<&'static str> {
        let resumed = self.host.resume(owner, handle, now);
        self.changed(resumed).map(name)
    }

    fn undo_resume(&mut self, owner: &str, handle: &str) {
        self.host.undo_resume(owner, handle);
    }

    fn restrict(
        &mut self,
        actor: &str,
        level: &str,
        resource: &str,
        now: Option<f64>,
    ) -> PyResult<()> {
        let how = Narrowing::Restrict;
        let narrowed = self.host.narrow(how, actor, level, resource, now);
        self.changed(narrowed)
    }

    fn suspend(
        &mut self,
        actor: &str,
        level: &str,
        resource: &str,
        now: Option<f64>,
    ) -> PyResult<()> {
        let how = Narrowing::Suspend;
        let narrowed = self.host.narrow(how, actor, level, resource, now);
        self.changed(narrowed)
    }

    fn lift(&mut self, actor: &str, level: &str, resource: &str, now: Option<f64>) -> PyResult<()> {
        let lifted = self.host.lift(actor, level, resource, now);
        self.changed(lifted)
    }

    /// Replace the preapprovals, given as {(worker, resource): (owner, seconds, reads)}.
    fn preapprove(&mut self, policy: HashMap<(String, String), Preapproval<'_>>) -> PyResult<()> {
        let policy = policy
            .into_iter()
            .map(|(pair, (owner, duration, reads))| {
                let terms = Terms {
                    owner,
                    duration: count(&duration)?,
                    reads: Some(count(&reads)?),
                };
                Ok((pair, terms))
            })
            .collect::<PyResult<_>>()?;
        self.host.preapprove(policy).map_err(refused)
    }

    /// Returns the handle of the one assignment under this preapproval.
    fn request(
        &mut self,
        worker: Option<&str>,
        resource: &str,
        request_key: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> PyResult<String> {
        let worker = worker.unwrap_or_default();
        let given = self
            .host
            .request(worker, resource, request_key, request_id, now);
        self.given(given)
    }

    /// Returns a fresh reference, whatever becomes of the case.
    fn escalate(
        &mut self,
        worker: Option<&str>,
        resource: &str,
        question: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> PyResult<String> {
        let worker = worker.unwrap_or_default();
        let given = self
            .host
            .escalate(worker, resource, question, request_id, now);
        self.given(given)
    }

    /// Returns (reference, worker, resource, question) of each open case, oldest first.
    fn escalations(&self, owner: &str) -> Vec<(String, String, String, String)> {
        let cases = self.host.escalations(owner).into_iter();
        cases
            .map(|case| (case.reference, case.worker, case.resource, case.question))
            .collect()
    }

    fn offer(
        &mut self,
        owner: String,
        reference: &str,
        duration: Bound<'_, PyAny>,
        reads: Option<Bound<'_, PyAny>>,
        now: Option<f64>,
    ) -> PyResult<()> {
        let terms = Terms {
            owner,
            duration: count(&duration)?,
            reads: reads.as_ref().map(count).transpose()?,
        };
        let offered = self.host.offer(reference, terms, now);
        self.changed(offered)
    }

    fn decline(&mut self, owner: &str, reference: &str, now: Option<f64>) -> PyResult<()> {
        let declined = self.host.decline(owner, reference, now);
        self.changed(declined)
    }

    /// Returns the handle of the one assignment under this offer.
    fn take(
        &mut self,
        worker: Option<&str>,
        reference: &str,
        request_key: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> PyResult<String> {
        let worker = worker.unwrap_or_default();
        let given = self
            .host
            .take(worker, reference, request_key, request_id, now);
        self.given(given)
    }

    /// The owner answers a proposal, given as (requester, specialist, resource, recipient). Returns (worker, handle,
    /// reference, deadline) of the approved run, or None when the owner said no.
    fn commission(
        &mut self,
        owner: &str,
        request_key: &str,
        proposal: (String, String, String, String),
        allow: bool,
        seconds: Bound<'_, PyAny>,
        now: Option<f64>,
    ) -> PyResult<Option<(String, String, String, f64)>> {
        let (requester, specialist, resource, recipient) = proposal;
        let proposal = Proposal {
            requester,
            specialist,
            resource,
            recipient,
        };
        let seconds = count(&seconds)?;
        let answered = self
            .host
            .commission(owner, request_key, proposal, allow, seconds, now);
        let run = self.changed(answered)?;
        Ok(run.map(|run| {
            let receipt = run.receipt;
            (
                run.worker,
                receipt.handle,
                receipt.reference,
                receipt.deadline,
            )
        }))
    }

    /// Reserves the one launch of an approval. Returns the restricted reason, or "approved", as `authorize` does.
    fn launch(&mut self, owner: &str, handle: &str, now: Option<f64>) -> PyResult<&'static str> {
        let launched = self.host.launch(owner, handle, now);
        self.reason(launched)
    }

    /// `channel` is the caller's own name for one private channel, never used for another.
    fn claim(&mut self, handle: &str, channel: &str, now: Option<f64>) -> PyResult<&'static str> {
        let claimed = self.host.claim(handle, channel, now);
        self.reason(claimed)
    }

    fn bind(
        &mut self,
        handle: &str,
        worker: Option<&str>,
        now: Option<f64>,
    ) -> PyResult<&'static str> {
        let bound = self.host.bind(handle, worker.unwrap_or_default(), now);
        self.reason(bound)
    }

    /// Releases one finding and completes its assignment. `computed` is the one claim the result supports, as the
    /// trusted adapter worked it out.
    #[allow(clippy::too_many_arguments)] // The positional call Python makes.
    fn publish(
        &mut self,
        handle: &str,
        worker: Option<&str>,
        recipient: &str,
        request_id: &str,
        adapter: Option<&str>,
        claim: &str,
        computed: &str,
        now: Option<f64>,
    ) -> PyResult<&'static str> {
        let finding = Finding {
            worker: worker.unwrap_or_default(),
            recipient,
            request_id,
            adapter,
            claim,
            computed,
        };
        let published = self.host.publish(handle, finding, now);
        self.reason(published)
    }

    fn withdraw(&mut self, owner: &str, request_key: &str) {
        self.host.withdraw(owner, request_key);
    }

    /// Returns (handle, reference, deadline, definition). `now` is unused by an identical retry.
    #[pyo3(signature = (owner, requester, request, now, preapproved=false))]
    fn approve(
        &mut self,
        owner: &str,
        requester: Option<&str>,
        request: Fields<'_>,
        now: Option<f64>,
        preapproved: bool,
    ) -> PyResult<(String, String, f64, Option<String>)> {
        let (worker, action, resource, recipient, duration, request_key, reads, capability) =
            request;
        let request = Request {
            worker,
            action,
            resource,
            recipient,
            duration: count(&duration)?,
            request_key,
            reads: reads.as_ref().map(count).transpose()?,
            capability,
        };
        let approved = self
            .host
            .approve(owner, requester, preapproved, request, || now);
        let receipt = self.changed(approved)?;
        Ok((
            receipt.handle,
            receipt.reference,
            receipt.deadline,
            receipt.definition,
        ))
    }
}

#[pymodule]
fn _ephemeral_authorization(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Host>()
}
