//! One specialist for each proposal an owner approves. An independent owner answers a proposal once, the approval
//! starts one worker, and that worker reads nothing until the channel it was started on is bound.

use super::*;

/// What the trusted host puts to an owner. An agent chose the resource at most.
#[derive(Clone, PartialEq)]
pub struct Proposal {
    pub requester: String,
    /// The role that policy lets an owner approve. Each run gets an alias of its own.
    pub specialist: String,
    pub resource: String,
    /// Who the finding is for.
    pub recipient: String,
}

/// An approved run. No `Debug`: the receipt holds a bearer secret.
#[derive(Clone, PartialEq)]
pub struct Commission {
    /// The alias its one worker starts under.
    pub worker: String,
    pub receipt: Receipt,
}

#[derive(Clone, Copy, PartialEq)]
enum Stage {
    Approved,
    Launched,
    /// Its worker has a private channel no other run has used.
    Claimed,
    Bound,
    /// The start failed. This approval starts nothing again.
    Failed,
}

type Answer = (Proposal, bool, i64);

#[derive(Default)]
pub(crate) struct Commissions {
    /// (owner, request key), what the owner answered, and the run if it approved.
    answers: HashMap<(String, String), (Answer, Option<Commission>)>,
    /// How far the run of an approval has come, by the approval's number.
    stages: HashMap<u64, Stage>,
    /// Every private channel a run has claimed. The host names each one once.
    channels: HashSet<String>,
}

impl Host {
    /// The owner answers one proposal, once per request key. The same answer again returns the same run, and a
    /// different one conflicts. Time starts at the approval, so a slow start spends it.
    pub fn commission(
        &mut self,
        owner: &str,
        request_key: &str,
        proposal: Proposal,
        allow: bool,
        seconds: i64,
        now: Option<f64>,
    ) -> Result<Option<Commission>, Refusal> {
        let (requester, specialist) = (&proposal.requester, &proposal.specialist);
        // Whoever proposes or does the work never approves it.
        let scope = (owner.into(), specialist.clone(), proposal.resource.clone());
        if !self.permissions.contains(&scope) || owner == requester || owner == specialist {
            return Err(Refusal::NotPermitted);
        }
        let worker = random_hex::<12>()?;
        let request = Request {
            worker: worker.clone(),
            action: "metadata.read".into(),
            resource: proposal.resource.clone(),
            recipient: worker.clone(),
            duration: seconds,
            request_key: request_key.into(),
            reads: None,
            capability: None,
        };
        if !well_formed(&request)
            || ![requester, &proposal.recipient]
                .iter()
                .all(|a| valid_alias(a))
        {
            return Err(Refusal::Malformed);
        }
        let named = (owner.to_string(), request_key.to_string());
        let answer = (proposal, allow, seconds);
        if let Some((given, run)) = self.commissions.answers.get(&named) {
            self.audit.settled(); // Asking again writes the record of a no that is still owed.
            return if *given == answer {
                Ok(run.clone())
            } else {
                Err(Refusal::KeyReused)
            };
        }
        let proposal = &answer.0;
        if !allow {
            // A no grants nothing, so it stands whatever the log does. Its record is owed until the log takes it.
            let declined = Event {
                requested_resource: self.known(&proposal.resource),
                ..event(None, owner, "approve", "declined", now)
            };
            self.commissions.answers.insert(named, (answer, None));
            self.audit.owe(declined);
            self.audit.settled();
            return Ok(None);
        }
        // Policy names the role, not this run. The alias is permitted for this one approval only.
        let own = (owner.into(), worker.clone(), proposal.resource.clone());
        self.permissions.insert(own.clone());
        let approved = self.approve(owner, Some(&proposal.requester), false, request, || {
            finite(now)
        });
        self.permissions.remove(&own);
        let receipt = approved?;
        self.commissions.stages.insert(self.issued, Stage::Approved);
        let run = Commission { worker, receipt };
        let given = (answer, Some(run.clone()));
        self.commissions.answers.insert(named, given);
        Ok(Some(run))
    }

