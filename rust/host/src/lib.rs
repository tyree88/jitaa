//! Live approvals for one host generation, held in memory. The evaluator crate stays stateless.
//! Every change needs `&mut Host`, so a caller that shares one serializes its decisions.

#![forbid(unsafe_code)]

#[cfg(test)]
mod tests;

use ephemeral_authorization::{
    evaluate, valid_alias, Decision, Denial, Input, MetadataAssignment, Phase, State,
};
use std::collections::{HashMap, HashSet};

/// What an owner asks the host to approve. Nothing here is trusted until `Host::approve` checks it.
#[derive(Clone, PartialEq)]
pub struct Request {
    pub worker: String,
    pub action: String,
    pub resource: String,
    pub recipient: String,
    pub duration: i64,
    pub request_key: String,
    /// Provider reads this assignment may spend. `None` means no limit.
    pub reads: Option<i64>,
    /// `name@version` of a registered definition. `None` uses the host's projection.
    pub capability: Option<String>,
}

/// The host's record of an approval. No `Debug`: the handle is a bearer secret.
#[derive(Clone, PartialEq)]
pub struct Receipt {
    pub handle: String,
    pub reference: String,
    pub deadline: f64,
    /// Digest of the capability definition pinned at approval.
    pub definition: Option<String>,
}

/// Restricted reasons for the host. A refusal changes nothing.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refusal {
    Malformed,
    NotPermitted,
    KeyReused,
    UnknownCapability,
    InvalidTime,
    NoRandomness,
    Redefined,
}

struct Approval {
    request: Request,
    requester: String,
    receipt: Receipt,
    state: State,
    /// Reads charged before the provider call, whatever came of them.
    charges: i64,
    /// How often it was suspended, so a release can tell that its invoke came before one.
    suspensions: u32,
    /// A provider failure its owner has not reviewed.
    unreviewed: bool,
}

/// One use the host decides: before the provider call, and again before its result leaves.
#[derive(Clone, Copy)]
pub struct Use<'a> {
    pub phase: Phase,
    /// The caller its channel proved, or an empty name when it proved none.
    pub worker: &'a str,
    pub action: &'a str,
    pub resource: &'a str,
    /// The trusted host's own ID for this request. It pairs an invoke with its release.
    pub request_id: &'a str,
    /// The adapter as configured, named by its digest.
    pub adapter: Option<&'a str>,
}

/// Restricted reasons for the host. The worker gets a generic denial.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Denied {
    Decision(Denial),
    CapabilityUnverified,
    AdapterUnapproved,
    NarrowerRequired,
    ReviewRequired,
    BudgetExhausted,
}

/// One caller's decision about one assignment.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Act {
    /// The owner ends it.
    Cancel,
    Complete,
    /// The owner makes a suspended one active again, with its old deadline.
    Resume,
    /// The assigned worker ends it.
    Surrender,
    /// The assigned worker asks for its state. A due expiry becomes final.
    Status,
}

/// How a steward stops the assignments on a resource.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Narrowing {
    Restrict,
    Suspend,
}

pub struct Host {
    /// (owner, worker, resource) the organization lets an owner approve.
    permissions: HashSet<(String, String, String)>,
    capabilities: HashSet<String>,
    /// Every reference ever registered and its digest. Never forgotten.
    defined: HashMap<String, String>,
    /// (owner, request key) and its one approval, kept for the generation so a retry never issues another.
    approvals: HashMap<(String, String), Approval>,
    /// Handle and its key in `approvals`.
    handles: HashMap<String, (String, String)>,
    /// (actor, level, resource) the organization lets impose restrictions.
    stewards: HashSet<(String, String, String)>,
    /// (level, resource) in force. Any one refuses new approvals, retries and resumption.
    restrictions: HashSet<(String, String)>,
    /// (adapter, definition digest) approved to serve a pinned capability.
    adapters: HashSet<(String, String)>,
    /// (owner, resource) whose commission is settled.
    settled: HashSet<(String, String)>,
    /// Resources where a settled commission requires the narrower operation.
    narrower: HashSet<String>,
    /// Resources where a provider failure blocks the next read until its owner reviews it.
    reviewed: HashSet<String>,
    /// Reads every approval may hold together, and those of one owner. An unused limit is held whole.
    organization_reads: Option<i64>,
    owner_reads: HashMap<String, i64>,
    /// Request ID of an allowed invoke, its approval's key and how often that was suspended by then.
    invoked: HashMap<String, ((String, String), u32)>,
}

