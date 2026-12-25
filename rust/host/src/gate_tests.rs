//! Whole protected calls on threads. The provider, the store and the workers are small test parts.

use super::conversations::Conversations;
use super::disclosure::{Declassifier, Question, Transform};
use super::tests::{host, request};
use super::*;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering::SeqCst};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::{Arc, LazyLock, Mutex};
use std::thread;
use std::time::{Duration, Instant};

const LONG: Duration = Duration::from_secs(5);
const SHORT: Duration = Duration::from_millis(50);

/// A gate on a clock the test sets, with everything its log took.
struct Lab {
    gate: Arc<Gate>,
    now: Arc<AtomicU64>,
    events: Arc<Mutex<Vec<Event>>>,
}

fn lab() -> Lab {
    let events: Arc<Mutex<Vec<Event>>> = Arc::default();
    let kept = Arc::clone(&events);
    let mut host = host();
    host.audit = Audit::new(Box::new(move |event| {
        kept.lock().unwrap().push(event.clone());
        true
    }));
    host.govern([("security".into(), "owner".into(), "alpha".into())])
        .unwrap();
    host.project("region").unwrap();
    let now: Arc<AtomicU64> = Arc::default();
    let clock = Arc::clone(&now);
    let clock = Box::new(move || Some(clock.load(SeqCst) as f64));
    let gate = Arc::new(Gate::new(host, clock));
    Lab { gate, now, events }
}

impl Lab {
    fn approve(&self, key: &str, action: &str) -> String {
        let request = Request {
            action: action.into(),
            request_key: key.into(),
            ..request()
        };
        let approved = self.gate.approve("owner", None, false, request);
        approved.ok().unwrap().handle
    }

    fn told(&self) -> Vec<(&'static str, &'static str)> {
        let events = self.events.lock().unwrap();
        let told = events.iter().map(|event| (event.phase, event.reason));
        told.filter(|(phase, _)| *phase != "approve").collect()
    }

    fn cancel(&self, handle: &str, patience: Duration) -> Result<State, Refusal> {
        self.gate.close("owner", handle, Ending::Cancel, patience)
    }

    fn read(
        &self,
        handle: &str,
        provider: impl FnOnce() -> Result<HashMap<String, &'static str>, ()>,
    ) -> Result<Vec<(String, &'static str)>, Failed<()>> {
        let provider = |_: &str, _: &str| provider();
        self.gate.read(
            proven,
            || None,
            handle,
            "metadata.read",
            "alpha",
            None,
            provider,
        )
    }

    fn write(&self, handle: &str, store: &Shelf) -> Result<(), Failed<()>> {
        self.gate
            .write(proven, || None, handle, "alpha", "ready", store, SHORT)
    }
}

fn proven() -> Result<Option<String>, Unavailable> {
    Ok(Some("worker-a".into()))
}

fn metadata() -> Result<HashMap<String, &'static str>, ()> {
    let fields = [("region", "east"), ("private", "canary")];
    Ok(fields.map(|(name, value)| (name.into(), value)).into())
}

/// A store that commits when the test lets it, and answers questions as told.
struct Shelf {
    gate: Arc<Gate>,
    entered: Sender<()>,
    resume: Mutex<Receiver<Result<(), ()>>>,
    /// `None` for a store that cannot be asked.
    answer: Option<Arc<Mutex<Option<Landed>>>>,
}

impl Store for Shelf {
    type Staged = ();
    type Error = ();
    fn prepare(&self, _: &str, _: &str, _: &str) -> Result<(), ()> {
        Ok(())
    }
    fn commit(&self, (): ()) -> Result<(), ()> {
        self.entered.send(()).unwrap();
        self.resume.lock().unwrap().recv_timeout(LONG).unwrap()
    }
    fn abort(&self, (): ()) -> Result<(), ()> {
        Err(())
    }
    fn ask(&self) -> Option<Ask> {
        let (gate, answer) = (Arc::clone(&self.gate), Arc::clone(self.answer.as_ref()?));
        Some(Arc::new(move |id| {
            let (gate, answer, id) = (Arc::clone(&gate), Arc::clone(&answer), id.to_string());
            thread::spawn(move || {
                let answer = *answer.lock().unwrap();
                gate.timed(|host, now| host.answered(&id, answer, now))
            });
            true
        }))
    }
}

type Shelved = (Shelf, Receiver<()>, Sender<Result<(), ()>>);

fn shelf(lab: &Lab, answer: Option<Arc<Mutex<Option<Landed>>>>) -> Shelved {
    let ((entered, waits), (go, resume)) = (channel(), channel());
    let shelf = Shelf {
        gate: Arc::clone(&lab.gate),
        entered,
        resume: Mutex::new(resume),
        answer,
    };
    (shelf, waits, go)
}

