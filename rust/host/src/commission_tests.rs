use super::*;
use std::sync::{Arc, Mutex};

const NOW: Option<f64> = Some(0.0);

type Book = Arc<Mutex<(Vec<Event>, bool)>>;

/// A host whose policy lets the owner approve one role on two resources, proposed by discovery for the reviewer.
/// The log refuses while the flag is set.
fn host() -> (Host, Book) {
    let book = Book::default();
    let kept = Arc::clone(&book);
    let scope = |resource: &str| ("owner".into(), "region-check".into(), resource.into());
    let log = move |event: &Event| {
        let mut book = kept.lock().unwrap();
        if !book.1 {
            book.0.push(event.clone());
        }
        !book.1
    };
    let permissions = [scope("alpha"), scope("beta")];
    let mut host = Host::new(permissions, Box::new(log));
    host.route([route()]);
    (host, book)
}

fn route() -> (String, (String, String)) {
    let between = ("discovery".into(), "reviewer".into());
    ("region-check".into(), between)
}

fn proposal(resource: &str) -> Proposal {
    Proposal {
        requester: "discovery".into(),
        specialist: "region-check".into(),
        resource: resource.into(),
        recipient: "reviewer".into(),
        action: "metadata.read".into(),
    }
}

fn approved(host: &mut Host, key: &str, resource: &str) -> Commission {
    let run = host.commission("owner", key, proposal(resource), true, 60, NOW);
    run.ok().flatten().unwrap()
}

/// Launch, claim a fresh channel and bind.
fn started(host: &mut Host, key: &str, resource: &str) -> Commission {
    let run = approved(host, key, resource);
    let handle = &run.receipt.handle;
    assert_eq!(host.launch("owner", handle, NOW), Ok(()));
    assert_eq!(host.claim(handle, &format!("channel-{key}"), NOW), Ok(()));
    assert_eq!(host.bind(handle, &run.worker, NOW), Ok(()));
    run
}

fn ask(host: &mut Host, run: &Commission, phase: Phase, request_id: &str) -> Result<(), Denied> {
    let resource = host.held(&run.receipt.handle).unwrap().resource.to_string();
    let ask = Use {
        phase,
        worker: &run.worker,
        action: "metadata.read",
        resource: &resource,
        request_id,
        adapter: None,
        task: None,
    };
    host.authorize(&run.receipt.handle, ask, NOW)
}

fn told(book: &Book) -> Vec<(&'static str, &'static str)> {
    let book = book.lock().unwrap();
    book.0
        .iter()
        .map(|event| (event.phase, event.reason))
        .collect()
}

#[test]
fn only_an_independent_owner_approves_and_answers_once() {
    let (mut host, book) = host();
    let refused = |answer: Result<Option<Commission>, Refusal>| answer.err();
    for actor in ["discovery", "region-check", "reviewer", ""] {
        let asked = host.commission(actor, "one", proposal("alpha"), true, 60, NOW);
        assert_eq!(refused(asked), Some(Refusal::NotPermitted), "{actor}");
    }
    // Not even an owner whose own role would do the work.
    let role = || String::from("region-check");
    host.permissions.insert((role(), role(), "alpha".into()));
    let asked = host.commission("region-check", "one", proposal("alpha"), true, 60, NOW);
    assert_eq!(refused(asked), Some(Refusal::NotPermitted));
    let mut own = proposal("alpha");
    own.requester = "owner".into();
    let asked = host.commission("owner", "own", own, true, 60, NOW);
    assert_eq!(refused(asked), Some(Refusal::NotPermitted));
    // Policy lists what an owner approves. Anything else is no proposal of this host.
    type Change = fn(&mut Proposal);
    let changes: [Change; 5] = [
        |p| p.resource = "gamma".into(),
        |p| p.specialist = "shell".into(),
        |p| p.requester = "worker".into(),
        |p| p.recipient = "peer".into(),
        |p| p.action = "metadata.write".into(),
    ];
    for change in changes {
        let mut changed = proposal("alpha");
        change(&mut changed);
        let asked = host.commission("owner", "other", changed, true, 60, NOW);
        assert_eq!(refused(asked), Some(Refusal::Malformed));
    }
    // Who asked and who is told go into records, so each is a name, also when policy lists one that is none.
    let names: [Change; 2] = [
        |p| p.requester = "two words".into(),
        |p| p.recipient = "two words".into(),
    ];
    // A yes for a requester that is no name is also refused later, at the approval. Only this check refuses a no.
    for (change, allow) in names
        .into_iter()
        .flat_map(|name| [(name, true), (name, false)])
    {
        let mut changed = proposal("alpha");
        change(&mut changed);
        let between = (changed.requester.clone(), changed.recipient.clone());
        host.route([(role(), between)]);
        let asked = host.commission("owner", "other", changed, allow, 60, NOW);
        assert_eq!(refused(asked), Some(Refusal::Malformed), "{allow}");
    }
    assert!(told(&book).is_empty()); // Not even a no was recorded.
    host.route([]);
    let asked = host.commission("owner", "other", proposal("alpha"), true, 60, NOW);
    assert_eq!(refused(asked), Some(Refusal::Malformed));
    host.route([route()]);
    for seconds in [0, 301] {
        let asked = host.commission("owner", "other", proposal("alpha"), true, seconds, NOW);
        assert_eq!(refused(asked), Some(Refusal::Malformed));
    }

    // A denial is final for its key and leaves nothing to start.
    let denied = host.commission("owner", "one", proposal("alpha"), false, 60, NOW);
    assert!(denied.is_ok_and(|run| run.is_none()));
    let asked = host.commission("owner", "one", proposal("alpha"), true, 60, NOW);
    assert_eq!(refused(asked), Some(Refusal::KeyReused));
    assert!(host.approvals.is_empty());
    assert_eq!(told(&book), [("approve", "declined")]);
}

