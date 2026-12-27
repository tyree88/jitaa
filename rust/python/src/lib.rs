//! Private adapter for the trusted Python host. Rust decides, and runs each protected call. Python supplies the
//! clock, the log, the worker checks, the provider and the store, and is called only from here.

mod conversations;
mod disclosure;

use ephemeral_host::{
    name, Ask, Clock, Definition, Denied, Ending, Event, Failed, Finding, Gate, Landed, Narrowing,
    Phase, Proposal, Refusal, Request, State, Store, Terms, Unavailable, Use, Worker,
};
use pyo3::exceptions::{
    PyConnectionError, PyException, PyOSError, PyPermissionError, PyRuntimeError, PyValueError,
};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyString};
use std::cell::RefCell;
use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::Arc;
use std::time::Duration;

fn denied() -> PyErr {
    PyPermissionError::new_err("Access denied")
}

/// `denial` is what this call tells a caller that policy does not allow.
fn refused(refusal: Refusal, denial: &'static str) -> PyErr {
    match refusal {
        Refusal::Malformed => PyValueError::new_err("Invalid request"),
        Refusal::KeyReused => {
            PyValueError::new_err("Request key already used with different inputs")
        }
        Refusal::UnknownCapability => PyValueError::new_err("Unknown capability"),
        Refusal::InvalidTime => PyValueError::new_err("Invalid authority time"),
        Refusal::Redefined => PyValueError::new_err("Capability definitions are immutable"),
        Refusal::NotPermitted | Refusal::NoRandomness => PyPermissionError::new_err(denial),
        Refusal::Unrecorded => denied(),
        Refusal::Unconfirmed => {
            PyRuntimeError::new_err("Access ended, but its record is not written yet")
        }
        Refusal::MayLand => PyRuntimeError::new_err("Access ended, but a write may still land"),
        Refusal::InFlight => PyRuntimeError::new_err("Access ended, but a call is still in flight"),
        Refusal::Unavailable => PyConnectionError::new_err("The host cannot decide"),
    }
}

/// An exact Python int. A bool converts to an i64 too, so it is refused here.
fn count(value: &Bound<'_, PyAny>) -> PyResult<i64> {
    if !value.is_exact_instance_of::<PyInt>() {
        return Err(refused(Refusal::Malformed, ""));
    }
    value.extract().map_err(|_| refused(Refusal::Malformed, ""))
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
    Option<String>,
);

fn requested(fields: Fields<'_>, effect: Option<String>) -> PyResult<Request> {
    let (worker, action, resource, recipient, duration, request_key, reads, capability, adapter) =
        fields;
    Ok(Request {
        worker,
        action,
        resource,
        recipient,
        duration: count(&duration)?,
        request_key,
        reads: reads.as_ref().map(count).transpose()?,
        capability,
        adapter,
        effect,
    })
}

/// (owner, seconds, reads) that a preapproval gives (worker, resource).
type Preapproval<'py> = (String, Bound<'py, PyAny>, Bound<'py, PyAny>);

thread_local! {
    /// The first interrupt, such as Ctrl-C, that Python code raised while this thread's call ran. The host takes it
    /// as a failure of that code. The caller gets it once the host is done.
    static INTERRUPT: RefCell<Option<PyErr>> = const { RefCell::new(None) };
}

/// Keep an interrupt for the caller. An ordinary error is only a failure, and none is shown to the worker.
fn failed(py: Python<'_>, error: PyErr) {
    if !error.is_instance_of::<PyException>(py) {
        INTERRUPT.with_borrow_mut(|held| {
            held.get_or_insert(error);
        });
    }
}

/// Call Python code that the host depends on. `None` when it failed.
fn ask<T>(call: impl FnOnce(Python<'_>) -> PyResult<T>) -> Option<T> {
    Python::attach(|py| call(py).map_err(|error| failed(py, error)).ok())
}

/// One reading. Only an exact float or an int that a float can hold dates a decision. Infinity and NaN pass, and
/// the host refuses them.
fn reading(now: &Bound<'_, PyAny>) -> Option<f64> {
    if now.is_exact_instance_of::<PyFloat>() {
        return now.extract().ok();
    }
    let whole: i64 = count(now).ok()?;
    // Beyond 2^53 a float skips integers, so a deadline could move.
    (whole.unsigned_abs() <= 1 << 53).then_some(whole as f64)
}

/// The clock as the host reads it while it decides. A clock that fails gives no reading.
fn readings(clock: Py<PyAny>) -> Clock {
    Box::new(move || ask(|py| Ok(reading(clock.bind(py).call0()?.as_any())))?)
}

/// Python strings built once from one host's permissions and fixed operations, then reused across its records.
/// Never interned globally and never grown from caller input, so every string is freed with the host.
type RecordStrings = HashMap<String, Py<PyString>>;

fn seed_strings(py: Python<'_>, permissions: &HashSet<(String, String, String)>) -> RecordStrings {
    let mut strings = RecordStrings::new();
    let mut keep = |text: &str| {
        if !strings.contains_key(text) {
            strings.insert(text.into(), PyString::new(py, text).unbind());
        }
    };
    for operation in ["metadata.read", "metadata.write"] {
        keep(operation);
    }
    for (owner, worker, resource) in permissions {
        keep(owner);
        keep(worker);
        keep(resource);
    }
    strings
}

fn shared_text<'py>(
    py: Python<'py>,
    strings: &RecordStrings,
    value: Option<&str>,
) -> Bound<'py, PyAny> {
    match value {
        Some(text) => strings
            .get(text)
            .map(|cached| cached.bind(py).clone())
            .unwrap_or_else(|| PyString::new(py, text))
            .into_any(),
        None => py.None().into_bound(py),
    }
}

