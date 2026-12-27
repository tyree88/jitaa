use super::*;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::{Arc, Mutex, PoisonError};

/// A definition with the digest that the host computes for it.
fn defined(reference: &str, fields: &[&str]) -> Vec<Definition> {
    let fields: Vec<String> = fields.iter().map(|field| text(field)).collect();
    vec![Definition {
        reference: reference.into(),
        digest: digest_of(reference, &fields).unwrap_or_default(),
        fields,
    }]
}

/// Version 1 of the definition that releases the region.
fn region() -> Vec<Definition> {
    defined("region@1", &["region"])
}

/// A digest in the form that `adapt` takes.
fn digest(of: &str) -> String {
    format!("sha256:{}", of.repeat(64))
}

pub(crate) fn host() -> Host {
    host_with(Box::new(|_| true))
}

fn host_with(log: Log) -> Host {
    let scope = |owner: &str, resource: &str| (owner.into(), "worker-a".into(), resource.into());
    let permissions = [
        scope("owner", "alpha"),
        scope("owner", "beta"),
        scope("backup", "alpha"),
    ];
    Host::new(permissions, log)
}

/// What the log holds, and how it answers the next record.
#[derive(Default)]
struct Book {
    events: Vec<Event>,
    fault: Option<Fault>,
}

#[derive(Clone, Copy, PartialEq)]
enum Fault {
    Refuses,
    /// Interrupted before the record is written, or just after.
    Before,
    After,
}

fn recorded() -> (Host, Arc<Mutex<Book>>) {
    let book = Arc::new(Mutex::new(Book::default()));
    let kept = Arc::clone(&book);
    let host = host_with(Box::new(move |event| {
        let mut book = kept.lock().unwrap_or_else(PoisonError::into_inner);
        let fault = book.fault;
        if matches!(fault, None | Some(Fault::After)) {
            book.events.push(event.clone());
        }
        if matches!(fault, Some(Fault::Before | Fault::After)) {
            panic!("the log was interrupted");
        }
        fault.is_none()
    }));
    (host, book)
}

fn fault(book: &Mutex<Book>, fault: Option<Fault>) {
    let mut book = book.lock().unwrap_or_else(PoisonError::into_inner);
    book.fault = fault;
}

/// The phase and reason of every record so far.
fn told(book: &Mutex<Book>) -> Vec<(&'static str, &'static str)> {
    let book = book.lock().unwrap_or_else(PoisonError::into_inner);
    let entry = |event: &Event| (event.phase, event.reason);
    book.events.iter().map(entry).collect()
}

