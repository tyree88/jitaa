//! Writes past their commit check. The host decides that a write may commit, then a store commits it, so an ending
//! must learn which came first. Nothing here waits: `Gate` does, with the host unlocked.

use crate::{called, Approval, Denied, Host};
use std::collections::{HashMap, HashSet};
use std::sync::Arc;

/// Starts to ask a store to refuse one write for good, without waiting for the answer. The answer goes to
/// `Gate::answered`. False if it could not start. The host is deciding meanwhile, so it cannot be called back.
pub type Ask = Arc<dyn Fn(&str) -> bool + Send + Sync>;

/// What a store says became of a write.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Landed {
    Committed,
    /// Refused for good. Nothing landed.
    Revoked,
}

/// The last write that was allowed to cause a named effect. Kept until its store refuses it.
pub(crate) struct Attempt {
    request_id: String,
    serial: u64,
    landed: bool,
}

/// Every map but `effects` is by request ID.
#[derive(Default)]
pub(crate) struct Writes {
    /// Decided writes, until their store reports. An ending waits for them.
    pub committing: HashMap<String, u64>,
    /// How to ask the store to refuse the write, until its outcome is known.
    pub fences: HashMap<String, Ask>,
    /// Questions a store has not answered yet. One at a time for each write.
    pub asking: HashSet<String>,
    /// Commits still running that an ending asked their store to refuse.
    pub ending: HashSet<String>,
    /// Failed commits whose store is being asked what became of them.
    pub failing: HashMap<String, u64>,
    /// Writes no longer waited for, with an unknown outcome. One with no fence only holds up a retirement, until
    /// its store call reports.
    pub late: HashMap<String, u64>,
    /// By resource and the owner's name for the effect, so another grant, task, worker, owner or adapter meets it too.
    effects: HashMap<(String, String), Attempt>,
}

impl Writes {
    pub fn attempt(&mut self, effect: (String, String), request_id: &str, serial: u64) {
        let attempt = Attempt {
            request_id: request_id.into(),
            serial,
            landed: false,
        };
        self.effects.insert(effect, attempt);
    }

    /// Whether the named effect that this write was allowed to cause is known to have landed. `None` without one.
    pub fn attempted(&self, request_id: &str) -> Option<bool> {
        let mut attempts = self.effects.values();
        let attempt = attempts.find(|attempt| attempt.request_id == request_id);
        attempt.map(|attempt| attempt.landed)
    }

    /// This write did not land and never will, so its effect may be attempted again.
    pub fn unattempted(&mut self, request_id: &str) {
        self.effects
            .retain(|_, attempt| attempt.request_id != request_id);
    }
}

impl Host {
    /// Fenced writes of these assignments whose outcome the store has not confirmed.
    fn unknown(&self, serials: &HashSet<u64>) -> Vec<String> {
        let writes = self.writes.committing.iter().chain(&self.writes.late);
        writes
            .filter(|(id, serial)| serials.contains(serial) && self.writes.fences.contains_key(*id))
            .map(|(id, _)| id.clone())
            .collect()
    }

    pub(crate) fn unlanded(&self, serials: &HashSet<u64>) -> bool {
        !self.unknown(serials).is_empty()
    }

    /// Whether an earlier write of this assignment may still land. It asks the store again, so an outage does not
    /// lock the worker out for good.
    pub(crate) fn undecided(&mut self, serial: u64) -> bool {
        let mut late = self.unknown(&HashSet::from([serial]));
        late.retain(|id| self.writes.late.contains_key(id));
        for id in &late {
            self.ask(id);
        }
        !late.is_empty()
            || self
                .writes
                .failing
                .values()
                .any(|failing| *failing == serial)
    }

    /// Refuse an effect that landed or still may, whichever grant attempted it. A live commit is only waited for. One
    /// that nothing waits for is asked about again.
    pub(crate) fn attemptable(&mut self, serial: u64) -> Result<(), Denied> {
        let request = self.approvals.get(&serial).map(|held| &held.request);
        let effect = request.and_then(|r| Some((r.resource.clone(), r.effect.clone()?)));
        let Some(attempt) = effect.and_then(|effect| self.writes.effects.get(&effect)) else {
            return Ok(());
        };
        if attempt.landed {
            return Err(Denied::Refused("effect_committed"));
        }
        let id = attempt.request_id.clone();
        if self.writes.late.contains_key(&id) {
            self.ask(&id);
        }
        Err(Denied::OutcomeUnknown)
    }