#[test]
fn a_read_releases_only_the_approved_fields_and_only_while_it_is_live() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.read");
    let released = lab.read(&handle, metadata);
    assert_eq!(released, Ok(vec![("region".into(), "east")]));
    let ended = lab.read(&handle, || {
        assert_eq!(lab.cancel(&handle, SHORT), Ok(State::Cancelled));
        metadata()
    });
    assert_eq!(ended, Err(Failed::Denied));
    let after = lab.read(&handle, || panic!("a denied read reached the provider"));
    assert_eq!(after, Err(Failed::Denied));
    let approved = ("invoke", APPROVED);
    let told = [
        approved,
        ("release", APPROVED),
        approved,
        ("cancelled", APPROVED),
        ("release", "cancelled"),
        ("invoke", "cancelled"),
    ];
    assert_eq!(lab.told(), told);
}

#[test]
fn a_read_that_asks_for_a_write_is_recorded_and_reaches_no_provider() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.write");
    for proof in [proven(), Err(Unavailable)] {
        let prove = || proof.clone();
        let provider = |_: &str, _: &str| -> Result<HashMap<String, ()>, ()> { unreachable!() };
        let (write, alpha) = ("metadata.write", "alpha");
        let read = lab
            .gate
            .read(prove, || None, &handle, write, alpha, None, provider);
        assert_eq!(read, Err(Failed::Denied));
    }
    let events = lab.events.lock().unwrap();
    let named = |event: &Event| (event.principal.clone(), event.requested_resource.clone());
    let refused = events.iter().filter(|event| event.phase == "invoke");
    let refused: Vec<_> = refused.map(|event| (event.reason, named(event))).collect();
    let worker = (Some("worker-a".into()), Some("alpha".into()));
    let nobody = ("verifier_unavailable", (None, None));
    assert_eq!(refused, [("outside_assignment", worker), nobody]);
}

#[test]
fn every_provider_failure_is_kept_for_review() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.read");
    assert_eq!(lab.read(&handle, || Err(())), Err(Failed::Provider(())));
    let partial = lab.read(&handle, || {
        Ok(HashMap::from([("private".into(), "canary")]))
    });
    assert_eq!(partial, Err(Failed::Malformed));
    let panicked = AssertUnwindSafe(|| lab.read(&handle, || panic!("the provider died")));
    assert!(catch_unwind(panicked).is_err());
    let failed = [("invoke", APPROVED), ("failed", "retry_permitted")];
    assert_eq!(lab.told(), failed.repeat(3));
    // A panic outside the host leaves it able to decide.
    assert!(lab.read(&handle, metadata).is_ok());
    // A host that was never told which field to release takes any result as malformed.
    let bare = Gate::new(host(), Box::new(|| Some(0.0)));
    let handle = bare.approve("owner", None, false, request());
    let handle = handle.ok().unwrap().handle;
    let provider = |_: &str, _: &str| metadata();
    let read = bare.read(
        proven,
        || None,
        &handle,
        "metadata.read",
        "alpha",
        None,
        provider,
    );
    assert_eq!(read, Err(Failed::Malformed));
}

/// A worker known by the channel number it was started with.
struct Peer {
    channel: u8,
    instance: Arc<Mutex<Result<String, Unavailable>>>,
}

impl Worker for Peer {
    type Channel = u8;
    type Instance = String;

    fn instance(&self) -> Result<String, Unavailable> {
        self.instance.lock().unwrap().clone()
    }

    fn is(&self, instance: &String) -> Result<bool, Unavailable> {
        Ok(self.instance()? == *instance)
    }
    fn proves(&self, channel: &u8) -> Result<bool, Unavailable> {
        Ok(self.channel == *channel)
    }
}

/// A worker that is unbound while it proves its channel.
struct Leaving<'a>(&'a Workers<Leaving<'a>>);

impl Worker for Leaving<'_> {
    type Channel = u8;
    type Instance = ();

    fn instance(&self) -> Result<(), Unavailable> {
        Ok(())
    }

    fn is(&self, _: &()) -> Result<bool, Unavailable> {
        Ok(true)
    }

    fn proves(&self, _: &u8) -> Result<bool, Unavailable> {
        self.0.unbind("worker-a");
        Ok(true)
    }
}

/// A worker that is unbound while it proves its channel, and whose own cleanup calls the registry.
struct Last;

static LAST: LazyLock<Workers<Last>> = LazyLock::new(Workers::default);

impl Worker for Last {
    type Channel = u8;
    type Instance = ();

    fn instance(&self) -> Result<(), Unavailable> {
        Ok(())
    }

    fn is(&self, _: &()) -> Result<bool, Unavailable> {
        Ok(true)
    }

    fn proves(&self, _: &u8) -> Result<bool, Unavailable> {
        LAST.unbind("worker-a");
        Ok(true)
    }
}

impl Drop for Last {
    fn drop(&mut self) {
        LAST.unbind("worker-a");
    }
}