/// Who may move an assignment, and how.
type Move = fn(&mut Host, &str, &str, Option<f64>) -> Option<State>;
type Act = (&'static str, Move);
const CANCEL: Act = ("owner", |host, by, handle, now| {
    host.close(by, handle, Ending::Cancel, now).ok()
});
const COMPLETE: Act = ("owner", |host, by, handle, now| {
    host.close(by, handle, Ending::Complete, now).ok()
});
const SURRENDER: Act = ("worker-a", |host, by, handle, now| {
    host.surrender(by, handle, "s1", now).ok()
});
const STATUS: Act = ("worker-a", |host, by, handle, now| {
    host.status(by, handle, "s1", now).ok()
});

pub(crate) fn request() -> Request {
    Request {
        worker: "worker-a".into(),
        action: "metadata.read".into(),
        resource: "alpha".into(),
        recipient: "worker-a".into(),
        duration: 10,
        request_key: "review-1".into(),
        reads: None,
        capability: None,
        adapter: None,
        effect: None,
    }
}

fn no_clock() -> Option<f64> {
    panic!("a retry or a refused request must not read the clock")
}

#[test]
fn concurrent_identical_retries_issue_one_approval_and_deadline() {
    let host = Arc::new(Mutex::new(host()));
    let threads: Vec<_> = (0..8)
        .map(|now| {
            let host = Arc::clone(&host);
            std::thread::spawn(move || {
                let mut host = host.lock().unwrap();
                host.approve("owner", None, false, request(), || Some(now as f64))
                    .ok()
                    .unwrap()
            })
        })
        .collect();
    let receipts: Vec<_> = threads.into_iter().map(|t| t.join().unwrap()).collect();
    assert!(receipts.iter().all(|receipt| *receipt == receipts[0]));
    assert_eq!(host.lock().unwrap().approvals.len(), 1);
}

#[test]
fn a_retry_reads_no_clock_and_a_changed_input_conflicts() {
    let mut host = host();
    let first = host
        .approve("owner", None, false, request(), || Some(0.0))
        .ok();
    assert!(first == host.approve("owner", None, false, request(), no_clock).ok());
    // Naming the owner is the same requester as naming none.
    assert!(
        first
            == host
                .approve("owner", Some("owner"), false, request(), no_clock)
                .ok()
    );
    let changes: [fn(&mut Request); 5] = [
        |r| r.resource = "beta".into(),
        |r| r.action = "metadata.write".into(),
        |r| r.duration = 11,
        |r| r.reads = Some(1),
        |r| r.capability = Some("region@1".into()),
    ];
    for change in changes {
        let mut changed = request();
        change(&mut changed);
        let refused = host.approve("owner", None, false, changed, no_clock).err();
        assert_eq!(refused, Some(Refusal::KeyReused));
    }
    let asked = host.approve("owner", Some("discovery"), false, request(), no_clock);
    assert_eq!(asked.err(), Some(Refusal::KeyReused));
    // Another owner has its own keys.
    let backup = host
        .approve("backup", None, false, request(), || Some(0.0))
        .ok();
    assert!(backup.is_some() && first != backup);
}

#[test]
fn a_malformed_or_unauthorized_request_leaves_no_approval() {
    let mut host = host();
    type Change = fn(&mut Request);
    let malformed: [Change; 10] = [
        |r| r.worker = "".into(),
        |r| r.resource = "alpha ".into(),
        |r| r.recipient = "*".into(),
        |r| r.request_key = "a".repeat(65),
        |r| r.action = "write".into(),
        |r| r.duration = 0,
        |r| r.duration = 301,
        |r| r.reads = Some(0),
        |r| r.reads = Some(1001),
        |r| r.capability = Some("region@01".into()),
    ];
    let forbidden: [Change; 3] = [
        |r| r.resource = "gamma".into(),
        |r| r.recipient = "worker-b".into(),
        |r| (r.worker, r.recipient) = ("worker-b".into(), "worker-b".into()),
    ];
    let malformed = malformed.map(|change| (change, Refusal::Malformed));
    let forbidden = forbidden.map(|change| (change, Refusal::NotPermitted));
    for (index, (change, reason)) in malformed.into_iter().chain(forbidden).enumerate() {
        let mut changed = request();
        change(&mut changed);
        let refused = host.approve("owner", None, false, changed, no_clock).err();
        assert_eq!(refused, Some(reason), "change {index}");
    }
    let stranger = host
        .approve("unknown", None, false, request(), no_clock)
        .err();
    assert_eq!(stranger, Some(Refusal::NotPermitted));
    // A handle in the requester's place would put a bearer secret in the audit log.
    let unnamed = host.approve("owner", Some("Bad Name"), false, request(), no_clock);
    assert_eq!(unnamed.err(), Some(Refusal::Malformed));
    assert!(host.approvals.is_empty());
}

#[test]
fn an_unusable_time_leaves_no_approval() {
    let mut host = host();
    for now in [
        None,
        Some(f64::NAN),
        Some(f64::INFINITY),
        Some(f64::NEG_INFINITY),
        Some(f64::MAX),
        Some(1e20),
    ] {
        let refused = host.approve("owner", None, false, request(), || now).err();
        assert_eq!(refused, Some(Refusal::InvalidTime), "{now:?}");
        assert!(host.approvals.is_empty());
    }
    let receipt = host
        .approve("owner", None, false, request(), || Some(0.25))
        .ok();
    assert_eq!(receipt.unwrap().deadline, 10.25);
}

#[test]
fn a_version_never_changes_meaning_and_a_removed_one_is_refused() {
    let mut host = host();
    let pinned = |key: &str| Request {
        capability: Some("region@1".into()),
        request_key: key.into(),
        ..request()
    };
    host.define(region()).unwrap();
    let digest = region().remove(0).digest;
    host.adapt([(format!("good@{digest}"), digest)]).unwrap();
    let receipt = host
        .approve("owner", None, false, pinned("one"), || Some(0.0))
        .ok();
    assert_eq!(receipt.unwrap().definition, Some(region().remove(0).digest));
    host.define(vec![]).unwrap();
    let removed = host
        .approve("owner", None, false, pinned("two"), no_clock)
        .err();
    assert_eq!(removed, Some(Refusal::UnknownCapability));
    let changed = defined("region@1", &["region", "status"]);
    assert_eq!(host.define(changed), Err(Refusal::Redefined));
    host.define(region()).unwrap();
    assert!(host
        .approve("owner", None, false, pinned("two"), || Some(0.0))
        .is_ok());
    for bad in [
        "region",
        "region@0",
        "region@01",
        "region@1000",
        "Region@1",
        "region@1@1",
    ] {
        let malformed = host.define(defined(bad, &["region"]));
        assert_eq!(malformed, Err(Refusal::Malformed), "{bad}");
    }
    let mut empty = region();
    empty[0].fields.clear();
    assert_eq!(host.define(empty), Err(Refusal::Malformed));
}

#[test]
fn only_open_assignments_move_and_time_wins() {
    let ends = [
        (CANCEL, State::Cancelled),
        (COMPLETE, State::Completed),
        (SURRENDER, State::Surrendered),
        (STATUS, State::Active),
    ];
    for ((by, act), end) in ends {
        let mut host = host();
        let handle = approved(&mut host, |_| ()).unwrap();
        for now in [None, Some(f64::NAN), Some(f64::INFINITY)] {
            assert_eq!(act(&mut host, by, &handle, now), None);
        }
        assert_eq!(act(&mut host, "backup", &handle, Some(0.0)), None);
        assert_eq!(host.state(&handle), Some(State::Active));
        assert_eq!(act(&mut host, by, &handle, Some(9.0)), Some(end));
        // At the deadline an open one expires. An ended one keeps its first ending, whatever the clock says.
        let last = if end == State::Active {
            State::Expired
        } else {
            end
        };
        let resumed = host.resume("owner", &handle, Some(0.0));
        assert_eq!(resumed, Err(Refusal::NotPermitted));
        for ((by, second), _) in ends {
            for now in [10.0, 0.0, f64::NAN] {
                assert_eq!(second(&mut host, by, &handle, Some(now)), Some(last));
            }
        }
        let read = host.close("owner", &handle, Ending::Cancel, None);
        assert_eq!(read, Ok(last), "an ended one needs no clock");
    }
}

#[test]
fn a_restriction_stops_its_resource_until_every_level_is_lifted() {
    let mut host = host();
    let entry = |level: &str| ("security".into(), level.into(), "alpha".into());
    host.govern([entry("owner"), entry("organization")])
        .unwrap();
    let handle = host
        .approve("owner", None, false, request(), || Some(0.0))
        .ok()
        .unwrap()
        .handle;
    let narrow =
        |host: &mut Host, how, level, now| host.narrow(how, "security", level, "alpha", now);
    assert_eq!(
        host.narrow(Narrowing::Restrict, "owner", "owner", "alpha", Some(0.0)),
        Err(Refusal::NotPermitted)
    );
    assert_eq!(
        narrow(&mut host, Narrowing::Restrict, "owner", None),
        Err(Refusal::InvalidTime)
    );
    assert_eq!(host.state(&handle), Some(State::Active));

    narrow(&mut host, Narrowing::Suspend, "owner", Some(1.0)).unwrap();
    narrow(&mut host, Narrowing::Suspend, "organization", Some(1.0)).unwrap();
    for level in ["owner", "organization"] {
        assert_eq!(
            host.resume("owner", &handle, Some(2.0)),
            Ok(State::Suspended)
        );
        assert_eq!(
            host.approve("owner", None, false, request(), || Some(2.0))
                .err(),
            Some(Refusal::NotPermitted)
        );
        assert_eq!(
            host.lift("owner", level, "alpha", Some(2.0)),
            Err(Refusal::NotPermitted)
        );
        host.lift("security", level, "alpha", Some(2.0)).unwrap();
    }
    assert_eq!(host.state(&handle), Some(State::Suspended));
    assert_eq!(host.resume("owner", &handle, Some(2.0)), Ok(State::Active));

    narrow(&mut host, Narrowing::Restrict, "owner", Some(3.0)).unwrap();
    assert_eq!(host.state(&handle), Some(State::Revoked));
}

#[test]
fn narrowing_moves_only_what_it_may() {
    let state_after = |how, cancelled, resource: &str, now| {
        let mut host = host();
        host.govern([("security".into(), "owner".into(), resource.into())])
            .unwrap();
        let handle = host
            .approve("owner", None, false, request(), || Some(0.0))
            .ok()
            .unwrap()
            .handle;
        if cancelled {
            cancel(&mut host, &handle);
        }
        host.narrow(how, "security", "owner", resource, Some(now))
            .unwrap();
        host.state(&handle).unwrap()
    };
    for (how, end) in [
        (Narrowing::Restrict, State::Revoked),
        (Narrowing::Suspend, State::Suspended),
    ] {
        assert_eq!(state_after(how, false, "alpha", 9.0), end);
        assert_eq!(state_after(how, false, "alpha", 10.0), State::Expired);
        assert_eq!(state_after(how, false, "beta", 9.0), State::Active);
        assert_eq!(state_after(how, true, "alpha", 9.0), State::Cancelled);
    }
    // Suspending a suspended assignment changes nothing, even past its deadline, as in Python.
    let mut host = host();
    host.govern([("security".into(), "owner".into(), "alpha".into())])
        .unwrap();
    let handle = host
        .approve("owner", None, false, request(), || Some(0.0))
        .ok()
        .unwrap()
        .handle;
    for now in [1.0, 10.0] {
        host.narrow(Narrowing::Suspend, "security", "owner", "alpha", Some(now))
            .unwrap();
        assert_eq!(host.state(&handle), Some(State::Suspended));
    }
}

#[test]
fn a_handle_can_never_pass_as_an_alias() {
    let receipt = host()
        .approve("owner", None, false, request(), || Some(0.0))
        .ok()
        .unwrap();
    assert_eq!((receipt.handle.len(), receipt.reference.len()), (65, 24));
    assert!(!valid_alias(&receipt.handle) && !receipt.handle.contains(&receipt.reference));
}

#[test]
fn asking_who_owns_an_assignment_changes_and_records_nothing() {
    let (mut host, book) = recorded();
    let handle = approved(&mut host, |_| ()).unwrap();
    let before = told(&book);
    assert!(host.owns("owner", &handle));
    // "backup" may approve the same work, and still does not own this assignment.
    assert!(!host.owns("backup", &handle) && !host.owns("owner", "unknown"));
    let after = (told(&book), host.state(&handle));
    assert_eq!(after, (before, Some(State::Active)));
}

const READ: Use<'static> = Use {
    phase: Phase::Invoke,
    worker: "worker-a",
    action: "metadata.read",
    resource: "alpha",
    request_id: "r1",
    adapter: None,
    task: None,
};
const RELEASE: Use<'static> = Use {
    phase: Phase::Release,
    ..READ
};

fn approved(host: &mut Host, change: impl FnOnce(&mut Request)) -> Result<String, Refusal> {
    let mut request = request();
    change(&mut request);
    let receipt = host.approve("owner", None, false, request, || Some(0.0));
    receipt.map(|receipt| receipt.handle)
}

fn cancel(host: &mut Host, handle: &str) {
    host.close("owner", handle, Ending::Cancel, Some(0.0))
        .unwrap();
}

fn steward(host: &mut Host) {
    host.govern([("security".into(), "owner".into(), "alpha".into())])
        .unwrap();
}

#[test]
fn a_read_is_spent_before_the_provider_call_whatever_comes_of_it() {
    let mut host = host();
    let handle = approved(&mut host, |r| r.reads = Some(2)).unwrap();
    let ask = |host: &mut Host, ask| host.authorize(&handle, ask, Some(1.0));
    assert_eq!(ask(&mut host, READ), Ok(()));
    assert_eq!(ask(&mut host, RELEASE), Ok(()));
    assert_eq!(ask(&mut host, READ), Ok(()));
    host.fail(&handle, "r1", Some(0.0));
    // A denied read spends nothing, and a release is never charged.
    assert_eq!(ask(&mut host, READ), Err(Denied::BudgetExhausted));
    assert_eq!(ask(&mut host, RELEASE), Ok(()));
    assert_eq!(host.approvals.values().next().unwrap().charges, 2);
}

#[test]
fn an_approval_allows_only_its_own_operation() {
    let mut host = host();
    let outside = Err(Denied::Decision(Denial::OutsideAssignment));
    let write = approved(&mut host, |r| r.action = "metadata.write".into()).unwrap();
    let read = approved(&mut host, |r| r.request_key = "read".into()).unwrap();
    for ask in [READ, RELEASE] {
        let action = "metadata.write";
        assert_eq!(host.authorize(&write, ask, Some(0.0)), outside);
        let writing = Use { action, ..ask };
        assert_eq!(host.authorize(&read, writing, Some(0.0)), outside);
        assert_eq!(host.authorize(&write, writing, Some(0.0)), Ok(()));
    }
}

