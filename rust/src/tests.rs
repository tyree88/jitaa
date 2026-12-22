use super::*;

fn request() -> Input<'static> {
    Input {
        phase: Phase::Invoke,
        verified_worker: "worker-a",
        action: "metadata.read",
        resource: "alpha",
        now: 15.0,
        assignment: Some(MetadataAssignment {
            worker: "worker-a",
            recipient: "worker-a",
            resource: "alpha",
            state: State::Active,
            deadline: 60.0,
        }),
    }
}

#[test]
fn cancellation_between_checks_withholds_release() {
    let mut input = request();
    assert_eq!(evaluate(input), Decision::Allow);
    input.phase = Phase::Release;
    input.now = 25.0;
    let stale = input;
    input.assignment.as_mut().unwrap().state = State::Cancelled;
    assert_eq!(evaluate(input), deny(Denial::Cancelled));
    // A stateless evaluator cannot discover cancellation from old facts.
    assert_eq!(evaluate(stale), Decision::Allow);
}

#[test]
fn identity_precedes_expiry_and_recipient_is_checked_first_on_release() {
    let mut input = request();
    input.now = 60.0;
    input.verified_worker = "worker-b";
    assert_eq!(evaluate(input), deny(Denial::WrongWorker));
    input.phase = Phase::Release;
    assert_eq!(evaluate(input), deny(Denial::WrongRecipient));
    input.assignment = None;
    assert_eq!(evaluate(input), deny(Denial::UnknownAssignment));
}

#[test]
fn exact_deadline_expires_once_before_scope_check() {
    let mut input = request();
    input.phase = Phase::Release;
    input.now = 59.999;
    assert_eq!(evaluate(input), Decision::Allow);
    input.resource = "beta";
    assert_eq!(evaluate(input), deny(Denial::OutsideAssignment));
    input.now = 60.0;
    assert_eq!(
        evaluate(input),
        Decision::Deny {
            reason: Denial::Expired,
            transition: Some(Transition::Expire),
        }
    );
    input.assignment.as_mut().unwrap().state = State::Expired;
    assert_eq!(evaluate(input), deny(Denial::Expired));
}

#[test]
fn observed_expiry_is_final_when_the_clock_steps_back() {
    let mut input = request();
    input.assignment.as_mut().unwrap().state = State::Expired;
    for phase in [Phase::Invoke, Phase::Release] {
        input.phase = phase;
        assert_eq!(evaluate(input), deny(Denial::Expired));
    }
}

#[test]
fn terminal_states_survive_later_deadlines() {
    let mut input = request();
    input.now = 61.0;
    input.assignment.as_mut().unwrap().state = State::Completed;
    assert_eq!(evaluate(input), deny(Denial::Completed));
    input.assignment.as_mut().unwrap().state = State::Cancelled;
    assert_eq!(evaluate(input), deny(Denial::Cancelled));
    input.assignment.as_mut().unwrap().state = State::Surrendered;
    assert_eq!(evaluate(input), deny(Denial::Surrendered));
    input.assignment.as_mut().unwrap().state = State::Revoked;
    assert_eq!(evaluate(input), deny(Denial::Revoked));
}

#[test]
fn suspension_denies_until_the_deadline_then_expires() {
    let mut input = request();
    input.assignment.as_mut().unwrap().state = State::Suspended;
    assert_eq!(evaluate(input), deny(Denial::Suspended));
    input.now = input.assignment.unwrap().deadline;
    assert!(matches!(
        evaluate(input),
        Decision::Deny {
            reason: Denial::Expired,
            transition: Some(Transition::Expire)
        }
    ));
}

#[test]
fn surrender_denies_both_phases_before_the_deadline() {
    for phase in [Phase::Invoke, Phase::Release] {
        let mut input = request();
        input.phase = phase;
        input.assignment.as_mut().unwrap().state = State::Surrendered;
        assert_eq!(evaluate(input), deny(Denial::Surrendered));
    }
}

#[test]
fn only_the_approved_read_can_pass() {
    let mut input = request();
    input.action = "metadata.write";
    assert_eq!(evaluate(input), deny(Denial::OutsideAssignment));
    input.action = "metadata.read";
    input.resource = "alpha ";
    assert_eq!(evaluate(input), deny(Denial::OutsideAssignment));
}

#[test]
fn nonfinite_time_cannot_authorize_or_change_state() {
    for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        let mut input = request();
        input.now = bad;
        assert_eq!(evaluate(input), deny(Denial::InvalidTime));
        input.now = 15.0;
        input.assignment.as_mut().unwrap().deadline = bad;
        assert_eq!(evaluate(input), deny(Denial::InvalidTime));
    }
}

#[test]
fn canonical_aliases_allow_digits_separators_and_the_full_length() {
    let resource = "0-a_".repeat(16);
    let mut input = request();
    input.resource = &resource;
    input.assignment.as_mut().unwrap().resource = &resource;
    assert_eq!(evaluate(input), Decision::Allow);
}

#[test]
fn malformed_approved_facts_cannot_grant_access_even_on_an_exact_match() {
    for alias in ["", "-alpha", "A", "á", "a/b", "alpha ", &"a".repeat(65)] {
        let mut input = request();
        input.resource = alias;
        input.assignment.as_mut().unwrap().resource = alias;
        assert_eq!(evaluate(input), deny(Denial::InvalidAssignment));
    }
    let mut input = request();
    input.assignment.as_mut().unwrap().recipient = "worker-b";
    assert_eq!(evaluate(input), deny(Denial::InvalidAssignment));
    input.verified_worker = "";
    let grant = input.assignment.as_mut().unwrap();
    grant.worker = "";
    grant.recipient = "";
    assert_eq!(evaluate(input), deny(Denial::InvalidAssignment));
}