#[test]
fn a_worker_unbound_while_it_is_asked_is_dropped_with_nothing_locked() {
    assert_eq!(LAST.bind("worker-a", Last), Ok(true));
    let (told, answer) = channel();
    thread::spawn(move || told.send(LAST.verify(&1)));
    assert_eq!(answer.recv_timeout(LONG), Ok(Ok(None)));
}

fn peer(channel: u8, instance: &str) -> Peer {
    let instance = Arc::new(Mutex::new(Ok(instance.into())));
    Peer { channel, instance }
}

#[test]
fn a_channel_proves_one_live_instance_or_nobody() {
    let workers = Workers::default();
    let first = peer(1, "pod-1");
    let instance = Arc::clone(&first.instance);
    assert_eq!(workers.bind("worker-a", first), Ok(true));
    assert_eq!(workers.bind("worker-b", peer(2, "pod-2")), Ok(true));
    assert_eq!(workers.verify(&1), Ok(Some("worker-a".into())));
    assert_eq!(workers.verify(&3), Ok(None));
    // Two aliases behind one channel prove neither.
    assert_eq!(workers.bind("worker-c", peer(2, "pod-2")), Ok(true));
    assert_eq!(workers.verify(&2), Ok(None));
    // A replacement is another instance, and its alias is spent even after it is unbound.
    *instance.lock().unwrap() = Ok("pod-9".into());
    assert_eq!(workers.verify(&1), Ok(None));
    *instance.lock().unwrap() = Err(Unavailable);
    assert_eq!(workers.verify(&1), Err(Unavailable));
    workers.unbind("worker-a");
    assert_eq!(workers.verify(&1), Ok(None));
    assert_eq!(workers.bind("worker-a", peer(1, "pod-1")), Ok(false));
    assert_eq!(workers.verify(&1), Ok(None));
    let leaving = Workers::default();
    assert_eq!(leaving.bind("worker-a", Leaving(&leaving)), Ok(true));
    assert_eq!(leaving.verify(&1), Ok(None));
}

#[test]
fn unbinding_the_worker_during_the_read_gives_one_read_and_no_result() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.read");
    let workers = Workers::default();
    assert_eq!(workers.bind("worker-a", peer(1, "pod-1")), Ok(true));
    let mut reads = 0;
    let provider = |_: &str, _: &str| {
        reads += 1;
        workers.unbind("worker-a");
        metadata()
    };
    let prove = || workers.verify(&1);
    let read = lab.gate.read(
        prove,
        || None,
        &handle,
        "metadata.read",
        "alpha",
        None,
        provider,
    );
    assert_eq!((read, reads), (Err(Failed::Denied), 1));
    assert_eq!(
        lab.told(),
        [("invoke", APPROVED), ("release", "wrong_recipient")]
    );
    let lost = || Err(Unavailable);
    let provider = |_: &str, _: &str| -> Result<HashMap<String, ()>, ()> { unreachable!() };
    let read = lab.gate.read(
        lost,
        || None,
        &handle,
        "metadata.read",
        "alpha",
        None,
        provider,
    );
    assert_eq!(read, Err(Failed::Denied));
    assert_eq!(lab.told().last(), Some(&("invoke", "verifier_unavailable")));
}

#[test]
fn an_ending_waits_for_a_commit_already_allowed_and_nothing_else_does() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.write");
    let peer = lab.approve("two", "metadata.read");
    let (shelf, entered, go) = shelf(&lab, None);
    let done = AtomicBool::new(false);
    thread::scope(|scope| {
        let write = scope.spawn(|| lab.write(&handle, &shelf));
        entered.recv_timeout(LONG).unwrap();
        let ending = scope.spawn(|| {
            let ended = lab.cancel(&handle, LONG);
            assert!(done.load(SeqCst), "the ending overtook the commit");
            ended
        });
        thread::sleep(SHORT);
        assert!(lab.read(&peer, metadata).is_ok());
        done.store(true, SeqCst);
        go.send(Ok(())).unwrap();
        assert_eq!(write.join().unwrap(), Ok(()));
        assert_eq!(ending.join().unwrap(), Ok(State::Cancelled));
    });
}

/// How often the gate below blocked.
static BLOCKED: AtomicU64 = AtomicU64::new(0);

