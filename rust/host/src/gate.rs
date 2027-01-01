//! One host shared by threads. It reads the clock while it decides, waits for writes and runs a whole protected
//! read or write. Nothing outside the host runs while it is locked, except its own clock and log and, for the
//! disclosure gate, the host's release check.

use crate::*;
use std::collections::VecDeque;
use std::ops::{Deref, DerefMut};
use std::sync::{Condvar, Mutex, MutexGuard, PoisonError};
use std::thread::{self, Thread, ThreadId};
use std::time::{Duration, Instant};

/// One reading in seconds, or `None` when it cannot be read. It is called while the host decides.
pub type Clock = Box<dyn Fn() -> Option<f64> + Send + Sync>;

/// Runs a step that blocks until another thread goes on. It lets go of what that thread may need meanwhile, such as
/// an interpreter lock.
pub type Idle = fn(&(dyn Fn() + Sync));

/// How long others may take the turn before a waiting thread. After that it goes first, because an ending may be what
/// waits. In strict order from the start, every call would pay for a change of threads. It is also how long a free
/// turn is kept for that thread, and how long a thread waits before it looks again by itself.
const PASSED_OVER: Duration = Duration::from_millis(20);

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
    /// Only the thread whose turn it is locks the host, so nobody ever waits for this lock.
    host: Mutex<T>,
    turns: Mutex<Turns>,
    /// Wakes every ending that waits, after each decision.
    changed: Condvar,
    clock: Clock,
    idle: Option<Idle>,
}

#[derive(Default)]
struct Turns {
    /// The thread that is deciding. Its own log or clock cannot call back and wait for itself.
    deciding: Option<ThreadId>,
    /// How many decisions are over.
    over: u64,
    /// The threads that wait for their turn, and since when. The first one is woken when the turn is free.
    waiting: VecDeque<(Instant, Thread)>,
    /// When the last turn was given back.
    freed: Option<Instant>,
}

impl Turns {
    /// Whether nobody took the turn for so long that the first waiting thread may not come, as after a fork.
    fn unclaimed(&self) -> bool {
        self.freed.is_none_or(|at| at.elapsed() >= PASSED_OVER)
    }

    /// Whether this thread may take the turn now. Ask only once before `claim`: the answer changes with time.
    fn open_to(&self, me: ThreadId) -> bool {
        let first = self.waiting.front();
        let owed = first.is_some_and(|(since, t)| t.id() != me && since.elapsed() >= PASSED_OVER);
        self.deciding.is_none() && (!owed || self.unclaimed())
    }

    fn claim(&mut self, me: ThreadId) {
        if self.unclaimed() {
            // Whoever still waits adds itself again.
            self.waiting.clear();
        }
        self.waiting.retain(|(_, thread)| thread.id() != me);
        self.deciding = Some(me);
    }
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

    fn turns(&self) -> MutexGuard<'_, Turns> {
        self.turns.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn decider(&self) -> Option<ThreadId> {
        self.turns().deciding
    }

