//! Retiring a host for good, before another one takes its place (#142). The host ends everything it holds first,
//! and confirms only when no call that it admitted is in flight, no store call that it allowed is unreported, no
//! store still owes an answer about a write and no record is owed.

use crate::{event, finite, name, open, Host, Refusal, State, APPROVED};
use std::collections::HashSet;

impl Host {
    /// Stop this host for good. One reading ends every open assignment, and no permission is left, so nothing is
    /// approved, read, released or committed here again. Start no other host until this returns `Ok`.
    ///
    /// `InFlight` means that a call this host admitted has not returned, `MayLand` that a store call it allowed has
    /// not reported or a store has not answered whether a write landed, and `Unconfirmed` that a record is owed.
    /// Retire again to ask the stores, and write the records, again. `abandon` names the request IDs of calls that
    /// will never return: each is kept as a failure. A commit that was already allowed is never abandoned, because
    /// only its store knows whether it landed.
    ///
    /// Limit: when a commit fails on a store that cannot be asked, the write is kept as `failed`, or as
    /// `outcome_unknown` for a named effect, and nothing waits for it, though that store may still apply it. Before
    /// another host starts, have the store finish or refuse each such write: a check that finds no effect yet does not
    /// show that none will come. No code does.
    pub fn retire(&mut self, abandon: &[String], now: Option<f64>) -> Result<(), Refusal> {
        if !self.retired {
            let now = finite(now).ok_or(Refusal::InvalidTime)?;
            self.retired = true;
            self.permissions.clear();
            self.audit
                .owe(event(None, "", "retire", APPROVED, Some(now)));
            for held in self.approvals.values_mut() {
                if open(held.state) {
                    held.state = if now >= held.receipt.deadline {
                        State::Expired
                    } else {
                        State::Revoked
                    };
                    let ended = event(Some(held), "", name(held.state), APPROVED, Some(now));
                    self.audit.owe(ended);
                }
            }
        }
        for id in abandon {
            let started = self.invoked.get(id).map(|(serial, _)| *serial);
            let held = started.and_then(|serial| self.approvals.get(&serial));
            let handle = held.map(|held| held.receipt.handle.clone());
            if let Some(handle) = handle.filter(|_| !self.writes.committing.contains_key(id)) {
                self.fail(&handle, id, now);
            }
        }
        // Ask the store of each write whose outcome is unknown to refuse it.
        let all: HashSet<u64> = self.approvals.keys().copied().collect();
        self.drained(&all, &mut HashSet::new());
        let settled = self.audit.settled();
        let writes = &self.writes;
        if !(writes.committing.is_empty() && writes.late.is_empty()) {
            return Err(Refusal::MayLand);
        }
        if !self.invoked.is_empty() {
            return Err(Refusal::InFlight);
        }
        settled.then_some(()).ok_or(Refusal::Unconfirmed)
    }
}