#[test]
fn concurrent_approvals_and_starts_launch_one_worker() {
    let (host, _) = host();
    let host = Arc::new(Mutex::new(host));
    let threads: Vec<_> = (0..8)
        .map(|_| {
            let host = Arc::clone(&host);
            std::thread::spawn(move || {
                let run = approved(&mut host.lock().unwrap(), "one", "alpha");
                let launched = host
                    .lock()
                    .unwrap()
                    .launch("owner", &run.receipt.handle, NOW);
                (run, launched.is_ok())
            })
        })
        .collect();
    let runs: Vec<_> = threads.into_iter().map(|t| t.join().unwrap()).collect();
    assert!(runs.iter().all(|(run, _)| *run == runs[0].0));
    assert_eq!(runs.iter().filter(|(_, launched)| *launched).count(), 1);
    let mut host = host.lock().unwrap();
    assert_eq!(host.approvals.len(), 1);
    // A later start changes nothing, and a different answer conflicts.
    let again = host.launch("owner", &runs[0].0.receipt.handle, NOW);
    assert_eq!(again, Err(Denied::Refused("already_launched")));
    for (resource, allow, seconds) in [
        ("beta", true, 60),
        ("alpha", true, 61),
        ("alpha", false, 60),
    ] {
        let asked = host.commission("owner", "one", proposal(resource), allow, seconds, NOW);
        assert_eq!(asked.err(), Some(Refusal::KeyReused));
    }
}

#[test]
fn nothing_starts_without_an_open_approval_and_its_record() {
    let (mut host, book) = host();
    let run = approved(&mut host, "one", "alpha");
    let handle = &run.receipt.handle;
    for actor in ["discovery", "", &run.worker] {
        let started = host.launch(actor, handle, NOW);
        assert_eq!(started, Err(Denied::Refused("not_owner")));
    }
    assert_eq!(
        host.launch("owner", "unknown", NOW),
        Err(Denied::Refused("not_owner"))
    );
    assert_eq!(
        host.launch("owner", handle, None),
        Err(Denied::ClockUnavailable)
    );
    book.lock().unwrap().1 = true;
    assert_eq!(host.launch("owner", handle, NOW), Err(Denied::Unrecorded));
    book.lock().unwrap().1 = false;
    assert_eq!(host.launch("owner", handle, NOW), Ok(()));

    let cancelled = approved(&mut host, "two", "alpha").receipt.handle;
    let ended = host.close("owner", &cancelled, Ending::Cancel, NOW);
    assert_eq!(ended, Ok(State::Cancelled));
    let started = host.launch("owner", &cancelled, NOW);
    assert_eq!(started, Err(Denied::Decision(Denial::Cancelled)));
    let late = approved(&mut host, "three", "alpha").receipt.handle;
    let started = host.launch("owner", &late, Some(60.0));
    assert_eq!(started, Err(Denied::Decision(Denial::Expired)));

    // An assignment that no owner commissioned has no launch to reserve.
    let plain = Request {
        worker: "region-check".into(),
        action: "metadata.read".into(),
        resource: "alpha".into(),
        recipient: "region-check".into(),
        duration: 60,
        request_key: "plain".into(),
        reads: None,
        capability: None,
        adapter: None,
        effect: None,
    };
    let plain = host.approve("owner", None, false, plain, || NOW);
    let started = host.launch("owner", &plain.ok().unwrap().handle, NOW);
    assert_eq!(started, Err(Denied::Refused("not_commissioned")));
    assert!(told(&book).contains(&("launch", "not_commissioned")));
}