/// The record with the fields and names of the Python host's own. Every record shares one Python string for each field
/// name and each fixed value, and reuses per-host strings seeded from permissions. Other text gets a copy, because an
/// interned string is never freed on some versions of Python, such as 3.12.3.
fn entry<'py>(
    py: Python<'py>,
    event: &Event,
    strings: &RecordStrings,
) -> PyResult<Bound<'py, PyDict>> {
    let entry = PyDict::new(py);
    let decision = if event.allowed() { "allow" } else { "deny" };
    entry.set_item(intern!(py, "time"), event.time)?;
    entry.set_item(intern!(py, "request_id"), &event.request_id)?;
    entry.set_item(intern!(py, "assignment"), &event.assignment)?;
    entry.set_item(
        intern!(py, "principal"),
        shared_text(py, strings, event.principal.as_deref()),
    )?;
    entry.set_item(
        intern!(py, "worker"),
        shared_text(py, strings, event.worker.as_deref()),
    )?;
    entry.set_item(
        intern!(py, "operation"),
        shared_text(py, strings, event.operation.as_deref()),
    )?;
    entry.set_item(
        intern!(py, "approved_resource"),
        shared_text(py, strings, event.approved_resource.as_deref()),
    )?;
    entry.set_item(
        intern!(py, "requested_resource"),
        shared_text(py, strings, event.requested_resource.as_deref()),
    )?;
    entry.set_item(intern!(py, "phase"), PyString::intern(py, event.phase))?;
    entry.set_item(intern!(py, "decision"), PyString::intern(py, decision))?;
    entry.set_item(intern!(py, "reason"), PyString::intern(py, event.reason))?;
    entry.set_item(intern!(py, "capability"), &event.capability)?;
    entry.set_item(intern!(py, "adapter"), &event.adapter)?;
    entry.set_item(
        intern!(py, "requester"),
        shared_text(py, strings, event.requester.as_deref()),
    )?;
    // The Python engine has none of these, so a record holds only the ones that apply.
    for (name, value) in [
        (intern!(py, "task"), &event.task),
        (intern!(py, "upstream"), &event.upstream),
        (intern!(py, "effect"), &event.effect),
    ] {
        if let Some(value) = value {
            entry.set_item(name, value)?;
        }
    }
    if !event.parents.is_empty() {
        entry.set_item(intern!(py, "parents"), &event.parents)?;
    }
    Ok(entry)
}

/// The host may wait for a thread that needs the interpreter lock, so it lets go of the lock while it waits, and only
/// then: a thread that had to take the lock again while it holds the host would make every other one wait.
fn gate<T: Send>(decides: T, clock: Py<PyAny>) -> Gate<T> {
    let idle = |step: &(dyn Fn() + Sync)| Python::attach(|py| py.detach(step));
    Gate::new(decides, readings(clock)).blocking_in(idle)
}

/// Run one call on the host.
fn run<T>(_py: Python<'_>, call: impl FnOnce() -> T) -> PyResult<T> {
    let answer = call();
    INTERRUPT.take().map_or(Ok(answer), Err)
}

/// The restricted reason, for the trusted host only.
fn reason(answer: Result<(), Denied>) -> &'static str {
    answer.map_or_else(Denied::reason, |()| "approved")
}

fn told(answer: Result<State, Denied>) -> PyResult<&'static str> {
    answer.map(name).map_err(|_| denied())
}

fn patience(seconds: f64) -> PyResult<Duration> {
    Duration::try_from_secs_f64(seconds).map_err(|_| PyValueError::new_err("Invalid wait"))
}

