//! Access a worker asks for: under a preapproval, or by making its case to an owner. Every grant goes through
//! `Host::approve`, so current policy decides it. The worker learns only whether it got a handle.

use super::*;

/// The most characters in one question.
const QUESTION: usize = 200;
/// The most references one worker may hold, so it cannot flood owners or the host.
const REFERENCES: usize = 32;

/// What an owner offers for one read assignment.
#[derive(Clone, PartialEq)]
pub struct Terms {
    pub owner: String,
    pub duration: i64,
    pub reads: Option<i64>,
}

/// An open case as its owner sees it. Workers never see this.
#[derive(Clone, PartialEq)]
pub struct Case {
    pub reference: String,
    pub worker: String,
    pub resource: String,
    pub question: String,
}

enum Answer {
    Pending,
    Offered(Terms),
    /// The worker's request key and the host's own key for the one assignment it got.
    Accepted(Terms, String, String),
}

#[derive(Default)]
pub(crate) struct Requests {
    /// (worker, resource) that policy approves in advance.
    preapproved: HashMap<(String, String), Terms>,
    /// (worker, resource) that got its one assignment, and the worker's request key for it.
    given: HashMap<(String, String), String>,
    /// (owner, worker, the worker's request key) and the host's own key for that approval. A worker's text never
    /// becomes a request key, so it cannot reach an approval its owner made.
    pub(crate) keys: HashMap<(String, String, String), String>,
    /// By number, so an owner reads the oldest first.
    cases: BTreeMap<u64, (Case, Answer)>,
    opened: u64,
    /// Every reference a worker holds and its case. The case carries the first one.
    pub(crate) references: HashMap<String, u64>,
}

impl Requests {
    fn case(&self, reference: &str) -> Option<&(Case, Answer)> {
        self.cases.get(self.references.get(reference)?)
    }

    /// The case an owner names by the reference it was shown.
    fn shown(&self, reference: &str) -> Option<(u64, &(Case, Answer))> {
        let number = *self.references.get(reference)?;
        let entry = self.cases.get(&number)?;
        (entry.0.reference == reference).then_some((number, entry))
    }

    fn holds(&self, worker: &str) -> usize {
        let cases = self.references.values();
        cases
            .filter_map(|number| self.cases.get(number))
            .filter(|(case, _)| case.worker == worker)
            .count()
    }
}

impl Host {
    /// Replace the preapprovals. Withdrawing one stops every later issue under it and clears its issue record, so
    /// granting it again allows one more assignment.
    pub fn preapprove(&mut self, policy: HashMap<(String, String), Terms>) -> Result<(), Refusal> {
        let bounded = |((worker, resource), terms): (&(String, String), &Terms)| {
            !terms.owner.is_empty()
                && terms.reads.is_some()
                && well_formed(&read(worker, resource, terms, "check".into()))
        };
        if !policy.iter().all(bounded) {
            return Err(Refusal::Malformed);
        }
        self.asked.given.retain(|pair, _| policy.contains_key(pair));
        self.asked.preapproved = policy;
        Ok(())
    }

