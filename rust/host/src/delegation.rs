//! An allowance to delegate, one level deep. An owner lets one worker ask for grants for others within fixed bounds,
//! and its holder can never use it. Every grant under it is an ordinary approval that the host decides afresh. It
//! draws on the reads of the allowance and stops with it.

use super::*;

/// How an approval takes part in a delegation, fixed when it was approved.
#[derive(Clone, PartialEq)]
pub(crate) enum Link {
    /// Its worker may ask for this many grants for these workers.
    Allows {
        recipients: BTreeSet<String>,
        grants: i64,
    },
    /// It was issued under the approval with this number and public reference.
    Under { above: u64, reference: String },
}

/// One grant under an allowance, as the trusted host sees it.
pub struct Delegated {
    pub handle: String,
    pub reference: String,
    /// The public reference of the allowance.
    pub upstream: String,
    pub worker: String,
}

impl Approval {
    pub(crate) fn above(&self) -> Option<u64> {
        match self.link {
            Some(Link::Under { above, .. }) => Some(above),
            _ => None,
        }
    }

    pub(crate) fn upstream(&self) -> Option<&String> {
        match &self.link {
            Some(Link::Under { reference, .. }) => Some(reference),
            _ => None,
        }
    }

    pub(crate) fn allows(&self) -> bool {
        matches!(self.link, Some(Link::Allows { .. }))
    }
}

impl Host {
    /// The owner lets `request.worker` ask for grants of this action on this resource, for these recipients only. Its
    /// reads, duration and task bound them all together. The owner may allow only what it could approve itself.
    pub fn allow_delegation(
        &mut self,
        owner: &str,
        request: Request,
        task: Task,
        recipients: BTreeSet<String>,
        grants: i64,
        now: Option<f64>,
    ) -> Result<Receipt, Refusal> {
        // Nobody approves for itself (PFL-027). A grant without a definition binds no route.
        let apart = request.worker != owner
            && !recipients.contains(owner)
            && !recipients.contains(&request.worker);
        let bounded = request.reads.is_some() && request.capability.is_some() && grants >= 1;
        if !apart || !bounded || recipients.is_empty() {
            return Err(Refusal::Malformed);
        }
        let link = Link::Allows { recipients, grants };
        self.grant(owner, None, false, request, Some(task), Some(link), || now)
    }

    /// The holder of an allowance asks for one grant for `asked.worker`. It gets only the public reference, and one
    /// denial whatever was wrong.
    pub fn delegate(
        &mut self,
        worker: &str,
        handle: &str,
        asked: Request,
        request_id: &str,
        now: Option<f64>,
    ) -> Result<String, Refusal> {
        const PHASE: &str = "delegate";
        let target = self.known(&asked.resource);
        let before = self.state(handle);
        let granted = self
            .delegable(worker, handle, &asked, now)
            .and_then(|above| self.issue_under(above, asked, now));
        let ended = self.state(handle) != before;
        let (held, reason) = match &granted {
            Ok(receipt) => (self.held(&receipt.handle), APPROVED),
            Err(reason) => (self.held(handle), *reason),
        };
        let event = Event {
            requested_resource: target,
            ..called(request_id.into(), held, worker, PHASE, reason, now)
        };
        if let (true, Some(serial), Some(now)) = (ended, self.handles.get(handle).copied(), now) {
            self.audit.owe(event);
            self.fell(serial, worker, now);
            self.audit.settled();
            return Err(Refusal::NotPermitted);
        }
        // The grant stands. If this record is refused, the same key gets the same reference later.
        let recorded = self.recorded(&event);
        let receipt = granted.map_err(|_| Refusal::NotPermitted)?;
        recorded.map(|()| receipt.reference)
    }

