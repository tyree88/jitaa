//! What one agent may disclose to another, for the trusted Python host.

use crate::{ask, count, denied, readings, refused, run};
use ephemeral_host::disclosure::{Disclosure, Event, Proposal, Question, Reason};
use ephemeral_host::disclosure::{Reuse, Transform};
use ephemeral_host::{Gate, Refusal};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::{HashMap, HashSet};

type Decides = ephemeral_host::disclosure::Declassifier;

/// One call decides at a time, from any thread.
#[pyclass(frozen)]
pub struct Declassifier {
    gate: Gate<Decides>,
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
    Transform::named(name).ok_or_else(|| refused(Refusal::Malformed, ""))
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
    /// One change that reads no clock, such as a change of policy.
    fn set<T: Send>(
        &self,
        py: Python<'_>,
        step: impl FnOnce(&mut Decides) -> Result<T, Refusal> + Send,
    ) -> PyResult<T> {
        run(py, || self.gate.with(step))?
            .and_then(|answer| answer)
            .map_err(|refusal| refused(refusal, ""))
    }

    /// One decision at one reading of the clock. A worker hears only that it is denied.
    fn timed<T: Send>(
        &self,
        py: Python<'_>,
        step: impl FnOnce(&mut Decides, Option<f64>) -> Result<T, Reason> + Send,
    ) -> PyResult<T> {
        run(py, || self.gate.timed(step))?
            .map_err(|refusal| refused(refusal, ""))?
            .map_err(|_| denied())
    }
}

#[pymethods]
impl Declassifier {
    /// `log` is called with each record and `clock` for each reading while the gate decides, so neither can call
    /// the gate back. The log refuses a record by raising.
    #[new]
    fn new(log: Py<PyAny>, clock: Py<PyAny>) -> Self {
        let log =
            Box::new(move |event: &Event| ask(|py| log.call1(py, (entry(py, event)?,))).is_some());
        let gate = Gate::new(Decides::new(log), readings(clock));
        Declassifier { gate }
    }

    /// Each rule is (proposer, recipient, purpose, source, transform, parameter).
    fn policy(&self, py: Python<'_>, rules: &Bound<'_, PyAny>) -> PyResult<()> {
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
        self.set(py, |gate| gate.policy(policy))
    }

    /// Each source with the (lowest, highest) value it can take, `None` where unbounded.
    fn protected(
        &self,
        py: Python<'_>,
        ranges: HashMap<String, (End<'_>, End<'_>)>,
    ) -> PyResult<()> {
        let bound = |end: End<'_>| end.as_ref().map(count).transpose();
        let ranges = ranges
            .into_iter()
            .map(|(source, (low, high))| Ok((source, (bound(low)?, bound(high)?))))
            .collect::<PyResult<Vec<_>>>()?;
        self.set(py, |gate| gate.protected(ranges))
    }

    fn audiences(&self, py: Python<'_>, audiences: HashMap<String, String>) -> PyResult<()> {
        self.set(py, |gate| gate.audiences(audiences))
    }

    /// Each entry is (recipient, purpose, source, transform, parameter).
    fn reuse(&self, py: Python<'_>, entries: &Bound<'_, PyAny>) -> PyResult<()> {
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
        self.set(py, |gate| gate.reuse(reuse))
    }

    #[pyo3(signature = (source, value, reader, task=None))]
    fn record(
        &self,
        py: Python<'_>,
        source: &str,
        value: &Bound<'_, PyAny>,
        reader: &str,
        task: Option<&crate::Task>,
    ) -> PyResult<String> {
        let value = count(value)?;
        let record = |gate: &mut Decides, now| {
            gate.record_in(source, value, reader, task.map(|task| task.0.clone()), now)
        };
        run(py, || self.gate.timed(record))?
            .and_then(|recorded| recorded)
            .map_err(|refusal| match refusal {
                Refusal::NotPermitted => denied(),
                other => refused(other, ""),
            })
    }

    fn forget(&self, py: Python<'_>, reference: &str) -> PyResult<()> {
        self.set(py, |gate| {
            gate.forget(reference);
            Ok(())
        })
    }

    /// Record a call the host turned away: `worker` is `None` when its channel proved none, and otherwise its
    /// message had the wrong shape.
    fn refuse(&self, py: Python<'_>, worker: Option<&str>, phase: &str) -> PyResult<()> {
        let phase = match phase {
            "propose" => "propose",
            "collect" => "collect",
            "recall" => "recall",
            _ => return Err(refused(Refusal::Malformed, "")),
        };
        self.timed(py, |gate, now| {
            gate.refuse(phase, worker, now);
            Ok(())
        })
    }

    /// Returns the decision that the recipient can collect.
    #[allow(clippy::too_many_arguments)] // The positional call Python makes.
    fn propose(
        &self,
        py: Python<'_>,
        worker: &str,
        evidence: &str,
        transform: &str,
        recipient: &str,
        purpose: &str,
        output: &str,
    ) -> PyResult<String> {
        let ask = Proposal {
            evidence,
            transform,
            recipient,
            purpose,
            output,
        };
        self.timed(py, |gate, now| gate.propose(worker, ask, now))
    }

    /// Returns (answer, evidence, source, time read, transform, proposer, purpose). `release` is the host's own
    /// last check: it gets the approved terms, in the order of the Python `Disclosure`, and only `True` allows.
    /// `None` is for a host without one.
    fn collect(
        &self,
        py: Python<'_>,
        worker: &str,
        reference: &str,
        release: Option<Py<PyAny>>,
    ) -> PyResult<Answer> {
        let check = |held: &Disclosure| {
            let Some(release) = &release else {
                return true;
            };
            ask(|py| release.call1(py, terms(held))?.extract::<bool>(py)) == Some(true)
        };
        let delivery = self.timed(py, |gate, now| gate.collect(worker, reference, now, check))?;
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
        &self,
        py: Python<'_>,
        worker: &str,
        source: &str,
        transform: &str,
        threshold: i64,
        purpose: &str,
    ) -> PyResult<(bool, f64)> {
        self.timed(py, |gate, now| {
            gate.recall(worker, source, transform, threshold, purpose, now)
        })
    }
}