#[test]
fn a_call_blocks_in_idle_and_only_while_it_must_wait() {
    let Lab { gate, now, events } = lab();
    let idle = |step: &(dyn Fn() + Sync)| {
        BLOCKED.fetch_add(1, SeqCst);
        step();
    };
    let gate = Arc::new(Arc::into_inner(gate).unwrap().blocking_in(idle));
    let lab = Lab { gate, now, events };
    let blocked = |times: u64| {
        let started = Instant::now();
        while BLOCKED.load(SeqCst) < times {
            assert!(started.elapsed() < LONG, "blocked outside idle");
            thread::yield_now();
        }
    };
    let handle = lab.approve("one", "metadata.write");
    let peer = lab.approve("two", "metadata.read");
    assert!(lab.read(&peer, metadata).is_ok());
    assert_eq!(BLOCKED.load(SeqCst), 0);
    thread::scope(|scope| {
        let (entered, inside) = channel();
        let (go, gone) = channel();
        let deciding = scope.spawn({
            let gate = &lab.gate;
            move || gate.with(|_| entered.send(()).and(Ok(gone.recv_timeout(LONG))))
        });
        inside.recv_timeout(LONG).unwrap();
        let read = scope.spawn(|| lab.read(&peer, metadata));
        blocked(1);
        go.send(()).unwrap();
        assert!(read.join().unwrap().is_ok());
        assert!(deciding.join().unwrap().is_ok());
    });
    let before = BLOCKED.load(SeqCst);
    let (shelf, entered, go) = shelf(&lab, None);
    thread::scope(|scope| {
        let write = scope.spawn(|| lab.write(&handle, &shelf));
        entered.recv_timeout(LONG).unwrap();
        let ending = scope.spawn(|| lab.cancel(&handle, LONG));
        blocked(before + 1);
        go.send(Ok(())).unwrap();
        assert_eq!(write.join().unwrap(), Ok(()));
        assert_eq!(ending.join().unwrap(), Ok(State::Cancelled));
    });
}

/// A commit fails while an ending waits for the store's answer. `told`: the store can tell by then.
fn fails_while_an_ending_waits(told: bool) {
    let lab = lab();
    let handle = lab.approve("one", "metadata.write");
    let answer = Arc::new(Mutex::new(None));
    let (shelf, entered, go) = shelf(&lab, Some(Arc::clone(&answer)));
    thread::scope(|scope| {
        let write = scope.spawn(|| lab.write(&handle, &shelf));
        entered.recv_timeout(LONG).unwrap();
        let ending = scope.spawn(|| lab.cancel(&handle, LONG));
        // The ending asked the store to refuse the commit, and the store could not tell yet.
        let asked =
            |host: &mut Host| !host.writes.ending.is_empty() && host.writes.asking.is_empty();
        let waited = Instant::now();
        while lab.gate.with(asked) != Ok(true) {
            assert!(waited.elapsed() < LONG, "the ending never asked");
            thread::sleep(Duration::from_millis(1));
        }
        if told {
            *answer.lock().unwrap() = Some(Landed::Revoked);
        }
        go.send(Err(())).unwrap();
        assert_eq!(write.join().unwrap(), Err(Failed::Denied));
        if !told {
            // The ending still waits, so the assignment is live and only the ending's question gives the denial.
            let late = |host: &mut Host| host.writes.late.keys().next().cloned();
            let id = lab.gate.with(late).unwrap().unwrap();
            let refused = |host: &mut Host, now| host.answered(&id, Some(Landed::Revoked), now);
            assert_eq!(lab.gate.timed(refused), Ok(()));
        }
        assert_eq!(ending.join().unwrap(), Ok(State::Cancelled));
    });
}

#[test]
fn a_commit_that_fails_while_an_ending_waits_shows_the_worker_only_a_denial() {
    fails_while_an_ending_waits(true);
}

/// Without `ending` in `Host::failed` the first test passes whenever the ending wins the lock. This one cannot.
#[test]
fn a_commit_that_fails_before_its_store_can_tell_shows_the_worker_only_a_denial() {
    fails_while_an_ending_waits(false);
}

#[test]
fn a_commit_that_outlasts_the_ending_gives_no_receipt() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.write");
    let (shelf, entered, go) = shelf(&lab, None);
    thread::scope(|scope| {
        let write = scope.spawn(|| lab.write(&handle, &shelf));
        entered.recv_timeout(LONG).unwrap();
        let started = Instant::now();
        assert_eq!(lab.cancel(&handle, SHORT), Ok(State::Cancelled));
        assert!(started.elapsed() < LONG);
        go.send(Ok(())).unwrap();
        assert_eq!(write.join().unwrap(), Err(Failed::Denied));
    });
    let told = [
        ("invoke", APPROVED),
        ("release", APPROVED),
        ("failed", "retry_permitted"),
        ("cancelled", APPROVED),
        ("commit", "quarantined"),
    ];
    assert_eq!(lab.told(), told);
}