#[test]
fn a_second_answer_about_a_write_changes_nothing() {
    let (mut host, book) = recorded();
    let handle = approved(&mut host, |r| r.action = "metadata.write".into()).unwrap();
    let action = "metadata.write";
    host.fence("r1", Some(Arc::new(|_| true)));
    for ask in [READ, RELEASE] {
        let writing = Use { action, ..ask };
        assert_eq!(host.authorize(&handle, writing, Some(0.0)), Ok(()));
    }
    host.answered("r1", Some(Landed::Committed), Some(1.0));
    host.answered("r1", Some(Landed::Revoked), Some(1.0));
    // The write landed, so its commit is still waited for and no record says that it was refused.
    assert_eq!(host.writes.committing.len(), 1);
    assert_eq!(told(&book).last(), Some(&("release", "approved")));
}

#[test]
fn only_the_assigned_worker_makes_an_expiry_final() {
    let mut host = host();
    let handle = approved(&mut host, |_| ()).unwrap();
    for (ask, reason) in [
        (READ, Denial::WrongWorker),
        (RELEASE, Denial::WrongRecipient),
    ] {
        for worker in ["worker-b", ""] {
            let peer = host.authorize(&handle, Use { worker, ..ask }, Some(10.0));
            assert_eq!(peer, Err(Denied::Decision(reason)));
        }
    }
    assert_eq!(host.authorize(&handle, READ, Some(9.0)), Ok(()));
    // The clock steps back after the deadline was seen. The refused release already ended it.
    for now in [10.0, 0.0, f64::NAN] {
        let late = host.authorize(&handle, RELEASE, Some(now));
        assert_eq!(late, Err(Denied::Decision(Denial::Expired)));
    }
    let unknown = host.authorize("unknown", READ, Some(0.0));
    assert_eq!(unknown, Err(Denied::Decision(Denial::UnknownAssignment)));
}

#[test]
fn resuming_does_not_release_a_read_that_was_suspended() {
    let mut host = host();
    steward(&mut host);
    let handle = approved(&mut host, |_| ()).unwrap();
    assert_eq!(host.authorize(&handle, READ, Some(0.0)), Ok(()));
    host.narrow(Narrowing::Suspend, "security", "owner", "alpha", Some(1.0))
        .unwrap();
    host.lift("security", "owner", "alpha", Some(1.0)).unwrap();
    let resumed = host.resume("owner", &handle, Some(1.0));
    assert_eq!(resumed, Ok(State::Active));
    let late = host.authorize(&handle, RELEASE, Some(1.0));
    assert_eq!(late, Err(Denied::Decision(Denial::Suspended)));
    // A read that starts after the resumption is a new decision.
    assert_eq!(host.authorize(&handle, READ, Some(1.0)), Ok(()));
    assert_eq!(host.authorize(&handle, RELEASE, Some(1.0)), Ok(()));
}

#[test]
fn a_pinned_read_needs_its_version_and_an_adapter_approved_for_it() {
    let mut host = host();
    let pair = |adapter: &str, digest: &str| (adapter.to_string(), digest.to_string());
    let (digest, another) = (region().remove(0).digest, digest("1"));
    let (adapter, other) = (format!("adapter@{digest}"), format!("other@{digest}"));
    host.define(region()).unwrap();
    host.adapt([pair(&adapter, &digest), pair(&other, &another)])
        .unwrap();
    let handle = approved(&mut host, |r| {
        (r.capability, r.reads) = (Some("region@1".into()), Some(1))
    })
    .unwrap();
    let ask = |phase, adapter| Use {
        phase,
        adapter,
        ..READ
    };
    for adapter in [None, Some(other.as_str()), Some("unknown")] {
        let refused = host.authorize(&handle, ask(Phase::Invoke, adapter), Some(0.0));
        assert_eq!(refused, Err(Denied::AdapterUnapproved));
    }
    // None of those refusals spent the only read.
    let good = Some(adapter.as_str());
    assert_eq!(
        host.authorize(&handle, ask(Phase::Invoke, good), Some(0.0)),
        Ok(())
    );
    host.define(vec![]).unwrap();
    let removed = host.authorize(&handle, ask(Phase::Release, good), Some(0.0));
    assert_eq!(removed, Err(Denied::CapabilityUnverified));
    host.define(region()).unwrap();
    host.adapt([]).unwrap();
    let withdrawn = host.authorize(&handle, ask(Phase::Release, good), Some(0.0));
    assert_eq!(withdrawn, Err(Denied::AdapterUnapproved));
    // A required narrower operation is checked after the adapter.
    host.require_narrower(["alpha".to_string()]).unwrap();
    host.settle("owner", "alpha", Some(0.0)).unwrap();
    let both = host.authorize(&handle, ask(Phase::Invoke, good), Some(0.0));
    assert_eq!(both, Err(Denied::AdapterUnapproved));
}

/// The adapter of the grant is the one that asks, so only the policy can refuse it here.
#[test]
fn an_adapter_approved_only_for_another_definition_serves_no_grant() {
    let mut host = host();
    let definition = region().remove(0).digest;
    let adapter = format!("adapter@{definition}");
    let approve = |host: &mut Host, digest: String| host.adapt([(adapter.clone(), digest)]);
    host.define(region()).unwrap();
    approve(&mut host, definition.clone()).unwrap();
    let handle = approved(&mut host, |r| {
        (r.capability, r.reads) = (Some("region@1".into()), Some(1))
    })
    .unwrap();
    let ask = |phase| Use {
        phase,
        adapter: Some(&adapter),
        ..READ
    };
    approve(&mut host, digest("1")).unwrap();
    let refused = host.authorize(&handle, ask(Phase::Invoke), Some(0.0));
    assert_eq!(refused, Err(Denied::AdapterUnapproved));
    // The refusal did not spend the only read.
    approve(&mut host, definition).unwrap();
    let read = host.authorize(&handle, ask(Phase::Invoke), Some(0.0));
    assert_eq!(read, Ok(()));
    approve(&mut host, digest("1")).unwrap();
    let withheld = host.authorize(&handle, ask(Phase::Release), Some(0.0));
    assert_eq!(withheld, Err(Denied::AdapterUnapproved));
}

/// A write that names an effect, up to the commit that its store has not reported yet.
fn committing(host: &mut Host, id: &str, effect: &str) -> Result<(), Denied> {
    let handle = approved(host, |r| {
        (r.action, r.request_key) = ("metadata.write".into(), id.into());
        r.effect = Some(effect.into());
    });
    let handle = handle.unwrap();
    for phase in [Phase::Invoke, Phase::Release] {
        let write = Use {
            phase,
            action: "metadata.write",
            request_id: id,
            ..READ
        };
        host.authorize(&handle, write, Some(0.0))?;
        host.fence(id, Some(Arc::new(|_| true)));
    }
    Ok(())
}

#[test]
fn a_refused_write_frees_its_own_effect_and_no_other() {
    let mut host = host();
    assert_eq!(committing(&mut host, "w1", "first"), Ok(()));
    assert_eq!(committing(&mut host, "w2", "second"), Ok(()));
    host.answered("w1", Some(Landed::Revoked), Some(0.0));
    let second = committing(&mut host, "w3", "second");
    assert_eq!(second, Err(Denied::OutcomeUnknown));
    assert_eq!(committing(&mut host, "w4", "first"), Ok(()));
}

#[test]
fn a_landed_effect_is_recorded_once_whoever_reports_it() {
    let (mut host, book) = recorded();
    assert_eq!(committing(&mut host, "w1", "first"), Ok(()));
    host.answered("w1", Some(Landed::Committed), Some(0.0));
    assert!(host.committed("w1", Some(0.0)));
    let landed = |entry: &&(&str, &str)| entry.1 == "committed";
    assert_eq!(told(&book).iter().filter(landed).count(), 1);
    let again = committing(&mut host, "w2", "first");
    assert_eq!(again, Err(Denied::Refused("effect_committed")));
}

