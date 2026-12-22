//! The compiled mediator for messages between workers. No Python rule stands behind it.

use crate::{count, decided, refused, write, Interrupt};
use ephemeral_host::{Exchange, Kind, Refusal, Terms};
use pyo3::exceptions::{PyPermissionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};
use std::collections::HashSet;
use std::sync::Arc;

fn malformed<E>(_: E) -> PyErr {
    PyValueError::new_err("Invalid conversation")
}

/// The refusal as the host's caller sees it. Only the record says which rule it was.
fn denied(what: &'static str) -> impl Fn(Refusal) -> PyErr {
    move |refusal| match refusal {
        Refusal::Malformed => malformed(()),
        Refusal::NotPermitted | Refusal::NoRandomness | Refusal::Unrecorded => {
            PyPermissionError::new_err(what)
        }
        refusal => refused(refusal),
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
/// the message did not have exactly these text fields. Rust checks what the fields hold.
#[pyclass]
pub struct Conversations {
    talk: ephemeral_host::Conversations,
    interrupt: Interrupt,
}

impl Conversations {
    fn told<T>(&self, answer: Result<T, Refusal>, what: &'static str) -> PyResult<T> {
        decided(&self.interrupt, answer)?.map_err(denied(what))
    }
}

#[pymethods]
impl Conversations {
    /// `log` is called with each record while the mediator decides, so it cannot call it back. It refuses a record
    /// by raising.
    #[new]
    fn new(log: Py<PyAny>) -> Self {
        let interrupt = Interrupt::default();
        let raised = Arc::clone(&interrupt);
        let log = Box::new(move |event: &Exchange| write(&log, &raised, |py| entry(py, event)));
        let talk = ephemeral_host::Conversations::new(log);
        Conversations { talk, interrupt }
    }

    fn allow(&mut self, scopes: HashSet<(String, String, String)>) {
        self.talk.allow(scopes);
    }

    fn preapprove(&mut self, entries: Vec<Bound<'_, PyAny>>) -> PyResult<()> {
        let invalid = || PyValueError::new_err("Invalid preapproval");
        let entries = entries.iter().map(terms).collect::<PyResult<_>>();
        let entries = entries.map_err(|_| invalid())?;
        self.talk.preapprove(entries).map_err(|_| invalid())
    }

    /// (conversations, undelivered messages) it holds.
    fn sizes(&self) -> (usize, usize) {
        self.talk.sizes()
    }

    fn permit(&mut self, terms: &Bound<'_, PyAny>, now: Option<f64>) -> PyResult<String> {
        let permitted = self.talk.permit(self::terms(terms)?, now);
        self.told(permitted, "Conversation denied")
    }

    fn revoke(&mut self, owner: &str, reference: &str, now: Option<f64>) -> PyResult<()> {
        let revoked = self.talk.revoke(owner, reference, now);
        self.told(revoked, "Revocation denied")
    }

    fn retire(&mut self, worker: &str, now: Option<f64>) -> bool {
        self.talk.retire(worker, now)
    }

    /// `replacement` is the alias its channel proved, or `None`.
    fn handoff(
        &mut self,
        owner: &str,
        reference: &str,
        previous: &str,
        replacement: Option<&str>,
        now: Option<f64>,
    ) -> PyResult<()> {
        let moved = self
            .talk
            .handoff(owner, reference, previous, replacement, now);
        self.told(moved, "Handoff denied")
    }

    fn disclose(&mut self, owner: &str, reference: &str, now: Option<f64>) -> PyResult<()> {
        let disclosed = self.talk.disclose(owner, reference, now);
        self.told(disclosed, "Disclosure denied")
    }

    /// The message is (recipient, purpose).
    fn invite(
        &mut self,
        worker: Option<&str>,
        message: Option<(String, String)>,
        now: Option<f64>,
    ) -> PyResult<String> {
        let invited = self.talk.invite(worker, two(&message), now);
        self.told(invited, "Access denied")
    }

    /// The message is (reference,).
    fn accept(
        &mut self,
        worker: Option<&str>,
        message: Option<(String,)>,
        now: Option<f64>,
    ) -> PyResult<()> {
        let reference = message.as_ref().map(|(reference,)| &**reference);
        let accepted = self.talk.accept(worker, reference, now);
        self.told(accepted, "Access denied")
    }

    /// The message is (reference,).
    fn leave(
        &mut self,
        worker: Option<&str>,
        message: Option<(String,)>,
        now: Option<f64>,
    ) -> PyResult<()> {
        let reference = message.as_ref().map(|(reference,)| &**reference);
        let left = self.talk.leave(worker, reference, now);
        self.told(left, "Access denied")
    }

    /// The message is (reference, text).
    fn ask(
        &mut self,
        worker: Option<&str>,
        message: Option<(String, String)>,
        now: Option<f64>,
    ) -> PyResult<()> {
        let asked = self.talk.ask(worker, two(&message), now);
        self.told(asked, "Access denied")
    }

    /// The message is (reference, text).
    fn reply(
        &mut self,
        worker: Option<&str>,
        message: Option<(String, String)>,
        now: Option<f64>,
    ) -> PyResult<()> {
        let replied = self.talk.reply(worker, two(&message), now);
        self.told(replied, "Access denied")
    }

    /// The message is (). Returns (reference, kind, sender, text), or `None` when nothing waits.
    fn receive(
        &mut self,
        worker: Option<&str>,
        message: Option<Bound<'_, PyTuple>>,
        now: Option<f64>,
    ) -> PyResult<Option<(String, &'static str, String, String)>> {
        let formed = message.is_some_and(|message| message.is_empty());
        let received = self.talk.receive(worker, formed, now);
        let received = self.told(received, "Access denied")?;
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
