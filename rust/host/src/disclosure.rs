//! What one agent may disclose to another. An agent proposes a less restricted answer about a confidential value.
//! Only the host's policy over the host's own evidence approves it.

use crate::audit::{Audit, Log, APPROVED};
use crate::{random_hex, Refusal};
use ephemeral_authorization::valid_alias;
use std::collections::{HashMap, HashSet};

/// Seconds an approved answer waits for its recipient.
const LIFETIME: f64 = 60.0;
/// Seconds after which evidence is too old to answer from.
const MAX_AGE: f64 = 300.0;

/// An approved transformation of a confidential value. Each yields less than its input.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Transform {
    AtLeast,
}

impl Transform {
    pub fn named(name: &str) -> Option<Self> {
        (name == "at-least").then_some(Transform::AtLeast)
    }

    pub fn name(self) -> &'static str {
        match self {
            Transform::AtLeast => "at-least",
        }
    }

    fn answer(self, value: i64, parameter: i64) -> bool {
        match self {
            Transform::AtLeast => value >= parameter,
        }
    }

    /// The values an answer leaves possible.
    fn leaves(self, parameter: i64, answer: bool) -> Span {
        let parameter = i128::from(parameter);
        match (self, answer) {
            (Transform::AtLeast, true) => (Some(parameter), None),
            (Transform::AtLeast, false) => (None, Some(parameter - 1)),
        }
    }

    /// Whether an answer about `known` also settles `asked`.
    fn settles(self, known: i64, answer: bool, asked: i64) -> bool {
        match self {
            Transform::AtLeast if answer => known >= asked,
            Transform::AtLeast => known <= asked,
        }
    }
}

/// The lowest and highest value still possible, `None` where unbounded.
type Span = (Option<i128>, Option<i128>);

fn intersect(a: Span, b: Span) -> Span {
    (a.0.max(b.0), a.1.into_iter().chain(b.1).min())
}

/// What policy names, together with the one parameter it allows.
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct Question {
    pub proposer: String,
    pub recipient: String,
    pub purpose: String,
    pub source: String,
    pub transform: Transform,
}

/// What an agent sent. The host proved who sent it.
#[derive(Clone, Copy)]
pub struct Proposal<'a> {
    pub evidence: &'a str,
    pub transform: &'a str,
    pub recipient: &'a str,
    pub purpose: &'a str,
    /// The exact text of the answer. It is compared, never used.
    pub output: &'a str,
}

/// A retained finding that a worker asks for again.
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct Reuse {
    pub worker: String,
    pub purpose: String,
    pub source: String,
    pub transform: Transform,
    pub threshold: i64,
}

/// One approved answer. No `Debug`: it holds the answer.
#[derive(Clone)]
pub struct Disclosure {
    pub question: Question,
    pub parameter: i64,
    pub evidence: String,
    pub output: bool,
    pub deadline: f64,
    state: Standing,
}

#[derive(Clone, Copy, PartialEq)]
enum Standing {
    Approved,
    Collected,
    Expired,
    Withheld,
}

/// What the recipient gets, and when the value was read.
pub struct Delivery {
    pub disclosure: Disclosure,
    pub observed: f64,
}

/// One restricted record. It never holds the answer, a parameter, the value or an evidence reference.
#[derive(Debug, Clone, PartialEq)]
pub struct Event {
    /// The reading that decided, or `None` when there was no usable one.
    pub time: Option<f64>,
    pub decision: Option<String>,
    pub principal: Option<String>,
    pub phase: &'static str,
    /// "approved", or why it was not.
    pub reason: &'static str,
    /// These three are set only for an approval, and `recipient` only for a proposal.
    pub recipient: Option<String>,
    pub purpose: Option<String>,
    pub source: Option<String>,
}

impl Event {
    pub fn allowed(&self) -> bool {
        self.reason == APPROVED
    }
}

/// The restricted reason of a denial, for the host only. The worker gets a generic one.
pub type Reason = &'static str;

