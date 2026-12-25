//! One host shared by threads. It reads the clock while it decides, waits for writes and runs a whole protected
//! read or write. Nothing outside the host runs while it is locked, except its own clock and log and, for the
//! disclosure gate, the host's release check.

use crate::*;
use std::ops::{Deref, DerefMut};
use std::sync::{Condvar, LockResult, Mutex, MutexGuard, PoisonError, TryLockError};
use std::thread::{self, ThreadId};
use std::time::{Duration, Instant};

/// One reading in seconds, or `None` when it cannot be read. It is called while the host decides.
pub type Clock = Box<dyn Fn() -> Option<f64> + Send + Sync>;

/// Runs a step that blocks until another thread goes on. It lets go of what that thread may need meanwhile, such as
/// an interpreter lock.
pub type Idle = fn(&(dyn Fn() + Sync));

/// Why a protected call gave the worker nothing. Only `Denied` may reach the worker.
#[derive(Debug, PartialEq, Eq)]
pub enum Failed<E> {
    Denied,
    /// The provider's result lacks a field that it should release.
    Malformed,
    /// The provider or store failed. The failure is kept for review.
    Provider(E),
}

/// Where approved writes land. A staged write is invisible until `commit`.
pub trait Store {
    type Staged;
    type Error;
    fn prepare(&self, resource: &str, value: &str, id: &str) -> Result<Self::Staged, Self::Error>;
    fn commit(&self, staged: Self::Staged) -> Result<(), Self::Error>;
    fn abort(&self, staged: Self::Staged) -> Result<(), Self::Error>;
    /// How to ask this store to refuse a write, if it can. Without it an ending waits, then a write may land late.
    fn ask(&self) -> Option<Ask> {
        None
    }
}

/// `T` is what decides behind it: the host, or another mediator with the same lock, clock and log rules.
pub struct Gate<T: Send = Host> {
    host: Mutex<T>,
    /// The thread that is deciding, so its own log or clock cannot call back and wait for itself.
    deciding: Mutex<Option<ThreadId>>,
    /// How many decisions are over. `changed` tells of each one.
    turns: Mutex<u64>,
    changed: Condvar,
    clock: Clock,
    idle: Option<Idle>,
}

/// The host, held for one decision.
struct Turn<'a, T: Send = Host> {
    gate: &'a Gate<T>,
    host: Option<MutexGuard<'a, T>>,
}

impl<T: Send> Gate<T> {
    pub fn new(host: T, clock: Clock) -> Self {
        Gate {
            host: Mutex::new(host),
            deciding: Mutex::default(),
            turns: Mutex::default(),
            changed: Condvar::new(),
            clock,
            idle: None,
        }
    }

    /// Block only inside `idle`, for callers that hold a lock which the deciding thread may need.
    pub fn blocking_in(self, idle: Idle) -> Self {
        let idle = Some(idle);
        Gate { idle, ..self }
    }

    fn block(&self, step: &(dyn Fn() + Sync)) {
        match self.idle {
            Some(idle) => idle(step),
            None => step(),
        }
    }

    fn lock(&self) -> LockResult<MutexGuard<'_, T>> {
        if self.idle.is_none() {
            return self.host.lock();
        }
        loop {
            match self.host.try_lock() {
                Ok(host) => return Ok(host),
                Err(TryLockError::Poisoned(host)) => return Err(host),
                Err(TryLockError::WouldBlock) => self.block(&|| drop(self.host.lock())),
            }
        }
    }

    /// After a panic cut a decision short the host answers nothing, so every use is denied.
    fn enter(&self) -> Result<Turn<'_, T>, Refusal> {
        if self.decider() == Some(thread::current().id()) {
            return Err(Refusal::Unavailable);
        }
        let host = self.lock().map_err(|_| Refusal::Unavailable)?;
        self.decides(Some(thread::current().id()));
        let host = Some(host);
        Ok(Turn { gate: self, host })
    }

    fn decider(&self) -> Option<ThreadId> {
        let deciding = self.deciding.lock();
        *deciding.unwrap_or_else(PoisonError::into_inner)
    }

    fn turns(&self) -> MutexGuard<'_, u64> {
        self.turns.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn decides(&self, thread: Option<ThreadId>) {
        let mut deciding = self.deciding.lock().unwrap_or_else(PoisonError::into_inner);
        *deciding = thread;
    }

    /// Run one step on the host, such as a change of policy.
    pub fn with<R>(&self, step: impl FnOnce(&mut T) -> R) -> Result<R, Refusal> {
        Ok(step(&mut *self.enter()?))
    }

    /// Run one step on the host at one reading of its clock.
    pub fn timed<R>(&self, step: impl FnOnce(&mut T, Option<f64>) -> R) -> Result<R, Refusal> {
        let mut host = self.enter()?;
        let now = (self.clock)();
        Ok(step(&mut host, now))
    }
}