#[test]
fn nothing_is_read_before_the_claimed_channel_is_bound() {
    let (mut host, _) = host();
    let run = approved(&mut host, "one", "alpha");
    let handle = &run.receipt.handle;
    let unbound = Err(Denied::Refused("unbound"));
    assert_eq!(ask(&mut host, &run, Phase::Invoke, "r1"), unbound);
    // Each step needs the one before it.
    assert_eq!(
        host.claim(handle, "channel", NOW),
        Err(Denied::Refused("not_launched"))
    );
    let early = host.bind(handle, &run.worker, NOW);
    assert_eq!(early, Err(Denied::Refused("not_claimed")));
    assert_eq!(host.launch("owner", handle, NOW), Ok(()));
    assert_eq!(ask(&mut host, &run, Phase::Invoke, "r1"), unbound);
    let early = host.bind(handle, &run.worker, NOW);
    assert_eq!(early, Err(Denied::Refused("not_claimed")));
    assert_eq!(host.claim(handle, "channel", NOW), Ok(()));
    assert_eq!(ask(&mut host, &run, Phase::Invoke, "r1"), unbound);
    assert_eq!(ask(&mut host, &run, Phase::Release, "r1"), unbound);
    assert_eq!(host.held(handle).unwrap().charges, 0);
    assert_eq!(host.bind(handle, &run.worker, Some(59.0)), Ok(()));
    assert_eq!(ask(&mut host, &run, Phase::Invoke, "r1"), Ok(()));
    // The start spent the approval's own time, and binding again changes nothing.
    assert_eq!(run.receipt.deadline, 60.0);
    let again = host.bind(handle, &run.worker, NOW);
    assert_eq!(again, Err(Denied::Refused("not_claimed")));
    assert_eq!(host.state(handle), Some(State::Active));
}

#[test]
fn a_failed_start_ends_the_run_and_its_sibling_goes_on() {
    let (mut host, book) = host();
    let sibling = started(&mut host, "sibling", "alpha");
    let launched = |host: &mut Host, key: &str| {
        let run = approved(host, key, "alpha");
        assert_eq!(host.launch("owner", &run.receipt.handle, NOW), Ok(()));
        run
    };
    // A private channel that another run has used.
    let run = launched(&mut host, "replay");
    let claimed = host.claim(&run.receipt.handle, "channel-sibling", NOW);
    assert_eq!(claimed, Err(Denied::Refused("channel_reused")));
    assert_eq!(host.state(&run.receipt.handle), Some(State::Cancelled));

    let starts = [
        ("exited", "", NOW, State::Cancelled),
        ("other", sibling.worker.as_str(), NOW, State::Cancelled),
        ("late", "own", Some(60.0), State::Expired),
    ];
    for (key, worker, now, left) in starts {
        let run = launched(&mut host, key);
        let handle = &run.receipt.handle;
        assert_eq!(host.claim(handle, key, NOW), Ok(()));
        let worker = if worker == "own" { &run.worker } else { worker };
        assert!(host.bind(handle, worker, now).is_err(), "{key}");
        assert_eq!(host.state(handle), Some(left), "{key}");
        assert!(host.launch("owner", handle, NOW).is_err());
        assert!(ask(&mut host, &run, Phase::Invoke, "r1").is_err());
    }

    // Without a time nothing can date the ending. The run still never binds or reads, and the log cannot stop it.
    let run = launched(&mut host, "untimed");
    let handle = &run.receipt.handle;
    assert_eq!(host.claim(handle, "untimed", NOW), Ok(()));
    assert_eq!(
        host.bind(handle, &run.worker, None),
        Err(Denied::ClockUnavailable)
    );
    assert!(host.bind(handle, &run.worker, NOW).is_err());
    let read = ask(&mut host, &run, Phase::Invoke, "r1");
    assert_eq!(read, Err(Denied::Refused("unbound")));
    let run = launched(&mut host, "unlogged");
    let handle = &run.receipt.handle;
    assert_eq!(host.claim(handle, "unlogged", NOW), Ok(()));
    book.lock().unwrap().1 = true;
    assert_eq!(host.bind(handle, &run.worker, NOW), Err(Denied::Unrecorded));
    assert_eq!(host.state(handle), Some(State::Cancelled));
    book.lock().unwrap().1 = false;

    assert_eq!(ask(&mut host, &sibling, Phase::Invoke, "r2"), Ok(()));
    assert_eq!(ask(&mut host, &sibling, Phase::Release, "r2"), Ok(()));
    assert!(told(&book).contains(&("cancelled", APPROVED)));
}

