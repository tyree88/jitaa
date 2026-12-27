//! An allowance to delegate. An owner lets one worker ask for grants for others within fixed bounds, and its holder can
//! never use it. Every grant under it is an ordinary approval that the host decides afresh. It draws on the reads of
//! the allowance and stops with it. The owner may put one allowance under another, and that is the longest chain.

use super::*;

/// How an approval takes part in a delegation, fixed when it was approved.
#[derive(Clone, PartialEq)]
pub(crate) enum Link {
    /// Its worker may ask for this many grants for these workers. The owner may have approved it under another
    /// allowance, with this number and public reference.
    Allows {
        recipients: BTreeSet<String>,
        grants: i64,
        under: Option<(u64, String)>,
    },
    /// It was issued under the approval with this number and public reference.
    Under { above: u64, reference: String },
}

/// One grant or allowance under another allowance, as the trusted host sees it.
pub struct Delegated {
    pub handle: String,
    pub reference: String,
    /// The public reference of the allowance.
    pub upstream: String,
    pub worker: String,
}

impl Link {
    /// The number of the allowance above it. That one was there first, so no cycle can be built.
    pub(crate) fn above(&self) -> Option<u64> {
        match self {
            Link::Under { above, .. } => Some(*above),
            Link::Allows { under, .. } => under.as_ref().map(|(above, _)| *above),
        }
    }
}

impl Approval {
    pub(crate) fn above(&self) -> Option<u64> {
        self.link()?.above()
    }

    pub(crate) fn upstream(&self) -> Option<&String> {
        match self.link()? {
            Link::Under { reference, .. } => Some(reference),
            Link::Allows { under, .. } => under.as_ref().map(|(_, reference)| reference),
        }
    }

    pub(crate) fn allows(&self) -> bool {
        matches!(self.link(), Some(Link::Allows { .. }))
    }
}

impl Host {
    /// The owner lets `request.worker` ask for grants of this action on this resource, for these recipients only. Its
    /// reads, duration and task bound them all together. The owner may allow only what it could approve itself.
    /// `under` is the handle of an allowance that this one must fit in and ends with.
    #[allow(clippy::too_many_arguments)] // Each fact comes from a different party.
    pub fn allow_delegation(
        &mut self,
        owner: &str,
        under: Option<&str>,
        mut request: Request,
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
        let under = match under {
            None => None,
            Some(handle) => {
                let above = self.nested(owner, handle, &request, &task, &recipients, grants, now);
                let above = above.ok_or(Refusal::NotPermitted)?;
                let held = self.approvals.get(&above).ok_or(Refusal::NotPermitted)?;
                request.adapter = held.receipt_adapter().map(Into::into);
                Some((above, held.reference_string()))
            }
        };
        let link = Link::Allows {
            recipients,
            grants,
            under,
        };
        self.grant(owner, None, false, request, Some(task), Some(link), || now)
    }