impl Host {
    pub fn new(permissions: impl IntoIterator<Item = (String, String, String)>) -> Self {
        Host {
            permissions: permissions.into_iter().collect(),
            capabilities: HashSet::new(),
            defined: HashMap::new(),
            approvals: HashMap::new(),
            handles: HashMap::new(),
            stewards: HashSet::new(),
            restrictions: HashSet::new(),
            adapters: HashSet::new(),
            settled: HashSet::new(),
            narrower: HashSet::new(),
            reviewed: HashSet::new(),
            organization_reads: None,
            owner_reads: HashMap::new(),
            invoked: HashMap::new(),
        }
    }

    /// Replace who may restrict which resource. Restrictions already in force stay.
    pub fn govern(&mut self, stewards: impl IntoIterator<Item = (String, String, String)>) {
        self.stewards = stewards.into_iter().collect();
    }

    /// Replace the adapters approved for each definition, given as (adapter, digest).
    pub fn adapt(&mut self, approved: impl IntoIterator<Item = (String, String)>) {
        self.adapters = approved.into_iter().collect();
    }

    /// Replace the resources where a settled commission must use the narrower operation.
    pub fn require_narrower(&mut self, resources: impl IntoIterator<Item = String>) {
        self.narrower = resources.into_iter().collect();
    }

    /// Replace the resources where the owner must review a provider failure before the next read.
    pub fn require_review(&mut self, resources: impl IntoIterator<Item = String>) {
        self.reviewed = resources.into_iter().collect();
    }

    /// Replace the read pools. Refused while an open assignment has no read limit to count.
    pub fn pool(
        &mut self,
        organization: Option<i64>,
        owners: HashMap<String, i64>,
    ) -> Result<(), Refusal> {
        let unbudgeted = |held: &Approval| open(held.state) && held.request.reads.is_none();
        let pooled = organization.is_some() || !owners.is_empty();
        if organization
            .iter()
            .chain(owners.values())
            .any(|reads| *reads < 0)
            || pooled && self.approvals.values().any(unbudgeted)
        {
            return Err(Refusal::Malformed);
        }
        (self.organization_reads, self.owner_reads) = (organization, owners);
        Ok(())
    }

    /// Record that verified evidence settles this owner's commission on a resource.
    pub fn settle(&mut self, owner: &str, resource: &str) {
        self.settled.insert((owner.into(), resource.into()));
    }

    /// Replace the registered capabilities, given as (reference, digest). A version never changes
    /// meaning, even after its removal.
    pub fn define(&mut self, definitions: Vec<(String, String)>) -> Result<(), Refusal> {
        let mut defined = self.defined.clone();
        for (reference, digest) in &definitions {
            if !valid_capability(reference) {
                return Err(Refusal::Malformed);
            }
            if defined.entry(reference.clone()).or_insert(digest.clone()) != digest {
                return Err(Refusal::Redefined);
            }
        }
        self.defined = defined;
        self.capabilities = definitions.into_iter().map(|(name, _)| name).collect();
        Ok(())
    }

