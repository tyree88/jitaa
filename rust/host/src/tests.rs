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
                host.approve("owner", None, request(), || Some(now as f64))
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
    let first = host.approve("owner", None, request(), || Some(0.0)).ok();
    assert!(first == host.approve("owner", None, request(), no_clock).ok());
    // Naming the owner is the same requester as naming none.
    assert!(
        first
            == host
                .approve("owner", Some("owner"), request(), no_clock)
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
        let refused = host.approve("owner", None, changed, no_clock).err();
        assert_eq!(refused, Some(Refusal::KeyReused));
    }
    let asked = host.approve("owner", Some("discovery"), request(), no_clock);
    assert_eq!(asked.err(), Some(Refusal::KeyReused));
    // Another owner has its own keys.
    let backup = host.approve("backup", None, request(), || Some(0.0)).ok();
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
        let refused = host.approve("owner", None, changed, no_clock).err();
        assert_eq!(refused, Some(reason), "change {index}");
    }
    let stranger = host.approve("unknown", None, request(), no_clock).err();
    assert_eq!(stranger, Some(Refusal::NotPermitted));
    // A handle in the requester's place would put a bearer secret in the audit log.
    let unnamed = host.approve("owner", Some("Bad Name"), request(), no_clock);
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
        let refused = host.approve("owner", None, request(), || now).err();
        assert_eq!(refused, Some(Refusal::InvalidTime), "{now:?}");
        assert!(host.approvals.is_empty());
    }
    let receipt = host.approve("owner", None, request(), || Some(0.25)).ok();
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
        .approve("owner", None, pinned("one"), || Some(0.0))
        .ok();
    assert_eq!(receipt.unwrap().definition.as_deref(), Some("first"));
    host.define(vec![]).unwrap();
    let removed = host.approve("owner", None, pinned("two"), no_clock).err();
    assert_eq!(removed, Some(Refusal::UnknownCapability));
    assert_eq!(host.define(entry("second")), Err(Refusal::Redefined));
    host.define(entry("first")).unwrap();
    assert!(host
        .approve("owner", None, pinned("two"), || Some(0.0))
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
        host.approve("owner", None, request(), || Some(now))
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
            .approve("owner", None, request(), || Some(0.0))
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
        .approve("owner", None, request(), || Some(0.0))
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
            host.approve("owner", None, request(), || Some(2.0)).err(),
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
            .approve("owner", None, request(), || Some(0.0))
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
        .approve("owner", None, request(), || Some(0.0))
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
        .approve("owner", None, request(), || Some(0.0))
        .ok()
        .unwrap();
    assert_eq!((receipt.handle.len(), receipt.reference.len()), (65, 24));
    assert!(!valid_alias(&receipt.handle) && !receipt.handle.contains(&receipt.reference));
}