#[test]
fn a_settled_commission_uses_the_narrower_operation() {
    let mut host = host();
    let handle = approved(&mut host, |_| ()).unwrap();
    assert_eq!(host.authorize(&handle, READ, Some(0.0)), Ok(()));
    host.require_narrower(["alpha".to_string()]).unwrap();
    assert_eq!(host.authorize(&handle, RELEASE, Some(0.0)), Ok(()));
    host.settle("owner", "alpha", Some(0.0)).unwrap();
    for ask in [READ, RELEASE] {
        let refused = host.authorize(&handle, ask, Some(0.0));
        assert_eq!(refused, Err(Denied::NarrowerRequired));
    }
    // A retry of the live approval is refused like a new one. Another resource and another owner are not.
    let refused = Err(Refusal::NotPermitted);
    assert_eq!(approved(&mut host, |_| ()), refused);
    assert_eq!(
        approved(&mut host, |r| r.request_key = "new".into()),
        refused
    );
    let beta = approved(&mut host, |r| {
        (r.resource, r.request_key) = ("beta".into(), "beta".into())
    });
    assert!(beta.is_ok());
    let backup = host.approve("backup", None, false, request(), || Some(0.0));
    assert!(backup.is_ok());
}

#[test]
fn a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it() {
    let mut host = host();
    let handle = approved(&mut host, |r| r.reads = Some(2)).unwrap();
    let failed = |host: &Host| host.approvals.values().any(|held| held.unreviewed);
    host.fail(&handle, "r1", Some(0.0));
    assert!(!failed(&host), "no invoke was allowed under this ID");
    assert_eq!(host.authorize(&handle, READ, Some(0.0)), Ok(()));
    host.fail("unknown", "r1", Some(0.0));
    host.fail(&handle, "r1", Some(0.0));
    assert!(!failed(&host), "the first report ended that invoke");
    assert_eq!(host.authorize(&handle, READ, Some(0.0)), Ok(()));
    host.fail(&handle, "r1", Some(0.0));
    assert!(failed(&host));

    let (owner, late) = (Some(9.0), Some(10.0));
    host.require_review(["alpha".to_string()]).unwrap();
    assert_eq!(
        host.authorize(&handle, READ, Some(0.0)),
        Err(Denied::ReviewRequired)
    );
    let around = |host: &mut Host, preapproved| {
        let request = Request {
            request_key: format!("around-{preapproved}"),
            ..request()
        };
        host.approve("backup", None, preapproved, request, || Some(0.0))
            .err()
    };
    assert_eq!(around(&mut host, true), Some(Refusal::NotPermitted));
    assert_eq!(around(&mut host, false), None);
    let refused = Err(Refusal::NotPermitted);
    assert_eq!(host.review("backup", &handle, owner), refused);
    for now in [None, Some(f64::NAN), late] {
        assert_eq!(host.review("owner", &handle, now), refused);
    }
    assert_eq!(host.review("owner", &handle, owner), Ok(()));
    assert_eq!(host.review("owner", &handle, owner), refused);
    // Review returns no read.
    assert_eq!(
        host.authorize(&handle, READ, Some(0.0)),
        Err(Denied::BudgetExhausted)
    );
}

#[test]
fn a_pool_holds_the_whole_limit_and_gets_back_only_unspent_reads() {
    let budgeted = |key: &'static str, reads| {
        move |r: &mut Request| (r.request_key, r.reads) = (key.into(), Some(reads))
    };
    let full = Err(Refusal::NotPermitted);
    let mut host = host();
    let unbudgeted = approved(&mut host, |_| ()).unwrap();
    let none = HashMap::new;
    assert_eq!(host.pool(Some(3), none()), Err(Refusal::Malformed));
    cancel(&mut host, &unbudgeted);
    for (organization, owner) in [(Some(-1), 1), (None, -1)] {
        let refused = host.pool(organization, HashMap::from([("owner".into(), owner)]));
        assert_eq!(refused, Err(Refusal::Malformed));
    }
    for (organization, owners) in [
        (Some(3), none()),
        (None, HashMap::from([("owner".to_string(), 3)])),
    ] {
        let mut host = self::host();
        let by_owner = organization.is_none();
        host.pool(organization, owners).unwrap();
        assert_eq!(approved(&mut host, |_| ()), Err(Refusal::Malformed));
        let first = approved(&mut host, budgeted("first", 2)).unwrap();
        assert_eq!(approved(&mut host, budgeted("second", 2)), full);
        let other = Request {
            reads: Some(3),
            ..request()
        };
        let backup = host.approve("backup", None, false, other, || Some(0.0));
        assert_eq!(backup.is_ok(), by_owner);
        // One of the two reads is spent, so ending the assignment returns one.
        assert_eq!(host.authorize(&first, READ, Some(0.0)), Ok(()));
        cancel(&mut host, &first);
        assert_eq!(approved(&mut host, budgeted("third", 3)), full);
        assert!(approved(&mut host, budgeted("third", 2)).is_ok());
    }
}

#[test]
fn a_clock_that_steps_back_cannot_free_pool_reads_twice() {
    let mut host = host();
    host.pool(Some(2), HashMap::new()).unwrap();
    let first = approved(&mut host, |r| r.reads = Some(2)).unwrap();
    let next = |host: &mut Host, key: &str, now| {
        let request = Request {
            request_key: key.into(),
            reads: Some(2),
            ..request()
        };
        host.approve("owner", None, false, request, || Some(now))
    };
    assert!(next(&mut host, "next", 10.0).is_ok());
    assert_eq!(host.state(&first), Some(State::Expired));
    let revived = host.authorize(&first, READ, Some(0.0));
    assert_eq!(revived, Err(Denied::Decision(Denial::Expired)));
    assert_eq!(
        next(&mut host, "again", 0.0).err(),
        Some(Refusal::NotPermitted)
    );
}

#[test]
fn two_reservations_for_the_last_reads_admit_one() {
    let host = Arc::new(Mutex::new(host()));
    host.lock().unwrap().pool(Some(3), HashMap::new()).unwrap();
    let threads: Vec<_> = ["one", "two"]
        .into_iter()
        .map(|key| {
            let host = Arc::clone(&host);
            std::thread::spawn(move || {
                let change = |r: &mut Request| (r.request_key, r.reads) = (key.into(), Some(2));
                approved(&mut host.lock().unwrap(), change).is_ok()
            })
        })
        .collect();
    let admitted = threads.into_iter().filter_map(|t| t.join().ok());
    assert_eq!(admitted.filter(|admitted| *admitted).count(), 1);
}

#[test]
fn nothing_is_granted_without_its_record() {
    let (mut host, book) = recorded();
    steward(&mut host);
    host.require_review(["alpha".to_string()]).unwrap();
    fault(&book, Some(Fault::Refuses));
    assert_eq!(approved(&mut host, |_| ()), Err(Refusal::Unrecorded));
    assert!(host.approvals.is_empty() && host.requests.is_empty() && host.handles.is_empty());
    fault(&book, None);
    let handle = approved(&mut host, |r| r.reads = Some(3)).unwrap();
    assert_eq!(told(&book), [("approve", "approved")]);

    // The refused allow still spent its read, and no release or failure can follow it.
    fault(&book, Some(Fault::Refuses));
    assert_eq!(
        host.authorize(&handle, READ, Some(0.0)),
        Err(Denied::Unrecorded)
    );
    assert!(host.invoked.is_empty());
    let status = host.status("worker-a", &handle, "s1", Some(0.0));
    assert_eq!(status, Err(Denied::Unrecorded));
    fault(&book, None);
    assert_eq!(host.authorize(&handle, READ, Some(0.0)), Ok(()));
    fault(&book, Some(Fault::Refuses));
    let withheld = host.authorize(&handle, RELEASE, Some(0.0));
    assert_eq!(withheld, Err(Denied::Unrecorded));
    fault(&book, None);
    assert_eq!(host.authorize(&handle, READ, Some(0.0)), Ok(()));
    assert_eq!(host.held(&handle).unwrap().charges, 3);
    host.fail(&handle, "r1", Some(0.0));

    fault(&book, Some(Fault::Refuses));
    let refused = Err(Refusal::Unrecorded);
    assert_eq!(host.review("owner", &handle, Some(0.0)), refused);
    assert!(host.held(&handle).unwrap().unreviewed);
    fault(&book, None);
    host.narrow(Narrowing::Suspend, "security", "owner", "alpha", Some(0.0))
        .unwrap();
    let lift = |host: &mut Host| host.lift("security", "owner", "alpha", Some(0.0));
    fault(&book, Some(Fault::Refuses));
    assert_eq!(lift(&mut host), refused);
    assert!(host.restricted("alpha"));
    fault(&book, None);
    lift(&mut host).unwrap();
    fault(&book, Some(Fault::Refuses));
    let resumed = host.resume("owner", &handle, Some(0.0));
    assert_eq!(resumed, Err(Refusal::Unrecorded));
    assert_eq!(host.state(&handle), Some(State::Suspended));
}