/// The one name from a fixed list, so a record never copies a caller's text.
fn listed(known: &[&'static str], value: &str) -> PyResult<&'static str> {
    let found = known.iter().find(|name| **name == value);
    found
        .copied()
        .ok_or_else(|| PyValueError::new_err("Unknown record name"))
}

const PHASES: &[&str] = &[
    "invoke",
    "release",
    "launch",
    "bind",
    "discover",
    "surrender",
    "status",
    "request",
    "escalate",
    "take",
    "abort",
];
const REASONS: &[&str] = &[
    "malformed_request",
    "verifier_unavailable",
    "authority_unavailable",
    "outside_assignment",
    "unverified",
    "abort_failed",
];

/// The exact text fields of a worker's message, in the order of `keys`. Anything more, less or other is refused,
/// and so is text that is not valid Unicode.
fn admit<const N: usize>(message: &Bound<'_, PyAny>, keys: [&str; N]) -> Option<[String; N]> {
    let message = message.cast::<PyDict>().ok()?;
    let mut fields = [const { String::new() }; N];
    for (field, key) in fields.iter_mut().zip(keys) {
        let value = message.get_item(key).ok()??;
        if !value.is_exact_instance_of::<PyString>() {
            return None;
        }
        *field = value.extract().ok()?;
    }
    (message.len() == N).then_some(fields)
}

/// A delegation request: the exact text fields, an adapter or none, and two exact whole numbers.
fn asked(message: &Bound<'_, PyAny>) -> Option<(String, Request)> {
    let text = message.cast::<PyDict>().ok()?.copy().ok()?;
    let number = |key: &str| {
        let value = count(&text.get_item(key).ok()??).ok()?;
        text.del_item(key).ok()?;
        Some(value)
    };
    let (duration, reads) = (number("duration")?, number("reads")?);
    let adapter: Option<String> = match text.get_item("adapter").ok()? {
        Some(named) if named.is_exact_instance_of::<PyString>() => {
            text.del_item("adapter").ok()?;
            Some(named.extract().ok()?)
        }
        _ => None, // Anything but text stays in the message, which is then refused.
    };
    let keys = [
        "handle",
        "worker",
        "action",
        "resource",
        "capability",
        "request_key",
    ];
    let [handle, worker, action, resource, capability, request_key] = admit(&text, keys)?;
    let request = Request {
        recipient: worker.clone(),
        worker,
        action,
        resource,
        duration,
        request_key,
        reads: Some(reads),
        capability: Some(capability),
        adapter,
        effect: None,
    };
    Some((handle, request))
}

/// The worker that `verify` names now.
fn proof(verify: &Py<PyAny>) -> Result<Option<String>, Unavailable> {
    ask(|py| verify.call0(py)?.extract(py)).ok_or(Unavailable)
}

/// The adapter as configured now. One that cannot be named is not approved.
fn adapter(named: &Py<PyAny>) -> Option<String> {
    ask(|py| named.call0(py)?.extract(py))?
}

/// A worker hears one denial, whatever stopped its request. An interrupt still reaches the host's caller.
fn worker_hears<T>(py: Python<'_>, answer: PyResult<T>) -> PyResult<T> {
    let plain = |error: PyErr| match error.is_instance_of::<PyException>(py) {
        true => denied(),
        false => error,
    };
    answer.map_err(plain)
}

/// The endings a worker may be told about.
const ENDINGS: [State; 5] = [
    State::Cancelled,
    State::Completed,
    State::Expired,
    State::Revoked,
    State::Surrendered,
];

fn worker_gets<T>(answer: Result<T, Failed<PyErr>>) -> PyResult<T> {
    answer.map_err(|why| match why {
        Failed::Denied => denied(),
        Failed::Malformed => PyValueError::new_err("Malformed provider result"),
        Failed::Provider(error) => error,
    })
}

struct Writer {
    store: Py<PyAny>,
    ask: Option<Py<PyAny>>,
}

impl Store for Writer {
    type Staged = Py<PyAny>;
    type Error = PyErr;

    fn prepare(&self, resource: &str, value: &str, id: &str) -> PyResult<Py<PyAny>> {
        let staged = (resource, value, id);
        Python::attach(|py| self.store.call_method1(py, "prepare", staged))
    }

    fn commit(&self, staged: Py<PyAny>) -> PyResult<()> {
        Python::attach(|py| {
            let committed = self.store.call_method1(py, "commit", (staged,));
            committed.map(drop).inspect_err(|error| {
                // An interrupt reaches the caller even when the worker gets only a denial.
                failed(py, error.clone_ref(py));
            })
        })
    }

    fn abort(&self, staged: Py<PyAny>) -> PyResult<()> {
        ask(|py| self.store.call_method1(py, "abort", (staged,)))
            .map(drop)
            .ok_or_else(denied)
    }

    fn ask(&self) -> Option<Ask> {
        let ask = Python::attach(|py| Some(self.ask.as_ref()?.clone_ref(py)))?;
        Some(asking(ask))
    }
}

/// `question` starts to ask the store about a request ID and returns at once. `Host.answered` takes the answer.
fn asking(question: Py<PyAny>) -> Ask {
    Arc::new(move |id| ask(|py| question.call1(py, (id,))).is_some())
}

/// The same Rust flag is shared by every grant attached to this task, and by every task under it.
#[pyclass(frozen)]
struct Task(ephemeral_host::Task);

#[pymethods]
impl Task {
    #[new]
    #[pyo3(signature = (owner, parent=None))]
    fn new(owner: String, parent: Option<&Self>) -> PyResult<Self> {
        let task = match parent {
            Some(parent) => ephemeral_host::Task::under(owner, &parent.0),
            None => ephemeral_host::Task::new(owner),
        };
        task.map(Self)
            .map_err(|refusal| refused(refusal, "Task denied"))
    }
}

/// The approval, use and lifecycle decisions, one at a time from any thread.
#[pyclass(frozen)]
struct Host {
    gate: Gate,
}

#[pymethods]
impl Host {
    /// `log` is called with each record and `clock` for each reading while the host decides, so neither can call the
    /// host back. The log refuses a record by raising.
    #[new]
    fn new(
        py: Python<'_>,
        permissions: HashSet<(String, String, String)>,
        log: Py<PyAny>,
        clock: Py<PyAny>,
    ) -> Self {
        let strings = seed_strings(py, &permissions);
        let log = Box::new(move |event: &Event| {
            ask(|py| log.call1(py, (entry(py, event, &strings)?,))).is_some()
        });
        let host = ephemeral_host::Host::new(permissions, log);
        let gate = gate(host, clock);
        Host { gate }
    }

    /// Each definition is (reference, digest, fields).
    fn define(
        &self,
        py: Python<'_>,
        definitions: Vec<(String, String, Vec<String>)>,
    ) -> PyResult<()> {
        let define = |(reference, digest, fields)| Definition {
            reference,
            digest,
            fields,
        };
        let definitions = definitions.into_iter().map(define).collect();
        self.changed(py, "", |host| host.define(definitions))
    }

    fn govern(&self, py: Python<'_>, stewards: HashSet<(String, String, String)>) -> PyResult<()> {
        self.changed(py, "", |host| host.govern(stewards))
    }

    fn adapt(&self, py: Python<'_>, approved: HashSet<(String, String)>) -> PyResult<()> {
        self.changed(py, "", |host| host.adapt(approved))
    }

    fn require_narrower(&self, py: Python<'_>, resources: HashSet<String>) -> PyResult<()> {
        self.changed(py, "", |host| host.require_narrower(resources))
    }

    fn require_review(&self, py: Python<'_>, resources: HashSet<String>) -> PyResult<()> {
        self.changed(py, "", |host| host.require_review(resources))
    }

    fn disclose(&self, py: Python<'_>, entries: HashSet<(String, String, String)>) -> PyResult<()> {
        self.changed(py, "", |host| host.disclose(entries))
    }

    fn project(&self, py: Python<'_>, field: &str) -> PyResult<()> {
        self.changed(py, "", |host| host.project(field))
    }

    /// The endings whose name the assigned worker may be told.
    fn reveal(&self, py: Python<'_>, endings: HashSet<String>) -> PyResult<()> {
        let named = |ending: &String| ENDINGS.into_iter().find(|state| name(*state) == ending);
        let endings: Option<Vec<State>> = endings.iter().map(named).collect();
        let endings = endings.ok_or_else(|| PyValueError::new_err("Invalid disclosure policy"))?;
        self.set(py, |host| host.reveal(endings))
    }

    fn pool(
        &self,
        py: Python<'_>,
        organization: Option<Bound<'_, PyAny>>,
        owners: HashMap<String, Bound<'_, PyAny>>,
    ) -> PyResult<()> {
        let organization = organization.as_ref().map(count).transpose()?;
        let owners = owners
            .into_iter()
            .map(|(owner, reads)| Ok((owner, count(&reads)?)))
            .collect::<PyResult<_>>()?;
        self.changed(py, "", |host| host.pool(organization, owners))
    }

    fn settle(&self, py: Python<'_>, owner: &str, resource: &str) -> PyResult<()> {
        self.timed(py, "Access denied", |host, now| {
            host.settle(owner, resource, now)
        })
    }

    /// Decides one use and returns the restricted reason, or "approved".
    #[allow(clippy::too_many_arguments)] // The positional call Python makes.
    #[pyo3(signature = (phase, worker, handle, action, resource, request_id, adapter=None))]
    fn authorize(
        &self,
        py: Python<'_>,
        phase: &str,
        worker: Option<&str>,
        handle: &str,
        action: &str,
        resource: &str,
        request_id: &str,
        adapter: Option<&str>,
    ) -> PyResult<&'static str> {
        let phases = [Phase::Launch, Phase::Bind, Phase::Invoke, Phase::Release];
        let phase = phases.into_iter().find(|known| known.name() == phase);
        let ask = Use {
            phase: phase.ok_or_else(|| PyValueError::new_err("Invalid metadata phase"))?,
            // A missing proof cannot match any valid worker or recipient alias.
            worker: worker.unwrap_or_default(),
            action,
            resource,
            request_id,
            adapter,
            task: None,
        };
        self.timed(py, "", |host, now| Ok(host.authorize(handle, ask, now)))
            .map(reason)
    }

    /// One protected read. `verify` and `adapter` are called before the provider and again before the release.
    fn read(
        &self,
        py: Python<'_>,
        verify: Py<PyAny>,
        adapter: Py<PyAny>,
        message: &Bound<'_, PyAny>,
        provider: Py<PyAny>,
    ) -> PyResult<HashMap<String, Py<PyAny>>> {
        let Some([handle, action, resource]) = admit(message, ["handle", "action", "resource"])
        else {
            run(py, || self.gate.malformed("invoke"))?;
            return Err(denied());
        };
        let fetch = |resource: &str, id: &str| {
            Python::attach(|py| {
                let found = provider.bind(py).call1((resource, id))?;
                // Anything but a mapping releases nothing.
                let Ok(found) = found.cast::<PyDict>() else {
                    return Ok(HashMap::new());
                };
                let named = found.iter().filter_map(|(field, value)| {
                    let field: String = field.extract().ok()?;
                    Some((field, value.unbind()))
                });
                Ok(named.collect())
            })
        };
        let released = run(py, || {
            let (prove, named) = (|| proof(&verify), || self::adapter(&adapter));
            let gate = &self.gate;
            gate.read(prove, named, &handle, &action, &resource, None, fetch)
        })?;
        worker_gets(released).map(|fields| fields.into_iter().collect())
    }

    /// One protected write. `ask` starts to ask the store to refuse a request ID, if the store can.
    #[allow(clippy::too_many_arguments)] // The positional call Python makes.
    fn write(
        &self,
        py: Python<'_>,
        verify: Py<PyAny>,
        adapter: Py<PyAny>,
        message: &Bound<'_, PyAny>,
        store: Py<PyAny>,
        ask: Option<Py<PyAny>>,
        wait: f64,
    ) -> PyResult<()> {
        let wait = patience(wait)?;
        let admitted = admit(message, ["handle", "resource", "value"]);
        let Some([handle, resource, value]) = admitted.filter(|_| !store.is_none(py)) else {
            run(py, || self.gate.malformed("invoke"))?;
            return Err(denied());
        };
        let store = Writer { store, ask };
        let written = run(py, || {
            let (prove, named) = (|| proof(&verify), || self::adapter(&adapter));
            let gate = &self.gate;
            gate.write(prove, named, &handle, &resource, &value, &store, wait)
        })?;
        worker_gets(written)
    }

    /// The fields an allowed read of this assignment may release.
    fn fields(&self, py: Python<'_>, handle: &str) -> PyResult<Vec<String>> {
        self.set(py, |host| host.fields(handle))
    }

    /// What policy lets this worker discover, as (reference, fields). No worker is a caller that nothing proves.
    fn discover(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        resource: &str,
        request_id: &str,
    ) -> PyResult<Vec<(String, Vec<String>)>> {
        self.timed(py, "", |host, now| {
            Ok(host.discover(worker.unwrap_or_default(), resource, request_id, now))
        })?
        .map_err(|_| denied())
    }

    /// A worker's own request to list what it may discover. Rust reads the message, proves the worker and decides.
    fn worker_discover(
        &self,
        py: Python<'_>,
        verify: Py<PyAny>,
        message: &Bound<'_, PyAny>,
    ) -> PyResult<Vec<(String, Vec<String>)>> {
        let [resource] = self.admitted(py, "discover", message, ["resource"])?;
        let (worker, id) = self.caller(py, "discover", &verify)?;
        worker_hears(py, self.discover(py, Some(&worker), &resource, &id))
    }

    /// Record a call that was refused before the host could decide it.
    fn refuse(
        &self,
        py: Python<'_>,
        phase: &str,
        reason: &str,
        request_id: &str,
        worker: Option<&str>,
        resource: Option<&str>,
    ) -> PyResult<()> {
        let (phase, reason) = (listed(PHASES, phase)?, listed(REASONS, reason)?);
        run(py, || {
            self.gate
                .refuse(phase, reason, request_id, worker, resource)
        })
    }

    fn fail(&self, py: Python<'_>, handle: &str, request_id: &str) -> PyResult<()> {
        self.timed(py, "", |host, now| {
            host.fail(handle, request_id, now);
            Ok(())
        })
    }

    fn fence(&self, py: Python<'_>, request_id: &str, ask: Option<Py<PyAny>>) -> PyResult<()> {
        self.set(py, |host| host.fence(request_id, ask.map(asking)))
    }

    /// `outcome` is "revoked", "committed" or `None` for unknown.
    fn answered(&self, py: Python<'_>, request_id: &str, outcome: Option<&str>) -> PyResult<()> {
        let outcome = match outcome {
            Some("revoked") => Some(Landed::Revoked),
            Some("committed") => Some(Landed::Committed),
            _ => None,
        };
        self.timed(py, "", |host, now| {
            host.answered(request_id, outcome, now);
            Ok(())
        })
    }

    fn committed(&self, py: Python<'_>, request_id: &str) -> PyResult<bool> {
        run(py, || self.gate.committed(request_id))
    }

    fn commit_failed(
        &self,
        py: Python<'_>,
        handle: &str,
        request_id: &str,
        wait: f64,
    ) -> PyResult<bool> {
        let wait = patience(wait)?;
        run(py, || self.gate.commit_failed(handle, request_id, wait))
    }

    fn review(&self, py: Python<'_>, owner: &str, handle: &str) -> PyResult<()> {
        self.timed(py, "Review denied", |host, now| {
            host.review(owner, handle, now)
        })
    }

    fn state(&self, py: Python<'_>, handle: &str) -> PyResult<Option<&'static str>> {
        self.set(py, |host| host.state(handle).map(name))
    }

    /// What is not settled yet. For the trusted host only.
    fn pending(&self, py: Python<'_>) -> PyResult<HashMap<&'static str, Vec<String>>> {
        self.set(py, |host| host.pending().into_iter().collect())
    }

    /// Stop this host for good, before another one takes its place. `abandon` names calls that will never return.
    fn retire(&self, py: Python<'_>, abandon: Vec<String>) -> PyResult<()> {
        self.timed(py, "", |host, now| host.retire(&abandon, now))
    }

    /// Returns the state it is left in.
    fn close(
        &self,
        py: Python<'_>,
        owner: &str,
        handle: &str,
        outcome: &str,
        wait: f64,
    ) -> PyResult<&'static str> {
        let how = match outcome {
            "cancelled" => Ending::Cancel,
            "completed" => Ending::Complete,
            _ => return Err(PyValueError::new_err("Invalid outcome")),
        };
        let wait = patience(wait)?;
        run(py, || self.gate.close(owner, handle, how, wait))?
            .map(name)
            .map_err(|refusal| refused(refusal, "Closure denied"))
    }

    fn surrender(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        handle: &str,
        request_id: &str,
        wait: f64,
    ) -> PyResult<&'static str> {
        let wait = patience(wait)?;
        told(run(py, || {
            self.gate
                .surrender(worker.unwrap_or_default(), handle, request_id, wait)
        })?)
    }

    /// A worker's own request to give its assignment up.
    fn worker_surrender(
        &self,
        py: Python<'_>,
        verify: Py<PyAny>,
        message: &Bound<'_, PyAny>,
        wait: f64,
    ) -> PyResult<&'static str> {
        let [handle] = self.admitted(py, "surrender", message, ["handle"])?;
        let (worker, id) = self.caller(py, "surrender", &verify)?;
        worker_hears(py, self.surrender(py, Some(&worker), &handle, &id, wait))
    }

    /// Whether the assignment is active, and the name of its ending only where policy shows that.
    fn status(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        handle: &str,
        request_id: &str,
    ) -> PyResult<(bool, Option<&'static str>)> {
        let worker = worker.unwrap_or_default();
        let answer = self.timed(py, "", |host, now| {
            let state = host.status(worker, handle, request_id, now);
            Ok(state.map(|state| host.told(state)))
        })?;
        let (active, ended) = answer.map_err(|_| denied())?;
        Ok((active, ended.map(name)))
    }

    /// A worker's own question whether its assignment is still active.
    fn worker_status(
        &self,
        py: Python<'_>,
        verify: Py<PyAny>,
        message: &Bound<'_, PyAny>,
    ) -> PyResult<(bool, Option<&'static str>)> {
        let [handle] = self.admitted(py, "status", message, ["handle"])?;
        let (worker, id) = self.caller(py, "status", &verify)?;
        worker_hears(py, self.status(py, Some(&worker), &handle, &id))
    }

    fn resume(&self, py: Python<'_>, owner: &str, handle: &str) -> PyResult<&'static str> {
        self.timed(py, "Resumption denied", |host, now| {
            host.resume(owner, handle, now).map_err(undated)
        })
        .map(name)
    }

    fn restrict(
        &self,
        py: Python<'_>,
        actor: &str,
        level: &str,
        resource: &str,
        wait: f64,
    ) -> PyResult<()> {
        self.narrow(py, Narrowing::Restrict, [actor, level, resource], wait)
    }

    fn suspend(
        &self,
        py: Python<'_>,
        actor: &str,
        level: &str,
        resource: &str,
        wait: f64,
    ) -> PyResult<()> {
        self.narrow(py, Narrowing::Suspend, [actor, level, resource], wait)
    }

    fn lift(&self, py: Python<'_>, actor: &str, level: &str, resource: &str) -> PyResult<()> {
        self.timed(py, "Restriction denied", |host, now| {
            host.lift(actor, level, resource, now).map_err(undated)
        })
    }

    /// Replace the preapprovals, given as {(worker, resource): (owner, seconds, reads)}.
    fn preapprove(
        &self,
        py: Python<'_>,
        policy: HashMap<(String, String), Preapproval<'_>>,
    ) -> PyResult<()> {
        let policy = policy.into_iter().map(|(pair, (owner, duration, reads))| {
            let terms = Terms {
                owner,
                duration: count(&duration)?,
                reads: Some(count(&reads)?),
            };
            Ok((pair, terms))
        });
        let policy = policy.collect::<PyResult<_>>()?;
        self.changed(py, "", |host| host.preapprove(policy))
    }

    /// Returns the handle of the one assignment under this preapproval.
    fn request(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        resource: &str,
        request_key: &str,
        request_id: &str,
    ) -> PyResult<String> {
        let worker = worker.unwrap_or_default();
        self.given(py, |host, now| {
            host.request(worker, resource, request_key, request_id, now)
        })
    }

    /// A worker's own request for the one assignment under its preapproval. Rust reads the message, proves the
    /// worker and decides.
    fn worker_request(
        &self,
        py: Python<'_>,
        verify: Py<PyAny>,
        message: &Bound<'_, PyAny>,
    ) -> PyResult<String> {
        let [resource, key] = self.admitted(py, "request", message, ["resource", "request_key"])?;
        let (worker, id) = self.caller(py, "request", &verify)?;
        worker_hears(py, self.request(py, Some(&worker), &resource, &key, &id))
    }

    /// Returns a fresh reference, whatever becomes of the case.
    fn escalate(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        resource: &str,
        question: &str,
        request_id: &str,
    ) -> PyResult<String> {
        let worker = worker.unwrap_or_default();
        self.given(py, |host, now| {
            host.escalate(worker, resource, question, request_id, now)
        })
    }

    /// A worker's own case for broader authority.
    fn worker_escalate(
        &self,
        py: Python<'_>,
        verify: Py<PyAny>,
        message: &Bound<'_, PyAny>,
    ) -> PyResult<String> {
        let [resource, question] =
            self.admitted(py, "escalate", message, ["resource", "question"])?;
        let (worker, id) = self.caller(py, "escalate", &verify)?;
        worker_hears(
            py,
            self.escalate(py, Some(&worker), &resource, &question, &id),
        )
    }

    /// Returns (reference, worker, resource, question) of each open case, oldest first.
    fn escalations(
        &self,
        py: Python<'_>,
        owner: &str,
    ) -> PyResult<Vec<(String, String, String, String)>> {
        let cases = self.set(py, |host| host.escalations(owner))?.into_iter();
        Ok(cases
            .map(|case| (case.reference, case.worker, case.resource, case.question))
            .collect())
    }

    fn offer(
        &self,
        py: Python<'_>,
        owner: String,
        reference: &str,
        duration: Bound<'_, PyAny>,
        reads: Option<Bound<'_, PyAny>>,
    ) -> PyResult<()> {
        // A term that is no whole number goes to the host as one it refuses, after it checks who may answer.
        let terms = Terms {
            owner,
            duration: count(&duration).unwrap_or(0),
            reads: reads.as_ref().map(|reads| count(reads).unwrap_or(0)),
        };
        self.timed(py, "Offer denied", |host, now| {
            host.offer(reference, terms, now)
        })
    }

    fn decline(&self, py: Python<'_>, owner: &str, reference: &str) -> PyResult<()> {
        self.timed(py, "Decline denied", |host, now| {
            host.decline(owner, reference, now)
        })
    }

    /// Returns the handle of the one assignment under this offer.
    fn take(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        reference: &str,
        request_key: &str,
        request_id: &str,
    ) -> PyResult<String> {
        let worker = worker.unwrap_or_default();
        self.given(py, |host, now| {
            host.take(worker, reference, request_key, request_id, now)
        })
    }

    /// A worker's own taking of the offer that answered its case.
    fn worker_take(
        &self,
        py: Python<'_>,
        verify: Py<PyAny>,
        message: &Bound<'_, PyAny>,
    ) -> PyResult<String> {
        let [reference, key] = self.admitted(py, "take", message, ["reference", "request_key"])?;
        let (worker, id) = self.caller(py, "take", &verify)?;
        worker_hears(py, self.take(py, Some(&worker), &reference, &key, &id))
    }

    /// Who may propose a run of each role and who its finding is for, as {role: (requester, recipient)}.
    fn route(&self, py: Python<'_>, roles: HashMap<String, (String, String)>) -> PyResult<()> {
        self.set(py, |host| host.route(roles))
    }

    /// The owner answers a proposal, given as (requester, specialist, resource, recipient, action). Returns (worker,
    /// handle, reference, deadline) of the approved run, or `None` when the owner said no.
    fn commission(
        &self,
        py: Python<'_>,
        owner: &str,
        request_key: &str,
        proposal: (String, String, String, String, String),
        allow: bool,
        seconds: Bound<'_, PyAny>,
    ) -> PyResult<Option<(String, String, String, f64)>> {
        let (requester, specialist, resource, recipient, action) = proposal;
        let proposal = Proposal {
            requester,
            specialist,
            resource,
            recipient,
            action,
        };
        // Seconds that are no whole number go to the host as a time it refuses, after it checks who may approve.
        let seconds = count(&seconds).unwrap_or(0);
        let run = self.timed(py, "Approval denied", |host, now| {
            host.commission(owner, request_key, proposal, allow, seconds, now)
        })?;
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
    fn launch(&self, py: Python<'_>, owner: &str, handle: &str) -> PyResult<&'static str> {
        self.timed(py, "", |host, now| Ok(host.launch(owner, handle, now)))
            .map(reason)
    }

    /// `channel` is the caller's own name for one private channel, never used for another.
    fn claim(&self, py: Python<'_>, handle: &str, channel: &str) -> PyResult<&'static str> {
        self.timed(py, "", |host, now| Ok(host.claim(handle, channel, now)))
            .map(reason)
    }

    fn bind(&self, py: Python<'_>, handle: &str, worker: Option<&str>) -> PyResult<&'static str> {
        let worker = worker.unwrap_or_default();
        self.timed(py, "", |host, now| Ok(host.bind(handle, worker, now)))
            .map(reason)
    }

    /// Whether a finding of this run may go to `recipient`, asked before the read that would support it.
    fn addressed(
        &self,
        py: Python<'_>,
        handle: &str,
        recipient: Option<&str>,
    ) -> PyResult<&'static str> {
        let recipient = recipient.unwrap_or_default();
        self.timed(py, "", |host, now| {
            Ok(host.addressed(handle, recipient, now))
        })
        .map(reason)
    }

    /// Releases one finding and completes its assignment. `computed` is the one claim the result supports, as the
    /// trusted adapter worked it out.
    #[allow(clippy::too_many_arguments)] // The positional call Python makes.
    fn publish(
        &self,
        py: Python<'_>,
        handle: &str,
        worker: Option<&str>,
        recipient: &str,
        request_id: &str,
        adapter: Option<&str>,
        claim: &str,
        computed: &str,
    ) -> PyResult<&'static str> {
        let finding = Finding {
            worker: worker.unwrap_or_default(),
            recipient,
            request_id,
            adapter,
            claim,
            computed,
        };
        self.timed(py, "", |host, now| Ok(host.publish(handle, finding, now)))
            .map(reason)
    }

    fn end_task(&self, py: Python<'_>, owner: &str, task: &Task, wait: f64) -> PyResult<()> {
        let wait = patience(wait)?;
        run(py, || self.gate.end_task(owner, &task.0, wait))?
            .map_err(|refusal| refused(refusal, "Task ending denied"))
    }

    /// The owner lets the worker of this request ask for grants under it. `under` is the handle of the allowance above
    /// it, if any. Returns the handle that names the allowance.
    #[allow(clippy::too_many_arguments)] // The positional call Python makes.
    fn allow_delegation(
        &self,
        py: Python<'_>,
        owner: &str,
        request: Fields<'_>,
        task: &Task,
        recipients: BTreeSet<String>,
        grants: Bound<'_, PyAny>,
        effect: Option<String>,
        under: Option<&str>,
    ) -> PyResult<String> {
        let request = requested(request, effect)?;
        let (task, grants) = (task.0.clone(), count(&grants)?);
        self.timed(py, "Approval denied", |host, now| {
            host.allow_delegation(owner, under, request, task, recipients, grants, now)
        })
        .map(|receipt| receipt.handle)
    }

    /// The holder of an allowance asks for a grant for another worker. Returns only the grant's public reference.
    fn worker_delegate(
        &self,
        py: Python<'_>,
        verify: Py<PyAny>,
        message: &Bound<'_, PyAny>,
    ) -> PyResult<String> {
        const PHASE: &str = "delegate";
        let Some((handle, asked)) = asked(message) else {
            run(py, || self.gate.malformed(PHASE))?;
            return Err(denied());
        };
        let (worker, id) = self.caller(py, PHASE, &verify)?;
        let granted = self.given(py, |host, now| {
            host.delegate(&worker, &handle, asked, &id, now)
        });
        worker_hears(py, granted)
    }

    /// Returns (handle, reference, upstream reference, worker) of each grant under this owner's allowances.
    fn delegated(
        &self,
        py: Python<'_>,
        owner: &str,
    ) -> PyResult<Vec<(String, String, String, String)>> {
        let grants = self.set(py, |host| host.delegated(owner))?.into_iter();
        Ok(grants
            .map(|grant| (grant.handle, grant.reference, grant.upstream, grant.worker))
            .collect())
    }

    /// Returns (handle, reference, deadline, definition). An identical retry reads no clock.
    #[pyo3(signature = (owner, requester, request, preapproved=false, task=None, effect=None))]
    #[allow(clippy::too_many_arguments)] // The positional call Python makes.
    fn approve(
        &self,
        py: Python<'_>,
        owner: &str,
        requester: Option<&str>,
        request: Fields<'_>,
        preapproved: bool,
        task: Option<&Task>,
        effect: Option<String>,
    ) -> PyResult<(String, String, f64, Option<String>)> {
        let request = requested(request, effect)?;
        let receipt = run(py, || {
            self.gate.approve_in(
                owner,
                requester,
                preapproved,
                request,
                task.map(|t| t.0.clone()),
            )
        })?
        .map_err(|refusal| refused(refusal, "Approval denied"))?;
        Ok((
            receipt.handle,
            receipt.reference,
            receipt.deadline,
            receipt.definition,
        ))
    }
}

/// A steward or resuming owner is denied for a bad clock like for anything else.
fn undated(refusal: Refusal) -> Refusal {
    match refusal {
        Refusal::InvalidTime => Refusal::NotPermitted,
        other => other,
    }
}

impl Host {
    /// The text fields of a worker's message. Any other message is recorded and refused.
    fn admitted<const N: usize>(
        &self,
        py: Python<'_>,
        phase: &'static str,
        message: &Bound<'_, PyAny>,
        keys: [&str; N],
    ) -> PyResult<[String; N]> {
        if let Some(fields) = admit(message, keys) {
            return Ok(fields);
        }
        run(py, || self.gate.malformed(phase))?;
        Err(denied())
    }

    /// The worker that `verify` names for a request about its own access, and the ID of that request.
    fn caller(
        &self,
        py: Python<'_>,
        phase: &'static str,
        verify: &Py<PyAny>,
    ) -> PyResult<(String, String)> {
        run(py, || self.gate.caller(phase, || proof(verify)))?.ok_or_else(denied)
    }

    fn set<T: Send>(
        &self,
        py: Python<'_>,
        step: impl FnOnce(&mut ephemeral_host::Host) -> T + Send,
    ) -> PyResult<T> {
        run(py, || self.gate.with(step))?.map_err(|refusal| refused(refusal, ""))
    }

    fn changed<T: Send>(
        &self,
        py: Python<'_>,
        denial: &'static str,
        step: impl FnOnce(&mut ephemeral_host::Host) -> Result<T, Refusal> + Send,
    ) -> PyResult<T> {
        self.set(py, step)?
            .map_err(|refusal| refused(refusal, denial))
    }

    /// One step at one reading of the clock.
    fn timed<T: Send>(
        &self,
        py: Python<'_>,
        denial: &'static str,
        step: impl FnOnce(&mut ephemeral_host::Host, Option<f64>) -> Result<T, Refusal> + Send,
    ) -> PyResult<T> {
        run(py, || self.gate.timed(step))?
            .and_then(|answer| answer)
            .map_err(|refusal| refused(refusal, denial))
    }

    /// What a worker asked for. It never learns why it got nothing.
    fn given(
        &self,
        py: Python<'_>,
        step: impl FnOnce(&mut ephemeral_host::Host, Option<f64>) -> Result<String, Refusal> + Send,
    ) -> PyResult<String> {
        self.timed(py, "", |host, now| Ok(step(host, now)))?
            .map_err(|_| denied())
    }

    fn narrow(
        &self,
        py: Python<'_>,
        how: Narrowing,
        [actor, level, resource]: [&str; 3],
        wait: f64,
    ) -> PyResult<()> {
        let wait = patience(wait)?;
        run(py, || self.gate.narrow(how, actor, level, resource, wait))?
            .map_err(|refusal| refused(undated(refusal), "Restriction denied"))
    }
}

/// A worker object of the trusted host: it has an `instance_id` and `proves(channel)`.
struct Client(Py<PyAny>);

impl Worker for Client {
    type Channel = Py<PyAny>;

    type Instance = Py<PyAny>;

    fn instance(&self) -> Result<Py<PyAny>, Unavailable> {
        ask(|py| {
            Ok(self
                .0
                .bind(py)
                .getattr(intern!(py, "instance_id"))?
                .unbind())
        })
        .ok_or(Unavailable)
    }

    fn is(&self, instance: &Py<PyAny>) -> Result<bool, Unavailable> {
        ask(|py| {
            self.0
                .bind(py)
                .getattr(intern!(py, "instance_id"))?
                .eq(instance)
        })
        .ok_or(Unavailable)
    }

    fn proves(&self, channel: &Py<PyAny>) -> Result<bool, Unavailable> {
        ask(|py| {
            self.0
                .bind(py)
                .call_method1(intern!(py, "proves"), (channel,))?
                .is_truthy()
        })
        .ok_or(Unavailable)
    }
}

/// Which live worker each alias names.
#[pyclass(frozen)]
#[derive(Default)]
struct Workers {
    workers: ephemeral_host::Workers<Client>,
}

#[pymethods]
impl Workers {
    #[new]
    fn new() -> Self {
        Workers::default()
    }

    /// False if the alias was ever used.
    fn bind(&self, py: Python<'_>, alias: &str, client: Py<PyAny>) -> PyResult<bool> {
        let client = Client(client);
        run(py, || self.workers.bind(alias, client))?.map_err(unverified)
    }

    fn unbind(&self, py: Python<'_>, alias: &str) -> PyResult<()> {
        run(py, || self.workers.unbind(alias))
    }

    /// The one alias this channel proves, or `None`.
    fn verify(&self, py: Python<'_>, channel: Py<PyAny>) -> PyResult<Option<String>> {
        run(py, || self.workers.verify(&channel))?.map_err(unverified)
    }
}

fn unverified(_: Unavailable) -> PyErr {
    PyOSError::new_err("Worker verification unavailable")
}

#[pymodule]
fn _ephemeral_authorization(module: &Bound<'_, PyModule>) -> PyResult<()> {
    // `git archive` writes the commit here, and _rust_authority.py refuses another one.
    module.add("BUILD", "$Format:%H$")?;
    module.add_class::<conversations::Conversations>()?;
    module.add_class::<disclosure::Declassifier>()?;
    module.add_class::<Host>()?;
    module.add_class::<Task>()?;
    module.add_class::<Workers>()
}
