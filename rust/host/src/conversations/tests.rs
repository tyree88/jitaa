use super::*;
use std::sync::{Arc, Mutex};

type Book = Arc<Mutex<(Vec<Exchange>, bool)>>;
const A: Option<&str> = Some("worker-a");
const B: Option<&str> = Some("worker-b");
const C: Option<&str> = Some("worker-c");
const NOW: Option<f64> = Some(0.0);

fn terms(sender: &str, recipient: &str) -> Terms {
    Terms {
        owner: "owner".into(),
        sender: sender.into(),
        recipient: recipient.into(),
        purpose: "check".into(),
        duration: 30,
        questions: 2,
        replies: 1,
    }
}

/// A mediator whose policy lets three workers of one owner talk in every direction. The flag makes the log refuse.
fn mediator() -> (Conversations, Book) {
    let book = Book::default();
    let kept = Arc::clone(&book);
    let mut talk = Conversations::new(Box::new(move |event| {
        let mut book = kept.lock().unwrap();
        if !book.1 {
            book.0.push(event.clone());
        }
        !book.1
    }));
    let workers = ["worker-a", "worker-b", "worker-c"];
    let pairs = workers
        .iter()
        .flat_map(|from| workers.iter().map(move |to| (from, to)));
    talk.allow(pairs.map(|(from, to)| ("owner".into(), (*from).into(), (*to).into())));
    (talk, book)
}

/// That mediator with one permitted conversation and one waiting question.
fn asked() -> (Conversations, String, Book) {
    let (mut talk, book) = mediator();
    let one = talk.permit(terms("worker-a", "worker-b"), NOW).unwrap();
    talk.ask(A, Some((&one, "canary")), NOW).unwrap();
    (talk, one, book)
}

/// The phase and reason of the last record.
fn last(book: &Book) -> (&'static str, &'static str) {
    let book = book.lock().unwrap();
    book.0.last().map(|e| (e.phase, e.reason)).unwrap()
}

fn next(talk: &mut Conversations, worker: Option<&str>, now: Option<f64>) -> Option<String> {
    talk.receive(worker, true, now).unwrap().map(|m| m.text)
}

#[test]
fn one_question_gets_one_reply_and_no_record_holds_their_text() {
    let (mut talk, one, book) = asked();
    let reply = Some((&*one, "canary too"));
    assert_eq!(talk.reply(B, reply, NOW), Err(Refusal::NotPermitted));
    assert_eq!(next(&mut talk, B, NOW).as_deref(), Some("canary"));
    talk.reply(B, reply, NOW).unwrap();
    assert_eq!(talk.reply(B, reply, NOW), Err(Refusal::NotPermitted));
    assert_eq!(next(&mut talk, A, NOW).as_deref(), Some("canary too"));
    assert_eq!(next(&mut talk, A, NOW), None);
    let book = &book.lock().unwrap().0;
    let told: Vec<_> = book.iter().map(|e| (e.phase, e.reason)).collect();
    assert_eq!(
        told,
        [
            ("permit", APPROVED),
            ("ask", APPROVED),
            ("reply", "nothing_to_answer"),
            ("deliver", APPROVED),
            ("reply", APPROVED),
            ("reply", "exhausted"),
            ("deliver", APPROVED),
        ]
    );
    assert!(!format!("{book:?}").contains("canary"));
}

#[test]
fn what_ends_between_sending_and_delivery_delivers_nothing() {
    let (mut talk, ..) = asked();
    talk.allow([]);
    assert_eq!(next(&mut talk, B, NOW), None);

    let (mut talk, one, _) = asked();
    talk.revoke("owner", &one, None).unwrap();
    assert_eq!(next(&mut talk, B, NOW), None);

    let (mut talk, one, _) = asked();
    assert_eq!(next(&mut talk, B, Some(30.0)), None);
    // The lapse is final, even if the clock steps back.
    let late = talk.ask(A, Some((&one, "late")), NOW);
    assert_eq!(late, Err(Refusal::NotPermitted));
    assert_eq!(talk.sizes(), (1, 0));
}

