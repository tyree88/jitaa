use super::*;
use std::sync::{Arc, Mutex};

type Book = Arc<Mutex<(Vec<Exchange>, bool)>>;
const A: Option<&str> = Some("worker-a");
const B: Option<&str> = Some("worker-b");
const NOW: Option<f64> = Some(0.0);

/// A mediator with one permitted conversation and one waiting question. The flag makes the log refuse.
fn asked() -> (Conversations, String, Book) {
    let book = Book::default();
    let kept = Arc::clone(&book);
    let mut talk = Conversations::new(Box::new(move |event| {
        let mut book = kept.lock().unwrap();
        if !book.1 {
            book.0.push(event.clone());
        }
        !book.1
    }));
    let terms = Terms {
        owner: "owner".into(),
        sender: "worker-a".into(),
        recipient: "worker-b".into(),
        purpose: "check".into(),
        duration: 30,
        questions: 2,
        replies: 1,
    };
    talk.allow([terms.scope()]);
    let one = talk.permit(terms, NOW).unwrap();
    talk.ask(A, Some((&one, "canary")), NOW).unwrap();
    (talk, one, book)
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