    /// The number of the live allowance that covers this request, or why there is none. A due expiry becomes final,
    /// but only for the worker that holds the allowance.
    fn delegable(
        &mut self,
        worker: &str,
        handle: &str,
        asked: &Request,
        now: Option<f64>,
    ) -> Result<u64, &'static str> {
        const UNKNOWN: &str = "unknown_assignment";
        let serial = *self.handles.get(handle).ok_or(UNKNOWN)?;
        let held = self.approvals.get_mut(&serial).ok_or(UNKNOWN)?;
        if held.request.worker != worker {
            return Err("wrong_worker");
        }
        let now = finite(now).ok_or("clock_unavailable")?;
        let Some(Link::Allows { recipients, .. }) = &held.link else {
            return Err("not_delegable");
        };
        if open(held.state) && now >= held.receipt.deadline {
            held.state = State::Expired;
        }
        if held.state != State::Active {
            return Err(name(held.state));
        }
        if held.stopped() {
            return Err(name(State::Cancelled));
        }
        if held.stopping > 0 {
            return Err(Denied::Unavailable.reason());
        }
        if !recipients.contains(&asked.worker) {
            return Err("wrong_recipient");
        }
        let own = &held.request;
        if (&asked.action, &asked.resource, &asked.capability)
            != (&own.action, &own.resource, &own.capability)
            || asked.adapter.is_some() && asked.adapter != held.receipt.adapter
        {
            return Err("outside_assignment");
        }
        Ok(serial)
    }

    /// Approve the grant for the owner under a key of the host's own, as for any worker's request. The task, the
    /// route and the name of the effect come from the allowance.
    fn issue_under(
        &mut self,
        above: u64,
        asked: Request,
        now: Option<f64>,
    ) -> Result<Receipt, &'static str> {
        const DENIED: &str = "approval_denied";
        let held = self.approvals.get(&above).ok_or(DENIED)?;
        let (owner, delegator) = (held.owner.clone(), held.request.worker.clone());
        let (task, reference) = (held.task.clone(), held.receipt.reference.clone());
        let named = (owner.clone(), delegator.clone(), asked.request_key.clone());
        let key = match self.asked.keys.get(&named) {
            Some(key) => key.clone(),
            None => format!("w{}", random_hex::<24>().map_err(|_| DENIED)?),
        };
        let request = Request {
            request_key: key.clone(),
            adapter: held.receipt.adapter.clone(),
            effect: held.request.effect.clone(),
            ..asked
        };
        let link = Some(Link::Under { above, reference });
        let receipt = self
            .grant(&owner, Some(&delegator), true, request, task, link, || now)
            .map_err(|_| DENIED)?;
        self.asked.keys.insert(named, key);
        Ok(receipt)
    }

    /// Refuse a grant that outlives its allowance, exceeds its number of grants or does not fit what is left of its
    /// reads. An open grant holds its whole limit and an ended one what it spent. As for a pool, a due expiry becomes
    /// final first.
    pub(crate) fn allot(
        &mut self,
        above: u64,
        reads: Option<i64>,
        deadline: f64,
        now: f64,
    ) -> Result<(), Refusal> {
        let (mut drawn, mut issued) = (reads.ok_or(Refusal::Malformed)?, 1);
        for held in self.approvals.values_mut() {
            if held.above() != Some(above) {
                continue;
            }
            if open(held.state) && now >= held.receipt.deadline {
                held.state = State::Expired;
                let expired = event(Some(held), &held.owner, "expired", APPROVED, Some(now));
                self.audit.owe(expired);
            }
            issued += 1;
            drawn += match held.request.reads {
                Some(limit) if open(held.state) => limit,
                _ => held.charges,
            };
        }
        self.audit.settled();
        let held = self.approvals.get(&above).ok_or(Refusal::NotPermitted)?;
        let Some(Link::Allows { grants, .. }) = held.link else {
            return Err(Refusal::NotPermitted);
        };
        let within = deadline <= held.receipt.deadline;
        let fits = held.request.reads.is_some_and(|reads| drawn <= reads);
        (within && fits && issued <= grants)
            .then_some(())
            .ok_or(Refusal::NotPermitted)
    }

    /// The live flag of a new approval in a delegation. An allowance has its own below its task, and each grant under
    /// it shares that one.
    pub(crate) fn flag(
        &self,
        owner: &str,
        task: Option<&Task>,
        link: Option<&Link>,
    ) -> Result<Option<Task>, Refusal> {
        match link {
            None => Ok(None),
            Some(Link::Allows { .. }) => {
                let task = task.ok_or(Refusal::Malformed)?;
                Task::under(owner.into(), task).map(Some)
            }
            Some(Link::Under { above, .. }) => {
                let held = self.approvals.get(above);
                Ok(held.and_then(|held| held.branch.clone()))
            }
        }
    }

    /// Stop everything under this allowance at once, before its ending waits for a write or reads the clock. No flag
    /// comes back, so an ending that is then refused leaves the branch stopped. The end of one grant stops no other.
    pub(crate) fn sever(&self, handle: &str, may: impl Fn(&Approval) -> bool) {
        let held = self.held(handle).filter(|held| held.allows() && may(held));
        if let Some((held, branch)) = held.and_then(|held| Some((held, held.branch.as_ref()?))) {
            let _ = branch.stop(&held.owner);
        }
    }

    /// An approval and every grant under it.
    pub(crate) fn branch(&self, serial: u64) -> HashSet<u64> {
        let held = self.approvals.iter();
        let under = held.filter(|(_, held)| held.above() == Some(serial));
        under.map(|(own, _)| *own).chain([serial]).collect()
    }

    /// The allowance has ended, so every open grant under it ends too, each with a record of its own.
    pub(crate) fn fell(&mut self, serial: u64, principal: &str, now: f64) {
        for held in self.approvals.values_mut() {
            if held.above() == Some(serial) && open(held.state) {
                held.state = if now >= held.receipt.deadline {
                    State::Expired
                } else {
                    State::Cancelled
                };
                let ended = event(Some(held), principal, name(held.state), APPROVED, Some(now));
                self.audit.owe(ended);
            }
        }
    }

    /// Every grant issued under an allowance of this owner, oldest first. The trusted host gives each worker its
    /// handle, and the owner ends one alone with it.
    pub fn delegated(&self, owner: &str) -> Vec<Delegated> {
        let held = self.approvals.values().filter(|held| held.owner == owner);
        held.filter_map(|held| {
            Some(Delegated {
                handle: held.receipt.handle.clone(),
                reference: held.receipt.reference.clone(),
                upstream: held.upstream()?.clone(),
                worker: held.request.worker.clone(),
            })
        })
        .collect()
    }
}
