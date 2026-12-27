//! One specialist for each proposal an owner approves. An independent owner answers a proposal once, the approval
//! starts one worker, and that worker reads nothing until the channel it was started on is bound. A result released to
//! the worker is not a finding: publishing one is a decision of its own.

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
    /// What the run would do. A commissioned run only reads.
    pub action: String,
}

/// An approved run. No `Debug`: the receipt holds a bearer secret.
#[derive(Clone, PartialEq)]
pub struct Commission {
    /// The alias its one worker starts under.
    pub worker: String,
    pub receipt: Receipt,
}

/// What a worker reports from its own read. The trusted adapter names the one claim that the released result supports,
/// so no domain rule is needed here. Neither claim is ever recorded.
#[derive(Clone, Copy)]
pub struct Finding<'a> {
    /// The alias the worker's channel proves now, or an empty name when it proves none.
    pub worker: &'a str,
    pub recipient: &'a str,
    /// The read whose released result supports the claim.
    pub request_id: &'a str,
    pub adapter: Option<&'a str>,
    pub claim: &'a str,
    pub computed: &'a str,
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

const UNSUPPORTED: &str = "unsupported_finding";

#[derive(Default)]
pub(crate) struct Commissions {
    /// (owner, request key), what the owner answered, and the run if it approved.
    pub(crate) answers: HashMap<(String, String), (Answer, Option<Commission>)>,
    /// How far the run of an approval has come, by the approval's number.
    stages: HashMap<u64, Stage>,
    /// Who may propose a run of each role, and who its finding is for. A role that policy leaves out gets no run.
    routes: HashMap<String, (String, String)>,
    /// Who each run's finding is for.
    recipients: HashMap<u64, String>,
    /// The last read whose result a worker got, and how often its assignment was suspended by then. One finding
    /// spends it.
    evidence: HashMap<u64, (String, u32)>,
    /// Every private channel a run has claimed. The host names each one once.
    channels: HashSet<String>,
}