struct Evidence {
    task: Option<crate::Task>,
    source: String,
    value: i64,
    observed: f64,
    reader: String,
}

#[derive(PartialEq, Eq, Hash)]
struct Finding {
    evidence: String,
    transform: Transform,
    parameter: i64,
    output: bool,
}

pub struct Declassifier {
    audit: Audit<Event>,
    policy: HashMap<Question, i64>,
    /// Source and the range its value is known to lie in. No exact value of it may be revealed.
    protected: HashMap<String, Span>,
    /// Relay and the recipient it serves.
    audiences: HashMap<String, String>,
    reuse: HashSet<Reuse>,
    evidence: HashMap<String, Evidence>,
    decisions: HashMap<String, Disclosure>,
    /// (proposer, recipient, purpose, evidence) and its one decision.
    latest: HashMap<[String; 4], String>,
    /// (audience, source) and what was delivered so far. Kept for every source, in case it is protected later.
    known: HashMap<(String, String), Span>,
    /// Source, its newest observation and the findings delivered from that moment.
    retained: HashMap<String, (f64, HashSet<Finding>)>,
}

impl Declassifier {
    pub fn new(log: Log<Event>) -> Self {
        Declassifier {
            audit: Audit::new(log),
            policy: HashMap::new(),
            protected: HashMap::new(),
            audiences: HashMap::new(),
            reuse: HashSet::new(),
            evidence: HashMap::new(),
            decisions: HashMap::new(),
            latest: HashMap::new(),
            known: HashMap::new(),
            retained: HashMap::new(),
        }
    }

    /// Replace who may tell whom what. Two parameters for one question would be ambiguous.
    pub fn policy(
        &mut self,
        rules: impl IntoIterator<Item = (Question, i64)>,
    ) -> Result<(), Refusal> {
        let mut policy = HashMap::new();
        for (rule, parameter) in rules {
            aliases([&rule.proposer, &rule.recipient, &rule.purpose, &rule.source])?;
            let itself = rule.proposer == rule.recipient;
            if itself || *policy.entry(rule).or_insert(parameter) != parameter {
                return Err(Refusal::Malformed);
            }
        }
        self.policy = policy;
        Ok(())
    }

    /// Replace the protected sources, each with the range that any recipient may already know.
    pub fn protected(
        &mut self,
        ranges: impl IntoIterator<Item = (String, (Option<i64>, Option<i64>))>,
    ) -> Result<(), Refusal> {
        let mut protected = HashMap::new();
        for (source, (low, high)) in ranges {
            aliases([&source])?;
            if low.zip(high).is_some_and(|(low, high)| low >= high) {
                return Err(Refusal::Malformed);
            }
            protected.insert(source, (low.map(i128::from), high.map(i128::from)));
        }
        self.protected = protected;
        Ok(())
    }

    /// Replace which relay serves which recipient. A recipient is not itself a relay, so there are no chains.
    pub fn audiences(&mut self, audiences: HashMap<String, String>) -> Result<(), Refusal> {
        for (relay, served) in &audiences {
            aliases([relay, served])?;
            if audiences.contains_key(served) {
                return Err(Refusal::Malformed);
            }
        }
        self.audiences = audiences;
        Ok(())
    }

    /// Replace which retained findings may answer whom.
    pub fn reuse(&mut self, reuse: HashSet<Reuse>) -> Result<(), Refusal> {
        for rule in &reuse {
            aliases([&rule.worker, &rule.purpose, &rule.source])?;
        }
        self.reuse = reuse;
        Ok(())
    }

    /// The host keeps a confidential value that this worker read. An agent never supplies one.
    pub fn record(
        &mut self,
        source: &str,
        value: i64,
        reader: &str,
        now: Option<f64>,
    ) -> Result<String, Refusal> {
        self.record_in(source, value, reader, None, now)
    }

