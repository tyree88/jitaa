use super::*;
use std::sync::{Arc, Mutex};

const NOW: Option<f64> = Some(0.0);

type Book = Arc<Mutex<(Vec<Event>, bool)>>;

/// A host whose policy lets the owner approve one role on two resources. The log refuses while the flag is set.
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
    (Host::new(permissions, Box::new(log)), book)
}

fn proposal(resource: &str) -> Proposal {
    Proposal {
        requester: "discovery".into(),
        specialist: "region-check".into(),
        resource: resource.into(),
        recipient: "reviewer".into(),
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
    let resource = host
        .held(&run.receipt.handle)
        .unwrap()
        .request
        .resource
        .clone();
    let ask = Use {
        phase,
        worker: &run.worker,
        action: "metadata.read",
        resource: &resource,
        request_id,
        adapter: None,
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
    // Policy names the role and the resource. Who asked and who is told go into records, so each is a name.
    type Change = fn(&mut Proposal);
    let changes: [(Change, Refusal); 4] = [
        (|p| p.resource = "gamma".into(), Refusal::NotPermitted),
        (|p| p.specialist = "shell".into(), Refusal::NotPermitted),
        (|p| p.requester = "two words".into(), Refusal::Malformed),
        (|p| p.recipient = "two words".into(), Refusal::Malformed),
    ];
    for (change, refusal) in changes {
        let mut changed = proposal("alpha");
        change(&mut changed);
        let asked = host.commission("owner", "other", changed, true, 60, NOW);
        assert_eq!(refused(asked), Some(refusal));
    }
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
    let more = Request {
        request_key: "two".into(),
        ..host.held(&run.receipt.handle).unwrap().request.clone()
    };
    let more = host.approve("owner", None, false, more, || NOW);
    assert_eq!(more.err(), Some(Refusal::NotPermitted));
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