#[test]
fn an_ending_is_unconfirmed_until_the_store_says_what_became_of_the_write() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.write");
    let answer = Arc::new(Mutex::new(None));
    let (shelf, entered, go) = shelf(&lab, Some(Arc::clone(&answer)));
    thread::scope(|scope| {
        let write = scope.spawn(|| lab.write(&handle, &shelf));
        entered.recv_timeout(LONG).unwrap();
        assert_eq!(lab.cancel(&handle, SHORT), Err(Refusal::MayLand));
        let state = lab.gate.with(|host| host.state(&handle));
        assert_eq!(state, Ok(Some(State::Cancelled)));
        *answer.lock().unwrap() = Some(Landed::Revoked);
        assert_eq!(lab.cancel(&handle, LONG), Ok(State::Cancelled));
        go.send(Err(())).unwrap();
        // Its assignment had ended, so the worker never sees the store's error.
        assert_eq!(write.join().unwrap(), Err(Failed::Denied));
    });
    assert_eq!(lab.told().last(), Some(&("commit", "revoked")));
}

#[test]
fn an_unknown_outcome_blocks_the_next_use_of_that_assignment_only() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.write");
    let answer = Arc::new(Mutex::new(None));
    let (shelf, _entered, go) = shelf(&lab, Some(Arc::clone(&answer)));
    go.send(Err(())).unwrap();
    assert_eq!(lab.write(&handle, &shelf), Err(Failed::Provider(())));
    assert_eq!(lab.write(&handle, &shelf), Err(Failed::Denied));
    assert_eq!(lab.told().last(), Some(&("invoke", "outcome_unknown")));
    // A required narrower operation is checked before the unknown outcome.
    let narrower = |resources: &[&str]| {
        let resources = resources.iter().map(|name| name.to_string());
        let required = lab.gate.with(|host| {
            host.require_narrower(resources).unwrap();
            host.settle("owner", "alpha", Some(0.0))
        });
        assert_eq!(required, Ok(Ok(())));
    };
    narrower(&["alpha"]);
    assert_eq!(lab.write(&handle, &shelf), Err(Failed::Denied));
    assert_eq!(lab.told().last(), Some(&("invoke", "narrower_required")));
    narrower(&[]);
    *answer.lock().unwrap() = Some(Landed::Committed);
    let settled = Instant::now();
    while lab.gate.with(|host| host.undecided(1)) != Ok(false) {
        assert!(settled.elapsed() < LONG);
        thread::sleep(Duration::from_millis(1));
    }
    go.send(Ok(())).unwrap();
    assert_eq!(lab.write(&handle, &shelf), Ok(()));
}

/// Allow the commit of a write "w", whose store has one question open. Returns every question the store gets.
fn asked_about(lab: &Lab, handle: &str) -> Arc<Mutex<Vec<String>>> {
    let asked = Arc::new(Mutex::new(Vec::new()));
    let kept = Arc::clone(&asked);
    let ask: Ask = Arc::new(move |id| {
        kept.lock().unwrap().push(id.to_string());
        true
    });
    let written = |phase| Use {
        phase,
        worker: "worker-a",
        action: "metadata.write",
        resource: "alpha",
        request_id: "w",
        adapter: None,
        task: None,
    };
    let started = lab.gate.with(|host| {
        host.authorize(handle, written(Phase::Invoke), Some(0.0))?;
        host.fence("w", Some(ask));
        host.authorize(handle, written(Phase::Release), Some(0.0))?;
        host.ask("w"); // An older question is still running.
        Ok::<_, Denied>(())
    });
    assert_eq!(started, Ok(Ok(())));
    asked
}

#[test]
fn an_ending_asks_again_when_an_older_question_fails() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.write");
    let asked = asked_about(&lab, &handle);
    let answer = |landed| lab.gate.timed(|host, now| host.answered("w", landed, now));
    thread::scope(|scope| {
        let ending = scope.spawn(|| lab.cancel(&handle, LONG));
        thread::sleep(SHORT);
        assert_eq!(asked.lock().unwrap().len(), 1);
        assert_eq!(answer(None), Ok(()));
        let waited = Instant::now();
        while asked.lock().unwrap().len() < 2 {
            assert!(waited.elapsed() < LONG, "the ending never asked");
            thread::sleep(Duration::from_millis(1));
        }
        // Its own question could not tell either. An ending asks once.
        assert_eq!(answer(None), Ok(()));
        thread::sleep(SHORT);
        assert_eq!(asked.lock().unwrap().len(), 2);
        assert_eq!(answer(Some(Landed::Revoked)), Ok(()));
        assert_eq!(ending.join().unwrap(), Ok(State::Cancelled));
    });
}

#[test]
fn a_failed_commit_asks_again_when_an_older_question_gets_no_answer() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.write");
    let asked = asked_about(&lab, &handle);
    let answer = |landed| lab.gate.timed(|host, now| host.answered("w", landed, now));
    thread::scope(|scope| {
        let failed = scope.spawn(|| lab.gate.commit_failed(&handle, "w", LONG));
        // It keeps the host locked from this entry until it waits.
        while lab.gate.with(|host| host.writes.failing.is_empty()) != Ok(false) {
            assert!(!failed.is_finished());
            thread::yield_now();
        }
        assert_eq!(asked.lock().unwrap().len(), 1);
        assert_eq!(answer(None), Ok(()));
        while asked.lock().unwrap().len() < 2 {
            assert!(!failed.is_finished(), "a lost answer was the last word");
            thread::yield_now();
        }
        assert_eq!(answer(Some(Landed::Revoked)), Ok(()));
        assert!(!failed.join().unwrap(), "nothing ended the assignment");
    });
    // The store refused the write, so there is no failure to keep.
    assert_eq!(lab.told().last(), Some(&("commit", "revoked")));
    assert_eq!(lab.gate.with(|host| host.undecided(1)), Ok(false));
}

