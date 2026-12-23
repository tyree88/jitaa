use super::*;
use std::sync::{Arc, Mutex};

fn host() -> Host {
    let scope = |owner: &str, resource: &str| (owner.into(), "worker-a".into(), resource.into());
    Host::new([
        scope("owner", "alpha"),
        scope("owner", "beta"),
        scope("backup", "alpha"),
    ])
}

fn request() -> Request {
    Request {
        worker: "worker-a".into(),
        action: "metadata.read".into(),
        resource: "alpha".into(),
        recipient: "worker-a".into(),
        duration: 10,
        request_key: "review-1".into(),
        reads: None,
        capability: None,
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
    let entry = |digest: &str| vec![("region@1".to_string(), digest.to_string())];
    let pinned = |key: &str| Request {
        capability: Some("region@1".into()),
        request_key: key.into(),
        ..request()
    };
    host.define(entry("first")).unwrap();
    let receipt = host
        .approve("owner", None, false, pinned("one"), || Some(0.0))
        .ok();
    assert_eq!(receipt.unwrap().definition.as_deref(), Some("first"));
    host.define(vec![]).unwrap();
    let removed = host
        .approve("owner", None, false, pinned("two"), no_clock)
        .err();
    assert_eq!(removed, Some(Refusal::UnknownCapability));
    assert_eq!(host.define(entry("second")), Err(Refusal::Redefined));
    host.define(entry("first")).unwrap();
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
        let malformed = host.define(vec![(bad.into(), "first".into())]);
        assert_eq!(malformed, Err(Refusal::Malformed), "{bad}");
    }
}

#[test]
fn a_withdrawn_request_is_decided_again() {
    let mut host = host();
    let approve = |host: &mut Host, now| {
        host.approve("owner", None, false, request(), || Some(now))
            .ok()
            .unwrap()
    };
    let first = approve(&mut host, 0.0);
    host.withdraw("backup", "review-1");
    host.withdraw("owner", "review-2");
    assert!(approve(&mut host, 5.0) == first);
    host.withdraw("owner", "review-1");
    let second = approve(&mut host, 5.0);
    assert!(second.handle != first.handle && second.deadline == 15.0);
}

#[test]
fn only_open_assignments_move_and_time_wins() {
    let acts = [Act::Cancel, Act::Complete, Act::Surrender, Act::Status];
    let ends = [
        State::Cancelled,
        State::Completed,
        State::Surrendered,
        State::Active,
    ];
    let by = |act| match act {
        Act::Surrender | Act::Status => "worker-a",
        _ => "owner",
    };
    for (first, end) in acts.into_iter().zip(ends) {
        let mut host = host();
        let handle = host
            .approve("owner", None, false, request(), || Some(0.0))
            .ok()
            .unwrap()
            .handle;
        for now in [None, Some(f64::NAN), Some(f64::INFINITY)] {
            assert_eq!(
                host.act(by(first), &handle, first, now),
                Err(Refusal::InvalidTime)
            );
        }
        assert_eq!(
            host.act("backup", &handle, first, Some(0.0)),
            Err(Refusal::NotPermitted)
        );
        assert_eq!(host.state(&handle), Some(State::Active));
        assert_eq!(host.act(by(first), &handle, first, Some(9.0)), Ok(end));
        // At the deadline an open one expires. An ended one keeps its first ending, whatever the clock says.
        let last = if end == State::Active {
            State::Expired
        } else {
            end
        };
        assert_eq!(
            host.act("owner", &handle, Act::Resume, Some(0.0)),
            Err(Refusal::NotPermitted)
        );
        for second in acts {
            assert_eq!(host.act(by(second), &handle, second, Some(10.0)), Ok(last));
            assert_eq!(host.act(by(second), &handle, second, Some(0.0)), Ok(last));
            assert_eq!(host.act(by(second), &handle, second, None), Ok(last));
        }
    }
}