    /// Issue one assignment per owner and request key. An identical retry returns the first receipt
    /// and reads no clock. `clock` returns finite seconds, or `None` when it cannot be read.
    /// `preapproved` marks a request approved for the owner by policy, not by the owner.
    pub fn approve(
        &mut self,
        owner: &str,
        requester: Option<&str>,
        preapproved: bool,
        request: Request,
        clock: impl FnOnce() -> Option<f64>,
    ) -> Result<Receipt, Refusal> {
        if !well_formed(&request) || !requester.is_none_or(valid_alias) {
            return Err(Refusal::Malformed);
        }
        let requester = requester.unwrap_or(owner);
        let scope = (
            owner.into(),
            request.worker.clone(),
            request.resource.clone(),
        );
        // The tool returns its result directly to the calling worker.
        if !self.permissions.contains(&scope) || request.recipient != request.worker {
            return Err(Refusal::NotPermitted);
        }
        if self.restricted(&request.resource) || self.narrower_required(owner, &request.resource) {
            return Err(Refusal::NotPermitted);
        }
        // A preapproved request cannot step around a failure its owner must review.
        if preapproved
            && self.reviewed.contains(&request.resource)
            && self.approvals.values().any(|held| {
                held.unreviewed
                    && held.request.worker == request.worker
                    && held.request.resource == request.resource
            })
        {
            return Err(Refusal::NotPermitted);
        }
        let key = (owner.into(), request.request_key.clone());
        if let Some(held) = self.approvals.get(&key) {
            if held.request != request || held.requester != requester {
                return Err(Refusal::KeyReused);
            }
            return Ok(held.receipt.clone());
        }

        let definition = match &request.capability {
            None => None,
            Some(name) if self.capabilities.contains(name) => self.defined.get(name).cloned(),
            Some(_) => return Err(Refusal::UnknownCapability),
        };
        let now = clock().ok_or(Refusal::InvalidTime)?;
        let deadline = now + request.duration as f64;
        // PFL-132: refuse a deadline that no later reading can be compared with, or one already past.
        if !deadline.is_finite() || deadline <= now {
            return Err(Refusal::InvalidTime);
        }
        self.reserve(owner, request.reads, now)?;
        let receipt = Receipt {
            // 65 characters, so a handle can never pass as an alias and reach the audit log as a name.
            handle: format!("A{}", random_hex::<32>()?),
            reference: random_hex::<12>()?,
            deadline,
            definition,
        };
        let approval = Approval {
            request,
            requester: requester.into(),
            receipt: receipt.clone(),
            state: State::Active,
            charges: 0,
            suspensions: 0,
            unreviewed: false,
        };
        self.handles.insert(receipt.handle.clone(), key.clone());
        self.approvals.insert(key, approval);
        Ok(receipt)
    }

    /// Forget the approval under this key, so its next request is a new decision. The caller must have
    /// no live assignment for the key: it uses this when the log refused the record or an attempt never finished.
    pub fn withdraw(&mut self, owner: &str, request_key: &str) {
        if let Some(held) = self.approvals.remove(&(owner.into(), request_key.into())) {
            self.handles.remove(&held.receipt.handle);
        }
    }

    /// The state last decided for this handle, or `None` for one this generation never issued.
    pub fn state(&self, handle: &str) -> Option<State> {
        Some(self.approvals.get(self.handles.get(handle)?)?.state)
    }

    /// Decide one read from the host's own state. An allowed invoke is charged here, before the provider
    /// call. A due expiry becomes final with the denial. Writes are refused until #129.
    pub fn authorize(&mut self, handle: &str, ask: Use<'_>, now: f64) -> Result<(), Denied> {
        let invoked = match ask.phase {
            Phase::Invoke => None,
            Phase::Release => self.invoked.remove(ask.request_id),
        };
        let unknown = Denied::Decision(Denial::UnknownAssignment);
        let key = self.handles.get(handle).ok_or(unknown)?;
        let held = self.approvals.get(key).ok_or(unknown)?;
        let decision = evaluate(Input {
            phase: ask.phase,
            verified_worker: ask.worker,
            action: ask.action,
            resource: ask.resource,
            now,
            assignment: Some(MetadataAssignment {
                worker: &held.request.worker,
                recipient: &held.request.recipient,
                resource: &held.request.resource,
                state: held.state,
                deadline: held.receipt.deadline,
            }),
        });
        if let Decision::Deny { reason, transition } = decision {
            if let (Some(_), Some(held)) = (transition, self.approvals.get_mut(key)) {
                held.state = State::Expired;
            }
            return Err(Denied::Decision(reason));
        }
        // The evaluator decides reads and is not told which operation was approved.
        if held.request.action != ask.action {
            return Err(Denied::Decision(Denial::OutsideAssignment));
        }
        // Resuming never releases a read that was in flight when it was suspended.
        if invoked.is_some_and(|(_, suspensions)| suspensions != held.suspensions) {
            return Err(Denied::Decision(Denial::Suspended));
        }
        if let Some(name) = &held.request.capability {
            if !self.capabilities.contains(name) {
                return Err(Denied::CapabilityUnverified);
            }
            let approved = ask.adapter.zip(held.receipt.definition.as_deref());
            if !approved.is_some_and(|(adapter, digest)| {
                self.adapters.contains(&(adapter.into(), digest.into()))
            }) {
                return Err(Denied::AdapterUnapproved);
            }
        }
        if self.narrower_required(&key.0, &held.request.resource) {
            return Err(Denied::NarrowerRequired);
        }
        if ask.phase == Phase::Release {
            return Ok(());
        }
        if held.unreviewed && self.reviewed.contains(&held.request.resource) {
            return Err(Denied::ReviewRequired);
        }
        if held
            .request
            .reads
            .is_some_and(|reads| held.charges >= reads)
        {
            return Err(Denied::BudgetExhausted);
        }
        let started = (key.clone(), held.suspensions);
        if let Some(held) = self.approvals.get_mut(key) {
            held.charges += 1;
        }
        self.invoked.insert(ask.request_id.into(), started);
        Ok(())
    }