    /// The worker asks under its preapproval and gets a handle. One preapproval issues one assignment: a new key
    /// cannot chain deadlines or drain the pools. `worker` is empty when its channel proved none.
    pub fn request(
        &mut self,
        worker: &str,
        resource: &str,
        request_key: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> Result<String, Refusal> {
        const PHASE: &str = "request";
        let pair = (worker.to_string(), resource.to_string());
        let target = Some(resource);
        let Some(terms) = self.asked.preapproved.get(&pair).cloned() else {
            return Err(self.withheld(PHASE, "not_preapproved", worker, target, request_id, now));
        };
        if self
            .asked
            .given
            .get(&pair)
            .is_some_and(|key| key != request_key)
        {
            return Err(self.withheld(PHASE, "already_issued", worker, target, request_id, now));
        }
        let named = (terms.owner.clone(), worker.into(), request_key.into());
        let key = self.asked.keys.get(&named).cloned();
        let Ok((receipt, key)) = self.issue(worker, resource, &terms, key, now) else {
            return Err(self.withheld(PHASE, "approval_denied", worker, target, request_id, now));
        };
        self.asked.keys.insert(named, key);
        self.asked.given.insert(pair, request_key.into());
        // The assignment stands. If this record is refused, the same key gets the same handle later.
        let held = self.held(&receipt.handle);
        let event = Event {
            requested_resource: self.known(resource),
            ..called(request_id.into(), held, worker, PHASE, APPROVED, now)
        };
        self.recorded(&event)?;
        Ok(receipt.handle)
    }

    /// The worker makes its case for broader access. It grants nothing, and every call returns a fresh reference,
    /// so no reply shows whether or how an owner has answered.
    pub fn escalate(
        &mut self,
        worker: &str,
        resource: &str,
        question: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> Result<String, Refusal> {
        const PHASE: &str = "escalate";
        let target = Some(resource);
        let sized = (1..=QUESTION).contains(&question.chars().count());
        if worker.is_empty() || !valid_alias(resource) || !sized {
            let reason = if worker.is_empty() {
                "unverified"
            } else {
                "malformed_request"
            };
            return Err(self.withheld(PHASE, reason, worker, target, request_id, now));
        }
        let reference = random_hex::<12>()?;
        let ended: HashSet<u64> = self
            .asked
            .cases
            .iter()
            .filter_map(|(number, (_, answer))| {
                let Answer::Accepted(terms, _, host_key) = answer else {
                    return None;
                };
                let terminal = self
                    .requests
                    .get(&terms.owner, host_key)
                    .and_then(|serial| self.approvals.get(serial))
                    // Nothing sweeps a lapsed assignment, so its deadline ends it here. An unusable clock releases nothing.
                    .is_none_or(|held| {
                        !super::open(held.state)
                            || super::finite(now).is_some_and(|now| now >= held.deadline)
                    });
                terminal.then_some(*number)
            })
            .collect();
        self.asked.cases.retain(|number, _| !ended.contains(number));
        self.asked
            .references
            .retain(|_, number| !ended.contains(number));
        if self.asked.holds(worker) >= REFERENCES {
            // This reference names no case. Taking it reads like any unanswered one.
            self.withheld(PHASE, "limit", worker, target, request_id, now);
            return Ok(reference);
        }
        let open = self.asked.cases.iter().find(|(_, (case, answer))| {
            case.worker == worker && case.resource == resource && matches!(answer, Answer::Pending)
        });
        // Asking again joins the open case, so it adds nothing to the owner's queue.
        let number = open.map(|(number, _)| *number).unwrap_or_else(|| {
            self.asked.opened += 1;
            let case = Case {
                reference: reference.clone(),
                worker: worker.into(),
                resource: resource.into(),
                question: question.into(),
            };
            let number = self.asked.opened;
            self.asked.cases.insert(number, (case, Answer::Pending));
            number
        });
        self.asked.references.insert(reference.clone(), number);
        self.audit.owe(Event {
            requested_resource: self.known(resource),
            ..called(request_id.into(), None, worker, PHASE, "pending", now)
        });
        self.audit.settled();
        Ok(reference)
    }

    /// The open cases this owner could grant, oldest first.
    pub fn escalations(&self, owner: &str) -> Vec<Case> {
        let cases = self.asked.cases.values();
        cases
            .filter(|(case, answer)| {
                matches!(answer, Answer::Pending) && self.may_grant(owner, case)
            })
            .map(|(case, _)| case.clone())
            .collect()
    }

    /// An owner who could grant the case answers it with its own terms. It is still no grant.
    pub fn offer(
        &mut self,
        reference: &str,
        terms: Terms,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        let shown = self.asked.shown(reference);
        let (number, (case, _)) = shown
            .filter(|(_, (case, answer))| {
                matches!(answer, Answer::Pending) && self.may_grant(&terms.owner, case)
            })
            .ok_or(Refusal::NotPermitted)?;
        // Whether these terms may be granted is decided again when the worker takes them.
        if !well_formed(&read(&case.worker, &case.resource, &terms, "check".into())) {
            return Err(Refusal::Malformed);
        }
        let resource = case.resource.clone();
        self.replied(&terms.owner, "offer", &resource, now)?;
        if let Some((_, answer)) = self.asked.cases.get_mut(&number) {
            *answer = Answer::Offered(terms);
        }
        Ok(())
    }

    /// An owner who could grant the case declines it, or withdraws its own offer. The worker is not told. The case
    /// and its references are forgotten, so taking one reads as unanswered.
    pub fn decline(
        &mut self,
        owner: &str,
        reference: &str,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        let shown = self.asked.shown(reference);
        let (number, (case, _)) = shown
            .filter(|(_, (case, answer))| {
                self.may_grant(owner, case)
                    && match answer {
                        Answer::Pending => true,
                        Answer::Offered(terms) => terms.owner == owner,
                        Answer::Accepted(..) => false,
                    }
            })
            .ok_or(Refusal::NotPermitted)?;
        let resource = case.resource.clone();
        self.replied(owner, "decline", &resource, now)?;
        self.asked.cases.remove(&number);
        self.asked.references.retain(|_, named| *named != number);
        Ok(())
    }

    /// The worker takes an offer and gets a handle. A fresh approval under current policy decides, and one offer
    /// issues one assignment. Only the same key may ask again.
    pub fn take(
        &mut self,
        worker: &str,
        reference: &str,
        request_key: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> Result<String, Refusal> {
        const PHASE: &str = "take";
        let entry = self.asked.case(reference);
        let resource = entry.map(|(case, _)| case.resource.clone());
        let target = resource.as_deref();
        let open = match entry {
            Some((case, answer)) if case.worker == worker => match answer {
                Answer::Pending => Err("pending"),
                Answer::Offered(terms) => Ok((terms.clone(), None)),
                Answer::Accepted(terms, used, key) if used == request_key => {
                    Ok((terms.clone(), Some(key.clone())))
                }
                Answer::Accepted(..) => Err("already_taken"),
            },
            _ => Err("unknown_case"),
        };
        let (terms, key) = match open {
            Ok(open) => open,
            Err(reason) => {
                return Err(self.withheld(PHASE, reason, worker, target, request_id, now));
            }
        };
        let scope = target.unwrap_or_default();
        let Ok((receipt, key)) = self.issue(worker, scope, &terms, key, now) else {
            return Err(self.withheld(PHASE, "approval_denied", worker, target, request_id, now));
        };
        if !self.state(&receipt.handle).is_some_and(super::open) {
            return Err(self.withheld(PHASE, "ended", worker, target, request_id, now));
        }
        let number = self.asked.references.get(reference).copied();
        if let Some((_, answer)) = number.and_then(|number| self.asked.cases.get_mut(&number)) {
            *answer = Answer::Accepted(terms, request_key.into(), key);
        }
        // As for a request: the same key gets the same handle if this record is refused.
        let event = Event {
            requested_resource: self.known(scope),
            ..called(request_id.into(), None, worker, PHASE, APPROVED, now)
        };
        self.recorded(&event)?;
        Ok(receipt.handle)
    }

    /// Approve one read for the worker that asked, under a key of the host's own. A `key` from before is a retry.
    fn issue(
        &mut self,
        worker: &str,
        resource: &str,
        terms: &Terms,
        key: Option<String>,
        now: Option<f64>,
    ) -> Result<(Receipt, String), Refusal> {
        let key = match key {
            Some(key) => key,
            None => format!("w{}", random_hex::<24>()?),
        };
        let request = read(worker, resource, terms, key.clone());
        let receipt = self.approve(&terms.owner, Some(worker), true, request, || finite(now))?;
        Ok((receipt, key))
    }

    /// Whether policy lets this owner approve what the case asks for.
    fn may_grant(&self, owner: &str, case: &Case) -> bool {
        let scope = (owner.into(), case.worker.clone(), case.resource.clone());
        self.permissions.contains(&scope)
    }

    /// Date and record an owner's answer before it takes effect.
    fn replied(
        &mut self,
        owner: &str,
        phase: &'static str,
        resource: &str,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        let now = finite(now).ok_or(Refusal::InvalidTime)?;
        self.recorded(&Event {
            requested_resource: self.known(resource),
            ..event(None, owner, phase, APPROVED, Some(now))
        })
    }

    /// Record why the worker got nothing. Its reply never says.
    fn withheld(
        &mut self,
        phase: &'static str,
        reason: &'static str,
        worker: &str,
        target: Option<&str>,
        request_id: &str,
        now: Option<f64>,
    ) -> Refusal {
        self.audit.written(&Event {
            requested_resource: target.and_then(|resource| self.known(resource)),
            ..called(request_id.into(), None, worker, phase, reason, now)
        });
        Refusal::NotPermitted
    }
}

/// One read of this resource, returned only to the worker that asked.
pub(crate) fn read(worker: &str, resource: &str, terms: &Terms, request_key: String) -> Request {
    Request {
        worker: worker.into(),
        action: "metadata.read".into(),
        resource: resource.into(),
        recipient: worker.into(),
        duration: terms.duration,
        request_key,
        reads: terms.reads,
        capability: None,
        adapter: None,
        effect: None,
    }
}