impl Gate {
    pub fn approve(
        &self,
        owner: &str,
        requester: Option<&str>,
        preapproved: bool,
        request: Request,
    ) -> Result<Receipt, Refusal> {
        self.approve_in(owner, requester, preapproved, request, None)
    }

    pub fn approve_in(
        &self,
        owner: &str,
        requester: Option<&str>,
        preapproved: bool,
        request: Request,
        task: Option<Task>,
    ) -> Result<Receipt, Refusal> {
        let clock = || (self.clock)();
        self.with(|host| host.approve_in(owner, requester, preapproved, request, task, clock))?
    }

    /// The task stops before the host is asked, because its messages and evidence sit outside the host. So a host
    /// that is busy, cannot decide or has no clock keeps none of it live. After an error the ending is not
    /// confirmed: call again. A call from the host's own log or clock is refused and stops nothing.
    pub fn end_task(&self, owner: &str, task: &Task, patience: Duration) -> Result<(), Refusal> {
        if self.decider() != Some(thread::current().id()) {
            task.stop(owner)?;
        }
        let mut host = self.enter()?;
        host.drain(patience, |host| task.serials(host));
        host.end_task(owner, task, (self.clock)())
    }

    /// The owner ends its assignment. It waits at most `patience` for a write that was already allowed to commit.
    pub fn close(
        &self,
        owner: &str,
        handle: &str,
        how: Ending,
        patience: Duration,
    ) -> Result<State, Refusal> {
        let mut host = self.enter()?;
        host.sever(handle, |held| held.owner == owner);
        host.drain(patience, |host| {
            host.serial(handle, |held| held.owner == owner)
        });
        // An ended assignment needs no reading: nothing is left to decide.
        let now = host.state(handle).filter(|state| open(*state));
        let now = now.and_then(|_| (self.clock)());
        host.close(owner, handle, how, now)
    }

    /// The assigned worker ends its assignment. Only its own surrender waits, so no caller stalls on another's write.
    pub fn surrender(
        &self,
        worker: &str,
        handle: &str,
        request_id: &str,
        patience: Duration,
    ) -> Result<State, Denied> {
        let mut host = self.enter().map_err(|_| Denied::Unavailable)?;
        host.sever(handle, |held| held.request.worker == worker);
        host.drain(patience, |host| {
            host.serial(handle, |held| held.request.worker == worker)
        });
        let now = (self.clock)();
        host.surrender(worker, handle, request_id, now)
    }

    /// A steward stops every assignment on a resource, after the writes already allowed to commit there.
    pub fn narrow(
        &self,
        how: Narrowing,
        actor: &str,
        level: &str,
        resource: &str,
        patience: Duration,
    ) -> Result<(), Refusal> {
        let mut host = self.enter()?;
        host.drain(patience, |host| {
            if host.governs(actor, level, resource) {
                host.on(resource)
            } else {
                HashSet::new()
            }
        });
        let now = (self.clock)();
        host.narrow(how, actor, level, resource, now)
    }

    /// Whether the store's commit came back in time for the worker to have its receipt.
    pub fn committed(&self, request_id: &str) -> bool {
        let receipt = self.timed(|host, now| host.committed(request_id, now));
        receipt.unwrap_or(false)
    }

    /// A commit failed. Ask its store what became of it, then keep the failure unless it was refused in time.
    /// Returns whether the assignment had ended.
    pub fn commit_failed(&self, handle: &str, request_id: &str, patience: Duration) -> bool {
        let Ok(mut host) = self.enter() else {
            return true;
        };
        let taken = host.failing(handle, request_id);
        let answered = |host: &mut Host| !host.writes.asking.contains(request_id);
        // An ending may have asked already. Ask again if that answer was lost.
        if host.wait(patience, answered) && host.writes.fences.contains_key(request_id) {
            host.ask(request_id);
            host.wait(patience, answered);
        }
        let now = (self.clock)();
        host.failed(handle, request_id, taken, now)
    }