    /// Drop an invoke that no release will follow.
    pub fn forget(&mut self, request_id: &str) {
        self.invoked.remove(request_id);
    }

    /// Keep a provider failure after an allowed invoke until the owner reviews it.
    pub fn fail(&mut self, handle: &str, request_id: &str) {
        let Some((key, _)) = self.invoked.remove(request_id) else {
            return;
        };
        if self.handles.get(handle) == Some(&key) {
            if let Some(held) = self.approvals.get_mut(&key) {
                held.unreviewed = true;
            }
        }
    }

    /// The owner has reviewed a failure. It restores no deadline, read or access.
    pub fn review(&mut self, owner: &str, handle: &str, now: Option<f64>) -> Result<(), Refusal> {
        self.handles
            .get(handle)
            .filter(|key| key.0 == owner)
            .and_then(|key| self.approvals.get_mut(key))
            .filter(|held| held.unreviewed && open(held.state))
            .filter(|held| now.is_some_and(|now| now.is_finite() && now < held.receipt.deadline))
            .map(|held| held.unreviewed = false)
            .ok_or(Refusal::NotPermitted)
    }

    /// Decide one act and return the state it leaves. The first ending wins, and time ends an open
    /// assignment before the act can. `now` is one reading in seconds, or `None` when it cannot be read.
    pub fn act(
        &mut self,
        actor: &str,
        handle: &str,
        act: Act,
        now: Option<f64>,
    ) -> Result<State, Refusal> {
        let key = self.handles.get(handle).ok_or(Refusal::NotPermitted)?;
        let held = self.approvals.get(key).ok_or(Refusal::NotPermitted)?;
        let entitled = match act {
            Act::Cancel | Act::Complete | Act::Resume => &key.0,
            Act::Surrender | Act::Status => &held.request.worker,
        };
        if actor != entitled || (act == Act::Resume && held.state != State::Suspended) {
            return Err(Refusal::NotPermitted);
        }
        if !open(held.state) {
            return Ok(held.state);
        }
        let now = now
            .filter(|now| now.is_finite())
            .ok_or(Refusal::InvalidTime)?;
        let state = match act {
            _ if now >= held.receipt.deadline => State::Expired,
            Act::Cancel => State::Cancelled,
            Act::Complete => State::Completed,
            Act::Surrender => State::Surrendered,
            Act::Resume if !self.restricted(&held.request.resource) => State::Active,
            Act::Resume | Act::Status => held.state,
        };
        if let Some(held) = self.approvals.get_mut(key) {
            held.state = state;
        }
        Ok(state)
    }

    /// Suspend an active assignment again, when the log refused the record of its resumption.
    pub fn undo_resume(&mut self, owner: &str, handle: &str) {
        let held = self
            .handles
            .get(handle)
            .filter(|key| key.0 == owner)
            .and_then(|key| self.approvals.get_mut(key));
        if let Some(held) = held.filter(|held| held.state == State::Active) {
            held.state = State::Suspended;
        }
    }