#[test]
fn approving_a_run_gives_its_alias_nothing_else() {
    let (mut host, _) = host();
    let run = started(&mut host, "one", "alpha");
    let case = host.escalate(&run.worker, "alpha", "May I?", "id", NOW);
    assert!(case.is_ok() && host.escalations("owner").is_empty());
    let more = host
        .held(&run.receipt.handle)
        .unwrap()
        .to_request("two".into());
    let more = host.approve("owner", None, false, more, || NOW);
    assert_eq!(more.err(), Some(Refusal::NotPermitted));
}

/// A finding its evidence supports.
fn finding<'a>(run: &'a Commission, request_id: &'a str) -> Finding<'a> {
    Finding {
        worker: &run.worker,
        recipient: "reviewer",
        request_id,
        adapter: None,
        claim: "east",
        computed: "east",
    }
}

/// Bind a run and release one result to it.
fn released(host: &mut Host, key: &str, resource: &str) -> Commission {
    let run = started(host, key, resource);
    assert_eq!(ask(host, &run, Phase::Invoke, key), Ok(()));
    assert_eq!(ask(host, &run, Phase::Release, key), Ok(()));
    run
}

/// Allowed provider reads, results released to the specialist, and findings released to the reviewer.
fn effects(book: &Book) -> [usize; 3] {
    let told = told(book);
    ["invoke", "release", "publish"].map(|phase| {
        told.iter()
            .filter(|told| **told == (phase, APPROVED))
            .count()
    })
}

#[test]
fn a_cancellation_stops_whatever_has_not_happened_yet() {
    for (step, expected) in [[0, 0, 0], [1, 0, 0], [1, 1, 0], [1, 1, 1]]
        .iter()
        .enumerate()
    {
        let (mut host, book) = host();
        let run = started(&mut host, "one", "alpha");
        let handle = &run.receipt.handle;
        let turn = |host: &mut Host, at: usize| {
            if at == step {
                host.close("owner", handle, Ending::Cancel, NOW)
                    .ok()
                    .unwrap();
            }
        };
        turn(&mut host, 0);
        let _ = ask(&mut host, &run, Phase::Invoke, "r1");
        turn(&mut host, 1);
        let _ = ask(&mut host, &run, Phase::Release, "r1");
        turn(&mut host, 2);
        let published = host.publish(handle, finding(&run, "r1"), NOW);
        assert_eq!(published.is_ok(), step == 3);
        turn(&mut host, 3);
        assert_eq!(effects(&book), *expected);
        // The first ending stays: a published finding completed its assignment.
        let left = [State::Cancelled, State::Completed][usize::from(step == 3)];
        assert_eq!(host.state(handle), Some(left));
    }
}

#[test]
fn a_finding_needs_its_own_current_evidence_once() {
    let (mut host, book) = host();
    let run = started(&mut host, "one", "alpha");
    let peer = released(&mut host, "peer", "alpha");
    let handle = &run.receipt.handle;
    let refused = |reason| Err(Denied::Refused(reason));
    let unverified = refused("unverified_evidence");
    assert_eq!(host.publish(handle, finding(&run, "r1"), NOW), unverified);
    // A release that the host refused is no evidence: that result never reached the worker.
    assert_eq!(ask(&mut host, &run, Phase::Invoke, "r0"), Ok(()));
    let nobody = Commission {
        worker: String::new(),
        ..run.clone()
    };
    let withheld = ask(&mut host, &nobody, Phase::Release, "r0");
    assert_eq!(withheld, Err(Denied::Decision(Denial::WrongRecipient)));
    assert_eq!(host.publish(handle, finding(&run, "r0"), NOW), unverified);
    assert_eq!(ask(&mut host, &run, Phase::Invoke, "r1"), Ok(()));
    assert_eq!(host.publish(handle, finding(&run, "r1"), NOW), unverified);
    // A release that a peer asks for this run's read is no evidence for this run, and it spends the read.
    assert_eq!(ask(&mut host, &peer, Phase::Release, "r1"), Ok(()));
    assert_eq!(host.publish(handle, finding(&run, "r1"), NOW), unverified);
    assert_eq!(host.state(handle), Some(State::Active));
    assert_eq!(ask(&mut host, &run, Phase::Invoke, "r1"), Ok(()));
    assert_eq!(ask(&mut host, &run, Phase::Release, "r1"), Ok(()));

    // The peer's evidence, another recipient, a dead worker and a peer's channel support nothing.
    assert_eq!(host.publish(handle, finding(&run, "peer"), NOW), unverified);
    type Change = fn(&mut Finding);
    let changes: [(Change, Denial); 4] = [
        (|f| f.recipient = "discovery", Denial::WrongRecipient),
        (|f| f.recipient = "owner", Denial::WrongRecipient),
        (|f| f.worker = "", Denial::WrongWorker),
        (|f| f.worker = "worker-b", Denial::WrongWorker),
    ];
    for (change, reason) in changes {
        let mut changed = finding(&run, "r1");
        change(&mut changed);
        let published = host.publish(handle, changed, NOW);
        assert_eq!(published, Err(Denied::Decision(reason)));
    }
    let unknown = Err(Denied::Decision(Denial::UnknownAssignment));
    assert_eq!(host.publish("unknown", finding(&run, "r1"), NOW), unknown);

    // An unsupported claim spends the evidence, so the opposite claim cannot follow it.
    let mut stale = finding(&run, "r1");
    stale.claim = "west";
    assert_eq!(
        host.publish(handle, stale, NOW),
        refused("unsupported_finding")
    );
    assert_eq!(host.publish(handle, finding(&run, "r1"), NOW), unverified);
    // A release that no invoke came before is no evidence either.
    assert_eq!(ask(&mut host, &run, Phase::Release, "r1"), Ok(()));
    assert_eq!(host.publish(handle, finding(&run, "r1"), NOW), unverified);
    assert_eq!(host.state(handle), Some(State::Active));

    let own = &peer.receipt.handle;
    assert_eq!(host.publish(own, finding(&peer, "peer"), NOW), Ok(()));
    let again = host.publish(own, finding(&peer, "peer"), NOW);
    assert_eq!(again, Err(Denied::Decision(Denial::Completed)));
    assert_eq!(effects(&book)[2], 1);
    let records = format!("{:?}", book.lock().unwrap().0);
    assert!(!records.contains("east") && !records.contains(own.as_str()));
}

