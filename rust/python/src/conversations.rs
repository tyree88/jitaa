//! The compiled mediator for messages between workers. No Python rule stands behind it.

use crate::{ask, count, readings, refused, run};
use ephemeral_host::conversations::{Exchange, Kind, Terms};
use ephemeral_host::{Gate, Refusal};
use pyo3::exceptions::{PyPermissionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};
use std::collections::HashSet;

type Talk = ephemeral_host::conversations::Conversations;

fn malformed<E>(_: E) -> PyErr {
    PyValueError::new_err("Invalid conversation")
}

/// The refusal as the host's caller sees it. Only the record says which rule it was.
fn denied(what: &'static str) -> impl Fn(Refusal) -> PyErr {
    move |refusal| match refusal {
        Refusal::Malformed => malformed(()),
        Refusal::Unrecorded => PyPermissionError::new_err(what),
        refusal => refused(refusal, what),
    }
}

/// (owner, sender, recipient, purpose, duration, questions, replies), of exactly these types.
fn terms(value: &Bound<'_, PyAny>) -> PyResult<Terms> {
    let entry = value.cast_exact::<PyTuple>().map_err(malformed)?;
    let fields: [Bound<'_, PyAny>; 7] = entry
        .iter()
        .collect::<Vec<_>>()
        .try_into()
        .map_err(malformed)?;
    let name = |field: &Bound<'_, PyAny>| {
        let name = field.cast_exact::<PyString>().map_err(malformed)?;
        name.extract::<String>().map_err(malformed)
    };
    let number = |field| count(field).map_err(malformed);
    let [owner, sender, recipient, purpose, duration, questions, replies] = &fields;
    Ok(Terms {
        owner: name(owner)?,
        sender: name(sender)?,
        recipient: name(recipient)?,
        purpose: name(purpose)?,
        duration: number(duration)?,
        questions: number(questions)?,
        replies: number(replies)?,
    })
}

/// The record with the fields and names of the Python mediator's own.
fn entry<'py>(py: Python<'py>, event: &Exchange) -> PyResult<Bound<'py, PyDict>> {
    let approved = event.reason == "approved";
    let entry = PyDict::new(py);
    entry.set_item("time", event.time)?;
    entry.set_item("conversation", &event.conversation)?;
    entry.set_item("principal", &event.principal)?;
    entry.set_item("phase", event.phase)?;
    entry.set_item("decision", if approved { "allow" } else { "deny" })?;
    entry.set_item("reason", event.reason)?;
    if let Some((terms, deadline)) = &event.opened {
        entry.set_item("sender", &terms.sender)?;
        entry.set_item("recipient", &terms.recipient)?;
        entry.set_item("purpose", &terms.purpose)?;
        entry.set_item("deadline", deadline)?;
        entry.set_item("questions", terms.questions)?;
        entry.set_item("replies", terms.replies)?;
    }
    if let Some(withheld) = event.withheld {
        entry.set_item("withheld", withheld)?;
    }
    if let Some((previous, replacement)) = &event.moved {
        entry.set_item("previous", previous)?;
        entry.set_item("replacement", replacement)?;
    }
    Ok(entry)
}

fn two(message: &Option<(String, String)>) -> Option<(&str, &str)> {
    message.as_ref().map(|(one, two)| (&**one, &**two))
}

/// Every worker's call takes the alias its channel proved, or `None`, then a tuple of what it sent, or `None` when
/// the message did not have exactly these text fields. Rust checks what the fields hold. One call decides at a
/// time, from any thread.
#[pyclass(frozen)]
pub struct Conversations {
    talk: Gate<Talk>,
}

impl Conversations {
    /// One step that reads no clock, such as a change of policy.
    fn with<T: Send>(
        &self,
        py: Python<'_>,
        step: impl FnOnce(&mut Talk) -> T + Send,
    ) -> PyResult<T> {
        run(py, || self.talk.with(step))?.map_err(|refusal| refused(refusal, ""))
    }

    /// One decision at one reading of the clock. `what` is what a caller hears when it is not allowed.
    fn timed<T: Send>(
        &self,
        py: Python<'_>,
        what: &'static str,
        step: impl FnOnce(&mut Talk, Option<f64>) -> Result<T, Refusal> + Send,
    ) -> PyResult<T> {
        run(py, || self.talk.timed(step))?
            .and_then(|answer| answer)
            .map_err(denied(what))
    }
}