#[test]
fn a_restriction_stops_its_resource_until_every_level_is_lifted() {
    let mut host = host();
    let entry = |level: &str| ("security".into(), level.into(), "alpha".into());
    host.govern([entry("owner"), entry("organization")]);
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
            host.act("owner", &handle, Act::Resume, Some(2.0)),
            Ok(State::Suspended)
        );
        assert_eq!(
            host.approve("owner", None, false, request(), || Some(2.0))
                .err(),
            Some(Refusal::NotPermitted)
        );
        assert_eq!(
            host.lift("owner", level, "alpha"),
            Err(Refusal::NotPermitted)
        );
        host.lift("security", level, "alpha").unwrap();
    }
    assert_eq!(host.state(&handle), Some(State::Suspended));
    assert_eq!(
        host.act("owner", &handle, Act::Resume, Some(2.0)),
        Ok(State::Active)
    );
    host.undo_resume("backup", &handle);
    assert_eq!(host.state(&handle), Some(State::Active));
    host.undo_resume("owner", &handle);
    assert_eq!(host.state(&handle), Some(State::Suspended));

    narrow(&mut host, Narrowing::Restrict, "owner", Some(3.0)).unwrap();
    assert_eq!(host.state(&handle), Some(State::Revoked));
    host.undo_resume("owner", &handle);
    assert_eq!(host.state(&handle), Some(State::Revoked));
}

#[test]
fn narrowing_moves_only_what_it_may() {
    let state_after = |how, before: Option<Act>, resource: &str, now| {
        let mut host = host();
        host.govern([("security".into(), "owner".into(), resource.into())]);
        let handle = host
            .approve("owner", None, false, request(), || Some(0.0))
            .ok()
            .unwrap()
            .handle;
        if let Some(act) = before {
            host.act("owner", &handle, act, Some(0.0)).unwrap();
        }
        host.narrow(how, "security", "owner", resource, Some(now))
            .unwrap();
        host.state(&handle).unwrap()
    };
    for (how, end) in [
        (Narrowing::Restrict, State::Revoked),
        (Narrowing::Suspend, State::Suspended),
    ] {
        assert_eq!(state_after(how, None, "alpha", 9.0), end);
        assert_eq!(state_after(how, None, "alpha", 10.0), State::Expired);
        assert_eq!(state_after(how, None, "beta", 9.0), State::Active);
        assert_eq!(
            state_after(how, Some(Act::Cancel), "alpha", 9.0),
            State::Cancelled
        );
    }
    // Suspending a suspended assignment changes nothing, even past its deadline, as in Python.
    let mut host = host();
    host.govern([("security".into(), "owner".into(), "alpha".into())]);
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
    host.withdraw("owner", "review-1");
    assert!(host.state(&handle).is_none() && host.handles.is_empty());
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

const READ: Use<'static> = Use {
    phase: Phase::Invoke,
    worker: "worker-a",
    action: "metadata.read",
    resource: "alpha",
    request_id: "r1",
    adapter: None,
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

fn steward(host: &mut Host) {
    host.govern([("security".into(), "owner".into(), "alpha".into())]);
}

#[test]
fn a_read_is_spent_before_the_provider_call_whatever_comes_of_it() {
    let mut host = host();
    let handle = approved(&mut host, |r| r.reads = Some(2)).unwrap();
    let ask = |host: &mut Host, ask| host.authorize(&handle, ask, 1.0);
    assert_eq!(ask(&mut host, READ), Ok(()));
    assert_eq!(ask(&mut host, RELEASE), Ok(()));
    assert_eq!(ask(&mut host, READ), Ok(()));
    host.fail(&handle, "r1");
    // A denied read spends nothing, and a release is never charged.
    assert_eq!(ask(&mut host, READ), Err(Denied::BudgetExhausted));
    assert_eq!(ask(&mut host, RELEASE), Ok(()));
    assert_eq!(host.approvals.values().next().unwrap().charges, 2);
}

#[test]
fn a_write_approval_never_reads_and_no_write_is_allowed() {
    let mut host = host();
    let outside = Err(Denied::Decision(Denial::OutsideAssignment));
    let write = approved(&mut host, |r| r.action = "metadata.write".into()).unwrap();
    let read = approved(&mut host, |r| r.request_key = "read".into()).unwrap();
    for ask in [READ, RELEASE] {
        let action = "metadata.write";
        assert_eq!(host.authorize(&write, ask, 0.0), outside);
        assert_eq!(host.authorize(&write, Use { action, ..ask }, 0.0), outside);
        assert_eq!(host.authorize(&read, Use { action, ..ask }, 0.0), outside);
    }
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
            let peer = host.authorize(&handle, Use { worker, ..ask }, 10.0);
            assert_eq!(peer, Err(Denied::Decision(reason)));
        }
    }
    assert_eq!(host.authorize(&handle, READ, 9.0), Ok(()));
    // The clock steps back after the deadline was seen. The refused release already ended it.
    for now in [10.0, 0.0, f64::NAN] {
        let late = host.authorize(&handle, RELEASE, now);
        assert_eq!(late, Err(Denied::Decision(Denial::Expired)));
    }
    let unknown = host.authorize("unknown", READ, 0.0);
    assert_eq!(unknown, Err(Denied::Decision(Denial::UnknownAssignment)));
}