#[test]
fn a_wrong_recipient_is_refused_before_any_read() {
    let (mut host, book) = host();
    let run = started(&mut host, "one", "alpha");
    let handle = &run.receipt.handle;
    let before = told(&book);
    // The right one grants nothing yet, so it leaves no record.
    assert_eq!(host.addressed(handle, "reviewer", NOW), Ok(()));
    assert_eq!(told(&book), before);
    for recipient in ["discovery", "owner", ""] {
        let asked = host.addressed(handle, recipient, NOW);
        assert_eq!(asked, Err(Denied::Refused("wrong_recipient")));
        assert_eq!(told(&book).last(), Some(&("publish", "wrong_recipient")));
    }
    let asked = host.addressed("no-such-run", "reviewer", NOW);
    assert_eq!(asked, Err(Denied::Refused("unknown_assignment")));
    assert_eq!(told(&book).len(), before.len() + 4);
    let records = format!("{:?}", book.lock().unwrap().0);
    assert!(!records.contains(handle.as_str()) && !records.contains("no-such-run"));
    // A refusal spends nothing: the run still reads and publishes.
    assert_eq!(effects(&book), [0, 0, 0]);
    assert_eq!(ask(&mut host, &run, Phase::Invoke, "r1"), Ok(()));
    assert_eq!(ask(&mut host, &run, Phase::Release, "r1"), Ok(()));
    assert_eq!(host.publish(handle, finding(&run, "r1"), NOW), Ok(()));
    assert_eq!(effects(&book), [1, 1, 1]);
}