    /// The number of the owner's live allowance that covers another one below it.
    #[allow(clippy::too_many_arguments)] // Each fact comes from a different party.
    fn nested(
        &mut self,
        owner: &str,
        handle: &str,
        asked: &Request,
        task: &Task,
        recipients: &BTreeSet<String>,
        grants: i64,
        now: Option<f64>,
    ) -> Option<u64> {
        let held = self
            .held(handle)
            .filter(|held| held.owner.as_ref() == owner)?;
        let Some(Link::Allows {
            recipients: listed,
            grants: most,
            under: None, // A third level would need every rule here to follow a longer chain.
        }) = held.link()
        else {
            return None;
        };
        let covers = recipients.is_subset(listed)
            && grants <= *most
            && held.task() == Some(task)
            && held.effect() == asked.effect.as_deref();
        let (holder, serial) = (held.worker.clone(), *self.handles.get(handle)?);
        covers.then_some(())?;
        if let Some(now) = finite(now) {
            self.lapse(serial, now);
            self.audit.settled();
        }
        // Its new holder is one of its recipients, so what the old one may ask for bounds what the owner may add.
        self.delegable(&holder, handle, asked, now).ok()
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
        let top = self.approvals.get(&self.top(serial)).ok_or(UNKNOWN)?.state;
        let held = self.approvals.get_mut(&serial).ok_or(UNKNOWN)?;
        if held.worker.as_ref() != worker {
            return Err("wrong_worker");
        }
        let now = finite(now).ok_or("clock_unavailable")?;
        if !held.allows() {
            return Err("not_delegable");
        }
        if open(held.state) && now >= held.deadline {
            held.state = State::Expired;
        }
        // The owner resumes each link alone, so the one above may still be suspended.
        for state in [held.state, top] {
            if state != State::Active {
                return Err(name(state));
            }
        }
        if held.stopped() {
            return Err(name(State::Cancelled));
        }
        if held.stopping > 0 {
            return Err(Denied::Unavailable.reason());
        }
        let Some(Link::Allows { recipients, .. }) = held.link() else {
            return Err("not_delegable");
        };
        if !recipients.contains(&asked.worker) {
            return Err("wrong_recipient");
        }
        if (
            asked.action.as_str(),
            asked.resource.as_str(),
            asked.capability.as_deref(),
        ) != (held.action_str(), held.resource.as_ref(), held.capability())
            || asked.adapter.is_some() && asked.adapter.as_deref() != held.receipt_adapter()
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
        let (owner, delegator) = (held.owner.to_string(), held.worker.to_string());
        let (task, reference) = (held.task().cloned(), held.reference_string());
        let named = (owner.clone(), delegator.clone(), asked.request_key.clone());
        let key = match self.asked.keys.get(&named) {
            Some(key) => key.clone(),
            None => format!("w{}", random_hex::<24>().map_err(|_| DENIED)?),
        };
        let request = Request {
            request_key: key.clone(),
            adapter: held.receipt_adapter().map(Into::into),
            effect: held.effect().map(Into::into),
            ..asked
        };
        let link = Some(Link::Under { above, reference });
        let receipt = self
            .grant(&owner, Some(&delegator), true, request, task, link, || now)
            .map_err(|_| DENIED)?;
        self.asked.keys.insert(named, key);
        Ok(receipt)
    }

    /// A due expiry becomes final and ends everything below it.
    fn lapse(&mut self, serial: u64, now: f64) {
        let held = self.approvals.get_mut(&serial);
        let Some(held) = held.filter(|h| open(h.state) && now >= h.deadline) else {
            return;
        };
        held.state = State::Expired;
        let owner = held.owner.clone();
        let expired = event(Some(held), &owner, "expired", APPROVED, Some(now));
        self.audit.owe(expired);
        self.fell(serial, &owner, now);
    }

    /// The first allowance of the chain that this one is in. A chain has at most two, so one step reaches it.
    pub(crate) fn top(&self, serial: u64) -> u64 {
        let held = self.approvals.get(&serial);
        held.and_then(Approval::above).unwrap_or(serial)
    }

    /// Whether the allowance may have one more grant. Everything ever issued below it counts.
    fn roomy(&self, serial: u64) -> bool {
        let link = self.approvals.get(&serial).and_then(Approval::link);
        // The branch holds the allowance itself, which stands here for the new grant.
        matches!(link, Some(Link::Allows { grants, .. }) if self.branch(serial).len() as i64 <= *grants)
    }

    /// Refuse a grant that outlives its allowance, exceeds the number of grants of one above it or does not fit what is
    /// left of its reads. An open grant holds its whole limit and an ended one what was spent in its branch. As for a
    /// pool, a due expiry becomes final first.
    pub(crate) fn allot(
        &mut self,
        above: u64,
        reads: Option<i64>,
        deadline: f64,
        now: f64,
    ) -> Result<(), Refusal> {
        let mut drawn = reads.ok_or(Refusal::Malformed)?;
        let direct = self.approvals.iter();
        let direct = direct.filter(|(_, held)| held.above() == Some(above));
        let direct: Vec<u64> = direct.map(|(serial, _)| serial).collect();
        for serial in direct {
            self.lapse(serial, now);
            let held = self.approvals.get(&serial).filter(|h| open(h.state));
            let limit = held.and_then(Approval::reads);
            drawn += limit.unwrap_or_else(|| self.spent(serial));
        }
        self.audit.settled();
        let held = self.approvals.get(&above).ok_or(Refusal::NotPermitted)?;
        let within = deadline <= held.deadline;
        let fits = held.reads().is_some_and(|reads| drawn <= reads);
        (within && fits && self.roomy(above) && self.roomy(self.top(above)))
            .then_some(())
            .ok_or(Refusal::NotPermitted)
    }

