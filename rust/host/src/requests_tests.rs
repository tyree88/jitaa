use super::*;
use crate::requests::read;
use std::sync::{Arc, Mutex};

const NOW: Option<f64> = Some(0.0);

type Book = Arc<Mutex<(Vec<Event>, bool)>>;

/// A host for two workers and two owners, and what its log holds. The log refuses while the flag is set.
fn host() -> (Host, Book) {
    let book = Book::default();
    let kept = Arc::clone(&book);
    let log = move |event: &Event| {
        let mut book = kept.lock().unwrap();
        if !book.1 {
            book.0.push(event.clone());
        }
        !book.1
    };
    (logged(log), book)
}

fn logged(log: impl Fn(&Event) -> bool + Send + Sync + 'static) -> Host {
    let mut permissions = Vec::new();
    for owner in ["owner", "backup"] {
        for worker in ["worker-a", "worker-b"] {
            permissions.push((owner.into(), worker.into(), "alpha".into()));
        }
    }
    Host::new(permissions, Box::new(log))
}

/// The same host with a log that refuses the records of one phase, and only those, while the flag is set.
fn refusing(phase: &'static str) -> (Host, Arc<Mutex<bool>>) {
    let refuses = Arc::new(Mutex::new(true));
    let flag = Arc::clone(&refuses);
    let log = move |event: &Event| !(event.phase == phase && *flag.lock().unwrap());
    (logged(log), refuses)
}

fn terms(owner: &str) -> Terms {
    let owner = owner.into();
    Terms {
        owner,
        duration: 10,
        reads: Some(1),
    }
}

fn preapprove(host: &mut Host, pairs: &[(&str, &str)]) {
    let policy = pairs
        .iter()
        .map(|(worker, resource)| ((worker.to_string(), resource.to_string()), terms("owner")))
        .collect();
    assert_eq!(host.preapprove(policy), Ok(()));
}

fn last(book: &Book) -> (&'static str, &'static str) {
    let book = book.lock().unwrap();
    book.0
        .last()
        .map(|event| (event.phase, event.reason))
        .unwrap()
}

/// Ask from eight threads at once.
fn at_once<T: Send + 'static>(
    host: Host,
    ask: impl Fn(&mut Host, usize) -> T + Send + Sync + 'static,
) -> (Vec<T>, Host) {
    let (host, ask) = (Arc::new(Mutex::new(host)), Arc::new(ask));
    let threads: Vec<_> = (0..8)
        .map(|index| {
            let (host, ask) = (Arc::clone(&host), Arc::clone(&ask));
            std::thread::spawn(move || ask(&mut host.lock().unwrap(), index))
        })
        .collect();
    let answers = threads.into_iter().map(|thread| thread.join().unwrap());
    let answers = answers.collect();
    let host = Arc::into_inner(host).unwrap().into_inner().unwrap();
    (answers, host)
}

#[test]
fn one_preapproval_issues_one_assignment() {
    let (mut host, book) = host();
    preapprove(&mut host, &[("worker-a", "alpha")]);
    let (answers, mut host) = at_once(host, |host, index| {
        host.request("worker-a", "alpha", &format!("key-{index}"), "id", NOW)
    });
    assert_eq!(answers.iter().filter(|answer| answer.is_ok()).count(), 1);
    assert_eq!(host.approvals.len(), 1);

    // The key that got it gets it again. No other key does, not even once it has ended.
    let (index, handle) = answers.iter().enumerate().find(|(_, a)| a.is_ok()).unwrap();
    let handle = handle.clone().unwrap();
    let key = format!("key-{index}");
    let again = host.request("worker-a", "alpha", &key, "id", None);
    assert_eq!(again, Ok(handle.clone()));
    assert_eq!(
        host.close("owner", &handle, Ending::Cancel, NOW),
        Ok(State::Cancelled)
    );
    let refused = Err(Refusal::NotPermitted);
    assert_eq!(
        host.request("worker-a", "alpha", "later", "id", NOW),
        refused
    );
    assert_eq!(last(&book), ("request", "already_issued"));

    // Withdrawal stops every later issue. A new grant allows one more.
    preapprove(&mut host, &[]);
    assert_eq!(host.request("worker-a", "alpha", &key, "id", NOW), refused);
    assert_eq!(last(&book), ("request", "not_preapproved"));
    preapprove(&mut host, &[("worker-a", "alpha")]);
    assert!(host
        .request("worker-a", "alpha", "later", "id", NOW)
        .is_ok());
    assert_eq!(
        host.request("worker-a", "alpha", "latest", "id", NOW),
        refused
    );
    assert_eq!(host.approvals.len(), 2);
}