#[test]
fn an_ending_holds_while_the_log_fails_and_is_recorded_once_before_anything_later() {
    let read: Act = ("worker-a", |host, _, handle, now| {
        host.authorize(handle, READ, now).err().map(|_| ())?;
        host.state(handle)
    });
    let ends = [
        (CANCEL, 0.0, "cancelled", "approved"),
        (COMPLETE, 0.0, "completed", "approved"),
        (CANCEL, 10.0, "expired", "approved"),
        (SURRENDER, 0.0, "surrender", "approved"),
        (SURRENDER, 10.0, "surrender", "expired"),
        (STATUS, 10.0, "status", "expired"),
        (read, 10.0, "invoke", "expired"),
    ];
    for ((by, act), now, phase, reason) in ends {
        let (mut host, book) = recorded();
        let handle = approved(&mut host, |_| ()).unwrap();
        fault(&book, Some(Fault::Refuses));
        act(&mut host, by, &handle, Some(now));
        let ended = host.state(&handle);
        assert_ne!(ended, Some(State::Active), "{phase}");
        // Nothing is granted, and nothing says that it is recorded, while a record is owed.
        for _ in 0..2 {
            let again = host.close("owner", &handle, Ending::Cancel, Some(0.0));
            assert_eq!(again, Err(Refusal::Unconfirmed), "{phase}");
        }
        let next = approved(&mut host, |r| r.request_key = "next".into());
        assert_eq!(next, Err(Refusal::Unrecorded));
        assert_eq!(told(&book), [("approve", "approved")]);
        fault(&book, None);
        assert!(approved(&mut host, |r| r.request_key = "next".into()).is_ok());
        assert_eq!(host.state(&handle), ended);
        let end = (phase, reason);
        let written = [("approve", "approved"), end, ("approve", "approved")];
        assert_eq!(told(&book), written);
    }
}

#[test]
fn a_restriction_ends_every_assignment_while_the_log_fails() {
    for (how, phase, state) in [
        (Narrowing::Restrict, "restrict", State::Revoked),
        (Narrowing::Suspend, "suspend", State::Suspended),
    ] {
        let (mut host, book) = recorded();
        steward(&mut host);
        let keys = ["one", "two", "three"];
        let handles = keys.map(|key| approved(&mut host, |r| r.request_key = key.into()).unwrap());
        fault(&book, Some(Fault::Refuses));
        let narrow = |host: &mut Host| host.narrow(how, "security", "owner", "alpha", Some(0.0));
        assert_eq!(narrow(&mut host), Err(Refusal::Unconfirmed));
        for handle in &handles {
            assert_eq!(host.state(handle), Some(state));
        }
        fault(&book, None);
        narrow(&mut host).unwrap();
        let ended = (name(state), APPROVED);
        let mut written = vec![("approve", APPROVED); 3];
        written.extend([(phase, APPROVED), ended, ended, ended, (phase, APPROVED)]);
        assert_eq!(told(&book), written);
        // In the order of issue, so the records can be compared with the assignments they name.
        let book = book.lock().unwrap();
        let named = |range: std::ops::Range<usize>| {
            let events = book.events[range].iter();
            events.map(|e| e.assignment.clone()).collect::<Vec<_>>()
        };
        assert_eq!(named(0..3), named(4..7));
    }
}

#[test]
fn an_interrupted_log_leaves_no_usable_approval_and_no_lost_ending() {
    for (at, written) in [(Fault::Before, 0), (Fault::After, 1)] {
        let (mut host, book) = recorded();
        fault(&book, Some(at));
        let asked = catch_unwind(AssertUnwindSafe(|| approved(&mut host, |_| ())));
        assert!(asked.is_err());
        assert!(host.approvals.is_empty() && host.requests.is_empty() && host.handles.is_empty());
        assert_eq!(told(&book).len(), written);
        fault(&book, None);
        let handle = approved(&mut host, |_| ()).unwrap();

        fault(&book, Some(at));
        let close = |host: &mut Host| host.close("owner", &handle, Ending::Cancel, Some(0.0));
        assert!(catch_unwind(AssertUnwindSafe(|| close(&mut host))).is_err());
        assert_eq!(host.state(&handle), Some(State::Cancelled));
        fault(&book, None);
        assert_eq!(close(&mut host), Ok(State::Cancelled));
        // One interrupted after it was written is written again: a record can repeat, never go missing.
        let cancelled = |entry: &&(&str, &str)| entry.0 == "cancelled";
        assert_eq!(told(&book).iter().filter(cancelled).count(), 1 + written);
    }
    // The first record of a restriction is interrupted. Every assignment has already ended.
    let (mut host, book) = recorded();
    steward(&mut host);
    let keys = ["one", "two"];
    let handles = keys.map(|key| approved(&mut host, |r| r.request_key = key.into()).unwrap());
    fault(&book, Some(Fault::Before));
    let restrict =
        |host: &mut Host| host.narrow(Narrowing::Restrict, "security", "owner", "alpha", Some(0.0));
    assert!(catch_unwind(AssertUnwindSafe(|| restrict(&mut host))).is_err());
    assert_eq!(handles.map(|h| host.state(&h)), [Some(State::Revoked); 2]);
    fault(&book, None);
    restrict(&mut host).unwrap();
    let revoked = |entry: &&(&str, &str)| entry.0 == "revoked";
    assert_eq!(told(&book).iter().filter(revoked).count(), 2);
}

#[test]
fn a_record_carries_aliases_and_no_secret() {
    let (mut host, book) = recorded();
    let pair = |a: &str, b: &str| (a.to_string(), b.to_string());
    let digest = region().remove(0).digest;
    let named = format!("adapter@{digest}");
    host.define(region()).unwrap();
    host.adapt([pair(&named, &digest)]).unwrap();
    let secret = "request-key";
    let request = Request {
        request_key: secret.into(),
        capability: Some("region@1".into()),
        ..request()
    };
    let receipt = host
        .approve("owner", Some("lead"), false, request, || Some(1.0))
        .ok()
        .unwrap();
    let (handle, adapter) = (receipt.handle.as_str(), Some(named.as_str()));
    let ask = Use { adapter, ..READ };
    assert_eq!(host.authorize(handle, ask, Some(2.0)), Ok(()));
    let resource = "raw message";
    let outside = Use { resource, ..ask };
    assert!(host.authorize(handle, outside, Some(3.0)).is_err());
    assert!(host.authorize(handle, ask, None).is_err());
    assert!(host.authorize("guessed-handle", ask, Some(4.0)).is_err());
    assert!(host.surrender("worker-b", handle, "s1", Some(5.0)).is_err());
    let nobody = host.narrow(Narrowing::Restrict, "stranger", "owner", resource, None);
    assert_eq!(nobody, Err(Refusal::NotPermitted));
    host.refuse("abort", "abort_failed", "r1", None, Some(resource), None);

    let book = book.lock().unwrap();
    let text = format!("{:?}", book.events);
    for hidden in [handle, secret, resource, "guessed-handle"] {
        assert!(!text.contains(hidden), "a record holds {hidden}");
    }
    let some = |text: &str| Some(text.to_string());
    let invoke = Event {
        time: Some(2.0),
        request_id: "r1".into(),
        task: None,
        upstream: None,
        assignment: Some(receipt.reference.clone()),
        principal: some("worker-a"),
        worker: some("worker-a"),
        operation: some("metadata.read"),
        approved_resource: some("alpha"),
        requested_resource: some("alpha"),
        phase: "invoke",
        reason: "approved",
        capability: some(&digest),
        adapter: some(&named),
        requester: some("lead"),
        effect: None,
        parents: Vec::new(),
    };
    assert_eq!(book.events[1], invoke);
    let denied = |reason| Event {
        reason,
        ..invoke.clone()
    };
    let outside = Event {
        time: Some(3.0),
        requested_resource: None,
        ..denied("outside_assignment")
    };
    assert_eq!(book.events[2], outside);
    let untimed = Event {
        time: None,
        ..denied("clock_unavailable")
    };
    assert_eq!(book.events[3], untimed);
    let unknown = &book.events[4];
    let names = (&unknown.assignment, &unknown.worker, &unknown.requester);
    assert_eq!(names, (&None, &None, &None));
    assert_eq!(book.events[5].principal, some("worker-b"));
    assert_eq!(book.events[6].reason, "not_steward");
}

/// What a policy outside the rules gets. The checks below also read the host afterwards: it kept what it had.
const MALFORMED: Result<(), Refusal> = Err(Refusal::Malformed);

fn text(value: &str) -> String {
    value.into()
}