    /// Evidence attached to a task is usable only while that task is live.
    pub fn record_in(
        &mut self,
        source: &str,
        value: i64,
        reader: &str,
        task: Option<crate::Task>,
        now: Option<f64>,
    ) -> Result<String, Refusal> {
        aliases([source, reader])?;
        let observed = usable(now).ok_or(Refusal::InvalidTime)?;
        if task.as_ref().is_some_and(|task| !task.live()) {
            self.denied(event(
                "record",
                None,
                Some(reader),
                "unknown_evidence",
                Some(observed),
            ));
            return Err(Refusal::NotPermitted);
        }
        let reference = random_hex::<12>()?;
        let evidence = Evidence {
            task,
            source: source.into(),
            value,
            observed,
            reader: reader.into(),
        };
        self.evidence.insert(reference.clone(), evidence);
        Ok(reference)
    }

    /// Withdraw evidence, with every finding that rests on it.
    pub fn forget(&mut self, reference: &str) {
        self.evidence.remove(reference);
        self.retained.retain(|_, (_, findings)| {
            findings.retain(|finding| finding.evidence != reference);
            !findings.is_empty()
        });
    }

    /// Record a call that the host turned away before any rule: its channel proved no caller, or the message has
    /// the wrong shape.
    pub fn refuse(&mut self, phase: &'static str, worker: Option<&str>, now: Option<f64>) {
        let reason = match worker {
            None => "unverified",
            Some(_) => "malformed_request",
        };
        self.denied(event(phase, None, worker, reason, usable(now)));
    }

    /// Approve an answer only if policy allows it and its text is exactly what the host computes. Returns the
    /// decision that its recipient can collect.
    pub fn propose(
        &mut self,
        worker: &str,
        ask: Proposal<'_>,
        now: Option<f64>,
    ) -> Result<String, Reason> {
        let ended: Vec<_> = self
            .evidence
            .iter()
            .filter(|(_, evidence)| evidence.task.as_ref().is_some_and(|task| !task.live()))
            .map(|(reference, _)| reference.clone())
            .collect();
        for reference in ended {
            self.forget(&reference);
        }
        let now = usable(now);
        let asked = [worker, ask.recipient, ask.purpose, ask.evidence].map(String::from);
        let judged = self.judge(worker, ask, &asked, now).and_then(|held| {
            let reference = random_hex::<12>().map_err(|_| "authority_unavailable")?;
            Ok((reference, held))
        });
        let (reference, held) = match judged {
            Ok(approved) => approved,
            Err(reason) => {
                return Err(self.denied(event("propose", None, Some(worker), reason, now)))
            }
        };
        self.granted(Event {
            recipient: Some(held.question.recipient.clone()),
            purpose: Some(held.question.purpose.clone()),
            source: Some(held.question.source.clone()),
            ..event("propose", Some(&reference), Some(worker), APPROVED, now)
        })?;
        if let Some(replaced) = self.latest.insert(asked, reference.clone()) {
            self.decisions.remove(&replaced);
        }
        self.decisions.insert(reference.clone(), held);
        Ok(reference)
    }

    fn judge(
        &mut self,
        worker: &str,
        ask: Proposal<'_>,
        asked: &[String; 4],
        now: Option<f64>,
    ) -> Result<Disclosure, Reason> {
        let now = now.ok_or("invalid_time")?;
        // Checked before the evidence, so others learn nothing about it.
        let transform = Transform::named(ask.transform)
            .filter(|transform| {
                self.policy.keys().any(|rule| {
                    rule.transform == *transform
                        && rule.proposer == worker
                        && rule.recipient == ask.recipient
                        && rule.purpose == ask.purpose
                })
            })
            .ok_or("not_permitted")?;
        // Only the worker that read the value may propose from it.
        let evidence = self.evidence.get(ask.evidence);
        let evidence = evidence
            .filter(|evidence| evidence.reader == worker)
            .ok_or("unknown_evidence")?;
        let question = Question {
            proposer: worker.into(),
            recipient: ask.recipient.into(),
            purpose: ask.purpose.into(),
            source: evidence.source.clone(),
            transform,
        };
        // Policy names the source, so other evidence never fits.
        let parameter = *self.policy.get(&question).ok_or("not_permitted")?;
        if now - evidence.observed > MAX_AGE {
            return Err("stale_evidence");
        }
        let latest = self.latest.get(asked);
        let latest = latest.and_then(|reference| self.decisions.get(reference));
        if latest.is_some_and(|held| held.state == Standing::Approved && now < held.deadline) {
            return Err("already_decided");
        }
        let output = transform.answer(evidence.value, parameter);
        // Exact text only: a label, an added count or another encoding never passes.
        if ask.output != if output { "true" } else { "false" } {
            return Err("output_mismatch");
        }
        if self.pins(
            &question.source,
            transform,
            ask.recipient,
            parameter,
            now,
            None,
        ) {
            return Err("inference_limit");
        }
        Ok(Disclosure {
            question,
            parameter,
            evidence: ask.evidence.into(),
            output,
            deadline: now + LIFETIME,
            state: Standing::Approved,
        })
    }

