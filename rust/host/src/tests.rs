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
fn only_the_exact_approval_is_withdrawn() {
    let mut host = host();
    let approve = |host: &mut Host, now| {
        host.approve("owner", None, request(), || Some(now))
            .ok()
            .unwrap()
    };
    let first = approve(&mut host, 0.0);
    host.withdraw("backup", "review-1", &first.handle);
    host.withdraw("owner", "review-2", &first.handle);
    host.withdraw("owner", "review-1", "stale");
    assert!(approve(&mut host, 5.0) == first);
    host.withdraw("owner", "review-1", &first.handle);
    let second = approve(&mut host, 5.0);
    assert!(second.handle != first.handle && second.deadline == 15.0);
    // A late withdrawal of the first approval cannot remove the second.
    host.withdraw("owner", "review-1", &first.handle);
    assert!(approve(&mut host, 9.0) == second);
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