    /// Take the turn once no thread is deciding. A thread that had to wait has its turn before it leaves `idle`. It
    /// then competes for the interpreter lock only with threads that do not wait for this host.
    fn take<'a>(&'a self, mut turns: MutexGuard<'a, Turns>) {
        let me = thread::current();
        let since = Instant::now();
        while !turns.open_to(me.id()) {
            if turns
                .waiting
                .iter()
                .all(|(_, thread)| thread.id() != me.id())
            {
                turns.waiting.push_back((since, me.clone()));
            }
            drop(turns);
            thread::park_timeout(PASSED_OVER);
            turns = self.turns();
        }
        turns.claim(me.id());
    }

    /// Give the turn back, after the host is unlocked.
    fn leave(&self, mut turns: MutexGuard<'_, Turns>) {
        turns.deciding = None;
        turns.freed = Some(Instant::now());
        let first = turns.waiting.front().map(|(_, thread)| thread.clone());
        drop(turns);
        if let Some(first) = first {
            first.unpark();
        }
    }

    /// After a panic cut a decision short the host answers nothing, so every use is denied.
    fn enter(&self) -> Result<Turn<'_, T>, Refusal> {
        let me = thread::current().id();
        if self.decider() == Some(me) {
            return Err(Refusal::Unavailable);
        }
        let mut turns = self.turns();
        if turns.open_to(me) {
            turns.claim(me);
            drop(turns);
        } else {
            drop(turns);
            self.block(&|| self.take(self.turns()));
        }
        let mut turn = Turn {
            gate: self,
            host: None,
        };
        turn.host = Some(self.host.lock().map_err(|_| Refusal::Unavailable)?);
        Ok(turn)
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
        host.sever(handle, |held| held.owner.as_ref() == owner);
        host.drain(patience, |host| {
            host.serial(handle, |held| held.owner.as_ref() == owner)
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
        host.sever(handle, |held| held.worker.as_ref() == worker);
        host.drain(patience, |host| {
            host.serial(handle, |held| held.worker.as_ref() == worker)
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
            self.host = None;
            // Read before the turn is given back, so no decision after that is missed.
            let turns = gate.turns();
            let seen = turns.over;
            gate.leave(turns);
            gate.block(&|| {
                let waiting = |turns: &mut Turns| turns.over == seen;
                let woken = gate.changed.wait_timeout_while(gate.turns(), left, waiting);
                gate.take(woken.unwrap_or_else(PoisonError::into_inner).0);
            });
            // An ending still applies after another decision was cut short.
            self.host = Some(gate.host.lock().unwrap_or_else(PoisonError::into_inner));
        }
        true
    }

    fn wait_and_abandon(&mut self, patience: Duration, covered: &impl Fn(&Host) -> HashSet<u64>) {
        let mut asked = HashSet::new();
        if !self.wait(patience, |host| host.drained(&covered(host), &mut asked)) {
            let now = (self.gate.clock)();
            let left = covered(self);
            self.abandon(&left, now);
        }
    }

    /// Wait for the writes of these assignments, so that none lands after the ending that follows. An assignment
    /// can start one meanwhile, so `covered` is read again each time. The host stays locked from here on.
    /// What was approved before the wait starts nothing new during it, also when the ending is then refused.
    fn drain(&mut self, patience: Duration, covered: impl Fn(&Host) -> HashSet<u64>) {
        struct Stopping<'a, 'b> {
            turn: &'b mut Turn<'a>,
            serials: HashSet<u64>,
        }
        impl Drop for Stopping<'_, '_> {
            fn drop(&mut self) {
                if self.turn.host.is_none() {
                    let gate = self.turn.gate;
                    if gate.decider() != Some(thread::current().id()) {
                        gate.block(&|| gate.take(gate.turns()));
                    }
                    self.turn.host = Some(gate.host.lock().unwrap_or_else(PoisonError::into_inner));
                }
                if let Some(host) = self.turn.host.as_mut() {
                    for serial in &self.serials {
                        if let Some(held) = host.approvals.get_mut(serial) {
                            held.stopping -= 1;
                        }
                    }
                }
            }
        }
        let stopping = covered(self);
        for serial in &stopping {
            if let Some(held) = self.approvals.get_mut(serial) {
                held.stopping += 1;
            }
        }
        let guard = Stopping {
            turn: self,
            serials: stopping,
        };
        guard.turn.wait_and_abandon(patience, &covered);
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
        self.host = None;
        let mut turns = self.gate.turns();
        if turns.deciding == Some(thread::current().id()) {
            turns.over += 1;
            self.gate.leave(turns);
            self.gate.changed.notify_all();
        }
    }
}

#[cfg(test)]
mod turn_tests {
    use super::*;
    use std::panic::{catch_unwind, AssertUnwindSafe};
    use std::sync::atomic::{AtomicBool, Ordering::SeqCst};
    use std::sync::mpsc::channel;
    use std::sync::{Arc, Mutex};

    static DROP_PANIC: AtomicBool = AtomicBool::new(false);
    static DROP_HOOK: Mutex<Option<Box<dyn FnOnce() + Send>>> = Mutex::new(None);
    static DRAIN_PANIC: AtomicBool = AtomicBool::new(false);

    fn panicking_drop_idle(step: &(dyn Fn() + Sync)) {
        if DROP_PANIC.swap(false, SeqCst) {
            if let Some(hook) = DROP_HOOK.lock().unwrap().take() {
                hook();
            }
            panic!("idle panicked before re-taking turn");
        }
        step();
    }

    fn panicking_drain_idle(step: &(dyn Fn() + Sync)) {
        if DRAIN_PANIC.swap(false, SeqCst) {
            panic!("idle panicked during drain");
        }
        step();
    }

    #[test]
    fn a_thread_that_waited_long_goes_first_but_only_if_it_comes() {
        let gate = Gate::new((), Box::new(|| Some(0.0)));
        // It waits in the list and never comes, as after a fork.
        let gone = thread::spawn(thread::current).join().unwrap();
        let mut turns = gate.turns();
        let me = thread::current().id();
        turns.freed = Some(Instant::now());
        turns
            .waiting
            .push_back((Instant::now() - PASSED_OVER, gone.clone()));
        assert!(turns.open_to(gone.id()));
        assert!(!turns.open_to(me));
        drop(turns);
        let started = Instant::now();
        assert!(gate.with(|()| ()).is_ok());
        assert!(started.elapsed() < Duration::from_secs(5));
        assert!(gate.turns().waiting.is_empty());
    }

    #[test]
    fn a_turn_given_back_is_kept_for_a_thread_that_waited_long() {
        let gate = Gate::new((), Box::new(|| Some(0.0)));
        let long = thread::spawn(thread::current).join().unwrap();
        let me = thread::current().id();
        let mut turns = gate.turns();
        turns.claim(me);
        turns
            .waiting
            .push_back((Instant::now() - PASSED_OVER, long.clone()));
        let given = Instant::now();
        gate.leave(turns);
        let turns = gate.turns();
        let open = turns.open_to(me);
        // After a long pause of this thread the turn is free for all.
        assert!(!open || given.elapsed() >= PASSED_OVER);
        assert!(turns.open_to(long.id()));
    }

    #[test]
    fn turn_drop_does_not_release_another_threads_turn_after_block_panic() {
        let gate = Arc::new(
            Gate::new(crate::tests::host(), Box::new(|| Some(0.0)))
                .blocking_in(panicking_drop_idle),
        );
        let (t2_inside_tx, t2_inside_rx) = channel();
        let (t2_release_tx, t2_release_rx) = channel();
        let (t1_entered_tx, t1_entered_rx) = channel();

        *DROP_HOOK.lock().unwrap() = Some(Box::new(move || {
            t1_entered_tx.send(()).unwrap();
            t2_inside_rx.recv_timeout(Duration::from_secs(5)).unwrap();
        }));
        DROP_PANIC.store(true, SeqCst);

        thread::scope(|scope| {
            let g1 = Arc::clone(&gate);
            let t1 = scope.spawn(move || {
                catch_unwind(AssertUnwindSafe(|| {
                    let mut turn = g1.enter().unwrap();
                    let _ = turn.wait(Duration::from_secs(5), |_| false);
                }))
            });
            t1_entered_rx.recv_timeout(Duration::from_secs(5)).unwrap();
            let g2 = Arc::clone(&gate);
            let t2 = scope.spawn(move || {
                let me = thread::current().id();
                g2.with(|_| {
                    t2_inside_tx.send(()).unwrap();
                    t2_release_rx.recv_timeout(Duration::from_secs(5)).unwrap();
                    // T1 has already unwound and dropped its Turn; T2 must STILL be the sole decider!
                    assert_eq!(g2.decider(), Some(me));
                })
                .unwrap();
            });
            assert!(t1.join().unwrap().is_err());
            t2_release_tx.send(()).unwrap();
            t2.join().unwrap();
        });
        assert_eq!(gate.decider(), None);
    }

    #[test]
    fn drain_clears_stopping_when_wait_panics() {
        let mut host = crate::tests::host();
        let req = Request {
            worker: "worker-a".into(),
            action: "metadata.write".into(),
            resource: "alpha".into(),
            recipient: "worker-a".into(),
            duration: 60,
            request_key: "k-drain".into(),
            reads: None,
            capability: None,
            adapter: None,
            effect: None,
        };
        let handle = host
            .approve("owner", None, false, req, || Some(0.0))
            .unwrap()
            .handle;
        let serial = *host.handles.get(&handle).unwrap();
        let ask = Use {
            phase: Phase::Invoke,
            worker: "worker-a",
            action: "metadata.write",
            resource: "alpha",
            request_id: "r1",
            adapter: None,
            task: None,
        };
        host.authorize(&handle, ask, Some(0.0)).unwrap();
        let rel = Use {
            phase: Phase::Release,
            ..ask
        };
        host.authorize(&handle, rel, Some(0.0)).unwrap();
        let gate = Gate::new(host, Box::new(|| Some(0.0))).blocking_in(panicking_drain_idle);
        DRAIN_PANIC.store(true, SeqCst);
        let res = catch_unwind(AssertUnwindSafe(|| {
            let _ = gate.close("owner", &handle, Ending::Cancel, Duration::from_secs(5));
        }));
        assert!(res.is_err());
        let stopping = gate
            .with(|h| h.approvals.get(&serial).map(|a| a.stopping))
            .unwrap();
        assert_eq!(stopping, Some(0));
    }

    static INTERPRETER: Mutex<()> = Mutex::new(());
    static STALL: AtomicBool = AtomicBool::new(false);
    static STALL_HOOK: Mutex<Option<Box<dyn FnOnce() + Send>>> = Mutex::new(None);
    thread_local!(static HELD: std::cell::RefCell<Option<MutexGuard<'static, ()>>> = const { std::cell::RefCell::new(None) });

    /// Like the product's `idle`: let go of the interpreter lock during the wait and take it back after. When armed,
    /// it panics while the thread still holds that lock.
    fn interpreter_idle(step: &(dyn Fn() + Sync)) {
        if STALL.swap(false, SeqCst) {
            STALL_HOOK.lock().unwrap().take().unwrap()();
            panic!("idle panicked holding the interpreter lock");
        }
        let held = HELD.with(|held| held.borrow_mut().take());
        let had = held.is_some();
        drop(held);
        step();
        if had {
            HELD.with(|held| {
                *held.borrow_mut() =
                    Some(INTERPRETER.lock().unwrap_or_else(PoisonError::into_inner))
            });
        }
    }

    #[test]
    fn drain_unwinds_without_holding_the_interpreter_lock_against_the_turn() {
        let mut host = crate::tests::host();
        let req = Request {
            worker: "worker-a".into(),
            action: "metadata.write".into(),
            resource: "alpha".into(),
            recipient: "worker-a".into(),
            duration: 60,
            request_key: "k-lock".into(),
            reads: None,
            capability: None,
            adapter: None,
            effect: None,
        };
        let handle = host
            .approve("owner", None, false, req, || Some(0.0))
            .unwrap()
            .handle;
        let ask = Use {
            phase: Phase::Invoke,
            worker: "worker-a",
            action: "metadata.write",
            resource: "alpha",
            request_id: "r1",
            adapter: None,
            task: None,
        };
        host.authorize(&handle, ask, Some(0.0)).unwrap();
        let release = Use {
            phase: Phase::Release,
            ..ask
        };
        host.authorize(&handle, release, Some(0.0)).unwrap();
        let gate = Arc::new(Gate::new(host, Box::new(|| Some(0.0))).blocking_in(interpreter_idle));
        let (idle_tx, idle_rx) = channel();
        let (turn_tx, turn_rx) = channel();
        let (done_tx, done_rx) = channel();
        *STALL_HOOK.lock().unwrap() = Some(Box::new(move || {
            idle_tx.send(()).unwrap();
            turn_rx.recv_timeout(Duration::from_secs(5)).unwrap();
        }));
        STALL.store(true, SeqCst);
        let g1 = Arc::clone(&gate);
        thread::spawn(move || {
            HELD.with(|held| {
                *held.borrow_mut() =
                    Some(INTERPRETER.lock().unwrap_or_else(PoisonError::into_inner))
            });
            let _ = catch_unwind(AssertUnwindSafe(|| {
                let _ = g1.close("owner", &handle, Ending::Cancel, Duration::from_secs(5));
            }));
            done_tx.send(()).unwrap();
        });
        idle_rx.recv_timeout(Duration::from_secs(5)).unwrap();
        // Another thread has the turn and needs the interpreter lock that the first thread still holds.
        let g2 = Arc::clone(&gate);
        thread::spawn(move || {
            let _ = g2.with(|_| {
                turn_tx.send(()).unwrap();
                drop(INTERPRETER.lock().unwrap_or_else(PoisonError::into_inner));
            });
        });
        // Without the wait inside `block`, the first thread waits for the turn with the lock and neither goes on.
        assert!(done_rx.recv_timeout(Duration::from_secs(5)).is_ok());
    }
}
