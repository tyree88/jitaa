//! Private adapter for the trusted Python host. Approvals stay in memory. No provider access.

use ephemeral_authorization::{Denial, Phase, State};
use ephemeral_host::{Act, Denied, Narrowing, Refusal, Request, Use};
use pyo3::exceptions::{PyPermissionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyInt;
use std::collections::{HashMap, HashSet};

fn denied(reason: Denied) -> &'static str {
    match reason {
        Denied::Decision(reason) => match reason {
            Denial::UnknownAssignment => "unknown_assignment",
            Denial::WrongRecipient => "wrong_recipient",
            Denial::WrongWorker => "wrong_worker",
            Denial::Cancelled => "cancelled",
            Denial::Completed => "completed",
            Denial::Expired => "expired",
            Denial::Revoked => "revoked",
            Denial::Surrendered => "surrendered",
            Denial::Suspended => "suspended",
            Denial::OutsideAssignment => "outside_assignment",
            Denial::InvalidTime => "invalid_time",
            Denial::InvalidAssignment => "invalid_assignment",
        },
        Denied::CapabilityUnverified => "capability_unverified",
        Denied::AdapterUnapproved => "adapter_unapproved",
        Denied::NarrowerRequired => "narrower_required",
        Denied::ReviewRequired => "review_required",
        Denied::BudgetExhausted => "budget_exhausted",
    }
}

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

#[pyclass]
struct Host(ephemeral_host::Host);

fn state_name(state: State) -> &'static str {
    match state {
        State::Active => "active",
        State::Cancelled => "cancelled",
        State::Completed => "completed",
        State::Expired => "expired",
        State::Revoked => "revoked",
        State::Surrendered => "surrendered",
        State::Suspended => "suspended",
    }
}

#[pymethods]
impl Host {
    #[new]
    fn new(permissions: HashSet<(String, String, String)>) -> Self {
        Host(ephemeral_host::Host::new(permissions))
    }

    fn define(&mut self, definitions: Vec<(String, String)>) -> PyResult<()> {
        self.0.define(definitions).map_err(refused)
    }

    fn govern(&mut self, stewards: HashSet<(String, String, String)>) {
        self.0.govern(stewards);
    }

    fn adapt(&mut self, approved: HashSet<(String, String)>) {
        self.0.adapt(approved);
    }

    fn require_narrower(&mut self, resources: HashSet<String>) {
        self.0.require_narrower(resources);
    }

    fn require_review(&mut self, resources: HashSet<String>) {
        self.0.require_review(resources);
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
        self.0.pool(organization, owners).map_err(refused)
    }

    fn settle(&mut self, owner: &str, resource: &str) {
        self.0.settle(owner, resource);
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
        now: f64,
    ) -> PyResult<&'static str> {
        let ask = Use {
            phase: match phase {
                "invoke" => Phase::Invoke,
                "release" => Phase::Release,
                _ => return Err(PyValueError::new_err("Invalid metadata phase")),
            },
            // A missing proof cannot match any valid worker or recipient alias.
            worker: worker.unwrap_or_default(),
            action,
            resource,
            request_id,
            adapter,
        };
        Ok(match self.0.authorize(handle, ask, now) {
            Ok(()) => "approved",
            Err(reason) => denied(reason),
        })
    }

    fn forget(&mut self, request_id: &str) {
        self.0.forget(request_id);
    }

    fn fail(&mut self, handle: &str, request_id: &str) {
        self.0.fail(handle, request_id);
    }

    fn review(&mut self, owner: &str, handle: &str, now: Option<f64>) -> PyResult<()> {
        self.0.review(owner, handle, now).map_err(refused)
    }

    fn state(&self, handle: &str) -> Option<&'static str> {
        self.0.state(handle).map(state_name)
    }

    /// Returns the state the act leaves. `now` is unused once the assignment has ended.
    fn act(
        &mut self,
        actor: &str,
        handle: &str,
        act: &str,
        now: Option<f64>,
    ) -> PyResult<&'static str> {
        let act = match act {
            "cancelled" => Act::Cancel,
            "completed" => Act::Complete,
            "resume" => Act::Resume,
            "surrender" => Act::Surrender,
            "status" => Act::Status,
            _ => return Err(PyValueError::new_err("Invalid act")),
        };
        self.0
            .act(actor, handle, act, now)
            .map(state_name)
            .map_err(refused)
    }

    fn undo_resume(&mut self, owner: &str, handle: &str) {
        self.0.undo_resume(owner, handle);
    }

    fn restrict(
        &mut self,
        actor: &str,
        level: &str,
        resource: &str,
        now: Option<f64>,
    ) -> PyResult<()> {
        self.0
            .narrow(Narrowing::Restrict, actor, level, resource, now)
            .map_err(refused)
    }

    fn suspend(
        &mut self,
        actor: &str,
        level: &str,
        resource: &str,
        now: Option<f64>,
    ) -> PyResult<()> {
        self.0
            .narrow(Narrowing::Suspend, actor, level, resource, now)
            .map_err(refused)
    }

    fn lift(&mut self, actor: &str, level: &str, resource: &str) -> PyResult<()> {
        self.0.lift(actor, level, resource).map_err(refused)
    }

    fn withdraw(&mut self, owner: &str, request_key: &str) {
        self.0.withdraw(owner, request_key);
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
        let receipt = self
            .0
            .approve(owner, requester, preapproved, request, || now)
            .map_err(refused)?;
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