#[test]
fn a_steward_needs_an_actor_a_known_level_and_a_formed_resource() {
    let mut host = host();
    let entry =
        |actor: &str, level: &str, resource: &str| (text(actor), text(level), text(resource));
    host.govern([entry("security", "owner", "alpha")]).unwrap();
    let kept = host.stewards.clone();
    for (actor, level, resource) in [
        ("", "owner", "alpha"),
        ("security", "platform", "alpha"),
        ("security", "Owner", "alpha"),
        ("security", "owner ", "alpha"),
        ("security", "", "alpha"),
        ("security", "owner", "Alpha"),
        ("security", "owner", ""),
    ] {
        // One entry outside the rules refuses the good one that came with it.
        let policy = [
            entry("other", "organization", "beta"),
            entry(actor, level, resource),
        ];
        assert_eq!(
            host.govern(policy),
            MALFORMED,
            "{actor:?} {level:?} {resource:?}"
        );
        assert!(host.stewards == kept, "{actor:?} {level:?} {resource:?}");
    }
    // As in Python: any text names an actor, and the resource need not be one that a permission names.
    let loose = entry("Security Team", "organization", "gamma");
    host.govern([loose.clone()]).unwrap();
    assert!(host.stewards == HashSet::from([loose]));
}

#[test]
fn only_a_known_field_is_released() {
    let mut host = host();
    let handle = approved(&mut host, |_| ()).unwrap();
    for field in ["private", "Region", "region ", ""] {
        assert_eq!(host.project(field), MALFORMED, "{field:?}");
        assert_eq!(host.projection, None, "{field:?}");
        // The approval made before the first choice did not take the refused field either.
        assert_eq!(host.fields(&handle), Vec::<String>::new(), "{field:?}");
    }
    host.project("status").unwrap();
    assert_eq!(host.project("private"), MALFORMED);
    assert_eq!(host.projection.as_deref(), Some("status"));
    assert_eq!(host.fields(&handle), [text("status")]);

    // Each has the digest of its own fields, so only the fields can refuse it.
    let define = |host: &mut Host, fields: &[&str]| host.define(defined("leak@1", fields));
    host.define(region()).unwrap();
    let kept = (host.capabilities.clone(), host.defined.clone());
    for fields in [
        &["private"][..],
        &["region", "private"],
        &["Region"],
        // One canonical form, as in Python: sorted, each field once.
        &["status", "region"],
        &["region", "region"],
        &[],
    ] {
        assert_eq!(define(&mut host, fields), MALFORMED, "{fields:?}");
        assert!(
            (host.capabilities.clone(), host.defined.clone()) == kept,
            "{fields:?}"
        );
    }
    define(&mut host, &["region", "status"]).unwrap();
}

#[test]
fn a_reviewed_or_narrower_resource_is_one_that_a_permission_names() {
    let mut host = host();
    let named = |resources: &[&str]| -> Vec<String> { resources.iter().map(|r| text(r)).collect() };
    host.require_review(named(&["alpha"])).unwrap();
    host.require_narrower(named(&["beta"])).unwrap();
    for resource in ["gamma", "Alpha", "alpha ", ""] {
        let policy = named(&["alpha", "beta", resource]);
        assert_eq!(
            host.require_review(policy.clone()),
            MALFORMED,
            "{resource:?}"
        );
        assert_eq!(host.require_narrower(policy), MALFORMED, "{resource:?}");
        assert!(
            host.reviewed == HashSet::from([text("alpha")]),
            "{resource:?}"
        );
        assert!(
            host.narrower == HashSet::from([text("beta")]),
            "{resource:?}"
        );
    }
    host.require_review(named(&["alpha", "beta"])).unwrap();
    host.require_narrower(named(&[])).unwrap();
}

#[test]
fn a_discovery_entry_names_a_worker_a_resource_and_a_version_in_their_forms() {
    let mut host = host();
    let entry = |worker: &str, resource: &str, reference: &str| {
        (text(worker), text(resource), text(reference))
    };
    host.disclose([entry("worker-a", "alpha", "region@1")])
        .unwrap();
    let kept = host.discoverable.clone();
    for (worker, resource, reference) in [
        ("Worker A", "alpha", "region@1"),
        ("", "alpha", "region@1"),
        ("worker-a", "Alpha", "region@1"),
        ("worker-a", "", "region@1"),
        ("worker-a", "alpha", "region"),
        ("worker-a", "alpha", "region@01"),
        ("worker-a", "alpha", "region@1000"),
        ("worker-a", "alpha", "Region@1"),
    ] {
        let policy = [
            entry("worker-b", "beta", "region@2"),
            entry(worker, resource, reference),
        ];
        assert_eq!(
            host.disclose(policy),
            MALFORMED,
            "{worker:?} {resource:?} {reference:?}"
        );
        assert!(
            host.discoverable == kept,
            "{worker:?} {resource:?} {reference:?}"
        );
    }
    // As in Python: the resource need not be one that a permission names, nor the version a registered one.
    host.disclose([entry("worker-c", "gamma", "status@999")])
        .unwrap();
}

#[test]
fn an_adapter_approval_names_a_configured_adapter_and_a_digest() {
    let mut host = host();
    let pair = |adapter: &str, digest: &str| (text(adapter), text(digest));
    let digest = digest("0");
    let good = format!("adapter@{digest}");
    host.adapt([pair(&good, &digest)]).unwrap();
    let kept = host.adapters.clone();
    // The digits of this one are letters, so its upper case differs in the digits too.
    let upper = format!("sha256:{}", "A".repeat(64));
    let (short, long) = (&digest[..digest.len() - 1], format!("{digest}0"));
    for (adapter, approved) in [
        ("adapter", digest.as_str()),
        ("Bad Name", &digest),
        (&format!("Adapter@{digest}"), &digest),
        (&format!("adapter@{upper}"), &digest),
        (&format!("adapter@{short}"), &digest),
        (&format!("adapter@{long}"), &digest),
        (&format!("@{digest}"), &digest),
        (&good, "nonsense"),
        (&good, &upper),
        (&good, short),
        (&good, &long),
        (&good, &digest.replace("sha256:", "sha512:")),
        (&good, &digest.replace('0', "g")),
        (&good, ""),
    ] {
        let policy = [
            pair(&format!("other@{digest}"), &digest),
            pair(adapter, approved),
        ];
        assert_eq!(host.adapt(policy), MALFORMED, "{adapter:?} {approved:?}");
        assert!(host.adapters == kept, "{adapter:?} {approved:?}");
    }
}

#[test]
fn the_host_computes_the_digest_that_python_computes() {
    // SHA-256 of this many `a`, from `hashlib`. The lengths lie on each side of where a block ends.
    for (length, digest) in [
        (
            0,
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        ),
        (
            1,
            "ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb",
        ),
        (
            55,
            "9f4390f8d30c2dd92ec9f095b65e2b9ae9b0a925a5258e241c9f1e910f734318",
        ),
        (
            56,
            "b35439a4ac6f0948b6d6f9e3c6af0f5f590ce20f1bde7090ef7970686ec6738a",
        ),
        (
            63,
            "7d3e74a05d7db15bce4ad9ec0658ea98e3f06eeecf16b4c6fff2da457ddc2f34",
        ),
        (
            64,
            "ffe054fe7ae0cb6dc65c3af9b61d5209f439851db43d0ba5997337df154668eb",
        ),
        (
            65,
            "635361c48bb9eab14198e76ea8ab7f1a41685d6ad62aa9146d301d4f17eb0ae0",
        ),
        (
            119,
            "31eba51c313a5c08226adf18d4a359cfdfd8d2e816b13f4af952f7ea6584dcfb",
        ),
        (
            120,
            "2f3d335432c70b580af0e8e1b3674a7c020d683aa5f73aaaedfdc55af904c21c",
        ),
        (
            1000,
            "41edece42d63e8d9bf515a9ba6932e1c20cbc9f5a5d134645adb5db1b9737ea3",
        ),
    ] {
        assert_eq!(
            sha256::hex("a".repeat(length).as_bytes()),
            digest,
            "{length}"
        );
    }
    // `Capability(name, version, fields).digest` of `authorization.py`, for the shortest and the longest
    // definition and for those between them.
    let (short, long) = ("a".repeat(12), format!("0-_{}", "z".repeat(61)));
    for (reference, fields, digest) in [
        (
            "region@1",
            &["region"][..],
            "c1f203bd8acbf1d31428c72df9a79cf34b51342c7f0cb62dc891b64aa1876005",
        ),
        (
            "status@999",
            &["status"],
            "0cbb075a99b1f9b708592010273b0b47c7ddcc0f79d566519a11d376ef8ba4b8",
        ),
        (
            "both@10",
            &["region", "status"],
            "94015e0189b46df2ff784240c8b83c2fc348606eb0e6e2494b7f7e4f455a8f91",
        ),
        (
            "a@1",
            &["region"],
            "e48faf6906bb1ac0ad28e1078af0163b80aa59238b6d48ce71125ca6fb7ec6aa",
        ),
        (
            &format!("{short}@1"),
            &["region"],
            "cd74c83ccf3e4e3567ac113a4484ced1e5e3469dd39c3859f38c906b4344244d",
        ),
        (
            &format!("{short}a@1"),
            &["region"],
            "78bfd92f3b636cdf1f6a39ad5f45aad15102bd12494f52dada9a32969806d63b",
        ),
        (
            &format!("{long}@999"),
            &["region", "status"],
            "b1bff5aa3d65d8e7edc6f566b6f9b9f75f5ccb2f4a7e023346e7a3a22f97fbf4",
        ),
    ] {
        let given = defined(reference, fields).remove(0).digest;
        assert_eq!(given, format!("sha256:{digest}"), "{reference}");
    }
}

