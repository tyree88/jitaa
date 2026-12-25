//! Live approvals for one host generation, held in memory. The evaluator crate stays stateless.
//! Every change needs `&mut Host`, so a caller that shares one serializes its decisions. A decision and its
//! record are one call: a change that grants waits for its record, and one that ends access never does.

#![forbid(unsafe_code)]

mod audit;
mod commission;
#[cfg(test)]
mod commission_tests;
pub mod conversations;
mod delegation;
pub mod disclosure;
mod gate;
#[cfg(test)]
mod gate_tests;
mod requests;
#[cfg(test)]
mod requests_tests;
mod retire;
mod sha256;
mod tasks;
#[cfg(test)]
mod tests;
mod workers;
mod writes;

use audit::{Audit, APPROVED};
pub use audit::{Event, Log};
pub use commission::{Commission, Finding, Proposal};
pub use delegation::Delegated;
use delegation::Link;
use ephemeral_authorization::{evaluate, Decision, Input, MetadataAssignment};
pub use ephemeral_authorization::{valid_alias, Denial, State};
pub use gate::{Clock, Failed, Gate, Store};
pub use requests::{Case, Terms};
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::hash::Hash;
pub use tasks::Task;
pub use workers::{Unavailable, Worker, Workers};
use writes::Writes;
pub use writes::{Ask, Landed};

/// The only fields that a release may carry. `Host::project` and `Host::define` take no other.
const FIELDS: [&str; 2] = ["region", "status"];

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
    /// The configured adapter, `name@sha256:<digest>`, that may serve a pinned definition. `None` takes the only one
    /// that policy approves for it.
    pub adapter: Option<String>,
    /// The owner's name for the one external effect that a write may cause, shared by every grant for it. On one
    /// resource a named effect lands at most once in this generation. `None` identifies no effect: each write counts
    /// as a new one.
    pub effect: Option<String>,
}

/// The host's record of an approval. No `Debug`: the handle is a bearer secret.
#[derive(Clone, PartialEq)]
pub struct Receipt {
    pub handle: String,
    pub reference: String,
    pub deadline: f64,
    /// Digest of the capability definition pinned at approval.
    pub definition: Option<String>,
    /// The one configured adapter that may serve it. An adapter approved later needs an approval of its own.
    pub adapter: Option<String>,
}

/// Restricted reasons for the host. `Unconfirmed` and `MayLand` say that access has ended. Two more can leave a
/// change behind: a `settle` that is `Unrecorded` stays settled, and an `approve` under a read pool makes every due
/// expiry final, also when it is then refused.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refusal {
    Malformed,
    NotPermitted,
    KeyReused,
    UnknownCapability,
    InvalidTime,
    NoRandomness,
    Redefined,
    /// The log did not take the record, so nothing was granted.
    Unrecorded,
    /// Access has ended, but its record is not written yet. End it again to write it.
    Unconfirmed,
    /// Access has ended, but a write it covers may still land. End it again to ask its store again.
    MayLand,
    /// The host is retired, but a call that it admitted has not returned.
    InFlight,
    /// The host could not decide: its own log or clock called it back, or an earlier decision was cut short.
    Unavailable,
}

/// A registered version of an operation and the fields it may release.
#[derive(Clone, PartialEq)]
pub struct Definition {
    /// `name@version`
    pub reference: String,
    pub digest: String,
    pub fields: Vec<String>,
}

/// What the host is asked to allow.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Phase {
    /// Start a worker for the assignment, then bind it. Neither spends a read nor needs an adapter.
    Launch,
    Bind,
    /// Before the provider call, and again before its result leaves or its write commits.
    Invoke,
    Release,
}

impl Phase {
    pub fn name(self) -> &'static str {
        match self {
            Phase::Launch => "launch",
            Phase::Bind => "bind",
            Phase::Invoke => "invoke",
            Phase::Release => "release",
        }
    }
}

struct Approval {
    task: Option<Task>,
    owner: String,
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
    /// The field an unpinned approval may release: the host's choice when it was approved.
    projection: Option<String>,
    /// How many endings that cover it wait for a commit. While one does, it starts nothing new (PFL-254).
    stopping: u32,
    /// Its part in a delegation, and the live flag that an allowance shares with every grant under it.
    link: Option<Link>,
    branch: Option<Task>,
}

impl Approval {
    /// Whether its task or the allowance above it ended, also while that ending waits or could not be recorded. The
    /// flag of an allowance is below its task, so it answers for both.
    fn stopped(&self) -> bool {
        let flag = self.branch.as_ref().or(self.task.as_ref());
        flag.is_some_and(|flag| !flag.live())
    }
}

/// One use the host decides.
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
    /// The reference of the task that the caller names. It grants nothing and must match the assignment's.
    pub task: Option<&'a str>,
}

/// Restricted reasons for the host. The worker gets a generic denial.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Denied {
    Decision(Denial),
    CapabilityUnverified,
    AdapterUnapproved,
    NarrowerRequired,
    /// An earlier write of this assignment may still land.
    OutcomeUnknown,
    ReviewRequired,
    BudgetExhausted,
    ClockUnavailable,
    /// A step of a commissioned run that came out of turn, or a task that is not the assignment's.
    Refused(&'static str),
    /// The host could not decide. See `Refusal::Unavailable`.
    Unavailable,
    /// The log did not take the record of an allow, so nothing was allowed.
    Unrecorded,
    /// No channel proves the caller.
    Unverified,
}