    /// Record a call that was refused before the host could decide it.
    pub fn refuse(
        &self,
        phase: &'static str,
        reason: &'static str,
        request_id: &str,
        worker: Option<&str>,
        resource: Option<&str>,
    ) {
        // A host that cannot decide keeps no record either, and allows nothing.
        let _ =
            self.timed(|host, now| host.refuse(phase, reason, request_id, worker, resource, now));
    }

    /// The worker behind a request about its own access, such as a status question, and the ID of that request.
    /// An empty name is a caller that no channel proves. A proof that cannot be had is recorded and refused.
    pub fn caller(
        &self,
        phase: &'static str,
        prove: impl FnOnce() -> Result<Option<String>, Unavailable>,
    ) -> Option<(String, String)> {
        let id = random_hex::<12>().ok()?;
        let Ok(worker) = prove() else {
            self.refuse(phase, "verifier_unavailable", &id, None, None);
            return None;
        };
        Some((worker.unwrap_or_default(), id))
    }

    /// Record a message that is not one this host accepts.
    pub fn malformed(&self, phase: &'static str) {
        let id = random_hex::<12>().unwrap_or_default();
        self.refuse(phase, "malformed_request", &id, None, None);
    }

    /// Prove the caller again, then decide one use at a fresh reading. Returns the fields it may release.
    #[allow(clippy::too_many_arguments)] // Each fact comes from a different party.
    fn check(
        &self,
        phase: Phase,
        prove: &impl Fn() -> Result<Option<String>, Unavailable>,
        adapter: &impl Fn() -> Option<String>,
        handle: &str,
        action: &str,
        resource: &str,
        task: Option<&str>,
        request_id: &str,
    ) -> Result<Vec<String>, ()> {
        let Ok(worker) = prove() else {
            self.refuse(phase.name(), "verifier_unavailable", request_id, None, None);
            return Err(());
        };
        let adapter = adapter();
        let ask = Use {
            phase,
            // A missing proof cannot match any valid worker or recipient alias.
            worker: worker.as_deref().unwrap_or_default(),
            action,
            resource,
            request_id,
            adapter: adapter.as_deref(),
            task,
        };
        let decided = self.timed(|host, now| {
            let allowed = host.authorize(handle, ask, now);
            allowed.map(|()| host.fields(handle))
        });
        decided.map_err(drop)?.map_err(drop)
    }

    /// One protected read. `prove` names the worker that the caller's channel proves now and `adapter` the
    /// implementation as configured now. Both are asked before the provider call and again before the result
    /// leaves, and only the approved fields leave. `task` is the reference of the task that the caller names.
    #[allow(clippy::too_many_arguments)] // Each fact comes from a different party.
    pub fn read<T, E>(
        &self,
        prove: impl Fn() -> Result<Option<String>, Unavailable>,
        adapter: impl Fn() -> Option<String>,
        handle: &str,
        action: &str,
        resource: &str,
        task: Option<&str>,
        provider: impl FnOnce(&str, &str) -> Result<HashMap<String, T>, E>,
    ) -> Result<Vec<(String, T)>, Failed<E>> {
        let id = random_hex::<12>().map_err(|_| Failed::Denied)?;
        if action == "metadata.write" {
            // The method fixes the operation, so a write assignment never reads.
            match prove() {
                Ok(worker) => {
                    let (reason, worker) = ("outside_assignment", worker.as_deref());
                    self.refuse("invoke", reason, &id, worker, Some(resource));
                }
                Err(Unavailable) => self.refuse("invoke", "verifier_unavailable", &id, None, None),
            }
            return Err(Failed::Denied);
        }
        let check = |phase| {
            self.check(phase, &prove, &adapter, handle, action, resource, task, &id)
                .map_err(|()| Failed::Denied)
        };
        let fields = check(Phase::Invoke)?;
        let pending = Pending(self, handle, &id);
        let mut result = provider(resource, &id).map_err(Failed::Provider)?;
        if fields.is_empty() || !fields.iter().all(|field| result.contains_key(field)) {
            return Err(Failed::Malformed);
        }
        std::mem::forget(pending);
        check(Phase::Release)?;
        let released = fields.iter();
        Ok(released
            .filter_map(|field| result.remove_entry(field))
            .collect())
    }