#[test]
fn a_worker_cannot_reach_an_approval_its_owner_made() {
    let (mut host, _) = host();
    let own = read("worker-a", "alpha", &terms("owner"), "shared".into());
    let own = host
        .approve("owner", None, false, own, || NOW)
        .ok()
        .unwrap();
    preapprove(&mut host, &[("worker-a", "alpha")]);
    let asked = host.request("worker-a", "alpha", "shared", "id", NOW);
    assert!(asked.is_ok_and(|handle| handle != own.handle));
}

#[test]
fn an_unbounded_preapproval_is_refused_and_the_old_policy_stays() {
    let (mut host, _) = host();
    preapprove(&mut host, &[("worker-a", "alpha")]);
    let bad: [fn(&mut Terms); 5] = [
        |t| t.owner.clear(),
        |t| t.duration = 0,
        |t| t.duration = 301,
        |t| t.reads = None,
        |t| t.reads = Some(0),
    ];
    for change in bad {
        let mut terms = terms("owner");
        change(&mut terms);
        let policy = HashMap::from([(("worker-a".into(), "alpha".into()), terms)]);
        assert_eq!(host.preapprove(policy), Err(Refusal::Malformed));
    }
    assert!(host.request("worker-a", "alpha", "key", "id", NOW).is_ok());
}

#[test]
fn a_new_key_cannot_step_around_a_mandatory_review() {
    let (mut host, book) = host();
    preapprove(&mut host, &[("worker-a", "alpha")]);
    host.require_review(["alpha".into()]).unwrap();
    let own = read("worker-a", "alpha", &terms("owner"), "own".into());
    let handle = host
        .approve("owner", None, false, own, || NOW)
        .ok()
        .unwrap()
        .handle;
    let invoke = Use {
        phase: Phase::Invoke,
        worker: "worker-a",
        action: "metadata.read",
        resource: "alpha",
        request_id: "r1",
        adapter: None,
        task: None,
    };
    assert_eq!(host.authorize(&handle, invoke, NOW), Ok(()));
    host.fail(&handle, "r1", NOW);

    let case = host
        .escalate("worker-a", "alpha", "May I?", "id", NOW)
        .unwrap();
    assert_eq!(host.offer(&case, terms("backup"), NOW), Ok(()));
    let refused = Err(Refusal::NotPermitted);
    assert_eq!(
        host.request("worker-a", "alpha", "fresh", "id", NOW),
        refused
    );
    assert_eq!(last(&book), ("request", "approval_denied"));
    assert_eq!(host.take("worker-a", &case, "fresh", "id", NOW), refused);
    assert_eq!(last(&book), ("take", "approval_denied"));
    assert_eq!(host.review("owner", &handle, NOW), Ok(()));
    assert!(host.take("worker-a", &case, "fresh", "id", NOW).is_ok());
}

#[test]
fn one_offer_issues_one_assignment() {
    let (mut host, book) = host();
    let case = host
        .escalate("worker-a", "alpha", "May I?", "id", NOW)
        .unwrap();
    assert_eq!(host.offer(&case, terms("owner"), NOW), Ok(()));
    let taken = case.clone();
    let (answers, mut host) = at_once(host, move |host, index| {
        host.take("worker-a", &taken, &format!("key-{index}"), "id", NOW)
    });
    let given: Vec<_> = answers
        .iter()
        .enumerate()
        .filter(|(_, a)| a.is_ok())
        .collect();
    assert_eq!((given.len(), host.approvals.len()), (1, 1));
    let key = format!("key-{}", given[0].0);
    assert_eq!(host.take("worker-a", &case, &key, "id", NOW), *given[0].1);

    // Once it has ended, the same key gets nothing either.
    let handle = given[0].1.clone().unwrap();
    assert_eq!(
        host.close("owner", &handle, Ending::Complete, NOW),
        Ok(State::Completed)
    );
    let refused = Err(Refusal::NotPermitted);
    assert_eq!(host.take("worker-a", &case, &key, "id", NOW), refused);
    assert_eq!(last(&book), ("take", "ended"));
}