impl Denied {
    pub fn reason(self) -> &'static str {
        match self {
            Denied::Decision(reason) => match reason {
                Denial::UnknownAssignment => "unknown_assignment",
                Denial::WrongRecipient => "wrong_recipient",
                Denial::WrongWorker => "wrong_worker",
                Denial::Cancelled => name(State::Cancelled),
                Denial::Completed => name(State::Completed),
                Denial::Expired => name(State::Expired),
                Denial::Revoked => name(State::Revoked),
                Denial::Surrendered => name(State::Surrendered),
                Denial::Suspended => name(State::Suspended),
                Denial::OutsideAssignment => "outside_assignment",
                Denial::InvalidTime => "invalid_time",
                Denial::InvalidAssignment => "invalid_assignment",
            },
            Denied::CapabilityUnverified => "capability_unverified",
            Denied::AdapterUnapproved => "adapter_unapproved",
            Denied::NarrowerRequired => "narrower_required",
            Denied::OutcomeUnknown => "outcome_unknown",
            Denied::ReviewRequired => "review_required",
            Denied::BudgetExhausted => "budget_exhausted",
            Denied::ClockUnavailable => "clock_unavailable",
            Denied::Refused(reason) => reason,
            Denied::Unavailable => "authority_unavailable",
            Denied::Unrecorded => "unrecorded",
            Denied::Unverified => "unverified",
        }
    }
}

/// The name of a state in records and answers.
pub fn name(state: State) -> &'static str {
    match state {
        State::Active => "active",
        State::Cancelled => "cancelled",
        State::Completed => "completed",
        State::Expired => "expired",
        State::Revoked => "revoked",
        State::Surrendered => "surrendered",
        State::Suspended => "suspended",
    }
}

/// How an owner ends its assignment.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Ending {
    Cancel,
    Complete,
}

/// How a steward stops the assignments on a resource.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Narrowing {
    Restrict,
    Suspend,
}

pub struct Host {
    audit: Audit,
    /// (owner, worker, resource) the organization lets an owner approve.
    permissions: HashSet<(String, String, String)>,
    /// The resources policy names. A record never copies another name.
    resources: HashSet<String>,
    /// The registered definitions, and the fields each may release.
    capabilities: HashMap<String, Vec<String>>,
    /// Every reference ever registered and its digest. Never forgotten.
    defined: HashMap<String, String>,
    /// Every approval of this generation by serial number, so records come out in the order of issue.
    approvals: BTreeMap<u64, Approval>,
    issued: u64,
    /// (owner, request key) and its one approval, kept for the generation so a retry never issues another.
    requests: HashMap<(String, String), u64>,
    handles: HashMap<String, u64>,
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
    /// Request ID of an allowed invoke, its approval and how often that was suspended by then.
    invoked: HashMap<String, (u64, u32)>,
    /// Preapprovals, cases and offers.
    asked: requests::Requests,
    commissions: commission::Commissions,
    writes: Writes,
    /// The field an unpinned approval may release.
    projection: Option<String>,
    /// (worker, resource, reference) policy lets a worker discover.
    discoverable: HashSet<(String, String, String)>,
    /// The endings whose name the assigned worker may be told. None by default.
    revealed: Vec<State>,
    /// Set for good by `retire`.
    retired: bool,
}

impl Host {
    pub fn new(permissions: impl IntoIterator<Item = (String, String, String)>, log: Log) -> Self {
        let permissions: HashSet<_> = permissions.into_iter().collect();
        Host {
            audit: Audit::new(log),
            resources: permissions.iter().map(|(_, _, r)| r.clone()).collect(),
            permissions,
            capabilities: HashMap::new(),
            defined: HashMap::new(),
            approvals: BTreeMap::new(),
            issued: 0,
            requests: HashMap::new(),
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
            asked: Default::default(),
            commissions: Default::default(),
            writes: Writes::default(),
            projection: None,
            discoverable: HashSet::new(),
            revealed: Vec::new(),
            retired: false,
        }
    }

    /// Replace the endings whose name the assigned worker may be told.
    pub fn reveal(&mut self, endings: Vec<State>) {
        self.revealed = endings;
    }

    /// What the assigned worker is told about its assignment: whether it is active, and how it ended only where
    /// policy shows that.
    pub fn told(&self, state: State) -> (bool, Option<State>) {
        let ended = self.revealed.contains(&state).then_some(state);
        (state == State::Active, ended)
    }

    /// The field that later unpinned approvals release. Approvals made before the first choice take it too.
    pub fn project(&mut self, field: &str) -> Result<(), Refusal> {
        if !FIELDS.contains(&field) {
            return Err(Refusal::Malformed);
        }
        if self.projection.is_none() {
            for held in self.approvals.values_mut() {
                held.projection = Some(field.into());
            }
        }
        self.projection = Some(field.into());
        Ok(())
    }

    /// Replace what each worker may discover, given as (worker, resource, reference).
    pub fn disclose(
        &mut self,
        entries: impl IntoIterator<Item = (String, String, String)>,
    ) -> Result<(), Refusal> {
        self.discoverable = whole(entries, |(worker, resource, reference)| {
            valid_alias(worker) && valid_alias(resource) && valid_capability(reference)
        })?;
        Ok(())
    }

