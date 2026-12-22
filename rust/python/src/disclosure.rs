//! What one agent may disclose to another, for the trusted Python host.

use crate::{answered, count, refused, Interrupt};
use ephemeral_host::disclosure::{self, Disclosure, Event, Proposal, Question, Reason};
use ephemeral_host::disclosure::{Reuse, Transform};
use ephemeral_host::Refusal;
use pyo3::exceptions::PyPermissionError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, PoisonError};

#[pyclass]
pub struct Declassifier {
    gate: disclosure::Declassifier,
    interrupt: Interrupt,
}

/// The record with the fields and names of the Python gate's own.
fn entry<'py>(py: Python<'py>, event: &Event) -> PyResult<Bound<'py, PyDict>> {
    let entry = PyDict::new(py);
    entry.set_item("time", event.time)?;
    entry.set_item("decision", &event.decision)?;
    entry.set_item("principal", &event.principal)?;
    entry.set_item("phase", event.phase)?;
    entry.set_item("verdict", if event.allowed() { "allow" } else { "deny" })?;
    entry.set_item("reason", event.reason)?;
    for (name, term) in [
        ("recipient", &event.recipient),
        ("purpose", &event.purpose),
        ("source", &event.source),
    ] {
        if let Some(term) = term {
            entry.set_item(name, term)?;
        }
    }
    Ok(entry)
}

fn transform(name: &str) -> PyResult<Transform> {
    Transform::named(name).ok_or_else(|| refused(Refusal::Malformed))
}

type Rule<'py> = (String, String, String, String, String, Bound<'py, PyAny>);
type Entry<'py> = (String, String, String, String, Bound<'py, PyAny>);
type End<'py> = Option<Bound<'py, PyAny>>;
type Answer = (bool, String, String, f64, &'static str, String, String);
type Terms<'a> = (
    &'a str,
    &'a str,
    &'a str,
    &'a str,
    &'a str,
    i64,
    &'a str,
    bool,
    f64,
);

fn terms(held: &Disclosure) -> Terms<'_> {
    let question = &held.question;
    (
        &question.proposer,
        &question.recipient,
        &question.purpose,
        &question.source,
        question.transform.name(),
        held.parameter,
        &held.evidence,
        held.output,
        held.deadline,
    )
}

impl Declassifier {
    /// What the gate decided, unless the log or the release check was interrupted while it did.
    fn decided<T>(&self, answer: Result<T, Reason>) -> PyResult<T> {
        let mut held = self
            .interrupt
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        held.take().map_or(Ok(()), Err)?;
        answer.map_err(|_| PyPermissionError::new_err("Access denied"))
    }
}

/// `now` is one reading of the host's clock in seconds, or `None` when it cannot be read.
#[pymethods]
impl Declassifier {
    /// `log` is called with each record while the gate decides, so it cannot call the gate back. It refuses a
    /// record by raising.
    #[new]
    fn new(log: Py<PyAny>) -> Self {
        let interrupt = Interrupt::default();
        let raised = Arc::clone(&interrupt);
        let gate = disclosure::Declassifier::new(Box::new(move |event| {
            Python::attach(|py| {
                let written = entry(py, event).and_then(|entry| log.call1(py, (entry,)));
                answered(py, written, &raised).is_some()
            })
        }));
        Declassifier { gate, interrupt }
    }

    /// Each rule is (proposer, recipient, purpose, source, transform, parameter).
    fn policy(&mut self, rules: &Bound<'_, PyAny>) -> PyResult<()> {
        let mut policy = Vec::new();
        for rule in rules.try_iter()? {
            let (proposer, recipient, purpose, source, name, parameter): Rule = rule?.extract()?;
            let question = Question {
                proposer,
                recipient,
                purpose,
                source,
                transform: transform(&name)?,
            };
            policy.push((question, count(&parameter)?));
        }
        self.gate.policy(policy).map_err(refused)
    }