    /// Give the bound recipient its answer once, after every check passes again. `release` is the host's own last
    /// check, asked only when everything else allows it. A failed check withholds the answer for good. An answer
    /// whose record is refused was not delivered and still waits.
    pub fn collect(
        &mut self,
        worker: &str,
        reference: &str,
        now: Option<f64>,
        release: impl FnOnce(&Disclosure) -> bool,
    ) -> Result<Delivery, Reason> {
        let ended: Vec<_> = self
            .evidence
            .iter()
            .filter(|(_, evidence)| evidence.task.as_ref().is_some_and(|task| !task.live()))
            .map(|(reference, _)| reference.clone())
            .collect();
        for reference in ended {
            self.forget(&reference);
        }
        let now = usable(now);
        let held = self.decisions.get(reference).cloned();
        let named = held.as_ref().map(|_| reference);
        let told = |reason| event("collect", named, Some(worker), reason, now);
        let open = held.ok_or("unknown_decision").and_then(|held| {
            // Another worker can neither learn about nor spoil someone else's decision.
            if held.question.recipient != worker {
                return Err("not_recipient");
            }
            match held.state {
                Standing::Approved => Ok(held),
                Standing::Collected => Err("already_collected"),
                Standing::Expired => Err("expired"),
                Standing::Withheld => Err("withheld"),
            }
        });
        let held = match open {
            Ok(held) => held,
            Err(reason) => return Err(self.denied(told(reason))),
        };
        let observed = match self.deliverable(reference, &held, now, release) {
            Ok(observed) => observed,
            Err(reason) => {
                self.leave(
                    reference,
                    match reason {
                        "expired" => Standing::Expired,
                        _ => Standing::Withheld,
                    },
                );
                self.audit.owe(told(reason));
                self.audit.settled();
                return Err(reason);
            }
        };
        self.granted(told(APPROVED))?;
        self.leave(reference, Standing::Collected);
        self.learn(
            worker,
            &held.question.source,
            held.question.transform,
            held.parameter,
            held.output,
        );
        self.retain(&held, observed);
        Ok(Delivery {
            disclosure: held,
            observed,
        })
    }

    /// When the value was read, if every rule still lets this answer go.
    fn deliverable(
        &mut self,
        reference: &str,
        held: &Disclosure,
        now: Option<f64>,
        release: impl FnOnce(&Disclosure) -> bool,
    ) -> Result<f64, Reason> {
        let now = now.ok_or("invalid_time")?;
        if now >= held.deadline {
            return Err("expired");
        }
        if self.policy.get(&held.question) != Some(&held.parameter) {
            return Err("not_permitted");
        }
        let evidence = self.evidence.get(&held.evidence);
        let observed = evidence.ok_or("unknown_evidence")?.observed;
        if now - observed > MAX_AGE {
            return Err("stale_evidence");
        }
        // With current policy, and everything delivered since.
        let question = &held.question;
        if self.pins(
            &question.source,
            question.transform,
            &question.recipient,
            held.parameter,
            now,
            Some(reference),
        ) {
            return Err("inference_limit");
        }
        if !release(held) {
            return Err("release_refused");
        }
        // The task that the evidence belongs to can end while the host's own check runs.
        let ended = |read: &Evidence| read.task.as_ref().is_some_and(|task| !task.live());
        if self.evidence.get(&held.evidence).is_none_or(ended) {
            return Err("unknown_evidence");
        }
        Ok(observed)
    }