#[test]
fn a_broken_clock_or_a_refused_record_delivers_nothing_and_loses_nothing() {
    let (mut talk, one, book) = asked();
    for now in [None, Some(f64::NAN), Some(f64::INFINITY), Some(1e300)] {
        let received = talk.receive(B, true, now).map(|m| m.is_some());
        assert_eq!(received, Err(Refusal::NotPermitted));
    }
    book.lock().unwrap().1 = true;
    let received = talk.receive(B, true, NOW).map(|m| m.is_some());
    assert_eq!(received, Err(Refusal::Unrecorded));
    assert_eq!(talk.sizes(), (1, 1));
    // An ending holds whatever the log does, and its record is written before the next one.
    let ended = talk.revoke("owner", &one, NOW);
    assert_eq!((ended, talk.sizes()), (Err(Refusal::Unconfirmed), (1, 0)));
    book.lock().unwrap().1 = false;
    talk.revoke("owner", &one, NOW).unwrap();
    let book = &book.lock().unwrap().0;
    let told: Vec<_> = book.iter().map(|e| (e.reason, e.withheld)).collect();
    assert_eq!(
        told[told.len() - 2..],
        [(APPROVED, Some(1)), ("already_ended", Some(0))]
    );
}

#[test]
fn an_invitation_is_one_at_a_time_and_only_its_recipient_accepts_it_under_the_same_terms() {
    let (mut talk, book) = mediator();
    talk.preapprove(vec![terms("worker-a", "worker-b")])
        .unwrap();
    let invitation = Some(("worker-b", "check"));
    let one = talk.invite(A, invitation, NOW).unwrap();
    let denied = Err(Refusal::NotPermitted);
    // One open conversation for each preapproval.
    assert_eq!(talk.invite(A, invitation, NOW), denied);
    assert_eq!(last(&book), ("invite", "already_open"));
    assert_eq!(talk.accept(C, Some(&one), NOW), Err(Refusal::NotPermitted));
    assert_eq!(last(&book), ("accept", "not_invited"));
    // The preapproval must still be the entry that opened it. The same key with other terms is another entry.
    let longer = Terms {
        duration: 31,
        ..terms("worker-a", "worker-b")
    };
    talk.preapprove(vec![longer]).unwrap();
    assert_eq!(talk.accept(B, Some(&one), NOW), Err(Refusal::NotPermitted));
    assert_eq!(last(&book), ("accept", "not_preapproved"));
    talk.preapprove(vec![terms("worker-a", "worker-b")])
        .unwrap();
    assert_eq!(talk.accept(B, Some(&one), NOW), Ok(()));
}

#[test]
fn a_handoff_holds_what_waits_and_the_replacement_answers_only_what_it_is_shown() {
    let (mut talk, one, book) = asked();
    // The recipient is shown one question, and a second waits for it.
    assert_eq!(next(&mut talk, B, NOW).as_deref(), Some("canary"));
    talk.ask(A, Some((&one, "second")), NOW).unwrap();
    talk.handoff("owner", &one, "worker-b", C, NOW).unwrap();
    assert_eq!((next(&mut talk, C, NOW), talk.sizes()), (None, (1, 1)));
    let answer = talk.reply(C, Some((&one, "answer")), NOW);
    assert_eq!(answer, Err(Refusal::NotPermitted));
    assert_eq!(last(&book), ("reply", "nothing_to_answer"));
    talk.disclose("owner", &one, NOW).unwrap();
    assert_eq!(next(&mut talk, C, NOW).as_deref(), Some("second"));
    // An execution cleared to retire takes no place again.
    assert!(talk.retire("worker-b", NOW));
    let back = talk.handoff("owner", &one, "worker-c", B, NOW);
    assert_eq!(back, Err(Refusal::NotPermitted));
    assert_eq!(last(&book), ("handoff", "retired"));
}