#[test]
fn an_unanswered_case_never_shows_why() {
    let (mut host, book) = host();
    let ask = |host: &mut Host| {
        host.escalate("worker-a", "alpha", "May I?", "id", NOW)
            .unwrap()
    };
    let [pending, joined, declined, withdrawn] = [(); 4].map(|()| ask(&mut host));
    assert_eq!(host.escalations("owner").len(), 1);
    assert!(host.escalations("stranger").is_empty());

    let refused = Err(Refusal::NotPermitted);
    let take = |host: &mut Host, worker: &str, case: &str, reason: &str| {
        assert_eq!(host.take(worker, case, "key", "id", NOW), refused);
        assert_eq!(last(&book), ("take", reason));
    };
    take(&mut host, "worker-a", &pending, "pending");
    take(&mut host, "worker-a", &joined, "pending");
    take(&mut host, "worker-b", &pending, "unknown_case");
    take(&mut host, "worker-a", "nothing", "unknown_case");

    // Only the reference the owner was shown names the case, and only an owner who could grant it answers.
    let not = Err(Refusal::NotPermitted);
    assert_eq!(host.offer(&joined, terms("owner"), NOW), not);
    assert_eq!(host.offer(&pending, terms("stranger"), NOW), not);
    assert_eq!(host.decline("stranger", &pending, NOW), not);
    assert_eq!(host.offer(&pending, terms("owner"), NOW), Ok(()));
    assert_eq!(host.offer(&pending, terms("backup"), NOW), not);
    assert_eq!(host.decline("backup", &pending, NOW), not);
    assert_eq!(host.decline("owner", &pending, NOW), Ok(()));
    for case in [&pending, &joined, &declined, &withdrawn] {
        take(&mut host, "worker-a", case, "unknown_case");
    }
    assert!(host.asked.references.is_empty() && host.approvals.is_empty());
}

#[test]
fn a_worker_holds_at_most_32_references() {
    let (mut host, book) = host();
    for _ in 0..32 {
        assert!(host
            .escalate("worker-a", "alpha", "May I?", "id", NOW)
            .is_ok());
        assert_eq!(last(&book), ("escalate", "pending"));
    }
    let extra = host
        .escalate("worker-a", "alpha", "May I?", "id", NOW)
        .unwrap();
    assert_eq!((last(&book), extra.len()), (("escalate", "limit"), 24));
    assert_eq!(host.asked.references.len(), 32);
    assert!(host
        .escalate("worker-b", "alpha", "May I?", "id", NOW)
        .is_ok());
    assert_eq!(last(&book), ("escalate", "pending"));

    let long = "é".repeat(200);
    let cases = [("", "alpha", "May I?"), ("worker-b", "Alpha", "May I?")];
    for (worker, resource, question) in [cases[0], cases[1], ("worker-b", "alpha", "")] {
        let refused = host.escalate(worker, resource, question, "id", NOW);
        assert_eq!(refused, Err(Refusal::NotPermitted));
    }
    assert!(host.escalate("worker-b", "alpha", &long, "id", NOW).is_ok());
    let longer = host.escalate("worker-b", "alpha", &(long + "é"), "id", NOW);
    assert_eq!(longer, Err(Refusal::NotPermitted));
}
#[test]
fn a_grant_waits_for_its_record_and_a_retry_keeps_its_handle() {
    let (mut host, book) = host();
    let refuse = |refuses: bool| book.lock().unwrap().1 = refuses;
    preapprove(&mut host, &[("worker-a", "alpha")]);
    refuse(true);
    assert!(host.request("worker-a", "alpha", "key", "id", NOW).is_err());
    let case = host
        .escalate("worker-a", "alpha", "May I?", "id", NOW)
        .unwrap();
    let unrecorded = Err(Refusal::Unrecorded);
    assert_eq!(host.offer(&case, terms("owner"), NOW), unrecorded);
    assert_eq!(host.decline("owner", &case, NOW), unrecorded);
    assert!(host.approvals.is_empty());
    assert_eq!(host.escalations("owner").len(), 1);

    refuse(false);
    let first = host.request("worker-a", "alpha", "key", "id", NOW);
    refuse(true);
    let again = host.request("worker-a", "alpha", "key", "id", NOW);
    assert_eq!(again, Err(Refusal::Unrecorded));
    refuse(false);
    assert!(first.is_ok());
    assert_eq!(host.request("worker-a", "alpha", "key", "id", NOW), first);
    assert_eq!(
        host.offer(&case, terms("owner"), None),
        Err(Refusal::InvalidTime)
    );
    assert_eq!(host.offer(&case, terms("owner"), NOW), Ok(()));
    assert!(host
        .take("worker-a", &case, "secret-key", "id", NOW)
        .is_ok());

    // No handle, key, question or reference is in any record.
    let records = format!("{:?}", book.lock().unwrap().0);
    for text in [&first.unwrap(), &case, "May I?", "secret-key"] {
        assert!(!records.contains(text), "{text}");
    }
}