    /// The registered definitions policy lets this worker discover for a resource, by reference. It grants nothing.
    pub fn discover(
        &mut self,
        worker: &str,
        resource: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> Result<Vec<(String, Vec<String>)>, Denied> {
        if worker.is_empty() {
            // A caller that no channel proves learns nothing, not even that nothing is listed.
            let reason = Denied::Unverified.reason();
            self.refuse("discover", reason, request_id, None, None, now);
            return Err(Denied::Unverified);
        }
        let policy = self.discoverable.iter();
        let mut found: Vec<_> = policy
            .filter(|(to, on, _)| to == worker && on == resource)
            .filter_map(|(_, _, name)| Some((name.clone(), self.capabilities.get(name)?.clone())))
            .collect();
        found.sort();
        // No permission, an unknown resource and nothing registered all look the same.
        let reason = if found.is_empty() {
            "nothing_discoverable"
        } else {
            APPROVED
        };
        let event = Event {
            requested_resource: self.known(resource).filter(|_| !found.is_empty()),
            ..called(request_id.into(), None, worker, "discover", reason, now)
        };
        let written = self.audit.written(&event);
        (written || found.is_empty())
            .then_some(found)
            .ok_or(Denied::Unrecorded)
    }

    /// The fields an allowed read of this assignment may release.
    pub fn fields(&self, handle: &str) -> Vec<String> {
        let Some(held) = self.held(handle) else {
            return Vec::new();
        };
        match &held.request.capability {
            Some(name) => self.capabilities.get(name).cloned().unwrap_or_default(),
            None => held.projection.iter().cloned().collect(),
        }
    }

    /// Replace who may restrict which resource. Restrictions already in force stay.
    pub fn govern(
        &mut self,
        stewards: impl IntoIterator<Item = (String, String, String)>,
    ) -> Result<(), Refusal> {
        self.stewards = whole(stewards, |(actor, level, resource)| {
            let level = matches!(level.as_str(), "owner" | "organization");
            !actor.is_empty() && level && valid_alias(resource)
        })?;
        Ok(())
    }

    /// Replace the adapters approved for each definition, given as (adapter, digest).
    pub fn adapt(
        &mut self,
        approved: impl IntoIterator<Item = (String, String)>,
    ) -> Result<(), Refusal> {
        self.adapters = whole(approved, |(adapter, digest)| {
            valid_adapter(adapter) && valid_digest(digest)
        })?;
        Ok(())
    }

    /// Replace the resources where a settled commission must use the narrower operation.
    pub fn require_narrower(
        &mut self,
        resources: impl IntoIterator<Item = String>,
    ) -> Result<(), Refusal> {
        self.narrower = whole(resources, |resource| self.resources.contains(resource))?;
        Ok(())
    }

    /// Replace the resources where the owner must review a provider failure before the next read.
    pub fn require_review(
        &mut self,
        resources: impl IntoIterator<Item = String>,
    ) -> Result<(), Refusal> {
        self.reviewed = whole(resources, |resource| self.resources.contains(resource))?;
        Ok(())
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

    /// Verified evidence settles this owner's commission on a resource. It only narrows, so it stands even when
    /// its record is refused.
    pub fn settle(&mut self, owner: &str, resource: &str, now: Option<f64>) -> Result<(), Refusal> {
        let target = self.known(resource);
        if owner.is_empty() || target.is_none() {
            return Err(Refusal::Malformed);
        }
        self.settled.insert((owner.into(), resource.into()));
        let event = Event {
            requested_resource: target,
            ..event(None, owner, "settle", APPROVED, now)
        };
        self.recorded(&event)
    }

    /// Replace the registered capabilities. A version never changes meaning, even after its removal.
    pub fn define(&mut self, definitions: Vec<Definition>) -> Result<(), Refusal> {
        let mut defined = self.defined.clone();
        for Definition {
            reference,
            digest,
            fields,
        } in &definitions
        {
            // One canonical form: fields that a release may carry, sorted, each once.
            let known = fields.iter().all(|field| FIELDS.contains(&field.as_str()));
            let canonical = known && fields.windows(2).all(|pair| pair[0] < pair[1]);
            if !valid_capability(reference) || fields.is_empty() || !canonical {
                return Err(Refusal::Malformed);
            }
            // An owner approves a definition by its digest, so the host takes no digest on trust.
            if digest_of(reference, fields).as_ref() != Some(digest) {
                return Err(Refusal::Malformed);
            }
            if defined.entry(reference.clone()).or_insert(digest.clone()) != digest {
                return Err(Refusal::Redefined);
            }
        }
        self.defined = defined;
        let named = definitions.into_iter().map(|d| (d.reference, d.fields));
        self.capabilities = named.collect();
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
        self.approve_in(owner, requester, preapproved, request, None, clock)
    }

    /// Like approve, with an optional task that must remain live.
    pub fn approve_in(
        &mut self,
        owner: &str,
        requester: Option<&str>,
        preapproved: bool,
        request: Request,
        task: Option<Task>,
        clock: impl FnOnce() -> Option<f64>,
    ) -> Result<Receipt, Refusal> {
        self.grant(owner, requester, preapproved, request, task, None, clock)
    }

    /// The one path to an approval. `link` says how it takes part in a delegation.
    #[allow(clippy::too_many_arguments)] // Each fact comes from a different party.
    fn grant(
        &mut self,
        owner: &str,
        requester: Option<&str>,
        preapproved: bool,
        request: Request,
        task: Option<Task>,
        link: Option<Link>,
        clock: impl FnOnce() -> Option<f64>,
    ) -> Result<Receipt, Refusal> {
        if task.as_ref().is_some_and(|task| !task.admits(owner)) {
            return Err(Refusal::NotPermitted);
        }
        if !well_formed(&request) || !requester.is_none_or(valid_alias) {
            return Err(Refusal::Malformed);
        }
        let requester = requester.unwrap_or(owner);
        let may = |worker: &String| {
            let scope = (owner.into(), worker.clone(), request.resource.clone());
            self.permissions.contains(&scope)
        };
        // An allowance gives its holder no access, so what counts is whether the owner may approve its recipients.
        let permitted = match &link {
            Some(Link::Allows { recipients, .. }) => recipients.iter().all(may),
            _ => may(&request.worker),
        };
        // The tool returns its result directly to the calling worker.
        if !permitted || request.recipient != request.worker {
            return Err(Refusal::NotPermitted);
        }
        if self.restricted(&request.resource) || self.narrower_required(owner, &request.resource) {
            return Err(Refusal::NotPermitted);
        }
        // A preapproved request cannot step around a failure its owner must review, nor can the holder of an
        // allowance by naming another worker, at either level of its chain.
        let above = link.as_ref().and_then(Link::above);
        let chain = above.map(|above| self.branch(self.top(above)));
        let chain = chain.unwrap_or_default();
        if preapproved
            && self.reviewed.contains(&request.resource)
            && self.approvals.iter().any(|(serial, held)| {
                held.unreviewed
                    && (held.request.worker == request.worker || chain.contains(serial))
                    && held.request.resource == request.resource
            })
        {
            return Err(Refusal::NotPermitted);
        }
        let key = (owner.to_string(), request.request_key.clone());
        let held = self.requests.get(&key);
        if let Some(held) = held.and_then(|serial| self.approvals.get(serial)) {
            if held.request != request
                || held.requester != requester
                || held.task != task
                || held.link != link
            {
                return Err(Refusal::KeyReused);
            }
            return Ok(held.receipt.clone());
        }

        let definition = match &request.capability {
            None => None,
            Some(name) if self.capabilities.contains_key(name) => self.defined.get(name).cloned(),
            Some(_) => return Err(Refusal::UnknownCapability),
        };
        let adapter = self.serving(&request, definition.as_deref())?;
        let now = clock().ok_or(Refusal::InvalidTime)?;
        let deadline = now + request.duration as f64;
        // PFL-132: refuse a deadline that no later reading can be compared with, or one already past.
        if !deadline.is_finite() || deadline <= now {
            return Err(Refusal::InvalidTime);
        }
        // An allowance already holds its reads in the pools, so a grant under it adds none.
        let reads = match above {
            Some(above) => {
                self.allot(above, request.reads, deadline, now)?;
                Some(0)
            }
            None => request.reads,
        };
        self.reserve(owner, reads, now)?;
        let branch = self.flag(owner, task.as_ref(), link.as_ref())?;
        let receipt = Receipt {
            // 65 characters, so a handle can never pass as an alias and reach the audit log as a name.
            handle: format!("A{}", random_hex::<32>()?),
            reference: random_hex::<12>()?,
            deadline,
            definition,
            adapter,
        };
        let approval = Approval {
            task,
            owner: owner.into(),
            request,
            requester: requester.into(),
            receipt: receipt.clone(),
            state: State::Active,
            charges: 0,
            suspensions: 0,
            unreviewed: false,
            projection: self.projection.clone(),
            stopping: 0,
            link,
            branch,
        };
        // An allowance is no approval of a use, so its record does not read like one.
        let phase = if approval.allows() {
            "allow"
        } else {
            "approve"
        };
        self.recorded(&Event {
            adapter: receipt.adapter.clone(),
            ..event(Some(&approval), owner, phase, APPROVED, Some(now))
        })?;
        self.issued += 1;
        self.requests.insert(key, self.issued);
        self.handles.insert(receipt.handle.clone(), self.issued);
        self.approvals.insert(self.issued, approval);
        Ok(receipt)
    }

    /// The one adapter that an approval covers. Policy says which adapters may serve a definition, never which one a
    /// grant takes when there are several.
    fn serving(&self, request: &Request, digest: Option<&str>) -> Result<Option<String>, Refusal> {
        let Some(digest) = digest else {
            return Ok(None);
        };
        let named = request.adapter.as_ref();
        let mut approved = self
            .adapters
            .iter()
            .filter(|(adapter, to)| to == digest && named.is_none_or(|named| named == adapter));
        match (approved.next(), approved.next()) {
            (Some((adapter, _)), None) => Ok(Some(adapter.clone())),
            (None, _) => Err(Refusal::NotPermitted),
            _ => Err(Refusal::Malformed),
        }
    }

    /// The state last decided for this handle, or `None` for one this generation never issued.
    pub fn state(&self, handle: &str) -> Option<State> {
        Some(self.held(handle)?.state)
    }

    /// Whether this owner approved the assignment. It changes nothing and records nothing.
    pub fn owns(&self, owner: &str, handle: &str) -> bool {
        self.held(handle).is_some_and(|held| held.owner == owner)
    }

    /// Decide one use from the host's own state and record the decision. `now` is one reading in seconds, or
    /// `None` when it cannot be read. An allowed invoke is charged here, before the provider call, even if its
    /// record is refused. A due expiry becomes final with the denial. An allowed release of a write lets it commit,
    /// so an ending waits for it from here.
    pub fn authorize(
        &mut self,
        handle: &str,
        ask: Use<'_>,
        now: Option<f64>,
    ) -> Result<(), Denied> {
        // Only a run's own `launch` and `bind` start it, each once and in turn.
        if matches!(ask.phase, Phase::Launch | Phase::Bind) && self.commissioned(handle) {
            return Err(self.stopped(handle, ask.worker, ask.phase.name(), "out_of_turn", now));
        }
        self.used(handle, ask, now)
    }

    fn used(&mut self, handle: &str, ask: Use<'_>, now: Option<f64>) -> Result<(), Denied> {
        let invoked = match ask.phase {
            Phase::Release => self.invoked.remove(ask.request_id),
            _ => None,
        };
        let before = self.state(handle);
        let answer = match now {
            Some(now) => self.decide(handle, ask, now, invoked),
            None => Err(Denied::ClockUnavailable),
        };
        let reason = answer.map_or_else(Denied::reason, |()| APPROVED);
        let event = Event {
            requested_resource: self.known(ask.resource),
            adapter: ask.adapter.map(Into::into),
            ..called(
                ask.request_id.into(),
                self.held(handle),
                ask.worker,
                ask.phase.name(),
                reason,
                now,
            )
        };
        if self.state(handle) != before {
            self.audit.owe(event);
            self.audit.settled();
        } else if !self.audit.written(&event) && answer.is_ok() {
            self.invoked.remove(ask.request_id);
            self.writes.committing.remove(ask.request_id);
            self.writes.unattempted(ask.request_id);
            return Err(Denied::Unrecorded);
        }
        // A read's released result can support a finding. A write's release only allows its commit.
        if answer.is_ok() && ask.action == "metadata.read" {
            self.witness(handle, ask.request_id, invoked);
        }
        answer
    }

    fn decide(
        &mut self,
        handle: &str,
        ask: Use<'_>,
        now: f64,
        invoked: Option<(u64, u32)>,
    ) -> Result<(), Denied> {
        let unknown = Denied::Decision(Denial::UnknownAssignment);
        let serial = *self.handles.get(handle).ok_or(unknown)?;
        let held = self.approvals.get(&serial).ok_or(unknown)?;
        // Its holder may only ask for grants under it. Refused before the evaluator, so no attempt changes it.
        if held.allows() {
            return Err(Denied::Refused("delegation_only"));
        }
        // The gate can release its lock to wait for a commit before cancellation is recorded.
        let stopped = held.stopped();
        let decision = evaluate(Input {
            phase: match ask.phase {
                Phase::Release => ephemeral_authorization::Phase::Release,
                _ => ephemeral_authorization::Phase::Invoke,
            },
            verified_worker: ask.worker,
            // The evaluator knows one operation, so the approved one is matched here and passed under that name.
            action: if held.request.action == ask.action {
                "metadata.read"
            } else {
                ""
            },
            resource: ask.resource,
            now,
            assignment: Some(MetadataAssignment {
                worker: &held.request.worker,
                recipient: &held.request.recipient,
                resource: &held.request.resource,
                state: if stopped && open(held.state) {
                    State::Cancelled
                } else {
                    held.state
                },
                deadline: held.receipt.deadline,
            }),
        });
        if let Decision::Deny { reason, transition } = decision {
            if let (Some(_), Some(held)) = (transition, self.approvals.get_mut(&serial)) {
                held.state = State::Expired;
            }
            return Err(Denied::Decision(reason));
        }
        // Both ways: a grant of a task needs its task named, and a grant outside every task takes none.
        if held.task.as_ref().and_then(Task::reference) != ask.task {
            return Err(Denied::Refused("wrong_task"));
        }
        // A bind reads nothing, and refusing it would end the run even if the ending is then refused.
        if held.stopping > 0 && ask.phase != Phase::Bind {
            return Err(Denied::Unavailable);
        }
        if matches!(ask.phase, Phase::Launch | Phase::Bind) {
            return Ok(());
        }
        if self.unbound(serial) {
            return Err(Denied::Refused("unbound"));
        }
        // Resuming never releases a read that was in flight when it was suspended.
        if invoked.is_some_and(|(_, suspensions)| suspensions != held.suspensions) {
            return Err(Denied::Decision(Denial::Suspended));
        }
        if let Some(name) = &held.request.capability {
            if !self.capabilities.contains_key(name) {
                return Err(Denied::CapabilityUnverified);
            }
            let approved = ask.adapter.zip(held.receipt.definition.as_deref());
            if !approved.is_some_and(|(adapter, digest)| {
                self.adapters.contains(&(adapter.into(), digest.into()))
            }) || ask.adapter != held.receipt.adapter.as_deref()
            {
                return Err(Denied::AdapterUnapproved);
            }
        }
        if self.narrower_required(&held.owner, &held.request.resource) {
            return Err(Denied::NarrowerRequired);
        }
        if self.undecided(serial) {
            return Err(Denied::OutcomeUnknown);
        }
        self.attemptable(serial)?;
        let held = self.approvals.get(&serial).ok_or(unknown)?;
        if ask.phase == Phase::Release {
            if let Some(effect) = &held.request.effect {
                // From here the effect may land, so no other grant may attempt it before this outcome is known.
                let effect = (held.request.resource.clone(), effect.clone());
                self.writes.attempt(effect, ask.request_id, serial);
            }
            if let Some(started) = invoked.filter(|_| ask.action == "metadata.write") {
                // The commit follows. Keep the invoke until the outcome is reported.
                self.invoked.insert(ask.request_id.into(), started);
                let writes = &mut self.writes.committing;
                writes.insert(ask.request_id.into(), serial);
            }
            return Ok(());
        }
        if held.unreviewed && self.reviewed.contains(&held.request.resource) {
            return Err(Denied::ReviewRequired);
        }
        let limit = held.request.reads;
        if limit.is_some_and(|reads| held.charges >= reads) {
            return Err(Denied::BudgetExhausted);
        }
        let started = (serial, held.suspensions);
        if let Some(held) = self.approvals.get_mut(&serial) {
            held.charges += 1;
        }
        self.invoked.insert(ask.request_id.into(), started);
        Ok(())
    }

    /// Keep a provider or store failure after an allowed invoke until the owner reviews it. It stands and is
    /// recorded.
    pub fn fail(&mut self, handle: &str, request_id: &str, now: Option<f64>) {
        let writes = &mut self.writes;
        if let Some(serial) = writes.committing.remove(request_id) {
            if writes.fences.contains_key(request_id) {
                // A failed call does not show that nothing will land.
                writes.late.insert(request_id.into(), serial);
            }
        }
        let Some((serial, _)) = self.invoked.remove(request_id) else {
            return;
        };
        if self.handles.get(handle) != Some(&serial) {
            return;
        }
        let Some(held) = self.approvals.get_mut(&serial) else {
            return;
        };
        held.unreviewed = true;
        let (phase, reason) = match self.writes.attempted(request_id) {
            // Its own record says that it landed.
            Some(true) => return,
            // A lost reply to a named effect is no failure and permits no retry.
            Some(false) => ("commit", "outcome_unknown"),
            None if self.reviewed.contains(&held.request.resource) => ("failed", "review_required"),
            None => ("failed", "retry_permitted"),
        };
        let (id, worker) = (request_id.into(), &held.request.worker);
        self.audit.owe(Event {
            requested_resource: Some(held.request.resource.clone()),
            ..called(id, Some(held), worker, phase, reason, now)
        });
        self.audit.settled();
    }

    /// The owner has reviewed a failure. It restores no deadline, read or access.
    pub fn review(&mut self, owner: &str, handle: &str, now: Option<f64>) -> Result<(), Refusal> {
        let open = self.held(handle).filter(|held| {
            held.owner == owner
                && held.unreviewed
                && open(held.state)
                && now.is_some_and(|now| now.is_finite() && now < held.receipt.deadline)
        });
        let Some(held) = open else {
            self.denied(owner, "review", "nothing_to_review", None, now);
            return Err(Refusal::NotPermitted);
        };
        self.recorded(&event(Some(held), owner, "review", APPROVED, now))?;
        if let Some(held) = self.held_mut(handle) {
            held.unreviewed = false;
        }
        Ok(())
    }

    /// The owner ends its assignment. The first ending wins, and time ends an open assignment before the owner
    /// can. `Unconfirmed` means that it ended and its record is still owed: ask again to write it.
    pub fn close(
        &mut self,
        owner: &str,
        handle: &str,
        how: Ending,
        now: Option<f64>,
    ) -> Result<State, Refusal> {
        let serial = *self.handles.get(handle).ok_or(Refusal::NotPermitted)?;
        let held = self.approvals.get_mut(&serial);
        let held = held
            .filter(|held| held.owner == owner)
            .ok_or(Refusal::NotPermitted)?;
        if open(held.state) {
            let now = finite(now).ok_or(Refusal::InvalidTime)?;
            held.state = match how {
                _ if now >= held.receipt.deadline => State::Expired,
                Ending::Cancel => State::Cancelled,
                Ending::Complete => State::Completed,
            };
            let ended = event(Some(held), owner, name(held.state), APPROVED, Some(now));
            self.audit.owe(ended);
        }
        let state = held.state;
        if let Some(now) = finite(now) {
            self.fell(serial, owner, now);
        }
        self.confirmed(&self.branch(serial)).map(|()| state)
    }

    /// Finish the whole task, and every task below it, before flushing any records, even if one commit is uncertain.
    pub fn end_task(&mut self, owner: &str, task: &Task, now: Option<f64>) -> Result<(), Refusal> {
        task.stop(owner)?;
        let mut ended = HashSet::new();
        for (&serial, held) in &mut self.approvals {
            if !held.task.as_ref().is_some_and(|own| own.within(task)) {
                continue;
            }
            ended.insert(serial);
            if open(held.state) {
                let time = finite(now).ok_or(Refusal::InvalidTime)?;
                held.state = if time >= held.receipt.deadline {
                    State::Expired
                } else {
                    State::Cancelled
                };
                self.audit.owe(event(
                    Some(held),
                    owner,
                    name(held.state),
                    APPROVED,
                    Some(time),
                ));
            }
        }
        self.confirmed(&ended)
    }

    /// The assigned worker ends its own assignment early and gets the state it is left in, even while its
    /// record is owed.
    pub fn surrender(
        &mut self,
        worker: &str,
        handle: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> Result<State, Denied> {
        self.own("surrender", worker, handle, request_id, now)
    }

    /// The assigned worker asks for the state of its assignment. An expiry it is told of is final.
    pub fn status(
        &mut self,
        worker: &str,
        handle: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> Result<State, Denied> {
        self.own("status", worker, handle, request_id, now)
    }

    fn own(
        &mut self,
        phase: &'static str,
        worker: &str,
        handle: &str,
        request_id: &str,
        now: Option<f64>,
    ) -> Result<State, Denied> {
        let before = self.state(handle);
        // Time counts only after the handle and worker match, so a peer cannot make an expiry final.
        let answer = match (self.held_mut(handle), now) {
            (None, _) => Err(Denied::Decision(Denial::UnknownAssignment)),
            (Some(held), _) if held.request.worker != worker => {
                Err(Denied::Decision(Denial::WrongWorker))
            }
            (Some(_), None) => Err(Denied::ClockUnavailable),
            (Some(held), Some(_)) if !open(held.state) => Ok(held.state),
            (Some(_), Some(now)) if !now.is_finite() => Err(Denied::Decision(Denial::InvalidTime)),
            (Some(held), Some(now)) => {
                if now >= held.receipt.deadline {
                    held.state = State::Expired;
                } else if phase == "surrender" {
                    held.state = State::Surrendered;
                }
                // Access ended with the task. The state waits for the owner's ending, which records it.
                if open(held.state) && held.stopped() {
                    Ok(State::Cancelled)
                } else {
                    Ok(held.state)
                }
            }
        };
        let changed = self.state(handle) != before;
        let reason = match answer {
            Ok(State::Active) => APPROVED,
            Ok(State::Surrendered) if changed => APPROVED,
            Ok(state) => name(state),
            Err(denied) => denied.reason(),
        };
        let id = request_id.into();
        let event = called(id, self.held(handle), worker, phase, reason, now);
        if changed {
            self.audit.owe(event);
            if let (Some(serial), Some(now)) = (self.handles.get(handle).copied(), now) {
                self.fell(serial, worker, now);
            }
            self.audit.settled();
        } else if !self.audit.written(&event) && event.allowed() {
            return Err(Denied::Unrecorded);
        }
        answer
    }

    /// The owner makes a suspended assignment active again, with its old deadline and what is left of its reads.
    /// Returns the state it leaves: still suspended while a restriction applies, or expired.
    pub fn resume(
        &mut self,
        owner: &str,
        handle: &str,
        now: Option<f64>,
    ) -> Result<State, Refusal> {
        let held = self.held(handle);
        // Access ended with the task, also while the owner's ending waits to be recorded.
        let held = held.filter(|h| !h.stopped());
        let Some(held) = held.filter(|h| h.owner == owner && h.state == State::Suspended) else {
            self.denied(owner, "resume", "not_resumable", None, now);
            return Err(Refusal::NotPermitted);
        };
        let resource = held.request.resource.clone();
        let Some(now) = finite(now) else {
            self.denied(owner, "resume", "invalid_time", Some(&resource), None);
            return Err(Refusal::InvalidTime);
        };
        let (state, reason) = if now >= held.receipt.deadline {
            (State::Expired, "expired")
        } else if self.restricted(&resource) {
            (State::Suspended, "restricted")
        } else {
            (State::Active, APPROVED)
        };
        let resumed = event(Some(held), owner, "resume", reason, Some(now));
        if state == State::Active {
            self.recorded(&resumed)?;
        }
        if let Some(held) = self.held_mut(handle) {
            held.state = state;
        }
        if state == State::Expired {
            let expired = event(self.held(handle), owner, "expired", APPROVED, Some(now));
            self.audit.owe(expired);
            if let Some(serial) = self.handles.get(handle).copied() {
                self.fell(serial, owner, now);
            }
        }
        if state != State::Active {
            self.audit.written(&resumed);
        }
        Ok(state)
    }

    /// Block a resource and stop every open assignment on it. A lapsed one expires, so a clock that
    /// steps back cannot revive it. It holds even when `Unconfirmed` says that a record is still owed.
    pub fn narrow(
        &mut self,
        how: Narrowing,
        actor: &str,
        level: &str,
        resource: &str,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        let (phase, stopped) = match how {
            Narrowing::Restrict => ("restrict", State::Revoked),
            Narrowing::Suspend => ("suspend", State::Suspended),
        };
        let now = self.steward(phase, actor, level, resource, now)?;
        self.restrictions.insert((level.into(), resource.into()));
        self.audit.owe(Event {
            requested_resource: self.known(resource),
            ..event(None, actor, phase, APPROVED, Some(now))
        });
        let mut lapsed = Vec::new();
        for (serial, held) in &mut self.approvals {
            let applies = match how {
                Narrowing::Restrict => open(held.state),
                Narrowing::Suspend => held.state == State::Active,
            };
            if applies && held.request.resource == resource {
                held.state = if now >= held.receipt.deadline {
                    State::Expired
                } else {
                    stopped
                };
                if held.state == State::Suspended {
                    held.suspensions += 1;
                }
                let ended = event(Some(held), actor, name(held.state), APPROVED, Some(now));
                self.audit.owe(ended);
                if held.state == State::Expired && held.allows() {
                    lapsed.push(*serial);
                }
            }
        }
        // A grant that was suspended before is skipped above, but not the end of its allowance.
        for serial in lapsed {
            self.fell(serial, actor, now);
        }
        self.confirmed(&self.on(resource))
    }

    /// Remove one restriction. Others stay in force, and nothing is revived.
    pub fn lift(
        &mut self,
        actor: &str,
        level: &str,
        resource: &str,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        let now = self.steward("lift", actor, level, resource, now)?;
        self.recorded(&Event {
            requested_resource: self.known(resource),
            ..event(None, actor, "lift", APPROVED, Some(now))
        })?;
        self.restrictions.remove(&(level.into(), resource.into()));
        Ok(())
    }

    /// The time of a steward's act, if policy lets this steward decide on this resource.
    fn steward(
        &mut self,
        phase: &'static str,
        actor: &str,
        level: &str,
        resource: &str,
        now: Option<f64>,
    ) -> Result<f64, Refusal> {
        if !self.governs(actor, level, resource) {
            self.denied(actor, phase, "not_steward", Some(resource), now);
            return Err(Refusal::NotPermitted);
        }
        finite(now).ok_or_else(|| {
            self.denied(actor, phase, "invalid_time", Some(resource), None);
            Refusal::InvalidTime
        })
    }

    /// Record a denial that names no assignment. It holds whether or not the log takes it.
    fn denied(
        &mut self,
        actor: &str,
        phase: &'static str,
        reason: &'static str,
        target: Option<&str>,
        now: Option<f64>,
    ) {
        self.audit.written(&Event {
            requested_resource: target.and_then(|resource| self.known(resource)),
            ..event(None, actor, phase, reason, now)
        });
    }

    /// Write the record of something that needs it first.
    fn recorded(&mut self, event: &Event) -> Result<(), Refusal> {
        let written = self.audit.written(event);
        written.then_some(()).ok_or(Refusal::Unrecorded)
    }

    /// Never acknowledge an ending that a write may still outrun, or while a record is owed.
    fn confirmed(&mut self, ended: &HashSet<u64>) -> Result<(), Refusal> {
        if self.unlanded(ended) {
            self.audit.settled();
            return Err(Refusal::MayLand);
        }
        let settled = self.audit.settled();
        settled.then_some(()).ok_or(Refusal::Unconfirmed)
    }

    /// This assignment, if it exists and its caller may end it, with every grant under it.
    fn serial(&self, handle: &str, may: impl Fn(&Approval) -> bool) -> HashSet<u64> {
        let serial = self.handles.get(handle).copied();
        let held = serial.filter(|serial| self.approvals.get(serial).is_some_and(may));
        held.map(|serial| self.branch(serial)).unwrap_or_default()
    }

    fn governs(&self, actor: &str, level: &str, resource: &str) -> bool {
        let entry = (actor.into(), level.into(), resource.into());
        self.stewards.contains(&entry)
    }

    fn held(&self, handle: &str) -> Option<&Approval> {
        self.approvals.get(self.handles.get(handle)?)
    }

    fn held_mut(&mut self, handle: &str) -> Option<&mut Approval> {
        self.approvals.get_mut(self.handles.get(handle)?)
    }

    fn known(&self, resource: &str) -> Option<String> {
        self.resources.get(resource).cloned()
    }

    /// Refuse a request that does not fit every pool. A live assignment holds its whole limit and an ended one
    /// what it spent. A due expiry becomes final and is recorded first, so a clock that steps back cannot free its
    /// reads twice.
    fn reserve(&mut self, owner: &str, reads: Option<i64>, now: f64) -> Result<(), Refusal> {
        if self.organization_reads.is_none() && self.owner_reads.is_empty() {
            return Ok(());
        }
        let reads = reads.ok_or(Refusal::Malformed)?;
        let (mut shared, mut own) = (reads, reads);
        let mut allowances = HashSet::new();
        for (serial, held) in &mut self.approvals {
            let Some(limit) = held.request.reads else {
                continue;
            };
            if open(held.state) && now >= held.receipt.deadline {
                held.state = State::Expired;
                let expired = event(Some(held), owner, "expired", APPROVED, Some(now));
                self.audit.owe(expired);
                self.audit.settled();
            }
            let holds = if open(held.state) {
                limit
            } else {
                held.charges
            };
            // An open allowance holds its whole limit, so nothing below it is counted a second time.
            if held
                .above()
                .is_some_and(|above| allowances.contains(&above))
            {
                allowances.insert(*serial);
                continue;
            }
            if held.allows() && open(held.state) {
                allowances.insert(*serial);
            }
            shared += holds;
            if held.owner == owner {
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

/// A record with a fresh ID. An ending never waits for randomness, so the ID may be empty.
fn event(
    held: Option<&Approval>,
    principal: &str,
    phase: &'static str,
    reason: &'static str,
    now: Option<f64>,
) -> Event {
    let request_id = random_hex::<12>().unwrap_or_default();
    called(request_id, held, principal, phase, reason, now)
}

/// A record of a call that already has its ID.
fn called(
    request_id: String,
    held: Option<&Approval>,
    principal: &str,
    phase: &'static str,
    reason: &'static str,
    now: Option<f64>,
) -> Event {
    let request = held.map(|held| &held.request);
    let task = held.and_then(|held| held.task.as_ref());
    Event {
        time: finite(now),
        request_id,
        task: task.map(|task| task.label().into()),
        parents: task.map(Task::parents).unwrap_or_default(),
        upstream: held.and_then(|held| held.upstream().cloned()),
        assignment: held.map(|held| held.receipt.reference.clone()),
        principal: (!principal.is_empty()).then(|| principal.into()),
        worker: request.map(|request| request.worker.clone()),
        operation: request.map(|request| request.action.clone()),
        approved_resource: request.map(|request| request.resource.clone()),
        requested_resource: None,
        phase,
        reason,
        capability: held.and_then(|held| held.receipt.definition.clone()),
        adapter: None,
        requester: held.map(|held| held.requester.clone()),
        effect: request.and_then(|request| request.effect.clone()),
    }
}

fn finite(now: Option<f64>) -> Option<f64> {
    now.filter(|now| now.is_finite())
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
        && request
            .adapter
            .as_deref()
            .is_none_or(|adapter| request.capability.is_some() && valid_adapter(adapter))
        && request
            .effect
            .as_deref()
            .is_none_or(|effect| request.action == "metadata.write" && valid_alias(effect))
}

/// A policy is taken whole or not at all: one entry outside the rule refuses the others with it.
fn whole<T: Eq + Hash>(
    entries: impl IntoIterator<Item = T>,
    rule: impl Fn(&T) -> bool,
) -> Result<HashSet<T>, Refusal> {
    let entries: HashSet<T> = entries.into_iter().collect();
    let formed = entries.iter().all(rule);
    formed.then_some(entries).ok_or(Refusal::Malformed)
}

/// The digest that `authorization.py` gives a definition: SHA-256 of its JSON, keys in order, no spaces.
/// Nothing is escaped here: `Host::define` first takes only a reference and fields that hold nothing to escape.
fn digest_of(reference: &str, fields: &[String]) -> Option<String> {
    let (name, version) = reference.split_once('@')?;
    let fields: Vec<String> = fields.iter().map(|field| format!("\"{field}\"")).collect();
    let fields = fields.join(",");
    let canonical = format!(r#"{{"fields":[{fields}],"name":"{name}","version":{version}}}"#);
    Some(format!("sha256:{}", sha256::hex(canonical.as_bytes())))
}

/// `sha256:` and 64 lowercase hexadecimal digits.
fn valid_digest(digest: &str) -> bool {
    let hex = |b| matches!(b, b'0'..=b'9' | b'a'..=b'f');
    let digits = digest.strip_prefix("sha256:");
    digits.is_some_and(|digits| digits.len() == 64 && digits.bytes().all(hex))
}

/// `name@sha256:<digest of the configuration>`.
fn valid_adapter(adapter: &str) -> bool {
    let configured = |(name, digest)| valid_alias(name) && valid_digest(digest);
    adapter.split_once('@').is_some_and(configured)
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