#[test]
fn a_change_between_release_and_publication_stops_the_finding_and_not_its_peer() {
    type Change = fn(&mut Host, &str);
    let steward = (
        "steward".to_string(),
        "owner".to_string(),
        "alpha".to_string(),
    );
    let changes: [(&str, Change); 8] = [
        ("suspended", |host, _| {
            let suspended = host.narrow(Narrowing::Suspend, "steward", "owner", "alpha", NOW);
            assert_eq!(suspended, Ok(()));
        }),
        // Resuming does not bring back what was released before the suspension.
        ("suspended", |host, handle| {
            let suspended = host.narrow(Narrowing::Suspend, "steward", "owner", "alpha", NOW);
            assert_eq!(suspended, Ok(()));
            assert_eq!(host.lift("steward", "owner", "alpha", NOW), Ok(()));
            assert_eq!(host.resume("owner", handle, NOW), Ok(State::Active));
        }),
        ("revoked", |host, _| {
            let restricted = host.narrow(Narrowing::Restrict, "steward", "owner", "alpha", NOW);
            assert_eq!(restricted, Ok(()));
        }),
        ("narrower_required", |host, _| {
            host.require_narrower(["alpha".into()]).unwrap();
            assert_eq!(host.settle("owner", "alpha", NOW), Ok(()));
        }),
        ("cancelled", |host, handle| {
            assert!(host.close("owner", handle, Ending::Cancel, NOW).is_ok());
        }),
        ("completed", |host, handle| {
            assert!(host.close("owner", handle, Ending::Complete, NOW).is_ok());
        }),
        ("review_required", |host, handle| {
            host.require_review(["alpha".into()]).unwrap();
            let worker = host.held(handle).unwrap().worker.to_string();
            let retry = Use {
                phase: Phase::Invoke,
                worker: &worker,
                action: "metadata.read",
                resource: "alpha",
                request_id: "r2",
                adapter: None,
                task: None,
            };
            assert_eq!(host.authorize(handle, retry, NOW), Ok(()));
            host.fail(handle, "r2", NOW);
        }),
        // A withdrawn definition, as a pinned run would find it.
        ("capability_unverified", |host, handle| {
            host.held_mut(handle).unwrap().extra_mut().capability = Some("region@1".into());
        }),
    ];
    for (reason, change) in changes {
        let (mut host, book) = host();
        host.govern([steward.clone()]).unwrap();
        let run = released(&mut host, "one", "alpha");
        let peer = released(&mut host, "peer", "beta");
        change(&mut host, &run.receipt.handle);
        let refused = host.publish(&run.receipt.handle, finding(&run, "one"), NOW);
        assert_eq!(refused.map_err(Denied::reason), Err(reason));
        assert_eq!(told(&book).last(), Some(&("publish", reason)));
        let published = host.publish(&peer.receipt.handle, finding(&peer, "peer"), NOW);
        assert_eq!(published, Ok(()), "{reason}");
        assert_eq!(effects(&book)[2], 1);
    }
}

#[test]
fn a_withdrawn_adapter_stops_a_pinned_finding() {
    let (mut host, _) = host();
    let run = released(&mut host, "one", "alpha");
    let handle = &run.receipt.handle;
    // `define` takes a definition only with its own digest, and `adapt` an adapter that is named by its digest.
    let fields = vec!["region".to_string()];
    let digest = digest_of("region@1", &fields).unwrap();
    let good = format!("good@{digest}");
    assert_eq!(
        host.define(vec![Definition {
            reference: "region@1".into(),
            digest: digest.clone(),
            fields,
        }]),
        Ok(())
    );
    let extra = host.held_mut(handle).unwrap().extra_mut();
    extra.capability = Some("region@1".into());
    extra.definition = Some(digest.clone());
    extra.receipt_adapter = Some(good.clone());
    let mut pinned = finding(&run, "one");
    pinned.adapter = Some(&good);
    let refused = host.publish(handle, pinned, NOW);
    assert_eq!(refused, Err(Denied::AdapterUnapproved));
    host.adapt([(good.clone(), digest)]).unwrap();
    assert_eq!(host.publish(handle, pinned, NOW), Ok(()));
}

#[test]
fn a_quarantined_write_supports_no_finding() {
    let (mut host, book) = host();
    let run = released(&mut host, "one", "alpha");
    let handle = &run.receipt.handle;
    let write = Request {
        worker: run.worker.clone(),
        action: "metadata.write".into(),
        resource: "alpha".into(),
        recipient: run.worker.clone(),
        duration: 60,
        request_key: "write".into(),
        reads: None,
        capability: None,
        adapter: None,
        effect: None,
    };
    // The run's own alias carries no other permission, so the test gives it one for a write.
    host.permissions
        .insert(("owner".into(), run.worker.clone(), "alpha".into()));
    let writer = host.approve("owner", None, false, write, || NOW).ok();
    let writer = writer.unwrap().handle;
    for phase in [Phase::Invoke, Phase::Release] {
        let ask = Use {
            phase,
            worker: &run.worker,
            action: "metadata.write",
            resource: "alpha",
            request_id: "w1",
            adapter: None,
            task: None,
        };
        assert_eq!(host.authorize(&writer, ask, NOW), Ok(()));
    }
    assert!(host.close("owner", &writer, Ending::Cancel, NOW).is_ok());
    assert!(!host.committed("w1", NOW));
    assert_eq!(told(&book).last(), Some(&("commit", "quarantined")));
    let refused = |reason| Err(Denied::Refused(reason));
    let own = host.publish(&writer, finding(&run, "w1"), NOW);
    assert_eq!(own, refused("not_commissioned"));
    let borrowed = host.publish(handle, finding(&run, "w1"), NOW);
    assert_eq!(borrowed, refused("unverified_evidence"));
    assert_eq!(host.publish(handle, finding(&run, "one"), NOW), Ok(()));
}