#[test]
fn a_definition_is_taken_only_with_its_own_digest() {
    let mut host = host();
    host.define(region()).unwrap();
    let kept = (host.capabilities.clone(), host.defined.clone());
    // What an owner approved: the digest of the version that releases the region alone.
    let approved = region().remove(0).digest;
    let (upper, bare) = (approved.to_uppercase(), &approved["sha256:".len()..]);
    for (reference, fields, digest) in [
        // The same version with other fields under the approved digest.
        ("region@1", &["region", "status"][..], approved.as_str()),
        ("region@1", &["status"], &approved),
        // The digest of another name, and of another version.
        ("other@1", &["region"], &approved),
        ("region@2", &["region"], &approved),
        // A text in the right form that is the digest of nothing, and texts in no form.
        ("other@1", &["region"], &digest("0")),
        ("region@1", &["region"], &upper),
        ("region@1", &["region"], bare),
        ("region@1", &["region"], "digest"),
        ("region@1", &["region"], ""),
    ] {
        let mut entry = defined(reference, fields);
        entry[0].digest = digest.into();
        // A definition that the host would take stands before it, and goes with it.
        let policy = [defined("next@1", &["status"]), entry].concat();
        assert_eq!(host.define(policy), MALFORMED, "{reference} {digest:?}");
        assert!(
            (host.capabilities.clone(), host.defined.clone()) == kept,
            "{reference} {digest:?}"
        );
    }
    // With its own digest, the changed version is refused for what it is.
    let changed = defined("region@1", &["region", "status"]);
    assert_eq!(host.define(changed), Err(Refusal::Redefined));
    host.define(defined("other@1", &["region"])).unwrap();
}

#[test]
fn a_grant_answers_only_under_the_task_it_was_approved_in() {
    let (own, task) = Task::named("owner".into()).unwrap();
    let (other, _) = Task::named("owner".into()).unwrap();
    let (own, other) = (Some(own.as_str()), Some(other.as_str()));
    let wrong = Err(Denied::Refused("wrong_task"));
    // The task, what its grant answers to, and what it does not.
    let cases = [
        (Some(task), own, [None, other]),
        // A task in this process has no reference, so its grants need none named.
        (Some(Task::new("owner".into()).unwrap()), None, [own, other]),
        (None, None, [own, other]),
    ];
    for (task, right, others) in cases {
        let mut host = host();
        let mut request = request();
        request.reads = Some(1);
        let receipt = host.approve_in("owner", None, false, request, task, || Some(0.0));
        let handle = receipt.unwrap().handle;
        for named in others {
            let ask = Use {
                task: named,
                ..READ
            };
            // Another worker learns nothing about the task, and a wrong task uses up no read.
            let peer = Use {
                worker: "worker-b",
                ..ask
            };
            let refused = Err(Denied::Decision(Denial::WrongWorker));
            assert_eq!(host.authorize(&handle, peer, Some(0.0)), refused);
            assert_eq!(host.authorize(&handle, ask, Some(0.0)), wrong);
        }
        let ask = Use {
            task: right,
            ..READ
        };
        assert_eq!(host.authorize(&handle, ask, Some(0.0)), Ok(()));
        let release = Use {
            phase: Phase::Release,
            ..ask
        };
        let strayed = Use {
            task: others[0],
            ..release
        };
        assert_eq!(host.authorize(&handle, strayed, Some(0.0)), wrong);
    }
}

#[test]
fn a_task_ends_with_each_task_above_it_and_with_no_other() {
    let under = |task: &Task| Task::under("owner".into(), task).unwrap();
    let parent = Task::new("owner".into()).unwrap();
    let (one, two) = (under(&parent), under(&parent));
    let grandchild = under(&two);
    let all = [&parent, &one, &two, &grandchild];
    let live = || all.map(Task::live);
    // Which of the four end with each one.
    let within = |task| all.map(|below: &Task| below.within(task));
    assert_eq!(within(&parent), [true; 4]);
    assert_eq!(within(&one), [false, true, false, false]);
    assert_eq!(within(&two), [false, false, true, true]);
    assert_eq!(within(&grandchild), [false, false, false, true]);
    let labels = [&parent, &two].map(|task| task.label().to_string());
    assert_eq!(grandchild.parents(), labels);
    assert!(parent.parents().is_empty());

    let refused = |owner: &str, task| Task::under(owner.into(), task).err();
    let no = Some(Refusal::NotPermitted);
    assert_eq!(refused("backup", &grandchild), no);
    assert_eq!(one.stop("backup"), Err(Refusal::NotPermitted));
    assert_eq!(live(), [true; 4]);
    assert_eq!(one.stop("owner"), Ok(()));
    assert_eq!(live(), [true, false, true, true]);
    assert_eq!(parent.stop("owner"), Ok(()));
    assert_eq!(live(), [false; 4]);
    for task in all {
        assert_eq!(refused("owner", task), no);
    }
}

#[test]
fn compact_approval_invariants_and_strict_handle_decoding() {
    assert!(
        std::mem::size_of::<Approval>() <= 144,
        "unexpected Approval size: {}",
        std::mem::size_of::<Approval>()
    );
    // Deterministic strict lowercase hex decoding: uppercase hex, wrong prefix, wrong length, and non-hex fail.
    let sample = [0xab; 32];
    let lower = encode_handle(&sample);
    assert_eq!(decode_handle(&lower), Some(sample));
    let upper = format!("A{}", lower[1..].to_ascii_uppercase());
    assert_ne!(upper, lower);
    assert_eq!(decode_handle(&upper), None);
    assert_eq!(decode_handle(&format!("B{}", &lower[1..])), None);
    assert_eq!(decode_handle(&lower[..64]), None);
    assert_eq!(decode_handle(&format!("{lower}0")), None);
    assert_eq!(decode_handle(&format!("A{}g", &lower[1..64])), None);

    // Live Host lookup rejects mutated handles and keeps ordinary approvals Extra-free.
    let mut host = host();
    let receipt = host
        .approve("owner", None, false, request(), || Some(0.0))
        .unwrap();
    let flipped = format!("A{}", receipt.handle[1..].to_ascii_uppercase());
    if flipped != receipt.handle {
        assert_eq!(host.state(&flipped), None);
    }
    assert_eq!(host.state(&format!("B{}", &receipt.handle[1..])), None);
    assert_eq!(host.state(&receipt.handle[..64]), None);
    assert!(host.held(&receipt.handle).unwrap().extra.is_none());
}