    /// Answer from a retained finding, if policy lets this worker reuse it for this purpose. Returns the answer
    /// and when its value was read.
    pub fn recall(
        &mut self,
        worker: &str,
        source: &str,
        transform: &str,
        threshold: i64,
        purpose: &str,
        now: Option<f64>,
    ) -> Result<(bool, f64), Reason> {
        let ended: Vec<_> = self
            .evidence
            .iter()
            .filter(|(_, evidence)| evidence.task.as_ref().is_some_and(|task| !task.live()))
            .map(|(reference, _)| reference.clone())
            .collect();
        for reference in ended {
            self.forget(&reference);
        }
        let now = usable(now);
        let asked = Transform::named(transform).map(|transform| Reuse {
            worker: worker.into(),
            purpose: purpose.into(),
            source: source.into(),
            transform,
            threshold,
        });
        let (asked, output, observed) = match self.find(asked, now) {
            Ok(found) => found,
            Err(reason) => {
                return Err(self.denied(event("recall", None, Some(worker), reason, now)))
            }
        };
        self.granted(Event {
            purpose: Some(purpose.into()),
            source: Some(source.into()),
            ..event("recall", None, Some(worker), APPROVED, now)
        })?;
        self.learn(worker, source, asked.transform, threshold, output);
        Ok((output, observed))
    }

    fn find(
        &mut self,
        asked: Option<Reuse>,
        now: Option<f64>,
    ) -> Result<(Reuse, bool, f64), Reason> {
        let now = now.ok_or("invalid_time")?;
        // Checked before the findings, so others learn nothing about them.
        let asked = asked.filter(|asked| self.reuse.contains(asked));
        let asked = asked.ok_or("not_permitted")?;
        // Judged before any finding is read, so it reveals none.
        if self.pins(
            &asked.source,
            asked.transform,
            &asked.worker,
            asked.threshold,
            now,
            None,
        ) {
            return Err("inference_limit");
        }
        let (observed, findings) = self.retained.get(&asked.source).ok_or("not_established")?;
        let mut answers = findings
            .iter()
            .filter(|known| {
                known.transform == asked.transform
                    && known
                        .transform
                        .settles(known.parameter, known.output, asked.threshold)
            })
            .map(|known| known.output);
        // No finding, or findings from one moment that disagree.
        let output = answers.next().ok_or("not_established")?;
        if answers.any(|other| other != output) {
            return Err("not_established");
        }
        if now - observed > MAX_AGE {
            return Err("stale_evidence");
        }
        Ok((asked, output, *observed))
    }

    /// Could either answer, with what the audience has or may still receive, pin or contradict a protected value?
    /// Judged on the question alone, so whether the host answers never depends on the value.
    fn pins(
        &mut self,
        source: &str,
        transform: Transform,
        recipient: &str,
        parameter: i64,
        now: f64,
        skip: Option<&str>,
    ) -> bool {
        let Some(range) = self.protected.get(source) else {
            return false;
        };
        for held in self.decisions.values_mut() {
            if held.state == Standing::Approved && now >= held.deadline {
                held.state = Standing::Expired; // Final, so a clock that steps back cannot revive it.
            }
        }
        let audience = self.audience(recipient);
        let known = self.known.get(&(audience.into(), source.into()));
        let mut span = known.map_or(*range, |known| intersect(*known, *range));
        for (reference, held) in &self.decisions {
            let question = &held.question;
            if held.state == Standing::Approved
                && Some(reference.as_str()) != skip
                && question.source == source
                && self.audience(&question.recipient) == audience
            {
                let waiting = question.transform.leaves(held.parameter, held.output);
                span = intersect(span, waiting);
            }
        }
        [true, false].into_iter().any(|answer| {
            let (low, high) = intersect(span, transform.leaves(parameter, answer));
            low.zip(high).is_some_and(|(low, high)| low >= high)
        })
    }