#[test]
fn an_ordinary_read_supports_one_finding_for_its_approved_recipient_while_its_task_runs() {
    let (mut host, book) = host();
    let owned = ("owner".into(), "worker-a".into(), "alpha".into());
    host.permissions.insert(owned);
    let (reference, task) = Task::named("owner".into()).ok().unwrap();
    let mut approve = |action: &str, key: &str| {
        let request = Request {
            worker: "worker-a".into(),
            action: action.into(),
            resource: "alpha".into(),
            recipient: "worker-a".into(),
            duration: 60,
            request_key: key.into(),
            reads: None,
            capability: None,
            adapter: None,
            effect: None,
        };
        let task = Some(task.clone());
        let receipt = host.approve_in("owner", None, false, request, task, || NOW);
        let handle = receipt.ok().unwrap().handle;
        for phase in [Phase::Invoke, Phase::Release] {
            let ask = Use {
                phase,
                worker: "worker-a",
                action,
                resource: "alpha",
                request_id: key,
                adapter: None,
                task: Some(&reference),
            };
            assert_eq!(host.authorize(&handle, ask, NOW), Ok(()));
        }
        handle
    };
    let read = approve("metadata.read", "r1");
    let late = approve("metadata.read", "r2");
    let write = approve("metadata.write", "w1");
    let finding = |recipient, request_id| Finding {
        worker: "worker-a",
        recipient,
        request_id,
        adapter: None,
        claim: "east",
        computed: "east",
    };
    let wrong = Err(Denied::Decision(Denial::WrongRecipient));
    let elsewhere = host.publish(&read, finding("reviewer", "r1"), NOW);
    assert_eq!(elsewhere, wrong);
    // An allowed write still waits for its commit. Its release is no result that a finding could report.
    let written = host.publish(&write, finding("worker-a", "w1"), NOW);
    assert_eq!(written, Err(Denied::Refused("not_commissioned")));
    let unsupported = Err(Denied::Refused("unverified_evidence"));
    let borrowed = host.publish(&read, finding("worker-a", "r2"), NOW);
    assert_eq!(borrowed, unsupported);
    let published = host.publish(&read, finding("worker-a", "r1"), NOW);
    assert_eq!(published, Ok(()));
    let settled = [("publish", APPROVED), ("completed", APPROVED)];
    assert!(told(&book).ends_with(&settled));
    // The task stops before its assignments are closed one by one.
    task.stop("owner").ok().unwrap();
    let ended = host.publish(&late, finding("worker-a", "r2"), NOW);
    assert_eq!(ended, Err(Denied::Decision(Denial::Cancelled)));
    assert_eq!(effects(&book), [3, 3, 1]);
}

#[test]
fn time_ends_a_run_before_its_finding_and_the_record_is_kept() {
    let (mut host, book) = host();
    let run = released(&mut host, "one", "alpha");
    let handle = &run.receipt.handle;
    let untimed = host.publish(handle, finding(&run, "one"), None);
    assert_eq!(untimed, Err(Denied::ClockUnavailable));
    book.lock().unwrap().1 = true;
    let expired = Err(Denied::Decision(Denial::Expired));
    let late = host.publish(handle, finding(&run, "one"), Some(60.0));
    assert_eq!(late, expired);
    book.lock().unwrap().1 = false;
    assert_eq!(host.publish(handle, finding(&run, "one"), NOW), expired);
    let told = told(&book);
    assert_eq!(told[told.len() - 2..], [("publish", "expired"); 2]);
}

#[test]
fn a_finding_waits_for_its_record_and_wins_or_loses_against_a_cancellation() {
    let (mut host, book) = host();
    let run = released(&mut host, "one", "alpha");
    let handle = &run.receipt.handle;
    book.lock().unwrap().1 = true;
    let unrecorded = host.publish(handle, finding(&run, "one"), NOW);
    assert_eq!(unrecorded, Err(Denied::Unrecorded));
    assert_eq!(host.state(handle), Some(State::Active));
    book.lock().unwrap().1 = false;
    assert_eq!(host.publish(handle, finding(&run, "one"), NOW), Ok(()));
    let told = told(&book);
    assert_eq!(
        told[told.len() - 2..],
        [("publish", APPROVED), ("completed", APPROVED)]
    );

    for round in 0..50 {
        let key = format!("race-{round}");
        let run = released(&mut host, &key, "alpha");
        let shared = Mutex::new(std::mem::replace(&mut host, self::host().0));
        let (published, ended) = std::thread::scope(|scope| {
            let publish = scope.spawn(|| {
                let mut host = shared.lock().unwrap();
                host.publish(&run.receipt.handle, finding(&run, &key), NOW)
                    .is_ok()
            });
            let cancel = scope.spawn(|| {
                let mut host = shared.lock().unwrap();
                host.close("owner", &run.receipt.handle, Ending::Cancel, NOW)
                    .ok()
            });
            (publish.join().unwrap(), cancel.join().unwrap())
        });
        let left = if published {
            State::Completed
        } else {
            State::Cancelled
        };
        assert_eq!(ended, Some(left));
        host = shared.into_inner().unwrap();
    }
}