    /// One protected write: stage the value, then commit it only if the assignment is still live. Nothing is visible
    /// before the second check, and the store is told how to be asked about it first.
    #[allow(clippy::too_many_arguments)] // Each fact comes from a different party.
    pub fn write<S: Store>(
        &self,
        prove: impl Fn() -> Result<Option<String>, Unavailable>,
        adapter: impl Fn() -> Option<String>,
        handle: &str,
        resource: &str,
        value: &str,
        store: &S,
        patience: Duration,
    ) -> Result<(), Failed<S::Error>> {
        let id = random_hex::<12>().map_err(|_| Failed::Denied)?;
        if !valid_alias(value) {
            self.malformed("invoke");
            return Err(Failed::Denied);
        }
        let write = "metadata.write";
        let check = |phase| {
            self.check(phase, &prove, &adapter, handle, write, resource, None, &id)
                .map_err(|()| Failed::Denied)
        };
        check(Phase::Invoke)?;
        let pending = Pending(self, handle, &id);
        let staged = store
            .prepare(resource, value, &id)
            .map_err(Failed::Provider)?;
        std::mem::forget(pending);
        let _ = self.with(|host| host.fence(&id, store.ask()));
        if let Err(denied) = check(Phase::Release) {
            let _ = self.with(|host| host.fence(&id, None));
            if store.abort(staged).is_err() {
                // The denial stands, and never shows the worker the store's error.
                self.refuse("abort", "abort_failed", &id, None, Some(resource));
            }
            return Err(denied);
        }
        if let Err(error) = store.commit(staged) {
            // Whether the effect landed is uncertain.
            return Err(if self.commit_failed(handle, &id, patience) {
                Failed::Denied
            } else {
                Failed::Provider(error)
            });
        }
        let receipt = self.committed(&id).then_some(());
        receipt.ok_or(Failed::Denied)
    }
}

/// An allowed call whose outcome is not known yet. Dropping it, even in a panic, keeps a failure for review.
struct Pending<'a>(&'a Gate, &'a str, &'a str);

impl Drop for Pending<'_> {
    fn drop(&mut self) {
        let Pending(gate, handle, id) = self;
        let _ = gate.timed(|host, now| host.fail(handle, id, now));
    }
}

impl Turn<'_> {
    /// Unlock the host until `done`, checked after each decision of another thread. False if that takes too long.
    fn wait(&mut self, patience: Duration, mut done: impl FnMut(&mut Host) -> bool) -> bool {
        let started = Instant::now();
        while !done(self) {
            let left = patience.saturating_sub(started.elapsed());
            if left.is_zero() {
                return false;
            }
            let gate = self.gate;
            // Read before the host is unlocked, so no decision after that is missed.
            let seen = *gate.turns();
            gate.decides(None);
            self.host = None;
            gate.block(&|| {
                let waiting = |turns: &mut u64| *turns == seen;
                drop(gate.changed.wait_timeout_while(gate.turns(), left, waiting));
            });
            // An ending still applies after another decision was cut short.
            self.host = Some(gate.lock().unwrap_or_else(PoisonError::into_inner));
            self.gate.decides(Some(thread::current().id()));
        }
        true
    }

    /// Wait for the writes of these assignments, so that none lands after the ending that follows. An assignment
    /// can start one meanwhile, so `covered` is read again each time. The host stays locked from here on.
    /// What was approved before the wait starts nothing new during it, also when the ending is then refused.
    fn drain(&mut self, patience: Duration, covered: impl Fn(&Host) -> HashSet<u64>) {
        let mut asked = HashSet::new();
        let stopping = covered(self);
        for serial in &stopping {
            if let Some(held) = self.approvals.get_mut(serial) {
                held.stopping += 1;
            }
        }
        if !self.wait(patience, |host| host.drained(&covered(host), &mut asked)) {
            let now = (self.gate.clock)();
            let left = covered(self);
            self.abandon(&left, now);
        }
        for serial in &stopping {
            if let Some(held) = self.approvals.get_mut(serial) {
                held.stopping -= 1;
            }
        }
    }
}

impl<T: Send> Deref for Turn<'_, T> {
    type Target = T;
    fn deref(&self) -> &T {
        self.host.as_ref().expect("held except while it waits")
    }
}

impl<T: Send> DerefMut for Turn<'_, T> {
    fn deref_mut(&mut self) -> &mut T {
        self.host.as_mut().expect("held except while it waits")
    }
}

impl<T: Send> Drop for Turn<'_, T> {
    fn drop(&mut self) {
        self.gate.decides(None);
        self.host = None;
        *self.gate.turns() += 1;
        self.gate.changed.notify_all();
    }
}