    /// Count a delivered answer against its audience. A later change of relays cannot reset it.
    fn learn(
        &mut self,
        worker: &str,
        source: &str,
        transform: Transform,
        parameter: i64,
        output: bool,
    ) {
        let key = (self.audience(worker).into(), source.into());
        let known = self.known.entry(key).or_insert((None, None));
        *known = intersect(*known, transform.leaves(parameter, output));
    }

    /// Keep a delivered finding for later, whatever happens to its workers. Only the newest observation of a
    /// source answers, so an older one cannot outvote a change.
    fn retain(&mut self, held: &Disclosure, observed: f64) {
        let kept = self.retained.entry(held.question.source.clone());
        let kept = kept.or_insert((observed, HashSet::new()));
        if observed > kept.0 {
            *kept = (observed, HashSet::new());
        }
        if observed == kept.0 {
            kept.1.insert(Finding {
                evidence: held.evidence.clone(),
                transform: held.question.transform,
                parameter: held.parameter,
                output: held.output,
            });
        }
    }

    fn audience<'a>(&'a self, recipient: &'a str) -> &'a str {
        self.audiences
            .get(recipient)
            .map_or(recipient, |served| served)
    }

    fn leave(&mut self, reference: &str, state: Standing) {
        if let Some(held) = self.decisions.get_mut(reference) {
            held.state = state;
        }
    }

    /// A denial holds whether or not the log takes its record.
    fn denied(&mut self, event: Event) -> Reason {
        self.audit.written(&event);
        event.reason
    }

    /// What discloses waits for its record.
    fn granted(&mut self, event: Event) -> Result<(), Reason> {
        let written = self.audit.written(&event);
        written.then_some(()).ok_or("unrecorded")
    }
}

fn event(
    phase: &'static str,
    decision: Option<&str>,
    worker: Option<&str>,
    reason: Reason,
    time: Option<f64>,
) -> Event {
    Event {
        time,
        decision: decision.map(Into::into),
        principal: worker.map(Into::into),
        phase,
        reason,
        recipient: None,
        purpose: None,
        source: None,
    }
}

/// A reading that still counts whole seconds. Past 2^53 a float skips some, so an old value could pass as fresh.
fn usable(now: Option<f64>) -> Option<f64> {
    now.filter(|now| now.abs() < 9_007_199_254_740_992.0)
}