    /// Block a resource and stop every open assignment on it. A lapsed one expires, so a clock that
    /// steps back cannot revive it.
    pub fn narrow(
        &mut self,
        how: Narrowing,
        actor: &str,
        level: &str,
        resource: &str,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        self.steward(actor, level, resource)?;
        let now = now
            .filter(|now| now.is_finite())
            .ok_or(Refusal::InvalidTime)?;
        self.restrictions.insert((level.into(), resource.into()));
        for held in self.approvals.values_mut() {
            let applies = match how {
                Narrowing::Restrict => open(held.state),
                Narrowing::Suspend => held.state == State::Active,
            };
            if applies && held.request.resource == resource {
                held.state = match how {
                    _ if now >= held.receipt.deadline => State::Expired,
                    Narrowing::Restrict => State::Revoked,
                    Narrowing::Suspend => State::Suspended,
                };
                if held.state == State::Suspended {
                    held.suspensions += 1;
                }
            }
        }
        Ok(())
    }

    /// Remove one restriction. Others stay in force, and nothing is revived.
    pub fn lift(&mut self, actor: &str, level: &str, resource: &str) -> Result<(), Refusal> {
        self.steward(actor, level, resource)?;
        self.restrictions.remove(&(level.into(), resource.into()));
        Ok(())
    }

    fn steward(&self, actor: &str, level: &str, resource: &str) -> Result<(), Refusal> {
        let entry = (actor.into(), level.into(), resource.into());
        self.stewards
            .contains(&entry)
            .then_some(())
            .ok_or(Refusal::NotPermitted)
    }

    /// Refuse a request that does not fit every pool. A live assignment holds its whole limit and an ended one
    /// what it spent. A due expiry becomes final first, so a clock that steps back cannot free its reads twice.
    fn reserve(&mut self, owner: &str, reads: Option<i64>, now: f64) -> Result<(), Refusal> {
        if self.organization_reads.is_none() && self.owner_reads.is_empty() {
            return Ok(());
        }
        let reads = reads.ok_or(Refusal::Malformed)?;
        let (mut shared, mut own) = (reads, reads);
        for (key, held) in &mut self.approvals {
            let Some(limit) = held.request.reads else {
                continue;
            };
            if open(held.state) && now >= held.receipt.deadline {
                held.state = State::Expired;
            }
            let holds = if open(held.state) {
                limit
            } else {
                held.charges
            };
            shared += holds;
            if key.0 == owner {
                own += holds;
            }
        }
        let over = |pool: Option<&i64>, total| pool.is_some_and(|pool| total > *pool);
        if over(self.organization_reads.as_ref(), shared) || over(self.owner_reads.get(owner), own)
        {
            return Err(Refusal::NotPermitted);
        }
        Ok(())
    }

    fn narrower_required(&self, owner: &str, resource: &str) -> bool {
        self.narrower.contains(resource) && self.settled.contains(&(owner.into(), resource.into()))
    }

    fn restricted(&self, resource: &str) -> bool {
        self.restrictions.iter().any(|(_, held)| held == resource)
    }
}

/// States that can still end, by time or by a decision.
fn open(state: State) -> bool {
    matches!(state, State::Active | State::Suspended)
}

fn well_formed(request: &Request) -> bool {
    [
        &request.worker,
        &request.resource,
        &request.recipient,
        &request.request_key,
    ]
    .into_iter()
    .all(|alias| valid_alias(alias))
        && matches!(request.action.as_str(), "metadata.read" | "metadata.write")
        && (1..=300).contains(&request.duration)
        && request
            .reads
            .is_none_or(|reads| (1..=1000).contains(&reads))
        && request.capability.as_deref().is_none_or(valid_capability)
}

/// `name@version`, with a version from 1 to 999 in its one canonical form.
fn valid_capability(reference: &str) -> bool {
    reference.split_once('@').is_some_and(|(name, version)| {
        valid_alias(name)
            && (1..=3).contains(&version.len())
            && version.bytes().all(|b| b.is_ascii_digit())
            && !version.starts_with('0')
    })
}

fn random_hex<const N: usize>() -> Result<String, Refusal> {
    let mut bytes = [0; N];
    getrandom::fill(&mut bytes).map_err(|_| Refusal::NoRandomness)?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}