    /// Reserve the one launch of this approval, before any worker starts.
    pub fn launch(&mut self, owner: &str, handle: &str, now: Option<f64>) -> Result<(), Denied> {
        const PHASE: &str = "launch";
        let worker = match self.held(handle) {
            Some(held) if held.owner == owner => held.request.worker.clone(),
            _ => return Err(self.stopped(handle, owner, PHASE, "not_owner", now)),
        };
        let reason = match self.stage(handle) {
            Some(Stage::Approved) => None,
            Some(_) => Some("already_launched"),
            None => Some("not_commissioned"),
        };
        if let Some(reason) = reason {
            return Err(self.stopped(handle, &worker, PHASE, reason, now));
        }
        self.step(handle, Phase::Launch, &worker, now)?;
        self.reach(handle, Stage::Launched);
        Ok(())
    }

    /// Give the started worker's private channel to this run. `channel` is the host's own name for it, and a
    /// channel serves one run ever. A refusal ends the run.
    pub fn claim(&mut self, handle: &str, channel: &str, now: Option<f64>) -> Result<(), Denied> {
        const PHASE: &str = "claim";
        if self.stage(handle) != Some(Stage::Launched) {
            return Err(self.stopped(handle, "", PHASE, "not_launched", now));
        }
        if !valid_alias(channel) || !self.commissions.channels.insert(channel.into()) {
            let refused = self.stopped(handle, "", PHASE, "channel_reused", now);
            self.retire(handle, now);
            return Err(refused);
        }
        self.reach(handle, Stage::Claimed);
        Ok(())
    }

    /// Bind the worker that its claimed channel proved. A refusal ends the run, so a partial start holds nothing.
    pub fn bind(&mut self, handle: &str, worker: &str, now: Option<f64>) -> Result<(), Denied> {
        if self.stage(handle) != Some(Stage::Claimed) {
            return Err(self.stopped(handle, worker, "bind", "not_claimed", now));
        }
        let bound = self.step(handle, Phase::Bind, worker, now);
        if bound.is_ok() {
            self.reach(handle, Stage::Bound);
        } else {
            self.retire(handle, now);
        }
        bound
    }

    /// A commissioned worker whose channel is not bound yet. It neither reads nor gets a result.
    pub(crate) fn unbound(&self, serial: u64) -> bool {
        let stage = self.commissions.stages.get(&serial);
        stage.is_some_and(|stage| *stage != Stage::Bound)
    }

    /// Check identity, state, time and scope for one step of a run, under the run's own alias as its ID.
    fn step(
        &mut self,
        handle: &str,
        phase: Phase,
        worker: &str,
        now: Option<f64>,
    ) -> Result<(), Denied> {
        let request = self.held(handle).map(|held| held.request.clone());
        let request = request.ok_or(Denied::Decision(Denial::UnknownAssignment))?;
        let ask = Use {
            phase,
            worker,
            action: &request.action,
            resource: &request.resource,
            request_id: &request.worker,
            adapter: None,
        };
        self.used(handle, ask, now)
    }

    /// Whether an owner approved this assignment as a specialist's run.
    pub(crate) fn commissioned(&self, handle: &str) -> bool {
        self.stage(handle).is_some()
    }

    /// End a run whose start failed. Without a usable time it stays open until its deadline, but never reads.
    fn retire(&mut self, handle: &str, now: Option<f64>) {
        self.reach(handle, Stage::Failed);
        if let Some(owner) = self.held(handle).map(|held| held.owner.clone()) {
            // It holds even while its record is owed, and the owner's own cancellation writes that later.
            let _ = self.close(&owner, handle, Ending::Cancel, now);
        }
    }

    fn stage(&self, handle: &str) -> Option<Stage> {
        let stages = &self.commissions.stages;
        stages.get(self.handles.get(handle)?).copied()
    }

    fn reach(&mut self, handle: &str, stage: Stage) {
        if let Some(serial) = self.handles.get(handle) {
            self.commissions.stages.insert(*serial, stage);
        }
    }

    /// Record why a step did not happen.
    pub(crate) fn stopped(
        &mut self,
        handle: &str,
        principal: &str,
        phase: &'static str,
        reason: &'static str,
        now: Option<f64>,
    ) -> Denied {
        let event = event(self.held(handle), principal, phase, reason, now);
        self.audit.written(&event);
        Denied::Refused(reason)
    }
}