#[test]
fn compact_retry_equality_checks_every_request_and_metadata_field() {
    let mut host = Host::new(
        [
            ("owner".into(), "worker-a".into(), "alpha".into()),
            ("owner".into(), "worker-a".into(), "beta".into()),
            ("owner".into(), "worker-b".into(), "alpha".into()),
        ],
        Box::new(|_| true),
    );
    host.define(region()).unwrap();
    let digest = host.defined.get("region@1").unwrap().clone();
    let adapter_a = format!("adapter-a@{digest}");
    let adapter_b = format!("adapter-b@{digest}");
    host.adapt([(adapter_a.clone(), digest.clone())]).unwrap();

    // 1. Implicit adapter (`request.adapter = None`) resolves `receipt.adapter = Some(adapter_a)` while keeping
    //    `request.adapter` distinct for retry matching: same `None` retries OK, explicit `Some(adapter_a)` conflicts.
    let base_pinned = Request {
        request_key: "pinned-implicit".into(),
        reads: Some(3),
        capability: Some("region@1".into()),
        adapter: None,
        ..request()
    };
    let pinned_rcpt = host
        .approve("owner", None, false, base_pinned.clone(), || Some(0.0))
        .unwrap();
    assert_eq!(pinned_rcpt.adapter.as_deref(), Some(adapter_a.as_str()));
    let retry_same = host
        .approve("owner", Some("owner"), false, base_pinned.clone(), no_clock)
        .unwrap();
    assert!(retry_same == pinned_rcpt);

    // Mutate every single field of `base_pinned` / requester / task and assert KeyReused.
    host.adapt([
        (adapter_a.clone(), digest.clone()),
        (adapter_b.clone(), digest),
    ])
    .unwrap();
    let variants: Vec<(&str, Request, Option<&str>)> = vec![
        (
            "worker",
            Request {
                worker: "worker-b".into(),
                recipient: "worker-b".into(),
                ..base_pinned.clone()
            },
            None,
        ),
        (
            "action",
            Request {
                action: "metadata.write".into(),
                ..base_pinned.clone()
            },
            None,
        ),
        (
            "resource",
            Request {
                resource: "beta".into(),
                ..base_pinned.clone()
            },
            None,
        ),
        (
            "duration",
            Request {
                duration: 299,
                ..base_pinned.clone()
            },
            None,
        ),
        (
            "reads_some",
            Request {
                reads: Some(4),
                ..base_pinned.clone()
            },
            None,
        ),
        (
            "reads_none",
            Request {
                reads: None,
                ..base_pinned.clone()
            },
            None,
        ),
        (
            "capability",
            Request {
                capability: None,
                ..base_pinned.clone()
            },
            None,
        ),
        (
            "adapter_explicit",
            Request {
                adapter: Some(adapter_a.clone()),
                ..base_pinned.clone()
            },
            None,
        ),
        ("requester", base_pinned.clone(), Some("worker-b")),
    ];
    for (label, changed, req_by) in variants {
        assert_eq!(
            host.approve("owner", req_by, false, changed, no_clock)
                .err(),
            Some(Refusal::KeyReused),
            "retry mismatch undetected for {label}"
        );
    }

    // Reverse cases: explicit requester (`Some("worker-b")`) and explicit adapter (`Some(adapter_a)`) must reject
    // omitted/different values on retry and accept identical ones without reading the clock.
    let explicit_req = Request {
        request_key: "explicit-req-adapter".into(),
        reads: Some(2),
        capability: Some("region@1".into()),
        adapter: Some(adapter_a.clone()),
        ..request()
    };
    let explicit_rcpt = host
        .approve(
            "owner",
            Some("worker-b"),
            false,
            explicit_req.clone(),
            || Some(0.0),
        )
        .unwrap();
    let explicit_retry = host
        .approve(
            "owner",
            Some("worker-b"),
            false,
            explicit_req.clone(),
            no_clock,
        )
        .unwrap();
    assert!(explicit_retry == explicit_rcpt);
    assert_eq!(
        host.approve("owner", None, false, explicit_req.clone(), no_clock)
            .err(),
        Some(Refusal::KeyReused)
    );
    assert_eq!(
        host.approve(
            "owner",
            Some("owner"),
            false,
            explicit_req.clone(),
            no_clock
        )
        .err(),
        Some(Refusal::KeyReused)
    );
    for (label, alt_adapter) in [("adapter_none", None), ("adapter_other", Some(adapter_b))] {
        let mut changed = explicit_req.clone();
        changed.adapter = alt_adapter;
        assert_eq!(
            host.approve("owner", Some("worker-b"), false, changed, no_clock)
                .err(),
            Some(Refusal::KeyReused),
            "explicit adapter retry mismatch undetected for {label}"
        );
    }

    // 2. Named write effect must also match exactly on retry.
    let write_base = Request {
        action: "metadata.write".into(),
        request_key: "write-effect".into(),
        effect: Some("eff-1".into()),
        ..request()
    };
    let write_rcpt = host
        .approve("owner", None, false, write_base.clone(), || Some(0.0))
        .unwrap();
    assert!(
        host.approve("owner", None, false, write_base.clone(), no_clock)
            .unwrap()
            == write_rcpt
    );
    for (label, eff) in [
        ("effect_other", Some("eff-2".into())),
        ("effect_none", None),
    ] {
        let mut changed = write_base.clone();
        changed.effect = eff;
        assert_eq!(
            host.approve("owner", None, false, changed, no_clock).err(),
            Some(Refusal::KeyReused),
            "write retry mismatch undetected for {label}"
        );
    }

    // 3. Task and delegation link must also match exactly on retry.
    let task_a = Task::new("owner".into()).unwrap();
    let task_b = Task::new("owner".into()).unwrap();
    let task_req = Request {
        request_key: "task-link-key".into(),
        reads: Some(3),
        capability: Some("region@1".into()),
        adapter: Some(adapter_a),
        ..request()
    };
    let task_rcpt = host
        .approve_in(
            "owner",
            None,
            false,
            task_req.clone(),
            Some(task_a.clone()),
            || Some(0.0),
        )
        .unwrap();
    assert!(
        host.approve_in(
            "owner",
            None,
            false,
            task_req.clone(),
            Some(task_a.clone()),
            no_clock,
        )
        .unwrap()
            == task_rcpt
    );
    assert_eq!(
        host.approve_in(
            "owner",
            None,
            false,
            task_req.clone(),
            Some(task_b),
            no_clock
        )
        .err(),
        Some(Refusal::KeyReused),
        "retry mismatch undetected for task"
    );
    assert_eq!(
        host.allow_delegation(
            "owner",
            None,
            task_req,
            task_a,
            BTreeSet::from(["worker-b".into()]),
            1,
            Some(0.0),
        )
        .err(),
        Some(Refusal::KeyReused),
        "retry mismatch undetected for link"
    );
}

#[test]
fn fixed_intern_pool_never_grows_across_untrusted_commissioned_or_delegated_calls() {
    let mut host = Host::new(
        [
            ("owner".into(), "worker-a".into(), "alpha".into()),
            ("owner".into(), "worker-a".into(), "beta".into()),
            ("owner".into(), "worker-b".into(), "alpha".into()),
        ],
        Box::new(|_| true),
    );
    host.define(region()).unwrap();
    let digest = host.defined.get("region@1").unwrap().clone();
    host.adapt([(format!("adapter@{digest}"), digest)]).unwrap();
    let initial_pool = host.strings.len();
    assert!(initial_pool > 0);

    // Malformed & unauthorized requests with arbitrary fresh strings never touch `host.strings`.
    for i in 0..25 {
        let bad = Request {
            worker: format!("untrusted-worker-{i}"),
            recipient: format!("untrusted-worker-{i}"),
            resource: format!("untrusted-res-{i}"),
            request_key: format!("bad-key-{i}"),
            ..request()
        };
        assert!(host
            .approve(
                &format!("rogue-owner-{i}"),
                Some(&format!("req-{i}")),
                false,
                bad,
                || Some(0.0)
            )
            .is_err());
    }
    assert_eq!(host.strings.len(), initial_pool);
    assert!(host.requests.is_empty());

    // Ordinary approvals, retries, delegations, commissioned specialist runs (fresh worker alias outside permissions),
    // and retirement all keep `host.strings` strictly constant.
    for i in 0..5 {
        let req = Request {
            request_key: format!("ok-{i}"),
            ..request()
        };
        let r1 = host
            .approve("owner", None, false, req.clone(), || Some(0.0))
            .unwrap();
        let r2 = host.approve("owner", None, false, req, no_clock).unwrap();
        assert!(r1 == r2);
    }
    let task = Task::new("owner".into()).unwrap();
    let allow_req = Request {
        request_key: "allow-1".into(),
        reads: Some(5),
        capability: Some("region@1".into()),
        ..request()
    };
    let allowance = host
        .allow_delegation(
            "owner",
            None,
            allow_req,
            task.clone(),
            BTreeSet::from(["worker-b".into()]),
            2,
            Some(0.0),
        )
        .unwrap();
    let del_req = Request {
        worker: "worker-b".into(),
        recipient: "worker-b".into(),
        request_key: "del-1".into(),
        reads: Some(2),
        capability: Some("region@1".into()),
        ..request()
    };
    host.delegate("worker-a", &allowance.handle, del_req, "d-1", Some(0.0))
        .unwrap();
    // Commissioned run mints a fresh specialist alias not in `permissions` or `host.strings`.
    host.route([("worker-a".into(), ("discovery".into(), "reviewer".into()))]);
    let run = host
        .commission(
            "owner",
            "comm-1",
            Proposal {
                requester: "discovery".into(),
                specialist: "worker-a".into(),
                resource: "alpha".into(),
                recipient: "reviewer".into(),
                action: "metadata.read".into(),
            },
            true,
            60,
            Some(0.0),
        )
        .unwrap()
        .unwrap();
    assert!(!host.strings.contains(run.worker.as_str()));
    assert_eq!(host.strings.len(), initial_pool);
    host.retire(&[], Some(1.0)).unwrap();
    assert_eq!(host.strings.len(), initial_pool);
}