#[test]
fn an_owners_no_stands_while_the_log_is_down_and_its_record_is_owed() {
    // PFL-054: a no kept after a record that failed would stand for good, and the log would never hear of it.
    let (mut host, book) = host();
    book.lock().unwrap().1 = true;
    let no = host.commission("owner", "one", proposal("alpha"), false, 60, NOW);
    assert!(no.is_ok_and(|run| run.is_none()));
    book.lock().unwrap().1 = false;
    // The answer stands: the same key cannot say yes. Asking again writes the record that is owed.
    let yes = host.commission("owner", "one", proposal("alpha"), true, 60, NOW);
    assert_eq!(yes.err(), Some(Refusal::KeyReused));
    assert_eq!(told(&book), [("approve", "declined")]);
    assert!(host.approvals.is_empty());
}

#[test]
fn only_its_own_launch_and_bind_start_a_commissioned_run() {
    let (mut host, book) = host();
    let run = approved(&mut host, "one", "alpha");
    let handle = &run.receipt.handle;
    let out_of_turn = Err(Denied::Refused("out_of_turn"));
    // The general check answers neither step of a run: it would allow a second launch, or a bind before a claim.
    for phase in [Phase::Launch, Phase::Launch, Phase::Bind] {
        assert_eq!(ask(&mut host, &run, phase, "id"), out_of_turn);
    }
    assert_eq!(host.launch("owner", handle, NOW), Ok(()));
    assert_eq!(ask(&mut host, &run, Phase::Bind, "id"), out_of_turn);
    assert_eq!(host.claim(handle, "channel-one", NOW), Ok(()));
    assert_eq!(host.bind(handle, &run.worker, NOW), Ok(()));
    assert_eq!(ask(&mut host, &run, Phase::Launch, "id"), out_of_turn);
    let allowed = |phase| {
        told(&book)
            .iter()
            .filter(|told| **told == (phase, "approved"))
            .count()
    };
    assert_eq!((allowed("launch"), allowed("bind")), (1, 1));
    assert_eq!(ask(&mut host, &run, Phase::Invoke, "read"), Ok(()));
}

#[test]
fn a_run_and_a_read_pool_exclude_each_other() {
    // PFL-211, a limit and not a goal: a run has no read limit, so no pool can count it.
    let (mut pooled, _) = host();
    assert_eq!(pooled.pool(Some(10), HashMap::new()), Ok(()));
    let run = pooled.commission("owner", "one", proposal("alpha"), true, 60, NOW);
    assert_eq!(run.err(), Some(Refusal::Malformed));
    let (mut host, _) = host();
    approved(&mut host, "one", "alpha");
    assert_eq!(host.pool(Some(10), HashMap::new()), Err(Refusal::Malformed));
}

#[test]
fn a_request_key_is_shared_between_commission_and_approve() {
    let (mut host, _) = host();
    // 1) A declined commission key cannot later be approved via approve().
    assert!(matches!(
        host.commission("owner", "declined-key", proposal("alpha"), false, 60, NOW),
        Ok(None)
    ));
    let direct = Request {
        worker: "region-check".into(),
        action: "metadata.read".into(),
        resource: "alpha".into(),
        recipient: "region-check".into(),
        duration: 60,
        request_key: "declined-key".into(),
        reads: None,
        capability: None,
        adapter: None,
        effect: None,
    };
    assert_eq!(
        host.approve("owner", None, false, direct, || NOW).err(),
        Some(Refusal::KeyReused)
    );

    // 2) An approved request key cannot later be declined or approved via commission().
    let direct2 = Request {
        worker: "region-check".into(),
        action: "metadata.read".into(),
        resource: "alpha".into(),
        recipient: "region-check".into(),
        duration: 60,
        request_key: "approved-key".into(),
        reads: None,
        capability: None,
        adapter: None,
        effect: None,
    };
    assert!(host.approve("owner", None, false, direct2, || NOW).is_ok());
    assert_eq!(
        host.commission("owner", "approved-key", proposal("alpha"), false, 60, NOW)
            .err(),
        Some(Refusal::KeyReused)
    );
    assert_eq!(
        host.commission("owner", "approved-key", proposal("alpha"), true, 60, NOW)
            .err(),
        Some(Refusal::KeyReused)
    );
}