// The two cases below pin an order: the host keeps the key that got the assignment before it writes the record of
// the worker's call. With the record first, a refused record would leave the next key free to get a second one.
#[test]
fn a_request_whose_own_record_is_refused_still_issues_one_assignment() {
    let (mut host, refuses) = refusing("request");
    preapprove(&mut host, &[("worker-a", "alpha")]);
    let ask = |host: &mut Host, key| host.request("worker-a", "alpha", key, "id", NOW);
    // The approval is recorded and stands. Only the record of the worker's call is refused.
    assert_eq!(ask(&mut host, "k0"), Err(Refusal::Unrecorded));
    assert_eq!(ask(&mut host, "k1"), Err(Refusal::NotPermitted));
    assert_eq!(ask(&mut host, "k0"), Err(Refusal::Unrecorded));
    assert_eq!(host.approvals.len(), 1);
    *refuses.lock().unwrap() = false;
    let handle = ask(&mut host, "k0").unwrap();
    assert_eq!(ask(&mut host, "k1"), Err(Refusal::NotPermitted));
    assert_eq!(host.approvals.len(), 1);
    assert_eq!(host.state(&handle), Some(State::Active));
}

#[test]
fn a_take_whose_own_record_is_refused_still_issues_one_assignment() {
    let (mut host, refuses) = refusing("take");
    let case = host.escalate("worker-a", "alpha", "May I?", "id", NOW);
    let case = case.unwrap();
    assert_eq!(host.offer(&case, terms("owner"), NOW), Ok(()));
    let ask = |host: &mut Host, key| host.take("worker-a", &case, key, "id", NOW);
    assert_eq!(ask(&mut host, "k0"), Err(Refusal::Unrecorded));
    assert_eq!(ask(&mut host, "k1"), Err(Refusal::NotPermitted));
    assert_eq!(ask(&mut host, "k0"), Err(Refusal::Unrecorded));
    assert_eq!(host.approvals.len(), 1);
    *refuses.lock().unwrap() = false;
    let handle = ask(&mut host, "k0").unwrap();
    assert_eq!(ask(&mut host, "k1"), Err(Refusal::NotPermitted));
    assert_eq!(host.approvals.len(), 1);
    assert_eq!(host.state(&handle), Some(State::Active));
}

#[test]
fn terminal_accepted_escalations_release_their_slots() {
    let (mut host, book) = host();
    let mut handles = Vec::new();
    for i in 0..32 {
        let reference = host
            .escalate("worker-a", "alpha", "May I?", &format!("e{i}"), NOW)
            .unwrap();
        assert_eq!(last(&book), ("escalate", "pending"));
        assert_eq!(host.offer(&reference, terms("owner"), NOW), Ok(()));
        let h = host
            .take(
                "worker-a",
                &reference,
                &format!("k{i}"),
                &format!("t{i}"),
                NOW,
            )
            .unwrap();
        handles.push(h);
    }
    // While all 32 accepted assignments remain active, the 33rd still hits the limit.
    let _ = host
        .escalate("worker-a", "alpha", "Still full?", "e-full", NOW)
        .unwrap();
    assert_eq!(last(&book), ("escalate", "limit"));
    assert!(host.escalations("owner").is_empty());

    // Once an accepted assignment reaches a terminal state, its slot is released.
    assert_eq!(
        host.close("owner", &handles[0], Ending::Cancel, NOW),
        Ok(State::Cancelled)
    );
    let _ = host
        .escalate("worker-a", "alpha", "Now free?", "e-free", NOW)
        .unwrap();
    assert_eq!(last(&book), ("escalate", "pending"));
    assert_eq!(host.escalations("owner").len(), 1);

    // Open assignments keep their slots until their deadline, also when the clock cannot be read.
    let _ = host
        .escalate("worker-a", "alpha", "Full again?", "e-full2", NOW)
        .unwrap();
    assert_eq!(last(&book), ("escalate", "limit"));
    let _ = host
        .escalate("worker-a", "alpha", "No clock?", "e-blind", Some(f64::NAN))
        .unwrap();
    assert_eq!(last(&book), ("escalate", "limit"));
    // Assignments that ended only by their deadline release their slots, though no call touched their handles.
    let _ = host
        .escalate("worker-a", "alpha", "Late?", "e-late", Some(1000.0))
        .unwrap();
    assert_eq!(last(&book), ("escalate", "pending"));
}