/// The ending runs on a thread that is joined only after its answer, so a host that waits for itself fails here.
#[test]
fn a_log_that_calls_the_host_back_after_an_ending_waited_is_refused() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.write");
    asked_about(&lab, &handle);
    let (called, heard) = channel();
    let (gate, ending) = (Arc::clone(&lab.gate), Arc::clone(&lab.gate));
    let log = move |event: &Event| {
        if event.phase == "cancelled" {
            called.send(gate.with(|_| ())).unwrap();
        }
        true
    };
    let replaced = lab.gate.with(|host| host.audit = Audit::new(Box::new(log)));
    assert_eq!(replaced, Ok(()));
    let ended = thread::spawn(move || ending.close("owner", &handle, Ending::Cancel, LONG));
    // The ending keeps the host locked from this entry until it waits.
    while lab.gate.with(|host| host.writes.ending.is_empty()) != Ok(false) {
        assert!(!ended.is_finished());
        thread::yield_now();
    }
    let refused = |host: &mut Host, now| host.answered("w", Some(Landed::Revoked), now);
    assert_eq!(lab.gate.timed(refused), Ok(()));
    assert_eq!(heard.recv_timeout(LONG), Ok(Err(Refusal::Unavailable)));
    assert_eq!(ended.join().unwrap(), Ok(State::Cancelled));
}

#[test]
fn an_ending_that_gives_up_on_its_own_write_leaves_a_peers_write_alone() {
    let lab = lab();
    let handles = ["one", "two"].map(|key| lab.approve(key, "metadata.write"));
    let (first, first_entered, first_go) = shelf(&lab, None);
    let (second, second_entered, second_go) = shelf(&lab, None);
    thread::scope(|scope| {
        let one = scope.spawn(|| lab.write(&handles[0], &first));
        first_entered.recv_timeout(LONG).unwrap();
        let two = scope.spawn(|| lab.write(&handles[1], &second));
        second_entered.recv_timeout(LONG).unwrap();
        // Both commits are held, so this ending can only run out of patience.
        assert_eq!(lab.cancel(&handles[0], SHORT), Ok(State::Cancelled));
        second_go.send(Ok(())).unwrap();
        assert_eq!(two.join().unwrap(), Ok(()));
        first_go.send(Ok(())).unwrap();
        assert_eq!(one.join().unwrap(), Err(Failed::Denied));
    });
    let admitted = [("invoke", APPROVED), ("release", APPROVED)];
    let ended = [
        ("failed", "retry_permitted"),
        ("cancelled", APPROVED),
        ("commit", "quarantined"),
    ];
    assert_eq!(lab.told(), [&admitted[..], &admitted, &ended].concat());
}

#[test]
fn a_write_started_while_an_ending_waits_is_waited_for_too() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.write");
    let (first, first_entered, first_go) = shelf(&lab, None);
    let (second, second_entered, second_go) = shelf(&lab, None);
    let done = AtomicBool::new(false);
    thread::scope(|scope| {
        let one = scope.spawn(|| lab.write(&handle, &first));
        first_entered.recv_timeout(LONG).unwrap();
        let ending = scope.spawn(|| {
            let narrow = Narrowing::Restrict;
            let ended = lab.gate.narrow(narrow, "security", "owner", "alpha", LONG);
            assert!(done.load(SeqCst), "the ending overtook the second commit");
            ended
        });
        thread::sleep(SHORT); // The ending has chosen what to wait for.
        let two = scope.spawn(|| lab.write(&lab.approve("two", "metadata.write"), &second));
        second_entered.recv_timeout(LONG).unwrap();
        first_go.send(Ok(())).unwrap();
        assert_eq!(one.join().unwrap(), Ok(()));
        thread::sleep(SHORT);
        done.store(true, SeqCst);
        second_go.send(Ok(())).unwrap();
        assert_eq!(two.join().unwrap(), Ok(()));
        assert_eq!(ending.join().unwrap(), Ok(()));
    });
}