    /// Keep once that a named effect landed, also under an assignment that has ended. It releases nothing.
    fn landed(&mut self, request_id: &str, now: Option<f64>) {
        let mut attempts = self.writes.effects.values_mut();
        let Some(attempt) = attempts.find(|a| a.request_id == request_id && !a.landed) else {
            return;
        };
        attempt.landed = true;
        let held = self.approvals.get(&attempt.serial);
        let event = outcome_of(held, request_id, "committed", now);
        self.audit.owe(event);
        self.audit.settled();
    }

    pub(crate) fn ask(&mut self, request_id: &str) {
        let Some(ask) = self.writes.fences.get(request_id).cloned() else {
            return;
        };
        if self.writes.asking.insert(request_id.into()) && !ask(request_id) {
            self.writes.asking.remove(request_id);
        }
    }

    /// Whether no write of these assignments can land any more. Asks the store of each unknown one, once per ending.
    pub(crate) fn drained(&mut self, serials: &HashSet<u64>, asked: &mut HashSet<String>) -> bool {
        for id in self.unknown(serials) {
            if asked.contains(&id) {
                continue;
            }
            if self.writes.committing.contains_key(&id) {
                self.writes.ending.insert(id.clone());
            }
            // An older question may still fail. Then this ending asks its own.
            if !self.writes.asking.contains(&id) {
                self.ask(&id);
                asked.insert(id);
            }
        }
        let mut committing = self.writes.committing.values();
        !committing.any(|serial| serials.contains(serial)) && !self.unlanded(serials)
    }

    /// Stop waiting for these assignments' writes. Each is kept as a failure, because it may land late.
    pub(crate) fn abandon(&mut self, serials: &HashSet<u64>, now: Option<f64>) {
        let committing = self.writes.committing.iter();
        let left: Vec<_> = committing
            .filter(|(_, serial)| serials.contains(serial))
            .map(|(id, serial)| (id.clone(), *serial))
            .collect();
        for (id, serial) in left {
            let held = self.approvals.get(&serial);
            if let Some(handle) = held.map(|held| held.receipt.handle.clone()) {
                self.fail(&handle, &id, now);
                // Its store call has not reported, with a fence or without.
                self.writes.late.insert(id, serial);
            }
        }
    }

    /// Register how a write's store refuses it, before the commit check. `None` forgets it.
    pub fn fence(&mut self, request_id: &str, ask: Option<Ask>) {
        match ask {
            Some(ask) => self.writes.fences.insert(request_id.into(), ask),
            None => self.writes.fences.remove(request_id),
        };
    }

    /// The store answered whether it refused this write, or could not tell.
    pub fn answered(&mut self, request_id: &str, outcome: Option<Landed>, now: Option<f64>) {
        self.writes.asking.remove(request_id);
        let Some(outcome) = outcome else {
            return; // Still unknown, so an ending stays unconfirmed.
        };
        if self.writes.fences.remove(request_id).is_none() {
            return; // The write itself reported first.
        }
        let late = self.writes.late.remove(request_id);
        let serial = late.or(self.writes.committing.get(request_id).copied());
        if outcome == Landed::Committed {
            self.landed(request_id, now);
            return; // A landed write is still waited for.
        }
        // Nothing landed, so there is no uncertain effect to review.
        self.writes.committing.remove(request_id);
        self.writes.unattempted(request_id);
        self.invoked.remove(request_id);
        if let Some(held) = serial.and_then(|serial| self.approvals.get(&serial)) {
            let event = outcome_of(Some(held), request_id, "revoked", now);
            self.audit.owe(event);
            self.audit.settled();
        }
    }