#[cfg(test)]
mod tests {
    use crate::tests::{host, request};
    use crate::*;
    use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst};
    use std::sync::{Arc, Mutex};

    type Told = Arc<Mutex<Vec<(&'static str, &'static str)>>>;

    /// A host whose log keeps the phase and reason of each record, and refuses while the flag is set.
    fn recorded() -> (Host, Told, Arc<AtomicBool>) {
        let (told, refuses) = (Told::default(), Arc::new(AtomicBool::new(false)));
        let (kept, refused) = (Arc::clone(&told), Arc::clone(&refuses));
        let mut host = host();
        host.audit = Audit::new(Box::new(move |event| {
            let taken = !refused.load(SeqCst);
            if taken {
                kept.lock().unwrap().push((event.phase, event.reason));
            }
            taken
        }));
        (host, told, refuses)
    }

    fn approved(host: &mut Host, action: &str) -> String {
        let request = Request {
            action: action.into(),
            ..request()
        };
        let receipt = host.approve("owner", None, false, request, || Some(0.0));
        receipt.unwrap().handle
    }

    fn ask(phase: Phase, action: &'static str) -> Use<'static> {
        Use {
            phase,
            worker: "worker-a",
            action,
            resource: "alpha",
            request_id: "r1",
            adapter: None,
            task: None,
        }
    }

    /// One write, as request `r1`, past its invoke and its commit check.
    fn committing(host: &mut Host) -> String {
        let write = "metadata.write";
        let handle = approved(host, write);
        for phase in [Phase::Invoke, Phase::Release] {
            assert_eq!(
                host.authorize(&handle, ask(phase, write), Some(1.0)),
                Ok(())
            );
        }
        handle
    }

    #[test]
    fn a_retired_host_admits_nothing_and_confirms_only_when_no_call_is_in_flight() {
        let (mut host, told, _) = recorded();
        let read = "metadata.read";
        let handle = approved(&mut host, read);
        let short = Request {
            duration: 1,
            request_key: "short".into(),
            ..request()
        };
        host.approve("owner", None, false, short, || Some(0.0))
            .unwrap();
        assert_eq!(host.retire(&[], None), Err(Refusal::InvalidTime));
        assert_eq!(
            host.authorize(&handle, ask(Phase::Invoke, read), Some(1.0)),
            Ok(())
        );
        told.lock().unwrap().clear();

        assert_eq!(host.retire(&[], Some(2.0)), Err(Refusal::InFlight));
        assert_eq!(host.pending()[0], ("invoked", vec!["r1".to_string()]));
        // Naming the call that will not return keeps it as a failure. A name that the host does not know is ignored.
        let abandoned = ["other".to_string(), "r1".to_string()];
        assert_eq!(host.retire(&abandoned, Some(3.0)), Ok(()));
        assert_eq!(host.retire(&[], None), Ok(()));
        // An assignment that had lapsed expires, so a clock that steps back cannot revive it.
        let kept = [
            ("retire", APPROVED),
            ("revoked", APPROVED),
            ("expired", APPROVED),
            ("failed", "retry_permitted"),
        ];
        assert_eq!(*told.lock().unwrap(), kept);

        let revoked = Err(Denied::Decision(Denial::Revoked));
        assert_eq!(
            host.authorize(&handle, ask(Phase::Release, read), Some(4.0)),
            revoked
        );
        assert_eq!(
            host.authorize(&handle, ask(Phase::Invoke, read), Some(4.0)),
            revoked
        );
        let again = host.approve("owner", None, false, request(), || Some(4.0));
        assert_eq!(again.err(), Some(Refusal::NotPermitted));
        let other = Request {
            request_key: "later".into(),
            ..request()
        };
        let later = host.approve("owner", None, false, other, || Some(4.0));
        assert_eq!(later.err(), Some(Refusal::NotPermitted));
        let resumed = host.resume("owner", &handle, Some(4.0));
        assert_eq!(resumed, Err(Refusal::NotPermitted));
    }

    #[test]
    fn a_commit_that_was_allowed_or_a_record_that_is_owed_blocks_retirement() {
        let (mut host, told, refuses) = recorded();
        committing(&mut host);
        told.lock().unwrap().clear();
        refuses.store(true, SeqCst);

        // Only the store knows whether an allowed commit landed, so it is never abandoned.
        for abandon in [vec![], vec!["r1".to_string()]] {
            assert_eq!(host.retire(&abandon, Some(2.0)), Err(Refusal::MayLand));
        }
        assert!(
            !host.committed("r1", Some(3.0)),
            "a commit that returns to a retired host has no receipt"
        );
        assert_eq!(host.retire(&[], Some(3.0)), Err(Refusal::Unconfirmed));
        assert!(told.lock().unwrap().is_empty());
        refuses.store(false, SeqCst);
        assert_eq!(host.retire(&[], Some(4.0)), Ok(()));
        let kept = [
            ("retire", APPROVED),
            ("revoked", APPROVED),
            ("failed", "retry_permitted"),
            ("commit", "quarantined"),
        ];
        assert_eq!(*told.lock().unwrap(), kept);
    }

    #[test]
    fn a_retirement_asks_the_store_to_refuse_a_write_until_it_answers() {
        let (mut host, told, _) = recorded();
        let asked = Arc::new(AtomicUsize::new(0));
        let count = Arc::clone(&asked);
        host.fence(
            "r1",
            Some(Arc::new(move |_| count.fetch_add(1, SeqCst) < usize::MAX)),
        );
        committing(&mut host);
        told.lock().unwrap().clear();

        // One question at a time, and a new one each time the store could not tell.
        for _ in 0..2 {
            assert_eq!(host.retire(&[], Some(2.0)), Err(Refusal::MayLand));
        }
        assert_eq!(asked.load(SeqCst), 1);
        host.answered("r1", None, Some(2.0));
        assert_eq!(host.retire(&[], Some(3.0)), Err(Refusal::MayLand));
        assert_eq!(asked.load(SeqCst), 2);
        // The store refused the write, so nothing can land, and the host confirms while the call still runs.
        host.answered("r1", Some(Landed::Revoked), Some(3.0));
        assert_eq!(host.retire(&[], Some(4.0)), Ok(()));
        let kept = [
            ("retire", APPROVED),
            ("revoked", APPROVED),
            ("commit", "revoked"),
        ];
        assert_eq!(*told.lock().unwrap(), kept);
    }

    #[test]
    fn a_commit_that_an_ending_stopped_waiting_for_blocks_retirement_until_its_store_reports() {
        // Review of PR 242: an ending forgot such a commit when its store had no fence, so the retirement was
        // confirmed while the commit could still land.
        for fails in [false, true] {
            let (mut host, told, _) = recorded();
            let handle = committing(&mut host);
            let covered = host.on("alpha");
            host.abandon(&covered, Some(2.0)); // What an ending does when its wait runs out.
            told.lock().unwrap().clear();
            for _ in 0..2 {
                assert_eq!(host.retire(&[], Some(3.0)), Err(Refusal::MayLand));
            }
            assert_eq!(host.pending()[2], ("late", vec!["r1".to_string()]));
            // Only the store's own call settles it: the commit returns, or it fails.
            if fails {
                let taken = host.failing(&handle, "r1");
                assert!(host.failed(&handle, "r1", taken, Some(4.0)));
            } else {
                assert!(!host.committed("r1", Some(4.0)));
            }
            assert_eq!(host.retire(&[], Some(5.0)), Ok(()));
            let pending = host.pending();
            assert!(pending.iter().all(|(_, waiting)| waiting.is_empty()));
            let mut kept = vec![("retire", APPROVED), ("revoked", APPROVED)];
            if !fails {
                kept.push(("commit", "quarantined"));
            }
            assert_eq!(*told.lock().unwrap(), kept);
        }
    }

    #[test]
    fn a_fenced_write_that_an_ending_left_unknown_blocks_retirement_until_its_store_answers() {
        let (mut host, _, _) = recorded();
        host.fence("r1", Some(Arc::new(|_| true)));
        committing(&mut host);
        let covered = host.on("alpha");
        host.abandon(&covered, Some(2.0));
        assert_eq!(host.retire(&[], Some(3.0)), Err(Refusal::MayLand));
        let pending = host.pending();
        assert_eq!(pending[1], ("committing", vec![]));
        assert_eq!(pending[2], ("late", vec!["r1".to_string()]));
        host.answered("r1", Some(Landed::Revoked), Some(3.0));
        assert_eq!(host.retire(&[], Some(4.0)), Ok(()));
    }

    #[test]
    fn a_retirement_ends_a_suspended_assignment_and_nothing_resumes_it() {
        let (mut host, told, _) = recorded();
        host.govern([("security".into(), "owner".into(), "alpha".into())])
            .unwrap();
        let handle = approved(&mut host, "metadata.read");
        let suspended = host.narrow(Narrowing::Suspend, "security", "owner", "alpha", Some(1.0));
        assert_eq!(suspended, Ok(()));
        told.lock().unwrap().clear();
        assert_eq!(host.retire(&[], Some(2.0)), Ok(()));
        let kept = [("retire", APPROVED), ("revoked", APPROVED)];
        assert_eq!(*told.lock().unwrap(), kept);
        assert_eq!(host.lift("security", "owner", "alpha", Some(3.0)), Ok(()));
        let resumed = host.resume("owner", &handle, Some(4.0));
        assert_eq!(resumed, Err(Refusal::NotPermitted));
    }
}