#[test]
fn a_write_whose_assignment_ends_before_the_commit_check_is_aborted() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.write");
    let (shelf, _entered, _go) = shelf(&lab, None);
    let asked = AtomicU64::new(0);
    let prove = || {
        if asked.fetch_add(1, SeqCst) == 1 {
            lab.now.store(10, SeqCst);
        }
        proven()
    };
    let write = lab
        .gate
        .write(prove, || None, &handle, "alpha", "ready", &shelf, SHORT);
    assert_eq!(write, Err(Failed::Denied));
    let told = [
        ("invoke", APPROVED),
        ("release", "expired"),
        ("abort", "abort_failed"),
    ];
    assert_eq!(lab.told(), told);
}

#[test]
fn a_worker_asks_about_its_own_access_only_through_a_proof() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.read");
    lab.gate
        .with(|host| host.reveal(vec![State::Cancelled]))
        .unwrap();
    let status = |worker: &str, id: &str| {
        let asked = lab.gate.timed(|host, now| {
            let state = host.status(worker, &handle, id, now)?;
            Ok::<_, Denied>(host.told(state))
        });
        asked.unwrap()
    };
    // The proof names the worker, and each request gets its own ID.
    let (worker, id) = lab.gate.caller("status", proven).unwrap();
    assert_eq!((worker.as_str(), id.len()), ("worker-a", 24));
    assert_ne!(lab.gate.caller("status", proven).unwrap().1, id);
    assert_eq!(status(&worker, &id), Ok((true, None)));
    // A proof that cannot be had is recorded and answers nothing. A channel that proves nobody is nobody.
    assert_eq!(lab.gate.caller("status", || Err(Unavailable)), None);
    let (nobody, id) = lab.gate.caller("status", || Ok(None)).unwrap();
    assert!(nobody.is_empty() && status(&nobody, &id).is_err());
    let unlisted = |host: &mut Host| host.discover("", "alpha", "discovery", Some(0.0));
    assert_eq!(lab.gate.with(unlisted).unwrap(), Err(Denied::Unverified));
    // The worker hears how its assignment ended only where policy shows that ending.
    lab.cancel(&handle, SHORT).unwrap();
    assert_eq!(
        status("worker-a", "after"),
        Ok((false, Some(State::Cancelled)))
    );
    lab.gate.with(|host| host.reveal(Vec::new())).unwrap();
    assert_eq!(status("worker-a", "hidden"), Ok((false, None)));
    let told = [
        ("status", "approved"),
        ("status", "verifier_unavailable"),
        ("status", "wrong_worker"),
        ("discover", "unverified"),
        ("cancelled", "approved"),
        ("status", "cancelled"),
        ("status", "cancelled"),
    ];
    assert_eq!(lab.told(), told);
}

#[test]
fn a_clock_or_log_that_calls_the_host_back_is_refused() {
    let slot: Arc<Mutex<Option<Arc<Gate>>>> = Arc::default();
    let called = Arc::clone(&slot);
    let clock = Box::new(move || {
        let gate = called.lock().unwrap().clone()?;
        gate.with(|host| host.state("unknown")).err().map(|_| 0.0)
    });
    let gate = Arc::new(Gate::new(host(), clock));
    *slot.lock().unwrap() = Some(Arc::clone(&gate));
    // The call back failed, so the clock answered.
    assert!(gate.approve("owner", None, false, request()).is_ok());
    *slot.lock().unwrap() = None;
}

#[test]
fn a_decision_cut_short_leaves_a_host_that_allows_nothing() {
    let lab = lab();
    let handle = lab.approve("one", "metadata.read");
    let cut = AssertUnwindSafe(|| lab.gate.with(|_| panic!("a fault in the host")));
    assert!(catch_unwind(cut).is_err());
    let read = lab.read(&handle, || panic!("a denied read reached the provider"));
    assert_eq!(read, Err(Failed::Denied));
    assert_eq!(lab.cancel(&handle, SHORT), Err(Refusal::Unavailable));
    // A commit that returns now gets no receipt, and one that fails shows the worker only a denial.
    assert!(!lab.gate.committed("w1"));
    assert!(lab.gate.commit_failed(&handle, "w1", SHORT));
}

/// A message and an answer of each of two tasks, still undelivered. They sit outside the host, under other locks.
struct Waiting {
    talk: Conversations,
    facts: Declassifier,
    tasks: [Task; 2],
    conversations: [String; 2],
    answers: [String; 2],
}

fn waiting() -> Waiting {
    waiting_in([(); 2].map(|()| Task::new("owner".into()).unwrap()))
}