    /// The reads charged in this branch. An allowance itself spends none.
    fn spent(&self, serial: u64) -> i64 {
        let branch = self.branch(serial);
        let held = branch.iter().filter_map(|own| self.approvals.get(own));
        held.map(|held| held.charges).sum()
    }

    /// The live flag of a new approval in a delegation. An allowance has its own, below that of its task or of the
    /// allowance above it, and each grant under it shares that one.
    pub(crate) fn flag(
        &self,
        owner: &str,
        task: Option<&Task>,
        link: Option<&Link>,
    ) -> Result<Option<Task>, Refusal> {
        let above = link.and_then(Link::above);
        let above = above.and_then(|above| self.approvals.get(&above)?.branch());
        match link {
            None => Ok(None),
            Some(Link::Under { .. }) => Ok(above.cloned()),
            Some(Link::Allows { under, .. }) => {
                let parent = if under.is_some() { above } else { task };
                Task::under(owner.into(), parent.ok_or(Refusal::Malformed)?).map(Some)
            }
        }
    }

    /// Stop everything under this allowance at once, before its ending waits for a write or reads the clock. No flag
    /// comes back, so an ending that is then refused leaves the branch stopped. The end of one grant stops no other.
    pub(crate) fn sever(&self, handle: &str, may: impl Fn(&Approval) -> bool) {
        let held = self.held(handle).filter(|held| held.allows() && may(held));
        if let Some((held, branch)) = held.and_then(|held| Some((held, held.branch()?))) {
            let _ = branch.stop(&held.owner);
        }
    }

    /// An approval and everything below it, at every level.
    pub(crate) fn branch(&self, serial: u64) -> HashSet<u64> {
        let mut branch = HashSet::from([serial]);
        // Nothing is below any other approval, so its ending costs the same whatever else the host holds (PFL-263).
        if !self.approvals.get(&serial).is_some_and(Approval::allows) {
            return branch;
        }
        // What is above another has the lower number, so one pass in that order finds all of it.
        for (own, held) in self.approvals.iter() {
            if held.above().is_some_and(|above| branch.contains(&above)) {
                branch.insert(own);
            }
        }
        branch
    }

    /// The allowance has ended, so everything open below it ends too, each with a record of its own.
    pub(crate) fn fell(&mut self, serial: u64, principal: &str, now: f64) {
        let branch = self.branch(serial);
        if branch.len() == 1 {
            return; // Only the one that has ended.
        }
        for (own, held) in self.approvals.iter_mut() {
            if branch.contains(&own) && open(held.state) {
                held.state = if now >= held.deadline {
                    State::Expired
                } else {
                    State::Cancelled
                };
                let ended = event(Some(held), principal, name(held.state), APPROVED, Some(now));
                self.audit.owe(ended);
            }
        }
    }

    /// Everything below an allowance of this owner, oldest first: each grant, and each allowance that the owner put
    /// under another. The trusted host gives each worker its handle, and the owner ends one link with it.
    pub fn delegated(&self, owner: &str) -> Vec<Delegated> {
        let held = self
            .approvals
            .values()
            .filter(|held| held.owner.as_ref() == owner);
        held.filter_map(|held| {
            Some(Delegated {
                handle: held.handle_string(),
                reference: held.reference_string(),
                upstream: held.upstream()?.clone(),
                worker: held.worker.to_string(),
            })
        })
        .collect()
    }
}