fn aliases<const N: usize>(names: [&str; N]) -> Result<(), Refusal> {
    let valid = names.into_iter().all(valid_alias);
    valid.then_some(()).ok_or(Refusal::Malformed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Mutex, PoisonError};

    type Book = Arc<Mutex<(bool, Vec<Event>)>>;

    fn gate() -> (Declassifier, Book) {
        let book = Book::default();
        let kept = Arc::clone(&book);
        let mut gate = Declassifier::new(Box::new(move |event| {
            let mut book = kept.lock().unwrap_or_else(PoisonError::into_inner);
            if !book.0 {
                book.1.push(event.clone());
            }
            !book.0
        }));
        let rule = |proposer: &str, recipient: &str, parameter| {
            let question = Question {
                proposer: proposer.into(),
                recipient: recipient.into(),
                purpose: "terms".into(),
                source: "credit".into(),
                transform: Transform::AtLeast,
            };
            (question, parameter)
        };
        assert!(gate
            .policy([rule("finance", "sales", 3), rule("audit", "relay", 4)])
            .is_ok());
        (gate, book)
    }

    fn refuses(book: &Book, refuses: bool) {
        book.lock().unwrap_or_else(PoisonError::into_inner).0 = refuses;
    }

    fn told(book: &Book) -> Vec<Reason> {
        let book = book.lock().unwrap_or_else(PoisonError::into_inner);
        book.1.iter().map(|event| event.reason).collect()
    }

    fn ask<'a>(evidence: &'a str, recipient: &'a str, output: &'a str) -> Proposal<'a> {
        Proposal {
            evidence,
            transform: "at-least",
            recipient,
            purpose: "terms",
            output,
        }
    }

    fn evidence(gate: &mut Declassifier, reader: &str) -> String {
        gate.record("credit", 3, reader, Some(0.0)).ok().unwrap()
    }

    #[test]
    fn the_recipient_gets_one_answer_and_the_host_checks_last() {
        let (mut gate, book) = gate();
        let read = evidence(&mut gate, "finance");
        let decision = gate.propose("finance", ask(&read, "sales", "true"), Some(1.0));
        let decision = decision.unwrap();
        let wrong = gate.collect("audit", &decision, Some(2.0), |_| panic!("asked"));
        assert_eq!(wrong.err(), Some("not_recipient"));
        let answer = gate.collect("sales", &decision, Some(2.0), |held| held.output);
        assert!(answer.is_ok_and(|answer| answer.disclosure.output && answer.observed == 0.0));
        let again = gate.collect("sales", &decision, Some(2.0), |_| panic!("asked"));
        assert_eq!(again.err(), Some("already_collected"));
        assert_eq!(
            told(&book),
            ["approved", "not_recipient", "approved", "already_collected"]
        );
    }

    #[test]
    fn a_relay_and_its_recipient_cannot_pin_a_protected_value_together() {
        for relayed in [true, false] {
            let (mut gate, _) = gate();
            assert!(gate.protected([("credit".into(), (Some(0), None))]).is_ok());
            if relayed {
                let serves = HashMap::from([("relay".into(), "sales".into())]);
                assert!(gate.audiences(serves).is_ok());
            }
            let (one, two) = (evidence(&mut gate, "finance"), evidence(&mut gate, "audit"));
            let first = gate.propose("finance", ask(&one, "sales", "true"), Some(1.0));
            assert!(first.is_ok());
            // It still waits for sales, and "not at least four" would leave only three.
            let second = gate.propose("audit", ask(&two, "relay", "false"), Some(1.0));
            assert_eq!(second.err(), relayed.then_some("inference_limit"));
        }
    }

    #[test]
    fn an_answer_waits_for_its_record_and_an_ending_does_not() {
        let (mut gate, book) = gate();
        let read = evidence(&mut gate, "finance");
        refuses(&book, true);
        let refused = gate.propose("finance", ask(&read, "sales", "true"), Some(0.0));
        assert_eq!(refused, Err("unrecorded"));
        refuses(&book, false);
        let decision = gate.propose("finance", ask(&read, "sales", "true"), Some(0.0));
        let decision = decision.unwrap();
        refuses(&book, true);
        let refused = gate.collect("sales", &decision, Some(1.0), |_| true);
        assert_eq!(refused.err(), Some("unrecorded"));
        let refused = gate.collect("sales", &decision, Some(1.0), |_| false);
        assert_eq!(refused.err(), Some("release_refused"));
        refuses(&book, false);
        let late = gate.collect("sales", &decision, Some(1.0), |_| true);
        assert_eq!(late.err(), Some("withheld"));
        assert_eq!(told(&book), ["approved", "release_refused", "withheld"]);
    }

    fn approved(gate: &mut Declassifier) -> String {
        let read = evidence(gate, "finance");
        let decision = gate.propose("finance", ask(&read, "sales", "true"), Some(0.0));
        decision.unwrap()
    }

    #[test]
    fn only_the_reader_of_a_value_proposes_from_it() {
        let (mut gate, book) = gate();
        let read = evidence(&mut gate, "audit");
        let other = gate.propose("finance", ask(&read, "sales", "true"), Some(0.0));
        assert_eq!(other, Err("unknown_evidence"));
        assert_eq!(told(&book), ["unknown_evidence"]);
    }

    #[test]
    fn a_collection_asks_the_policy_and_the_limit_of_that_moment() {
        for limited in [false, true] {
            let (mut gate, book) = gate();
            let decision = approved(&mut gate);
            let reason = if limited {
                // Protected since the approval: "not at least three" would now leave only two.
                assert!(gate.protected([("credit".into(), (Some(2), None))]).is_ok());
                "inference_limit"
            } else {
                assert!(gate.policy([]).is_ok());
                "not_permitted"
            };
            let late = gate.collect("sales", &decision, Some(1.0), |_| panic!("asked"));
            assert_eq!(late.err(), Some(reason));
            assert_eq!(told(&book), ["approved", reason]);
        }
    }

    #[test]
    fn evidence_that_grows_too_old_before_the_collection_withholds_the_answer() {
        let (mut gate, book) = gate();
        let read = evidence(&mut gate, "finance");
        let decision = gate.propose("finance", ask(&read, "sales", "true"), Some(MAX_AGE));
        let late = gate.collect("sales", &decision.unwrap(), Some(MAX_AGE + 1.0), |_| {
            panic!("asked")
        });
        assert_eq!(late.err(), Some("stale_evidence"));
        assert_eq!(told(&book), ["approved", "stale_evidence"]);
    }

    #[test]
    fn an_expired_answer_stays_expired_when_the_clock_steps_back() {
        for judged in [false, true] {
            let (mut gate, _) = gate();
            assert!(gate.protected([("credit".into(), (Some(0), None))]).is_ok());
            let decision = approved(&mut gate);
            if judged {
                // Another proposal about the protected value is judged at the deadline.
                let other = evidence(&mut gate, "audit");
                let _ = gate.propose("audit", ask(&other, "relay", "false"), Some(60.0));
            } else {
                let late = gate.collect("sales", &decision, Some(60.0), |_| panic!("asked"));
                assert_eq!(late.err(), Some("expired"));
            }
            let back = gate.collect("sales", &decision, Some(1.0), |_| panic!("asked"));
            assert_eq!(back.err(), Some("expired"));
        }
    }

    #[test]
    fn a_finding_answers_again_until_it_is_stale_or_its_evidence_is_withdrawn() {
        let (mut gate, book) = gate();
        let read = evidence(&mut gate, "finance");
        let decision = gate.propose("finance", ask(&read, "sales", "true"), Some(0.0));
        let delivered = gate.collect("sales", &decision.unwrap(), Some(1.0), |_| true);
        assert!(delivered.is_ok());
        let again = Reuse {
            worker: "sales".into(),
            purpose: "terms".into(),
            source: "credit".into(),
            transform: Transform::AtLeast,
            threshold: 3,
        };
        assert!(gate.reuse(HashSet::from([again])).is_ok());
        let recall = |gate: &mut Declassifier, now| {
            gate.recall("sales", "credit", "at-least", 3, "terms", Some(now))
        };
        refuses(&book, true);
        assert_eq!(recall(&mut gate, 300.0), Err("unrecorded")); // No answer before its record.
        refuses(&book, false);
        assert_eq!(recall(&mut gate, 300.0), Ok((true, 0.0)));
        assert_eq!(recall(&mut gate, 301.0), Err("stale_evidence"));
        gate.forget(&read);
        assert_eq!(recall(&mut gate, 300.0), Err("not_established"));
        let reasons = told(&book);
        assert_eq!(reasons[3..], ["stale_evidence", "not_established"]);
    }

    #[test]
    fn a_clock_too_large_to_count_seconds_is_no_clock() {
        let (mut gate, book) = gate();
        let read = evidence(&mut gate, "finance");
        let large = Some(9_007_199_254_740_992.0);
        let recorded = gate.record("credit", 3, "finance", large);
        assert_eq!(recorded, Err(Refusal::InvalidTime));
        let refused = gate.propose("finance", ask(&read, "sales", "true"), large);
        assert_eq!(refused, Err("invalid_time"));
        let book = book.lock().unwrap_or_else(PoisonError::into_inner);
        assert_eq!(book.1[0].time, None);
    }

    #[test]
    fn the_smallest_parameter_overflows_nothing() {
        let least = Transform::AtLeast.leaves(i64::MIN, false);
        assert_eq!(least, (None, Some(i128::from(i64::MIN) - 1)));
    }
}