#[pymethods]
impl Conversations {
    /// `log` is called with each record and `clock` for each reading while the mediator decides, so neither can
    /// call it back. The log refuses a record by raising.
    #[new]
    fn new(log: Py<PyAny>, clock: Py<PyAny>) -> Self {
        let log = Box::new(move |event: &Exchange| {
            ask(|py| log.call1(py, (entry(py, event)?,))).is_some()
        });
        let talk = Gate::new(Talk::new(log), readings(clock));
        Conversations { talk }
    }

    fn allow(&self, py: Python<'_>, scopes: HashSet<(String, String, String)>) -> PyResult<()> {
        self.with(py, |talk| talk.allow(scopes))
    }

    fn preapprove(&self, py: Python<'_>, entries: Vec<Bound<'_, PyAny>>) -> PyResult<()> {
        let invalid = || PyValueError::new_err("Invalid preapproval");
        let entries = entries.iter().map(terms).collect::<PyResult<_>>();
        let entries = entries.map_err(|_| invalid())?;
        self.with(py, |talk| talk.preapprove(entries))?
            .map_err(|_| invalid())
    }

    /// (conversations, undelivered messages) it holds.
    fn sizes(&self, py: Python<'_>) -> PyResult<(usize, usize)> {
        self.with(py, |talk| talk.sizes())
    }

    #[pyo3(signature = (terms, task=None))]
    fn permit(
        &self,
        py: Python<'_>,
        terms: &Bound<'_, PyAny>,
        task: Option<&crate::Task>,
    ) -> PyResult<String> {
        let terms = self::terms(terms)?;
        self.timed(py, "Conversation denied", |talk, now| {
            talk.permit_in(terms, task.map(|task| task.0.clone()), now)
        })
    }

    fn revoke(&self, py: Python<'_>, owner: &str, reference: &str) -> PyResult<()> {
        self.timed(py, "Revocation denied", |talk, now| {
            talk.revoke(owner, reference, now)
        })
    }

    fn retire(&self, py: Python<'_>, worker: &str) -> PyResult<bool> {
        self.timed(py, "", |talk, now| Ok(talk.retire(worker, now)))
    }

    /// `replacement` is the alias its channel proved, or `None`.
    fn handoff(
        &self,
        py: Python<'_>,
        owner: &str,
        reference: &str,
        previous: &str,
        replacement: Option<&str>,
    ) -> PyResult<()> {
        self.timed(py, "Handoff denied", |talk, now| {
            talk.handoff(owner, reference, previous, replacement, now)
        })
    }

    fn disclose(&self, py: Python<'_>, owner: &str, reference: &str) -> PyResult<()> {
        self.timed(py, "Disclosure denied", |talk, now| {
            talk.disclose(owner, reference, now)
        })
    }

    /// The message is (recipient, purpose).
    fn invite(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        message: Option<(String, String)>,
    ) -> PyResult<String> {
        self.timed(py, "Access denied", |talk, now| {
            talk.invite(worker, two(&message), now)
        })
    }

    /// The message is (reference,).
    fn accept(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        message: Option<(String,)>,
    ) -> PyResult<()> {
        let reference = message.as_ref().map(|(reference,)| &**reference);
        self.timed(py, "Access denied", |talk, now| {
            talk.accept(worker, reference, now)
        })
    }

    /// The message is (reference,).
    fn leave(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        message: Option<(String,)>,
    ) -> PyResult<()> {
        let reference = message.as_ref().map(|(reference,)| &**reference);
        self.timed(py, "Access denied", |talk, now| {
            talk.leave(worker, reference, now)
        })
    }

    /// The message is (reference, text).
    fn ask(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        message: Option<(String, String)>,
    ) -> PyResult<()> {
        self.timed(py, "Access denied", |talk, now| {
            talk.ask(worker, two(&message), now)
        })
    }

    /// The message is (reference, text).
    fn reply(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        message: Option<(String, String)>,
    ) -> PyResult<()> {
        self.timed(py, "Access denied", |talk, now| {
            talk.reply(worker, two(&message), now)
        })
    }

    /// The message is (). Returns (reference, kind, sender, text), or `None` when nothing waits.
    fn receive(
        &self,
        py: Python<'_>,
        worker: Option<&str>,
        message: Option<Bound<'_, PyTuple>>,
    ) -> PyResult<Option<(String, &'static str, String, String)>> {
        let formed = message.is_some_and(|message| message.is_empty());
        let received = self.timed(py, "Access denied", |talk, now| {
            talk.receive(worker, formed, now)
        })?;
        Ok(received.map(|message| {
            let kind = match message.kind {
                Kind::Question => "question",
                Kind::Reply => "reply",
                Kind::Invitation => "invitation",
            };
            (message.conversation, kind, message.sender, message.text)
        }))
    }
}