fn waiting_in(tasks: [Task; 2]) -> Waiting {
    let mut talk = Conversations::new(Box::new(|_| true));
    let mut facts = Declassifier::new(Box::new(|_| true));
    talk.allow([("owner".into(), "worker-a".into(), "worker-b".into())]);
    let question = Question {
        proposer: "worker-a".into(),
        recipient: "worker-b".into(),
        purpose: "order".into(),
        source: "stock".into(),
        transform: Transform::AtLeast,
    };
    facts.policy([(question, 3)]).unwrap();
    let conversations = tasks.clone().map(|task| {
        let terms = conversations::Terms {
            owner: "owner".into(),
            sender: "worker-a".into(),
            recipient: "worker-b".into(),
            purpose: "order".into(),
            duration: 60,
            questions: 9,
            replies: 9,
        };
        let opened = talk.permit_in(terms, Some(task), Some(0.0)).unwrap();
        let asked = talk.ask(Some("worker-a"), Some((&opened, "ready")), Some(0.0));
        assert_eq!(asked, Ok(()));
        opened
    });
    let answers = tasks.clone().map(|task| {
        let read = facts.record_in("stock", 5, "worker-a", Some(task), Some(0.0));
        let proposal = disclosure::Proposal {
            evidence: &read.unwrap(),
            transform: "at-least",
            recipient: "worker-b",
            purpose: "order",
            output: "true",
        };
        facts.propose("worker-a", proposal, Some(0.0)).unwrap()
    });
    Waiting {
        talk,
        facts,
        tasks,
        conversations,
        answers,
    }
}

impl Waiting {
    /// The first task ended and the second did not.
    fn only_the_second_continues(&mut self) {
        let [ended, kept] = &self.conversations;
        let mut ask = |to| {
            self.talk
                .ask(Some("worker-a"), Some((to, "again")), Some(1.0))
        };
        assert_eq!(ask(ended), Err(Refusal::NotPermitted));
        assert_eq!(ask(kept), Ok(()));
        while let Some(message) = self
            .talk
            .receive(Some("worker-b"), true, Some(1.0))
            .unwrap()
        {
            assert_eq!(&message.conversation, kept);
        }
        let [ended, kept] = &self.answers;
        let withheld = self
            .facts
            .collect("worker-b", ended, Some(1.0), |_| panic!("asked"));
        assert_eq!(withheld.err(), Some("unknown_evidence"));
        assert!(self
            .facts
            .collect("worker-b", kept, Some(1.0), |_| true)
            .is_ok());
    }
}

#[test]
fn a_task_ends_though_its_host_cannot_decide() {
    let lab = lab();
    let mut waiting = waiting();
    let task = waiting.tasks[0].clone();
    let cut = AssertUnwindSafe(|| lab.gate.with(|_| panic!("a fault in the host")));
    assert!(catch_unwind(cut).is_err());
    // The ending is not confirmed, and repeating it is safe.
    for _ in 0..2 {
        assert_eq!(
            lab.gate.end_task("owner", &task, SHORT),
            Err(Refusal::Unavailable)
        );
        assert!(!task.live());
    }
    let other = waiting.tasks[1].clone();
    assert_eq!(
        lab.gate.end_task("backup", &other, SHORT),
        Err(Refusal::NotPermitted)
    );
    assert!(other.live());
    waiting.only_the_second_continues();
}

#[test]
fn a_task_stops_while_another_decision_holds_the_host() {
    let lab = lab();
    let mut waiting = waiting();
    let task = waiting.tasks[0].clone();
    thread::scope(|scope| {
        let ending = lab.gate.with(|_| {
            let ending = scope.spawn(|| lab.gate.end_task("owner", &task, LONG));
            let started = Instant::now();
            while task.live() {
                assert!(started.elapsed() < LONG, "the ending waits for the host");
                thread::yield_now();
            }
            waiting.only_the_second_continues();
            assert!(!ending.is_finished());
            ending
        });
        assert_eq!(ending.unwrap().join().unwrap(), Ok(()));
    });
}

#[test]
fn a_task_ending_called_from_the_hosts_own_decision_changes_nothing() {
    let lab = lab();
    let task = Task::new("owner".into()).unwrap();
    let called = lab.gate.with(|_| lab.gate.end_task("owner", &task, SHORT));
    assert_eq!(called, Ok(Err(Refusal::Unavailable)));
    assert!(task.live());
    assert_eq!(lab.gate.end_task("owner", &task, SHORT), Ok(()));
    assert!(!task.live());
}

#[test]
fn a_parent_stops_the_work_of_its_child_though_its_host_cannot_decide() {
    let lab = lab();
    let [parent, other] = [(); 2].map(|()| Task::new("owner".into()).unwrap());
    let child = Task::under("owner".into(), &parent).unwrap();
    let mut waiting = waiting_in([child.clone(), other]);
    // A call from the host's own decision stops nothing.
    let called = lab
        .gate
        .with(|_| lab.gate.end_task("owner", &parent, SHORT));
    assert_eq!(called, Ok(Err(Refusal::Unavailable)));
    assert!(child.live());
    let cut = AssertUnwindSafe(|| lab.gate.with(|_| panic!("a fault in the host")));
    assert!(catch_unwind(cut).is_err());
    let ended = lab.gate.end_task("owner", &parent, SHORT);
    assert_eq!(ended, Err(Refusal::Unavailable));
    assert!(!child.live());
    waiting.only_the_second_continues();
}