#[test]
fn resuming_does_not_release_a_read_that_was_suspended() {
    let mut host = host();
    steward(&mut host);
    let handle = approved(&mut host, |_| ()).unwrap();
    assert_eq!(host.authorize(&handle, READ, 0.0), Ok(()));
    host.narrow(Narrowing::Suspend, "security", "owner", "alpha", Some(1.0))
        .unwrap();
    host.lift("security", "owner", "alpha").unwrap();
    let resumed = host.act("owner", &handle, Act::Resume, Some(1.0));
    assert_eq!(resumed, Ok(State::Active));
    let late = host.authorize(&handle, RELEASE, 1.0);
    assert_eq!(late, Err(Denied::Decision(Denial::Suspended)));
    // A read that starts after the resumption is a new decision.
    assert_eq!(host.authorize(&handle, READ, 1.0), Ok(()));
    assert_eq!(host.authorize(&handle, RELEASE, 1.0), Ok(()));
}

#[test]
fn a_pinned_read_needs_its_version_and_an_adapter_approved_for_it() {
    let mut host = host();
    let entry = || vec![("region@1".to_string(), "digest".to_string())];
    let pair = |adapter: &str, digest: &str| (adapter.to_string(), digest.to_string());
    host.define(entry()).unwrap();
    host.adapt([pair("adapter", "digest"), pair("other", "another")]);
    let handle = approved(&mut host, |r| {
        (r.capability, r.reads) = (Some("region@1".into()), Some(1))
    })
    .unwrap();
    let ask = |phase, adapter| Use {
        phase,
        adapter,
        ..READ
    };
    for adapter in [None, Some("other"), Some("unknown")] {
        let refused = host.authorize(&handle, ask(Phase::Invoke, adapter), 0.0);
        assert_eq!(refused, Err(Denied::AdapterUnapproved));
    }
    // None of those refusals spent the only read.
    let good = Some("adapter");
    assert_eq!(
        host.authorize(&handle, ask(Phase::Invoke, good), 0.0),
        Ok(())
    );
    host.define(vec![]).unwrap();
    let removed = host.authorize(&handle, ask(Phase::Release, good), 0.0);
    assert_eq!(removed, Err(Denied::CapabilityUnverified));
    host.define(entry()).unwrap();
    host.adapt([]);
    let withdrawn = host.authorize(&handle, ask(Phase::Release, good), 0.0);
    assert_eq!(withdrawn, Err(Denied::AdapterUnapproved));
}

#[test]
fn a_settled_commission_uses_the_narrower_operation() {
    let mut host = host();
    let handle = approved(&mut host, |_| ()).unwrap();
    assert_eq!(host.authorize(&handle, READ, 0.0), Ok(()));
    host.require_narrower(["alpha".to_string()]);
    assert_eq!(host.authorize(&handle, RELEASE, 0.0), Ok(()));
    host.settle("owner", "alpha");
    for ask in [READ, RELEASE] {
        let refused = host.authorize(&handle, ask, 0.0);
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
    host.fail(&handle, "r1");
    assert!(!failed(&host), "no invoke was allowed under this ID");
    assert_eq!(host.authorize(&handle, READ, 0.0), Ok(()));
    host.fail("unknown", "r1");
    host.fail(&handle, "r1");
    assert!(!failed(&host), "the first report ended that invoke");
    assert_eq!(host.authorize(&handle, READ, 0.0), Ok(()));
    host.fail(&handle, "r1");
    assert!(failed(&host));

    let (owner, late) = (Some(9.0), Some(10.0));
    host.require_review(["alpha".to_string()]);
    assert_eq!(
        host.authorize(&handle, READ, 0.0),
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
        host.authorize(&handle, READ, 0.0),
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
    host.act("owner", &unbudgeted, Act::Cancel, Some(0.0))
        .unwrap();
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
        assert_eq!(host.authorize(&first, READ, 0.0), Ok(()));
        host.act("owner", &first, Act::Cancel, Some(0.0)).unwrap();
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
    let revived = host.authorize(&first, READ, 0.0);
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