impl Host {
    /// Replace who may propose a run of each role and who its finding is for, given as role -> (requester, recipient).
    pub fn route(&mut self, roles: impl IntoIterator<Item = (String, (String, String))>) {
        self.commissions.routes = roles.into_iter().collect();
    }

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
        // Whoever proposes or does the work never approves it. Nor does anyone whom policy lets approve nothing.
        let owns = self.permissions.iter().any(|(by, ..)| by == owner);
        if !owns || owner == requester || owner == specialist {
            return Err(Refusal::NotPermitted);
        }
        // Policy lists what an owner approves: the role on this resource, who proposes it and who gets its finding.
        let scope = (owner.into(), specialist.clone(), proposal.resource.clone());
        let route = (requester.clone(), proposal.recipient.clone());
        let listed = self.permissions.contains(&scope)
            && self.commissions.routes.get(specialist) == Some(&route);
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
            adapter: None,
            effect: None,
        };
        if !listed
            || proposal.action != request.action
            || !well_formed(&request)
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
        if self.requests.get(owner, request_key).is_some() {
            return Err(Refusal::KeyReused);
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
        let recipient = proposal.recipient.clone();
        self.commissions.recipients.insert(self.issued, recipient);
        let run = Commission { worker, receipt };
        let given = (answer, Some(run.clone()));
        self.commissions.answers.insert(named, given);
        Ok(Some(run))
    }

    /// Reserve the one launch of this approval, before any worker starts.
    pub fn launch(&mut self, owner: &str, handle: &str, now: Option<f64>) -> Result<(), Denied> {
        const PHASE: &str = "launch";
        let worker = match self.held(handle) {
            Some(held) if held.owner.as_ref() == owner => held.worker.to_string(),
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
            self.abort(handle, now);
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
            self.abort(handle, now);
        }
        bound
    }

    /// Release one finding to the recipient it is for and complete the assignment, as one decision. Every rule for a
    /// release applies again now, so whatever ended or narrowed the access since then stops the finding. A
    /// commissioned run and an ordinary approved read are decided alike.
    pub fn publish(
        &mut self,
        handle: &str,
        finding: Finding<'_>,
        now: Option<f64>,
    ) -> Result<(), Denied> {
        let before = self.state(handle);
        let answer = match now {
            Some(now) => self.supported(handle, finding, now),
            None => Err(Denied::ClockUnavailable),
        };
        let reason = answer.map_or_else(Denied::reason, |()| APPROVED);
        let held = self.held(handle);
        let id = finding.request_id.into();
        let event = Event {
            requested_resource: held.map(|held| held.resource.to_string()),
            adapter: finding.adapter.map(Into::into),
            ..called(id, held, finding.worker, "publish", reason, now)
        };
        if self.state(handle) != before {
            self.audit.owe(event);
            self.audit.settled();
        } else if !self.audit.written(&event) && answer.is_ok() {
            return Err(Denied::Unrecorded);
        }
        // An unsupported claim spends the evidence too, or a worker could follow it with the opposite one.
        if matches!(answer, Ok(()) | Err(Denied::Refused(UNSUPPORTED))) {
            if let Some(serial) = self.handles.get(handle) {
                self.commissions.evidence.remove(serial);
            }
        }
        if let (Ok(()), Some(held)) = (answer, self.held(handle)) {
            let owner = held.owner.clone();
            // The finding is recorded. This ending stands even while its own record is owed.
            let _ = self.close(&owner, handle, Ending::Complete, now);
        }
        answer
    }

    /// Refuse a finding for anyone but the run's recipient before a read is spent on it. `publish` asks again.
    pub fn addressed(
        &mut self,
        handle: &str,
        recipient: &str,
        now: Option<f64>,
    ) -> Result<(), Denied> {
        let meant = self.meant(handle, recipient).map(|_| ());
        meant.map_err(|refused| self.stopped(handle, "", "publish", refused.reason(), now))
    }

    /// The approval's number, if its finding is for this recipient. The finding of an ordinary read is for the
    /// recipient that its owner approved. A write supports none.
    fn meant(&self, handle: &str, recipient: &str) -> Result<u64, Denied> {
        let unknown = Denied::Decision(Denial::UnknownAssignment);
        let serial = *self.handles.get(handle).ok_or(unknown)?;
        let held = self.held(handle).ok_or(unknown)?;
        let named = self.commissions.recipients.get(&serial).map(String::as_str);
        let named = named.or((held.action == Action::Read).then_some(held.worker.as_ref()));
        if named.ok_or(Denied::Refused("not_commissioned"))? != recipient {
            return Err(Denied::Decision(Denial::WrongRecipient));
        }
        Ok(serial)
    }

    fn supported(&mut self, handle: &str, finding: Finding<'_>, now: f64) -> Result<(), Denied> {
        let unknown = Denied::Decision(Denial::UnknownAssignment);
        let held = self.held(handle).ok_or(unknown)?;
        let (worker, action, resource, task) = (
            held.worker.clone(),
            held.action_str(),
            held.resource.clone(),
            held.task().cloned(),
        );
        let serial = self.meant(handle, finding.recipient)?;
        if finding.worker != worker.as_ref() {
            return Err(Denied::Decision(Denial::WrongWorker));
        }
        let evidence = self.commissions.evidence.get(&serial).cloned();
        let ask = Use {
            phase: Phase::Release,
            worker: finding.worker,
            action,
            resource: &resource,
            request_id: finding.request_id,
            adapter: finding.adapter,
            // The trusted host names the assignment itself. Whether its task still runs is decided below.
            task: task.as_ref().and_then(Task::reference),
        };
        let since = evidence.as_ref().map(|(_, suspended)| (serial, *suspended));
        self.decide(handle, ask, now, since)?;
        let unreviewed = self.held(handle).is_some_and(|held| held.unreviewed);
        if unreviewed && self.reviewed.contains(resource.as_ref()) {
            return Err(Denied::ReviewRequired);
        }
        if evidence.is_none_or(|(request_id, _)| request_id != finding.request_id) {
            return Err(Denied::Refused("unverified_evidence"));
        }
        if finding.claim != finding.computed {
            return Err(Denied::Refused(UNSUPPORTED));
        }
        Ok(())
    }

    /// Keep an approved release as the evidence for one finding, if this assignment invoked it.
    pub(crate) fn witness(&mut self, handle: &str, request_id: &str, invoked: Option<(u64, u32)>) {
        let asked = self.handles.get(handle);
        if let Some((serial, suspended)) = invoked.filter(|(serial, _)| asked == Some(serial)) {
            let evidence = (request_id.into(), suspended);
            self.commissions.evidence.insert(serial, evidence);
        }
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
        let held = self.held(handle);
        let (action, resource, own_worker) = held
            .map(|h| (h.action_str(), h.resource.clone(), h.worker.clone()))
            .ok_or(Denied::Decision(Denial::UnknownAssignment))?;
        let ask = Use {
            phase,
            worker,
            action,
            resource: &resource,
            request_id: &own_worker,
            adapter: None,
            task: None,
        };
        self.used(handle, ask, now)
    }

    /// Whether an owner approved this assignment as a specialist's run.
    pub(crate) fn commissioned(&self, handle: &str) -> bool {
        self.stage(handle).is_some()
    }

    /// End a run whose start failed. Without a usable time it stays open until its deadline, but never reads.
    fn abort(&mut self, handle: &str, now: Option<f64>) {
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