    /// The store committed an approved write. Returns whether the worker may have its receipt: only a commit that is
    /// still waited for and returns to an active assignment before its deadline. Nothing else shows that it came
    /// before the end, so its receipt is quarantined and the outcome is kept for review (PFL-152).
    pub fn committed(&mut self, request_id: &str, now: Option<f64>) -> bool {
        let serial = self.writes.committing.remove(request_id);
        self.writes.fences.remove(request_id);
        self.writes.late.remove(request_id);
        self.writes.ending.remove(request_id);
        self.landed(request_id, now);
        let held = serial.and_then(|serial| self.approvals.get(&serial));
        if held.is_some_and(|held| receivable(held, now)) {
            self.invoked.remove(request_id);
            return true;
        }
        let event = outcome_of(held, request_id, "quarantined", now);
        let handle = held.map(|held| held.receipt.handle.clone());
        self.fail(&handle.unwrap_or_default(), request_id, now);
        self.audit.owe(event);
        self.audit.settled();
        false
    }

    /// A commit failed. No other write of the assignment may start until its store was asked what became of it.
    /// Returns whether an ending already stopped waiting for it.
    pub(crate) fn failing(&mut self, handle: &str, request_id: &str) -> bool {
        if let Some(serial) = self.handles.get(handle) {
            self.writes.failing.insert(request_id.into(), *serial);
        }
        !self.writes.committing.contains_key(request_id)
    }

    /// Keep a failed commit for review unless it was refused in time. Returns whether its assignment had ended, so
    /// that the worker gets the denial of any ended write.
    pub(crate) fn failed(&mut self, handle: &str, id: &str, taken: bool, now: Option<f64>) -> bool {
        let live = self.held(handle).is_some_and(|held| receivable(held, now));
        let ending = self.writes.ending.remove(id);
        self.fail(handle, id, now);
        self.writes.failing.remove(id);
        if !self.writes.fences.contains_key(id) {
            // Its store call reported, and no store can be asked more.
            self.writes.late.remove(id);
        }
        taken || ending || !live
    }

    /// Record a call that was refused before the host could decide it. No release follows a refused one.
    pub fn refuse(
        &mut self,
        phase: &'static str,
        reason: &'static str,
        request_id: &str,
        worker: Option<&str>,
        resource: Option<&str>,
        now: Option<f64>,
    ) {
        if phase == "release" {
            self.invoked.remove(request_id);
        }
        let mut refused = called(
            request_id.into(),
            None,
            worker.unwrap_or_default(),
            phase,
            reason,
            now,
        );
        refused.requested_resource = resource.and_then(|resource| self.known(resource));
        self.audit.written(&refused);
    }

    /// What is not settled yet: the request IDs of calls and writes by what each waits for, the phases of the records
    /// that are owed, and the restrictions in force as level/resource. It names no assignment and holds no handle.
    pub fn pending(&self) -> [(&'static str, Vec<String>); 9] {
        let ids = |writes: &HashMap<String, u64>| writes.keys().cloned().collect();
        let writes = &self.writes;
        [
            ("invoked", self.invoked.keys().cloned().collect()),
            ("committing", ids(&writes.committing)),
            ("late", ids(&writes.late)),
            ("failing", ids(&writes.failing)),
            ("fences", writes.fences.keys().cloned().collect()),
            ("asking", writes.asking.iter().cloned().collect()),
            ("ending", writes.ending.iter().cloned().collect()),
            ("owed", self.audit.owed().map(Into::into).collect()),
            (
                "restrictions",
                self.restrictions
                    .iter()
                    .map(|(level, resource)| format!("{level}/{resource}"))
                    .collect(),
            ),
        ]
    }

    /// The assignments on a resource, for an ending that applies to all of them.
    pub(crate) fn on(&self, resource: &str) -> HashSet<u64> {
        let held = self.approvals.iter();
        held.filter(|(_, held)| held.request.resource == resource)
            .map(|(serial, _)| *serial)
            .collect()
    }
}

fn receivable(held: &Approval, now: Option<f64>) -> bool {
    held.state == crate::State::Active
        && now.is_some_and(|now| now.is_finite() && now < held.receipt.deadline)
}

fn outcome_of(
    held: Option<&Approval>,
    id: &str,
    reason: &'static str,
    now: Option<f64>,
) -> crate::Event {
    let request = held.map(|held| &held.request);
    let worker = request.map_or("", |request| &request.worker);
    crate::Event {
        requested_resource: request.map(|request| request.resource.clone()),
        ..called(id.into(), held, worker, "commit", reason, now)
    }
}