    /// Each source with the (lowest, highest) value it can take, `None` where unbounded.
    fn protected(&mut self, ranges: HashMap<String, (End<'_>, End<'_>)>) -> PyResult<()> {
        let bound = |end: End<'_>| end.as_ref().map(count).transpose();
        let ranges = ranges
            .into_iter()
            .map(|(source, (low, high))| Ok((source, (bound(low)?, bound(high)?))))
            .collect::<PyResult<Vec<_>>>()?;
        self.gate.protected(ranges).map_err(refused)
    }

    fn audiences(&mut self, audiences: HashMap<String, String>) -> PyResult<()> {
        self.gate.audiences(audiences).map_err(refused)
    }

    /// Each entry is (recipient, purpose, source, transform, parameter).
    fn reuse(&mut self, entries: &Bound<'_, PyAny>) -> PyResult<()> {
        let mut reuse = HashSet::new();
        for entry in entries.try_iter()? {
            let (worker, purpose, source, name, threshold): Entry = entry?.extract()?;
            reuse.insert(Reuse {
                worker,
                purpose,
                source,
                transform: transform(&name)?,
                threshold: count(&threshold)?,
            });
        }
        self.gate.reuse(reuse).map_err(refused)
    }

    fn record(
        &mut self,
        source: &str,
        value: &Bound<'_, PyAny>,
        reader: &str,
        now: Option<f64>,
    ) -> PyResult<String> {
        let recorded = self.gate.record(source, count(value)?, reader, now);
        recorded.map_err(refused)
    }

    fn forget(&mut self, reference: &str) {
        self.gate.forget(reference);
    }

    /// Record a call the host turned away: `worker` is `None` when its channel proved none, and otherwise its
    /// message had the wrong shape.
    fn refuse(&mut self, worker: Option<&str>, phase: &str, now: Option<f64>) -> PyResult<()> {
        let phase = match phase {
            "propose" => "propose",
            "collect" => "collect",
            "recall" => "recall",
            _ => return Err(refused(Refusal::Malformed)),
        };
        self.gate.refuse(phase, worker, now);
        self.decided(Ok(()))
    }

    /// Returns the decision that the recipient can collect.
    #[allow(clippy::too_many_arguments)] // The positional call Python makes.
    fn propose(
        &mut self,
        worker: &str,
        evidence: &str,
        transform: &str,
        recipient: &str,
        purpose: &str,
        output: &str,
        now: Option<f64>,
    ) -> PyResult<String> {
        let ask = Proposal {
            evidence,
            transform,
            recipient,
            purpose,
            output,
        };
        let decision = self.gate.propose(worker, ask, now);
        self.decided(decision)
    }

    /// Returns (answer, evidence, source, time read, transform, proposer, purpose). `release` is the host's own
    /// last check: it gets the approved terms, in the order of the Python `Disclosure`, and only `True` allows.
    /// `None` is for a host without one.
    fn collect(
        &mut self,
        worker: &str,
        reference: &str,
        release: Option<Bound<'_, PyAny>>,
        now: Option<f64>,
    ) -> PyResult<Answer> {
        let check = |held: &Disclosure| {
            let Some(release) = &release else {
                return true;
            };
            let answer = release.call1(terms(held));
            let answer = answer.and_then(|answer| answer.extract::<bool>());
            answered(release.py(), answer, &self.interrupt) == Some(true)
        };
        let delivery = self.gate.collect(worker, reference, now, check);
        let delivery = self.decided(delivery)?;
        let (observed, held) = (delivery.observed, delivery.disclosure);
        let question = held.question;
        Ok((
            held.output,
            held.evidence,
            question.source,
            observed,
            question.transform.name(),
            question.proposer,
            question.purpose,
        ))
    }

    /// Returns (answer, time read).
    fn recall(
        &mut self,
        worker: &str,
        source: &str,
        transform: &str,
        threshold: i64,
        purpose: &str,
        now: Option<f64>,
    ) -> PyResult<(bool, f64)> {
        let found = self
            .gate
            .recall(worker, source, transform, threshold, purpose, now);
        self.decided(found)
    }
}
