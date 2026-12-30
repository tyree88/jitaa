"""Remove one Rust guard at a time in a disposable copy of this repository and name the first test that notices.

    python3 rust/guards.py COPY [--unit] [GUARD | GUARD=CASE,CASE ...]

COPY is made if it is missing and refreshed from this checkout. Each guard gets the cheapest check first: the
evaluator's tests (for rust/src), the host's tests, then the binding suite on an extension built from COPY for the
interpreter in GUARDS_PYTHON (default: this one). --unit stops before the binding suite. GUARD=CASE,CASE runs only the
binding suite's cases of those names and lists each one that fails, to show which shared cases notice. Build output
goes to GUARDS_TARGET (default: COPY-target). Build nothing else there: Cargo would take a build of the copy, with a
guard removed, for this checkout's. One line per guard goes to stdout: guard, file:line, change, what failed, seconds.
The checks run on the unchanged copy first, so a broken setup is never read as a guard that was noticed.
"""
import os, re, shutil, signal, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = {"E": "rust/src/lib.rs", "H": "rust/host/src/lib.rs", "A": "rust/host/src/audit.rs",
         "W": "rust/host/src/writes.rs", "K": "rust/host/src/workers.rs", "G": "rust/host/src/gate.rs",
         "T": "rust/host/src/tasks.rs", "C": "rust/host/src/conversations.rs", "D": "rust/host/src/disclosure.rs",
         "P": "rust/host/src/commission.rs", "L": "rust/host/src/delegation.rs", "B": "rust/python/src/lib.rs"}
APPROVE = ("        self.recorded(&Event {\n            adapter: receipt.adapter.clone(),\n"
           '            ..event(Some(&approval), owner, phase, APPROVED, Some(now))\n        })?;\n')
ADAPTER = ("        if let Some(name) = held.capability() {\n            if !self.capabilities.contains_key(name) {\n"
           "                return Err(Denied::CapabilityUnverified);\n            }\n"
           "            let approved = ask.adapter.zip(held.definition());\n"
           "            if !approved.is_some_and(|(adapter, digest)| {\n"
           "                self.adapters.contains(&(adapter.into(), digest.into()))\n            }) || ask.adapter != held.receipt_adapter()\n            {\n"
           "                return Err(Denied::AdapterUnapproved);\n            }\n        }\n")
NARROWER = ("        if self.narrower_required(&held.owner, &held.resource) {\n"
            "            return Err(Denied::NarrowerRequired);\n        }\n")
UNKNOWN = "        if self.undecided(serial) {\n            return Err(Denied::OutcomeUnknown);\n        }\n"
REVIEW = ("        if held.unreviewed && self.reviewed.contains(held.resource.as_ref()) {\n"
          "            return Err(Denied::ReviewRequired);\n        }\n")
BUDGET = ("        let limit = held.reads();\n        if limit.is_some_and(|reads| held.charges >= reads) {\n"
          "            return Err(Denied::BudgetExhausted);\n        }\n")
CHARGE = "            if let Some(held) = self.approvals.get_mut(&serial) {\n                held.charges += 1;\n            }\n"
LIFTED = "        self.restrictions.remove(&(level.into(), resource.into()));\n"
HOLDS = "            let holds = if open(held.state) {\n                limit\n            } else {\n                held.charges\n            };"
DUE = ("            if open(held.state) && now >= held.deadline {\n                held.state = State::Expired;\n"
       '                let expired = event(Some(held), owner, "expired", APPROVED, Some(now));\n'
       "                self.audit.owe(expired);\n                self.audit.settled();\n            }\n")
# The same lines in three calls, told apart by the end of each signature.
ENDED = ("        let ended: Vec<_> = self\n            .evidence\n            .iter()\n"
         "            .filter(|(_, evidence)| evidence.task.as_ref().is_some_and(|task| !task.live()))\n")
PROPOSED, COLLECTED, RECALLED = (f"    ) -> Result<{answer}, Reason> {{\n{ENDED}" for answer in ("String", "Delivery", "(bool, f64)"))
# (file, guard, the code that is there, what replaces it). Each is one refusal, wait or record. An "order" entry swaps
# two checks. An "added fault" breaks a rule that holds because no code changes the value.
GUARDS = [
    ("E", "evaluator: unknown assignment allowed", "return deny(Denial::UnknownAssignment);", "return Decision::Allow;"),
    ("E", "evaluator: release to another recipient", "if input.phase == Phase::Release && input.verified_worker != grant.recipient {", "if false {"),
    ("E", "evaluator: another worker uses the handle", "if input.verified_worker != grant.worker {", "if false {"),
    ("E", "evaluator: recipient other than the worker", "grant.recipient != grant.worker || ", ""),
    ("E", "evaluator: malformed worker alias", "!valid_alias(grant.worker) || ", ""),
    ("E", "evaluator: malformed resource alias", " || !valid_alias(grant.resource)", ""),
    ("E", "evaluator: cancelled still decides", "State::Cancelled => return deny(Denial::Cancelled),", "State::Cancelled => {}"),
    ("E", "evaluator: completed still decides", "State::Completed => return deny(Denial::Completed),", "State::Completed => {}"),
    ("E", "evaluator: expired still decides", "State::Expired => return deny(Denial::Expired),", "State::Expired => {}"),
    ("E", "evaluator: revoked still decides", "State::Revoked => return deny(Denial::Revoked),", "State::Revoked => {}"),
    ("E", "evaluator: surrendered still decides", "State::Surrendered => return deny(Denial::Surrendered),", "State::Surrendered => {}"),
    ("E", "evaluator: non-finite reading", "!input.now.is_finite() || ", ""),
    ("E", "evaluator: non-finite deadline", " || !grant.deadline.is_finite()", ""),
    ("E", "evaluator: no expiry", "if input.now >= grant.deadline {", "if false {"),
    ("E", "evaluator: exact deadline still live", "if input.now >= grant.deadline {", "if input.now > grant.deadline {"),
    ("E", "evaluator: expiry not final", "transition: Some(Transition::Expire),", "transition: None,"),
    ("E", "evaluator: suspended still decides", "if matches!(grant.state, State::Suspended) {", "if false {"),
    ("E", "evaluator: any operation", 'input.action != "metadata.read" || ', ""),
    ("E", "evaluator: any resource", " || input.resource != grant.resource", ""),
    ("E", "alias: 65 characters", "(1..=64).contains(&value.len())", "(1..=65).contains(&value.len())"),
    ("E", "alias: any first character", "\n        && alnum(value.as_bytes()[0])", ""),
    ("E", "alias: any later character", "value.bytes().all(|b| alnum(b) || matches!(b, b'_' | b'-'))", "true"),
    ("E", "alias: upper case", "b.is_ascii_lowercase()", "b.is_ascii_alphabetic()"),

    ("H", "discover: any worker's policy", ".filter(|(to, on, _)| to == worker && on == resource)", ".filter(|(_, on, _)| on == resource)"),
    ("H", "discover: any resource's policy", ".filter(|(to, on, _)| to == worker && on == resource)", ".filter(|(to, _, _)| to == worker)"),
    ("H", "discover: lists an unregistered definition", "Some((name.clone(), self.capabilities.get(name)?.clone()))", "Some((name.clone(), self.capabilities.get(name).cloned().unwrap_or_default()))"),
    ("H", "discover: empty answer names the resource", "requested_resource: self.known(resource).filter(|_| !found.is_empty()),", "requested_resource: self.known(resource),"),
    ("H", "discover: answers a caller that nothing proves", "        if worker.is_empty() {\n            // A caller that no channel proves", "        if false {\n            // A caller that no channel proves"),
    ("H", "discover: unproven caller not recorded", '            self.refuse("discover", reason, request_id, None, None, now);\n', ""),
    ("H", "status: every ending is named to the worker", "let ended = self.revealed.contains(&state).then_some(state);", "let ended = (state != State::Active).then_some(state);"),
    ("H", "discover: listed without its record", "(written || found.is_empty())", "true"),
    ("H", "project: a later choice changes earlier approvals", "if self.projection.is_none() {", "if true {"),
    ("H", "pool: negative size", ".any(|reads| *reads < 0)", ".any(|_| false)"),
    ("H", "pool: set beside an unbudgeted open assignment", "\n            || pooled && self.approvals.values().any(unbudgeted)", ""),
    ("H", "settle: no owner", "owner.is_empty() || target.is_none()", "target.is_none()"),
    ("H", "settle: unknown resource", "owner.is_empty() || target.is_none()", "owner.is_empty()"),
    ("H", "settle: claims its record", "        self.recorded(&event)\n    }", "        let _ = self.recorded(&event);\n        Ok(())\n    }"),
    ("H", "define: malformed reference", "!valid_capability(reference) || fields.is_empty()", "fields.is_empty()"),
    ("H", "define: no fields", "!valid_capability(reference) || fields.is_empty()", "!valid_capability(reference)"),
    ("H", "define: a version changes meaning", "return Err(Refusal::Redefined);", ""),
    ("H", "approve: malformed request", "!well_formed(&request) || ", ""),
    ("H", "approve: malformed requester", " || !requester.is_none_or(valid_alias)", ""),
    ("H", "approve: no permission", "!permitted || ", "false && !permitted || "),
    ("H", "approve: recipient other than the worker", " || request.recipient != request.worker", ""),
    ("H", "approve: restricted resource", "self.restricted(&request.resource) || ", ""),
    ("H", "approve: narrower operation required", " || self.narrower_required(owner, &request.resource)", ""),
    ("H", "approve: preapproved around a review", "        if preapproved\n", "        if false && preapproved\n"),
    ("H", "approve: key reused with another request", "self.matches_request(request)\n            && ", ""),
    ("H", "approve: key reused by another requester", "\n            && self.requester() == requester", ""),
    ("H", "approve: a retry issues another assignment", "            return Ok(held.receipt());\n", ""),
    ("H", "approve: a retry reads the clock", "            return Ok(held.receipt());\n", "            clock();\n            return Ok(held.receipt());\n"),
    ("H", "approve: retry ignores duration", "\n            && i64::from(self.duration) == request.duration", ""),
    ("H", "approve: retry ignores reads", "\n            && self.reads() == request.reads", ""),
    ("H", "approve: retry ignores capability", "\n            && self.capability() == request.capability.as_deref()", ""),
    ("H", "approve: retry ignores requested adapter", "\n            && self.request_adapter() == request.adapter.as_deref()", ""),
    ("H", "approve: retry ignores effect", "\n            && self.effect() == request.effect.as_deref()", ""),
    ("H", "handle decode: accepts upper case hex", "b'a'..=b'f' => Some(b - b'a' + 10),", "b'a'..=b'f' => Some(b - b'a' + 10),\n        b'A'..=b'F' => Some(b - b'A' + 10),"),
    ("H", "approve: removed capability", "Some(name) if self.capabilities.contains_key(name) => self.defined.get(name).cloned(),", "Some(name) => self.defined.get(name).cloned(),"),
    ("H", "approve: unreadable clock", "clock().ok_or(Refusal::InvalidTime)?", "clock().unwrap_or(0.0)"),
    ("H", "approve: non-finite deadline", "!deadline.is_finite() || deadline <= now", "deadline <= now"),
    ("H", "approve: deadline not after now", "!deadline.is_finite() || deadline <= now", "!deadline.is_finite()"),
    ("H", "approve: pools ignored", "        self.reserve(owner, reads, now)?;\n", ""),
    ("H", "approve: handle fits an alias", 'const HANDLE_PREFIX: &str = "A";', 'const HANDLE_PREFIX: &str = "";'),
    ("H", "approve: kept without its record", APPROVE, APPROVE.replace("self.recorded", "let _ = self.recorded").replace("?;", ";")),
    ("H", "approve: not recorded", APPROVE, ""),
    ("H", "request: malformed alias", ".all(|alias| valid_alias(alias))", ".all(|_| true)"),
    ("H", "request: unknown operation", '\n        && matches!(request.action.as_str(), "metadata.read" | "metadata.write")', ""),
    ("H", "request: duration of 0", "(1..=300).contains(&request.duration)", "(0..=300).contains(&request.duration)"),
    ("H", "request: duration of 301", "(1..=300).contains(&request.duration)", "(1..=301).contains(&request.duration)"),
    ("H", "request: read limit of 0", "(1..=1000).contains(&reads)", "(0..=1000).contains(&reads)"),
    ("H", "request: read limit of 1001", "(1..=1000).contains(&reads)", "(1..=1001).contains(&reads)"),
    ("H", "request: malformed capability", "\n        && request.capability.as_deref().is_none_or(valid_capability)", ""),
    ("H", "capability: malformed name", "valid_alias(name)\n            && (1..=3)", "(1..=3)"),
    ("H", "capability: version of any length", "(1..=3).contains(&version.len())", "!version.is_empty()"),
    ("H", "capability: version not digits", "\n            && version.bytes().all(|b| b.is_ascii_digit())", ""),
    ("H", "capability: version with a leading zero", "\n            && !version.starts_with('0')", ""),
    ("H", "use: release keeps its invoke", "Phase::Release => self.invoked.remove(ask.request_id),", "Phase::Release => self.invoked.get(ask.request_id).copied(),"),
    ("H", "use: decided without a clock", "None => Err(Denied::ClockUnavailable),", "None => self.decide(handle, ask, 0.0, invoked),"),
    ("H", "use record: copies an unknown resource name", "requested_resource: self.known(ask.resource),", "requested_resource: Some(ask.resource.into()),"),
    ("H", "use record: leaves out the adapter", "            adapter: ask.adapter.map(Into::into),\n", ""),
    ("H", "use: expiry not owed", "        if self.state(handle) != before {\n            self.audit.owe(event);\n            self.audit.settled();\n        } else if", "        if false {\n        } else if"),
    ("H", "use: allowed without its record", "            self.writes.committing.remove(ask.request_id);\n            self.writes.unattempted(ask.request_id);\n            return Err(Denied::Unrecorded);", "            self.writes.committing.remove(ask.request_id);\n            self.writes.unattempted(ask.request_id);"),
    ("H", "use: unrecorded invoke kept", "            self.invoked.remove(ask.request_id);\n            self.writes.committing.remove(ask.request_id);", "            self.writes.committing.remove(ask.request_id);"),
    ("H", "use: unrecorded commit check kept", "            self.invoked.remove(ask.request_id);\n            self.writes.committing.remove(ask.request_id);", "            self.invoked.remove(ask.request_id);"),
    ("H", "use: another operation", "action: if held.action_str() == ask.action {", "action: if true {"),
    ("H", "use: expiry not kept", "                held.state = State::Expired;\n            }\n            return Err(Denied::Decision(reason));", "                let _ = held;\n            }\n            return Err(Denied::Decision(reason));"),
    ("H", "use: launch and bind are charged", "if matches!(ask.phase, Phase::Launch | Phase::Bind) {", "if false {"),
    ("H", "use: suspension since the invoke ignored", "invoked.is_some_and(|(_, suspensions)| suspensions != held.suspensions)", "false"),
    ("H", "use: removed capability still reads", "if !self.capabilities.contains_key(name) {", "if false {"),
    ("H", "use: any adapter", "return Err(Denied::AdapterUnapproved);", ""),
    ("H", "use: adapter approved for another definition", "self.adapters.contains(&(adapter.into(), digest.into()))", "self.adapters.iter().any(|(named, _)| named == adapter)"),
    ("H", "use: narrower operation ignored", NARROWER, ""),
    ("H", "order: narrower operation before the adapter", ADAPTER + NARROWER, NARROWER + ADAPTER),
    ("H", "order: unknown outcome before the narrower operation", NARROWER + UNKNOWN, UNKNOWN + "        let held = self.approvals.get(&serial).ok_or(unknown)?;\n" + NARROWER),
    ("H", "order: budget before the review", REVIEW + BUDGET, BUDGET + REVIEW),
    ("H", "use: a review hold charges a read", REVIEW, REVIEW.replace("            return", CHARGE + "            return")),
    ("H", "use: unknown write outcome ignored", UNKNOWN, ""),
    ("H", "commit check: failure after it not kept", "                self.invoked.insert(ask.request_id.into(), started);\n                let writes", "                let _ = started;\n                let writes"),
    ("H", "commit check: ending does not wait", "                writes.insert(ask.request_id.into(), serial);\n", ""),
    ("H", "commit check: a read counts as a write", 'invoked.filter(|_| ask.action == "metadata.write")', "invoked"),
    ("H", "use: review ignored", "if held.unreviewed && self.reviewed.contains(held.resource.as_ref()) {", "if false {"),
    ("H", "use: budget ignored", "limit.is_some_and(|reads| held.charges >= reads)", "limit.is_some_and(|_| false)"),
    ("H", "use: budget off by one", "held.charges >= reads", "held.charges > reads"),
    ("H", "use: read not charged", "            held.charges += 1;\n", ""),
    ("H", "use: invoke not kept for its release", "        self.invoked.insert(ask.request_id.into(), started);\n        Ok(())", "        let _ = started;\n        Ok(())"),
    ("H", "narrower: required without the policy", "self.narrower.contains(resource) && ", ""),
    ("H", "narrower: required without a settled commission", " && self.settled.contains(&(owner.into(), resource.into()))", ""),
    ("H", "narrower: any owner's commission", "self.settled.contains(&(owner.into(), resource.into()))", "self.settled.iter().any(|(_, on)| on == resource)"),
    ("H", "restricted: never", "self.restrictions.iter().any(|(_, held)| held == resource)", "false"),
    ("H", "fail: fenced write forgotten", "            if writes.fences.contains_key(request_id) {\n                // A failed call does not show that nothing will land.\n                writes.late.insert(request_id.into(), serial);\n            }\n", ""),
    ("H", "fail: kept without an invoke", "        let Some((serial, _)) = self.invoked.remove(request_id) else {\n            return;\n        };\n", "        let Some(serial) = self.handles.get(handle).copied() else {\n            return;\n        };\n"),
    ("H", "fail: kept for another assignment", "        if self.handles.get(handle) != Some(&serial) {\n            return;\n        }\n", ""),
    ("H", "fail: not kept for review", "        held.unreviewed = true;\n", ""),
    ("H", "fail: not recorded", "        self.audit.owe(Event {\n            requested_resource: Some(held.resource.to_string()),", "        let _ = (Event {\n            requested_resource: Some(held.resource.to_string()),"),
    ("H", "review: by anyone", "            held.owner.as_ref() == owner\n                && held.unreviewed", "            held.unreviewed"),
    ("H", "review: of nothing", "            held.owner.as_ref() == owner\n                && held.unreviewed\n", "            held.owner.as_ref() == owner\n"),
    ("H", "review: after the end", "                && open(held.state)\n                && now.is_some_and", "                && now.is_some_and"),
    ("H", "review: after the deadline", "now.is_some_and(|now| now.is_finite() && now < held.deadline)", "now.is_some_and(|now| now.is_finite())"),
    ("H", "review: under a broken clock", "\n                && now.is_some_and(|now| now.is_finite() && now < held.deadline)", ""),
    ("H", "review: without its record", '        self.recorded(&event(Some(held), owner, "review", APPROVED, now))?;\n', '        let _ = self.recorded(&event(Some(held), owner, "review", APPROVED, now));\n'),
    ("H", "review: denial not recorded", '            self.denied(owner, "review", "nothing_to_review", None, now);\n', ""),
    ("H", "close: by anyone", ".filter(|held| held.owner.as_ref() == owner)\n            .ok_or(Refusal::NotPermitted)?;\n        if open", ".filter(|_| true)\n            .ok_or(Refusal::NotPermitted)?;\n        if open"),
    ("H", "close: under a broken clock", "let now = finite(now).ok_or(Refusal::InvalidTime)?;\n            held.state = match how {", "let now = finite(now).unwrap_or(0.0);\n            held.state = match how {"),
    ("H", "close: past the deadline cancels", "                _ if now >= held.deadline => State::Expired,\n", ""),
    ("H", "close: an ended assignment ends again", "        if open(held.state) {\n            let now = finite(now).ok_or", "        if true {\n            let now = finite(now).ok_or"),
    ("H", "close: not recorded", "            self.audit.owe(ended);\n        }\n        let state", "            let _ = ended;\n        }\n        let state"),
    ("H", "ending: acknowledged while a write may land", "        if self.unlanded(ended) {\n            self.audit.settled();\n            return Err(Refusal::MayLand);\n        }\n", ""),
    ("H", "ending: acknowledged while its record is owed", "settled.then_some(()).ok_or(Refusal::Unconfirmed)", "Some(settled).map(|_| ()).ok_or(Refusal::Unconfirmed)"),
    ("H", "own: a peer surrenders or asks", "(Some(held), _) if held.worker.as_ref() != worker => {", "(Some(held), _) if false && held.worker.as_ref() != worker => {"),
    ("H", "own: answered without a clock", "(Some(_), None) => Err(Denied::ClockUnavailable),", "(Some(held), None) => Ok(held.state),"),
    ("H", "own: an ended assignment ends again", "            (Some(held), Some(_)) if !open(held.state) => Ok(held.state),\n", ""),
    ("H", "own: non-finite reading", "            (Some(_), Some(now)) if !now.is_finite() => Err(Denied::Decision(Denial::InvalidTime)),\n", ""),
    ("H", "own: no expiry", "                if now >= held.deadline {\n                    held.state = State::Expired;\n                } else if phase", "                if false {\n                    held.state = State::Expired;\n                } else if phase"),
    ("H", "own: ending not owed", "            self.audit.owe(event);\n            if let (Some(serial)", "            self.audit.written(&event);\n            if let (Some(serial)"),
    ("H", "own: active status without its record", "} else if !self.audit.written(&event) && event.allowed() {", "} else if !self.audit.written(&event) && false {"),
    ("H", "resume: by anyone", "h.owner.as_ref() == owner && h.state == State::Suspended", "h.state == State::Suspended"),
    ("H", "resume: of an assignment that is not suspended", "h.owner.as_ref() == owner && h.state == State::Suspended", "h.owner.as_ref() == owner"),
    ("H", "resume: denial not recorded", '            self.denied(owner, "resume", "not_resumable", None, now);\n', ""),
    ("H", "resume: under a broken clock", '        let Some(now) = finite(now) else {\n            self.denied(owner, "resume", "invalid_time", Some(&resource), None);\n            return Err(Refusal::InvalidTime);\n        };\n', "        let now = finite(now).unwrap_or(0.0);\n"),
    ("H", "resume: past the deadline", "let (state, reason) = if now >= held.deadline {", "let (state, reason) = if false {"),
    ("H", "resume: under a restriction", "} else if self.restricted(&resource) {", "} else if false {"),
    ("H", "resume: without its record", "            self.recorded(&resumed)?;\n", "            let _ = self.recorded(&resumed);\n"),
    ("H", "resume: expiry not owed", "            self.audit.owe(expired);\n            if let", "            let _ = expired;\n            if let"),
    ("H", "resume: refusal not recorded", "            self.audit.written(&resumed);\n", ""),
    ("H", "added fault: resuming gives back the spent reads", "            held.state = state;\n        }\n        if state == State::Expired {", "            held.state = state;\n            held.charges = 0;\n        }\n        if state == State::Expired {"),
    ("H", "added fault: resuming starts a new deadline", "            held.state = state;\n        }\n        if state == State::Expired {", "            held.state = state;\n            held.deadline = now + f64::from(held.duration);\n        }\n        if state == State::Expired {"),
    ("H", "added fault: a review gives back the spent reads", "            held.unreviewed = false;\n", "            held.unreviewed = false;\n            held.charges = 0;\n"),
    ("H", "added fault: a lift revives what the restriction ended", LIFTED, LIFTED + "        for held in self.approvals.values_mut() {\n            if held.state == State::Revoked && held.resource.as_ref() == resource {\n                held.state = State::Active;\n            }\n        }\n"),
    ("H", "resume record: handle as its request ID", 'let resumed = event(Some(held), owner, "resume", reason, Some(now));', 'let resumed = called(held.handle_string(), Some(held), owner, "resume", reason, Some(now));'),
    ("H", "resume record: handle as the expiry's request ID", 'let expired = event(self.held(handle), owner, "expired", APPROVED, Some(now));', 'let expired = called(handle.into(), self.held(handle), owner, "expired", APPROVED, Some(now));'),
    ("H", "steward: anyone restricts or lifts", '        if !self.governs(actor, level, resource) {\n            self.denied(actor, phase, "not_steward", Some(resource), now);\n            return Err(Refusal::NotPermitted);\n        }\n', ""),
    ("H", "steward: any level", "let entry = (actor.into(), level.into(), resource.into());\n        self.stewards.contains(&entry)", "let _ = level;\n        self.stewards.iter().any(|(by, _, on)| by == actor && on == resource)"),
    ("H", "steward: under a broken clock", '        finite(now).ok_or_else(|| {\n            self.denied(actor, phase, "invalid_time", Some(resource), None);\n            Refusal::InvalidTime\n        })', "        Ok(finite(now).unwrap_or(0.0))"),
    ("H", "steward: refusal not recorded", '            self.denied(actor, phase, "not_steward", Some(resource), now);\n', ""),
    ("H", "steward: clock refusal not recorded", '            self.denied(actor, phase, "invalid_time", Some(resource), None);\n', ""),
    ("H", "denial record: copies an unknown resource name", "requested_resource: target.and_then(|resource| self.known(resource)),", "requested_resource: target.map(Into::into),"),
    ("H", "denial record: not written", "        self.audit.written(&Event {\n            requested_resource: target", "        let _ = (&Event {\n            requested_resource: target"),
    ("H", "restrict: restriction not kept", "        self.restrictions.insert((level.into(), resource.into()));\n", ""),
    ("H", "restrict: not recorded", "        self.audit.owe(Event {\n            requested_resource: self.known(resource),", "        let _ = (Event {\n            requested_resource: self.known(resource),"),
    ("H", "record: copies an unknown resource name", "        self.resources.get(resource).cloned()", "        Some(resource.into())"),
    ("H", "restrict: ends an ended assignment again", "Narrowing::Restrict => open(held.state),", "Narrowing::Restrict => true,"),
    ("H", "suspend: suspends a suspended assignment again", "Narrowing::Suspend => held.state == State::Active,", "Narrowing::Suspend => open(held.state),"),
    ("H", "restrict: stops every resource", "if applies && held.resource.as_ref() == resource {", "if applies {"),
    ("H", "restrict: a lapsed assignment does not expire", "                held.state = if now >= held.deadline {\n                    State::Expired\n                } else {\n                    stopped\n                };", "                held.state = stopped;"),
    ("H", "suspend: not counted", "                    held.suspensions += 1;\n", ""),
    ("H", "restrict: endings not recorded", "                self.audit.owe(ended);\n                if held.state", "                let _ = ended;\n                if held.state"),
    ("H", "restrict record: handle as the ending's request ID", "let ended = event(Some(held), actor, name(held.state), APPROVED, Some(now));", "let ended = called(held.handle_string(), Some(held), actor, name(held.state), APPROVED, Some(now));"),
    ("H", "restrict: acknowledged while a write may land", "self.confirmed(&self.on(resource))", "self.confirmed(&HashSet::new())"),
    ("H", "lift: without its record", '            ..event(None, actor, "lift", APPROVED, Some(now))\n        })?;', '            ..event(None, actor, "lift", APPROVED, Some(now))\n        })\n        .ok();'),
    ("H", "lift: every level at once", "self.restrictions.remove(&(level.into(), resource.into()));", "self.restrictions.retain(|(_, on)| on != resource);"),
    ("H", "record first: never refused", "written.then_some(()).ok_or(Refusal::Unrecorded)", "Some(written).map(|_| ()).ok_or(Refusal::Unrecorded)"),
    ("H", "pool: request without a limit joins", "let reads = reads.ok_or(Refusal::Malformed)?;", "let reads = reads.unwrap_or(0);"),
    ("H", "pool: due expiry not kept", DUE, "            if open(held.state) && now >= held.deadline {\n                shared += held.charges;\n                own += if held.owner.as_ref() == owner { held.charges } else { 0 };\n                continue;\n            }\n"),
    ("H", "pool: due expiry not recorded", "                self.audit.owe(expired);\n                self.audit.settled();\n            }\n            let holds", "                let _ = expired;\n            }\n            let holds"),
    ("H", "pool record: handle as the expiry's request ID", 'let expired = event(Some(held), owner, "expired", APPROVED, Some(now));', 'let expired = called(held.handle_string(), Some(held), owner, "expired", APPROVED, Some(now));'),
    ("H", "pool: live assignment holds only what it spent", HOLDS, "            let _ = limit;\n            let holds = held.charges;"),
    ("H", "pool: ended assignment holds its whole limit", HOLDS, "            let holds = limit;"),
    ("H", "pool: owner pool counts every owner", "            if held.owner.as_ref() == owner {\n                own += holds;\n            }\n", "            own += holds;\n"),
    ("H", "pool: organization pool ignored", "over(self.organization_reads.as_ref(), shared) || ", ""),
    ("H", "pool: owner pool ignored", " || over(self.owner_reads.get(owner), own)", ""),
    ("H", "pool: one read over", "pool.is_some_and(|pool| total > *pool)", "pool.is_some_and(|pool| total > *pool + 1)"),
    ("H", "record: empty generated request ID", "let request_id = random_hex::<12>().unwrap_or_default();", "let request_id = String::new();"),
    ("H", "record: untimed record gets a time", "        time: finite(now),", "        time: Some(now.filter(|now| now.is_finite()).unwrap_or(0.0)),"),
    ("H", "record: non-finite time", "        time: finite(now),", "        time: now,"),
    ("H", "record: empty principal", "principal: (!principal.is_empty()).then(|| principal.into()),", "principal: Some(principal.into()),"),
    ("H", "record: leaves out the definition", "        capability: held.and_then(|held| held.definition().map(Into::into)),", "        capability: None,"),
    ("H", "record: leaves out the requester", "        requester: held.map(|held| held.requester().into()),", "        requester: None,"),
    ("H", "record: names the handle", "assignment: held.map(Approval::reference_string),", "assignment: held.map(Approval::handle_string),"),

    ("A", "audit: record written before older ones", "self.settled() && (self.log)(event)", "(self.log)(event)"),
    ("A", "audit: refused owed record dropped", "            if !(self.log)(event) {\n                return false;\n            }\n", "            if !(self.log)(event) {\n                self.owed.pop_front();\n                return false;\n            }\n"),
    ("A", "audit: owed record written again", "            self.owed.pop_front();\n        }\n        true", "            return true;\n        }\n        true"),

    ("W", "writes: another assignment's write counts", ".filter(|(id, serial)| serials.contains(serial) && self.writes.fences.contains_key(*id))", ".filter(|(id, _)| self.writes.fences.contains_key(*id))"),
    ("W", "writes: unknown outcome without a fence", ".filter(|(id, serial)| serials.contains(serial) && self.writes.fences.contains_key(*id))", ".filter(|(_, serial)| serials.contains(serial))"),
    ("W", "writes: commit in progress blocks the next use", "        late.retain(|id| self.writes.late.contains_key(id));\n", ""),
    ("W", "writes: late write does not block the next use", "        !late.is_empty()\n            || self", "        false\n            || self"),
    ("W", "writes: failing commit does not block the next use", "\n            || self\n                .writes\n                .failing\n                .values()\n                .any(|failing| *failing == serial)", ""),
    ("W", "writes: store not asked again at the next use", "        for id in &late {\n            self.ask(id);\n        }\n", ""),
    ("W", "writes: questions pile up", "if self.writes.asking.insert(request_id.into()) && !ask(request_id) {", "if (self.writes.asking.insert(request_id.into()), !ask(request_id)).1 {"),
    ("W", "writes: a question that cannot start stays open", "            self.writes.asking.remove(request_id);\n        }\n    }\n\n    /// Whether no write", "        }\n    }\n\n    /// Whether no write"),
    ("W", "drain: asks more than once per ending", "            if asked.contains(&id) {\n                continue;\n            }\n", ""),
    ("W", "drain: commit not marked as ended", "            if self.writes.committing.contains_key(&id) {\n                self.writes.ending.insert(id.clone());\n            }\n", ""),
    ("W", "drain: asks over an open question", "if !self.writes.asking.contains(&id) {", "if true {"),
    ("W", "drain: does not wait for a commit", "!committing.any(|serial| serials.contains(serial)) && !self.unlanded(serials)", "!self.unlanded(serials)"),
    ("W", "drain: does not wait for an unknown outcome", "!committing.any(|serial| serials.contains(serial)) && !self.unlanded(serials)", "!committing.any(|serial| serials.contains(serial))"),
    ("W", "abandon: other assignments' writes", "            .filter(|(_, serial)| serials.contains(serial))\n            .map(|(id, serial)| (id.clone(), *serial))", "            .map(|(id, serial)| (id.clone(), *serial))"),
    ("W", "abandon: write not kept as a failure", "                self.fail(&handle, &id, now);\n", ""),
    ("W", "answer: unknown taken as refused", "        let Some(outcome) = outcome else {\n            return; // Still unknown, so an ending stays unconfirmed.\n        };\n", "        let outcome = outcome.unwrap_or(Landed::Revoked);\n"),
    ("W", "answer: after the write reported", "        if self.writes.fences.remove(request_id).is_none() {\n            return; // The write itself reported first.\n        }\n", "        self.writes.fences.remove(request_id);\n"),
    ("W", "answer: committed taken as refused", "        if outcome == Landed::Committed {\n            self.landed(request_id, now);\n            return; // A landed write is still waited for.\n        }\n", ""),
    ("W", "answer: refused write still kept for review", "        self.invoked.remove(request_id);\n        if let Some(held) = serial", "        if let Some(held) = serial"),
    ("W", "answer: refused write still waited for", "        self.writes.committing.remove(request_id);\n        self.writes.unattempted", "        self.writes.unattempted"),
    ("W", "answer: refusal not recorded", '"revoked", now);\n            self.audit.owe(event);\n', '"revoked", now);\n            let _ = event;\n'),
    ("W", "commit: receipt after the end", "if held.is_some_and(|held| receivable(held, now)) {", "if held.is_some() {"),
    ("W", "commit: receipt when no longer waited for", "if held.is_some_and(|held| receivable(held, now)) {", "if held.is_none_or(|held| receivable(held, now)) {"),
    ("W", "commit: quarantined write not kept for review", "        self.fail(&handle.unwrap_or_default(), request_id, now);\n", ""),
    ("W", "commit: quarantine not recorded", "        self.audit.owe(event);\n        self.audit.settled();\n        false", "        let _ = event;\n        self.audit.settled();\n        false"),
    ("W", "failed commit: one an ending gave up on is not denied", "taken || ending || !live", "ending || !live"),
    ("W", "failed commit: one an ending asked about is not denied", "taken || ending || !live", "taken || !live"),
    ("W", "failed commit: ended assignment is not denied", "taken || ending || !live", "taken || ending"),
    ("W", "failed commit: not kept for review", "        self.fail(handle, id, now);\n        self.writes.failing.remove(id);", "        self.writes.failing.remove(id);"),
    ("W", "refuse: refused release keeps its invoke", '        if phase == "release" {\n            self.invoked.remove(request_id);\n        }\n', ""),
    ("W", "refuse record: copies an unknown resource name", "refused.requested_resource = resource.and_then(|resource| self.known(resource));", "refused.requested_resource = resource.map(Into::into);"),
    ("W", "refuse: not recorded", "        self.audit.written(&refused);\n", ""),
    ("W", "receivable: any state", "held.state == crate::State::Active\n        && now", "now"),
    ("W", "receivable: past the deadline", "now.is_some_and(|now| now.is_finite() && now < held.deadline)", "now.is_some_and(|now| now.is_finite())"),
    ("W", "receivable: without a clock", "now.is_some_and(|now| now.is_finite() && now < held.deadline)", "now.is_none_or(|now| !now.is_finite() || now < held.deadline)"),

    ("K", "workers: alias used again after its worker left", "let fresh = !bound.contains_key(alias);", "let fresh = bound.get(alias).is_none_or(Option::is_none);"),
    ("K", "workers: alias rebound over a live worker", "let fresh = !bound.contains_key(alias);", "let fresh = true;"),
    ("K", "workers: unbound worker still proves", "let gone = self.bound().get_mut(alias).and_then(Option::take);", "let gone = self.bound().get(alias).map(|_| ());"),
    ("K", "workers: replaced instance still proves", "entry.worker.is(&entry.instance)? && entry.worker.proves(channel)?", "entry.worker.proves(channel)?"),
    ("K", "workers: any live worker proves any channel", "entry.worker.is(&entry.instance)? && entry.worker.proves(channel)?", "entry.worker.is(&entry.instance)?"),
    ("K", "workers: two proofs name the first", "                if proven.is_some() {\n                    return Ok(None);\n                }\n", ""),
    ("K", "workers: unbound while asked still proves", "let held = current.get(&alias)?.as_ref()?;\n            Arc::ptr_eq(held, &entry).then_some(alias)", "let _ = (&current, &entry);\n            Some(alias)"),

    ("K", "workers: the last hold on a worker goes under the lock", "        Ok(proven.and_then(|(alias, entry)| {\n            // `entry` may be the last hold on the worker. It goes after the lock, as in `unbind`.\n            let current = self.bound();\n", "        let current = self.bound();\n        Ok(proven.and_then(|(alias, entry)| {\n"),
    ("G", "gate: log or clock calls the host back", "        if self.decider() == Some(thread::current().id()) {\n            return Err(Refusal::Unavailable);\n        }\n", ""),
    ("G", "gate: decides after a decision was cut short", "self.host.lock().map_err(|_| Refusal::Unavailable)?", "self.host.lock().unwrap_or_else(PoisonError::into_inner)"),
    ("G", "gate close: does not wait for a commit", "        host.drain(patience, |host| {\n            host.serial(handle, |held| held.owner.as_ref() == owner)\n        });\n", ""),
    ("G", "gate close: another owner's close waits", "host.serial(handle, |held| held.owner.as_ref() == owner)", "host.serial(handle, |_| true)"),
    ("G", "gate surrender: does not wait for a commit", "        host.drain(patience, |host| {\n            host.serial(handle, |held| held.worker.as_ref() == worker)\n        });\n", ""),
    ("G", "gate surrender: a peer's surrender waits", "host.serial(handle, |held| held.worker.as_ref() == worker)", "host.serial(handle, |_| true)"),
    ("G", "gate narrow: does not wait for a commit", "        host.drain(patience, |host| {\n            if host.governs(actor, level, resource) {\n                host.on(resource)\n            } else {\n                HashSet::new()\n            }\n        });\n", ""),
    ("G", "gate narrow: anyone's restriction waits", "if host.governs(actor, level, resource) {\n                host.on(resource)", "if true {\n                host.on(resource)"),
    ("G", "gate: receipt when the host cannot decide", "receipt.unwrap_or(false)", "receipt.unwrap_or(true)"),
    ("G", "gate: store error shown when the host cannot decide", "        let Ok(mut host) = self.enter() else {\n            return true;\n        };", "        let Ok(mut host) = self.enter() else {\n            return false;\n        };"),
    ("G", "gate: failed commit does not ask its store", "        if host.wait(patience, answered) && host.writes.fences.contains_key(request_id) {\n            host.ask(request_id);\n            host.wait(patience, answered);\n        }\n", ""),
    ("G", "gate: failed commit does not wait for an open question", "if host.wait(patience, answered) && host.writes", "if host.writes"),
    ("G", "gate caller: verifier outage answered as nobody", '        let Ok(worker) = prove() else {\n            self.refuse(phase, "verifier_unavailable", &id, None, None);\n            return None;\n        };\n        Some((worker.unwrap_or_default(), id))', "        Some((prove().unwrap_or_default().unwrap_or_default(), id))"),
    ("G", "gate caller: verifier outage not recorded", '            self.refuse(phase, "verifier_unavailable", &id, None, None);\n', ""),
    ("G", "gate: verifier outage decided as no proof", '        let Ok(worker) = prove() else {\n            self.refuse(phase.name(), "verifier_unavailable", request_id, None, None);\n            return Err(());\n        };', "        let worker = prove().unwrap_or_default();"),
    ("G", "gate read: a write assignment reads", 'if action == "metadata.write" {', "if false {"),
    ("G", "gate read: refused write action not recorded", "self.refuse(\"invoke\", reason, &id, worker, Some(resource));", "let _ = (reason, worker);"),
    ("G", "gate read: verifier outage at a write action not recorded", "Err(Unavailable) => self.refuse(\"invoke\", \"verifier_unavailable\", &id, None, None),", "Err(Unavailable) => {}"),
    ("G", "gate read: provider failure not kept", "let pending = Pending(self, handle, &id);\n        let mut result", "let pending = ();\n        let mut result"),
    ("G", "gate read: no fields approved", "fields.is_empty() || !fields.iter()", "!fields.iter()"),
    ("G", "gate read: result lacks a field", "fields.is_empty() || !fields.iter().all(|field| result.contains_key(field))", "fields.is_empty()"),
    ("G", "gate read: no check before release", "        check(Phase::Release)?;\n        let released", "        let released"),
    ("G", "gate read: every field leaves", "        Ok(released\n            .filter_map(|field| result.remove_entry(field))\n            .collect())", "        let _ = released;\n        Ok(result.into_iter().collect())"),
    ("G", "gate write: malformed value", '        if !valid_alias(value) {\n            self.malformed("invoke");\n            return Err(Failed::Denied);\n        }\n', ""),
    ("G", "gate write: no check before prepare", "        check(Phase::Invoke)?;\n        let pending = Pending(self, handle, &id);\n        let staged", "        let pending = Pending(self, handle, &id);\n        let staged"),
    ("G", "gate write: failed prepare not kept", "let pending = Pending(self, handle, &id);\n        let staged", "let pending = ();\n        let staged"),
    ("G", "gate write: store never asked", "        let _ = self.with(|host| host.fence(&id, store.ask()));\n", ""),
    ("G", "gate write: commits after a denied check", "if let Err(denied) = check(Phase::Release) {", "let _ = check(Phase::Release);\n        if let Err(denied) = Ok::<(), Failed<S::Error>>(()) {"),
    ("G", "gate write: denied write stays fenced", "            let _ = self.with(|host| host.fence(&id, None));\n", ""),
    ("G", "gate write: denied write not aborted", "if store.abort(staged).is_err() {", "if false {"),
    ("G", "gate write: failed abort not recorded", '                self.refuse("abort", "abort_failed", &id, None, Some(resource));\n', ""),
    ("G", "gate write: store error reaches an ended worker", "return Err(if self.commit_failed(handle, &id, patience) {", "return Err(if self.commit_failed(handle, &id, patience) && false {"),
    ("G", "gate write: receipt for any commit", "let receipt = self.committed(&id).then_some(());", "let receipt = Some(self.committed(&id)).map(drop);"),
    ("G", "gate wait: never gives up", "            if left.is_zero() {\n                return false;\n            }\n", ""),
    ("G", "gate wait: log or clock calls the host back after a wait", "gate.take(woken.unwrap_or_else(PoisonError::into_inner).0);", "drop(woken);"),
    ("G", "gate wait: a decision wakes no ending", "        turns.over += 1;\n", ""),
    ("G", "gate: waits for its turn outside idle", "self.block(&|| self.take(self.turns()));", "self.take(self.turns());"),
    # Only macOS shows this one.
    ("G", "gate: a thread that a signal passed over waits on", "wait_timeout(turns, PASSED_OVER)", "wait_timeout(turns, Duration::MAX)"),
    ("G", "gate drain: abandoned write not kept", "            self.abandon(&left, now);\n", ""),
    ("G", "gate drain: what it covers is not stopped", "let stopping = covered(self);", "let stopping: HashSet<u64> = HashSet::new();"),
    ("G", "gate drain: what it stopped stays stopped", "held.stopping -= 1;", "let _ = &held;"),
    ("G", "gate drain: frees what another ending stopped", "held.stopping -= 1;", "held.stopping = 0;"),
    ("H", "use: started while an ending that covers it waits", "if held.stopping > 0 && ask.phase != Phase::Bind {", "if false {"),
    ("H", "use: a launch while an ending that covers it waits", "if held.stopping > 0 && ask.phase != Phase::Bind {", "if held.stopping > 0 && !matches!(ask.phase, Phase::Launch | Phase::Bind) {"),
    ("H", "use: a bind refused while an ending that covers it waits", "if held.stopping > 0 && ask.phase != Phase::Bind {", "if held.stopping > 0 {"),

    # The bound route and the named effect (#281).
    ("H", "request: adapter without a capability", "request.capability.is_some() && valid_adapter(adapter)", "valid_adapter(adapter)"),
    ("H", "request: malformed adapter", "request.capability.is_some() && valid_adapter(adapter)", "request.capability.is_some()"),
    ("H", "request: effect on a read", 'request.action == "metadata.write" && valid_alias(effect)', "valid_alias(effect)"),
    ("H", "request: malformed effect", 'request.action == "metadata.write" && valid_alias(effect)', 'request.action == "metadata.write"'),
    ("H", "route approve: no adapter approved for the definition", "(None, _) => Err(Refusal::NotPermitted),", "(None, _) => Ok(None),"),
    ("H", "route approve: takes one of several adapters", "(Some((adapter, _)), None) => Ok(", "(Some((adapter, _)), _) => Ok("),
    ("H", "route approve: adapter approved for another definition", "to == digest && named", "named"),
    ("H", "route approve: the owner's choice ignored", " && named.is_none_or(|named| named == adapter)", ""),
    ("H", "route approve record: leaves out the adapter", "            adapter: receipt.adapter.clone(),\n", ""),
    ("H", "route use: another adapter than the approved one", " || ask.adapter != held.receipt_adapter()", ""),
    ("H", "effect use: attempted before", "        self.attemptable(serial)?;\n", ""),
    ("H", "effect use: commit check keeps no attempt", "self.writes.attempt(effect, ask.request_id, serial);", "let _ = effect;"),
    ("H", "effect use: unrecorded commit check keeps its attempt", "            self.writes.unattempted(ask.request_id);\n", ""),
    ("H", "effect fail: a landed effect may still land", "Some(true) => return,", 'Some(true) => ("commit", "outcome_unknown"),'),
    ("H", "effect fail: a lost reply permits a retry", 'Some(false) => ("commit", "outcome_unknown"),', 'Some(false) => ("failed", "retry_permitted"),'),
    ("H", "effect record: leaves out the effect", "        effect: held.and_then(|held| held.effect().map(Into::into)),", "        effect: None,"),
    ("H", "task record: leaves out the task", "        task: task.map(|task| task.label().into()),", "        task: task.and(None),"),
    ("W", "effect: a landed one is only unknown", '        if attempt.landed {\n            return Err(Denied::Refused("effect_committed"));\n        }\n', ""),
    ("W", "effect: a lost one is attempted again", "            self.ask(&id);\n        }\n        Err(Denied::OutcomeUnknown)", "            self.ask(&id);\n        }\n        Ok(())"),
    ("W", "effect: a lost one is not asked about again", "        if self.writes.late.contains_key(&id) {\n            self.ask(&id);\n        }\n        Err", "        let _ = id;\n        Err"),
    ("W", "effect: a running commit is asked about", "if self.writes.late.contains_key(&id) {", "if true {"),
    ("W", "effect: any refusal frees every effect", ".retain(|_, attempt| attempt.request_id != request_id);", ".clear();\n        let _ = request_id;"),
    ("W", "effect landed: recorded again", "a.request_id == request_id && !a.landed", "a.request_id == request_id"),
    ("W", "effect landed: not kept", "        attempt.landed = true;\n", ""),
    ("W", "effect landed: not recorded", '"committed", now);\n        self.audit.owe(event);\n', '"committed", now);\n        let _ = event;\n'),
    ("W", "effect answer: landed not kept", "            self.landed(request_id, now);\n            return;", "            return;"),
    ("W", "effect answer: refused one stays taken", "        self.writes.unattempted(request_id);\n        self.invoked", "        self.invoked"),
    ("W", "effect commit: landed not kept", "        self.landed(request_id, now);\n        let held = serial", "        let held = serial"),

    ("H", "publish: evidence of a refused release", 'if answer.is_ok() && ask.action == "metadata.read" {', 'if ask.action == "metadata.read" {'),
    ("P", "publish: evidence for an assignment that did not invoke the read", ".filter(|(serial, _)| asked == Some(serial))", ".filter(|_| asked.is_some())"),
    ("P", "publish: any recipient", "return Err(Denied::Decision(Denial::WrongRecipient));", "let _ = recipient;"),
    ("P", "publish: any worker", "if finding.worker != worker.as_ref() {", "if false {"),
    ("P", "publish: the task of the assignment not named", "task: task.as_ref().and_then(Task::reference),", "task: None,"),
    ("P", "publish: a finding from a write", "(held.action == Action::Read).then_some(held.worker.as_ref())", "Some(held.worker.as_ref())"),
    ("P", "publish: the rules of a release not asked again", "self.decide(handle, ask, now, since)?;", "let _ = (ask, now, since);"),
    ("P", "publish: a suspension that was resumed", "let since = evidence.as_ref().map(|(_, suspended)| (serial, *suspended));", "let since = None;"),
    ("P", "publish: no pending review", "if unreviewed && self.reviewed.contains(resource.as_ref()) {", "if unreviewed && false {"),
    ("P", "publish: evidence of another request", "if evidence.is_none_or(|(request_id, _)| request_id != finding.request_id) {", "if evidence.is_none() {"),
    ("P", "publish: no evidence", "if evidence.is_none_or(|(request_id, _)| request_id != finding.request_id) {", "if evidence.is_some_and(|(request_id, _)| request_id != finding.request_id) {"),
    ("P", "publish: any claim", "if finding.claim != finding.computed {", "if false {"),
    ("P", "publish: evidence used twice", "self.commissions.evidence.remove(serial);", "let _ = serial;"),
    ("P", "publish: the assignment stays open", "let _ = self.close(&owner, handle, Ending::Complete, now);", "let _ = owner;"),
    ("P", "publish: no record", "} else if !self.audit.written(&event) && answer.is_ok() {", "} else if !self.audit.written(&event) && false {"),

    ("B", "binding record: leaves out the task", '        (intern!(py, "task"), &event.task),\n', ""),
    ("B", "binding record: leaves out the effect", '        (intern!(py, "effect"), &event.effect),\n', ""),
    ("B", "binding record: copies a field name", 'intern!(py, "time")', 'PyString::new(py, "time")'),
    ("B", "binding record: copies a fixed value", "PyString::intern(py, event.reason)", "PyString::new(py, event.reason)"),
    ("B", "binding record: copies a permission string", "strings\n            .get(text)\n            .map(|cached| cached.bind(py).clone())\n            .unwrap_or_else(|| PyString::new(py, text))", "PyString::new(py, text)"),
    ("B", "binding record: leaves out the parents", "if !event.parents.is_empty() {", "if false {"),
    ("B", "binding task: the parent ignored", "Some(parent) => ephemeral_host::Task::under(owner, &parent.0),", "Some(_) => ephemeral_host::Task::new(owner),"),

    # Tasks (#279). The first word says which step the task guards.
    ("T", "task: any owner stops it", "if self.owner != owner {", "if false {"),
    ("T", "task: stays live after its ending", "        self.live.store(false, Ordering::Release);\n", ""),
    ("T", "task: takes another owner's work", "self.owner == owner && self.live()", "self.live()"),
    ("T", "task: takes work after its ending", "self.owner == owner && self.live()", "self.owner == owner"),
    ("T", "task: every task is the same", "Arc::ptr_eq(&self.live, &other.live)", "self.owner == other.owner"),
    # A task under a parent (#255).
    ("T", "task under: any owner's parent", "if !parent.admits(&owner) {", "if !parent.live() {"),
    ("T", "task under: keeps only the direct parent", "let mut above = parent.above.clone();", "let mut above = Vec::new();"),
    ("T", "task under: outlives the tasks above it", "self.live.load(Ordering::Acquire) && above.all(|(_, live)| live.load(Ordering::Acquire))", "{ above.next(); self.live.load(Ordering::Acquire) }"),
    ("T", "task under: an ending covers only the task itself", "self == task || above.any(|(_, live)| Arc::ptr_eq(live, &task.live))", "{ above.next(); self == task }"),
    ("H", "task record: leaves out the parents", "parents: task.map(Task::parents).unwrap_or_default(),", "parents: Vec::new(),"),
    ("H", "task approve: ended or another owner's", "if task.as_ref().is_some_and(|task| !task.admits(owner)) {", "if false {"),
    ("H", "task approve: key reused in another task", "\n            && self.task() == task.as_ref()", ""),
    ("H", "task use: decides after the task stopped", "let stopped = held.stopped();", "let stopped = false;"),
    ("H", "task use: reference not compared", "if held.task().and_then(Task::reference) != ask.task {", "if false {"),
    ("H", "task status: active after the task stopped", "if open(held.state) && held.stopped() {", "if false {"),
    ("H", "task resume: after the task stopped", "        let held = held.filter(|h| !h.stopped());\n", ""),
    ("H", "task end: ends grants outside the task", "if !held.task().is_some_and(|own| own.within(task)) {", "if false {"),
    ("G", "gate end task: waits for the host before it stops", "        if self.decider() != Some(thread::current().id()) {\n            task.stop(owner)?;\n        }\n        let mut host = self.enter()?;\n", "        let mut host = self.enter()?;\n        task.stop(owner)?;\n"),
    ("G", "gate end task: the host's own log or clock stops it", "if self.decider() != Some(thread::current().id()) {", "if true {"),
    ("G", "gate end task: does not wait for a commit", "        host.drain(patience, |host| task.serials(host));\n", ""),
    ("G", "gate end task: leaves its grants open", "        host.end_task(owner, task, (self.clock)())\n", "        Ok(())\n"),
    ("C", "task conversation: open after the task ended", "if self.task.as_ref().is_some_and(|task| !task.live()) {", "if false {"),
    ("C", "task conversation: ended or another owner's", "if let Some(scope) = task.as_ref().filter(|task| !task.admits(&terms.owner)) {", "if let Some(scope) = task.as_ref().filter(|_| false) {"),
    ("C", "task conversation: opened outside its task", "        held.task = task;\n", "        let _ = (held, task);\n"),
    ("D", "task evidence: recorded after the task ended", "if task.as_ref().is_some_and(|task| !task.live()) {", "if false {"),
    ("D", "task evidence: kept outside its task", "            task,\n            source: source.into(),", "            task: task.filter(|_| false),\n            source: source.into(),"),
    ("D", "task propose: from an ended task", PROPOSED, PROPOSED.replace("!task.live()", "false && !task.live()")),
    ("D", "task collect: the host is asked after the task ended", COLLECTED, COLLECTED.replace("!task.live()", "false && !task.live()")),
    ("D", "task collect: ended during the host's own check", "if self.evidence.get(&held.evidence).is_none_or(ended) {", "if false && self.evidence.get(&held.evidence).is_none_or(ended) {"),
    ("D", "task recall: from an ended task", RECALLED, RECALLED.replace("!task.live()", "false && !task.live()")),

    ("B", "binding count: bool as a number", '    if !value.is_exact_instance_of::<PyInt>() {\n        return Err(refused(Refusal::Malformed, ""));\n    }\n', ""),
    ("B", "binding: interrupt swallowed", "if !error.is_instance_of::<PyException>(py) {", "if false {"),
    ("B", "binding clock: float subclass reads", "if now.is_exact_instance_of::<PyFloat>() {", "if now.is_instance_of::<PyFloat>() {"),
    ("B", "binding clock: bool as a reading", "let whole: i64 = count(now).ok()?;", "let whole: i64 = now.extract().ok()?;"),
    ("B", "binding clock: integer beyond 2^53", "(whole.unsigned_abs() <= 1 << 53).then_some(whole as f64)", "Some(whole as f64)"),
    ("B", "binding: interrupt never raised", "INTERRUPT.take().map_or(Ok(answer), Err)", "Ok(answer)"),
    ("B", "binding fail: holds an interrupt until the next call", '        self.timed(py, "", |host, now| {\n            host.fail(handle, request_id, now);\n            Ok(())\n        })\n', '        let done = py.detach(|| self.gate.timed(|host, now| host.fail(handle, request_id, now)));\n        done.map_err(|refusal| refused(refusal, ""))\n'),
    ("B", "binding: restricted reason reaches the caller", "answer.map(name).map_err(|_| denied())", "answer.map(name).map_err(|why| PyPermissionError::new_err(why.reason()))"),
    ("B", "binding status: the reason of a refusal reaches the worker", "let (active, ended) = answer.map_err(|_| denied())?;", "let (active, ended) = answer.map_err(|why| PyPermissionError::new_err(why.reason()))?;"),
    ("B", "binding worker call: the host's error reaches the worker", "        true => denied(),\n        false => error,", "        true => error,\n        false => error,"),
    ("B", "binding worker call: malformed message not recorded", "        run(py, || self.gate.malformed(phase))?;\n        Err(denied())", "        Err(denied())"),
    ("B", "binding discover: the reason of a refusal reaches the caller", "        })?\n        .map_err(|_| denied())", "        })?\n        .map_err(|why| PyPermissionError::new_err(why.reason()))"),
    ("B", "binding worker call: a caller that nothing proves goes on as nobody", "run(py, || self.gate.caller(phase, || proof(verify)))?.ok_or_else(denied)", "Ok(run(py, || self.gate.caller(phase, || proof(verify)))?.unwrap_or_default())"),
    ("B", "binding authorize: a denial is answered as approved", 'answer.map_or_else(Denied::reason, |()| "approved")', 'answer.map_or("approved", |()| "approved")'),
    ("B", "binding read: a denied read answers no fields", "worker_gets(released).map(|fields| fields.into_iter().collect())", "worker_gets(released.or_else(|_: Failed<PyErr>| Ok(Default::default()))).map(|fields| fields.into_iter().collect())"),
    ("B", "binding write: a denied write answers done", "        worker_gets(written)\n", "        Ok(written.unwrap_or_default())\n"),
    ("B", "binding discover: a refusal is answered as an empty list", "        })?\n        .map_err(|_| denied())", "        })?\n        .or(Ok(Vec::new()))"),
    ("B", "binding close: a refusal is answered as cancelled", '.map_err(|refusal| refused(refusal, "Closure denied"))', '.or(Ok::<_, PyErr>("cancelled"))'),
    ("B", "binding surrender: a refusal is answered as surrendered", "answer.map(name).map_err(|_| denied())", 'Ok(answer.map_or("surrendered", name))'),
    ("B", "binding status: a refusal is answered as not active", "let (active, ended) = answer.map_err(|_| denied())?;", "let (active, ended) = answer.unwrap_or((false, None));"),
    ("B", "binding verify: an outage is answered as nobody", "run(py, || self.workers.verify(&channel))?.map_err(unverified)", "Ok(run(py, || self.workers.verify(&channel))?.unwrap_or_default())"),
    ("B", "binding bind: a worker that cannot be read is bound", "run(py, || self.workers.bind(alias, client))?.map_err(unverified)", "Ok(run(py, || self.workers.bind(alias, client))?.unwrap_or(true))"),
    ("B", "binding define: a refusal is answered as done", 'self.changed(py, "", |host| host.define(definitions))', 'self.changed(py, "", |host| host.define(definitions)).or(Ok(()))'),
    ("B", "binding pool: a refusal is answered as done", 'self.changed(py, "", |host| host.pool(organization, owners))', 'self.changed(py, "", |host| host.pool(organization, owners)).or(Ok(()))'),
    ("B", "binding settle: a refusal is answered as done", "            host.settle(owner, resource, now)\n        })", "            host.settle(owner, resource, now)\n        })\n        .or(Ok(()))"),
    ("B", "binding review: a refusal is answered as done", "            host.review(owner, handle, now)\n        })", "            host.review(owner, handle, now)\n        })\n        .or(Ok(()))"),
    ("B", "binding resume: a refusal is answered as active", '            host.resume(owner, handle, now).map_err(undated)\n        })\n        .map(name)', '            host.resume(owner, handle, now).map_err(undated)\n        })\n        .map(name)\n        .or(Ok("active"))'),
    ("B", "binding lift: a refusal is answered as done", "            host.lift(actor, level, resource, now).map_err(undated)\n        })", "            host.lift(actor, level, resource, now).map_err(undated)\n        })\n        .or(Ok(()))"),
    ("B", "binding restrict: a refusal is answered as done", '            .map_err(|refusal| refused(undated(refusal), "Restriction denied"))', '            .or(Ok(()))'),
    ("B", "binding govern: a host that cannot decide answers done", 'self.changed(py, "", |host| host.govern(stewards))', 'self.changed(py, "", |host| host.govern(stewards)).or(Ok(()))'),
    ("B", "binding adapt: a host that cannot decide answers done", 'self.changed(py, "", |host| host.adapt(approved))', 'self.changed(py, "", |host| host.adapt(approved)).or(Ok(()))'),
    ("B", "binding require narrower: a host that cannot decide answers done", 'self.changed(py, "", |host| host.require_narrower(resources))', 'self.changed(py, "", |host| host.require_narrower(resources)).or(Ok(()))'),
    ("B", "binding require review: a host that cannot decide answers done", 'self.changed(py, "", |host| host.require_review(resources))', 'self.changed(py, "", |host| host.require_review(resources)).or(Ok(()))'),
    ("B", "binding disclose: a host that cannot decide answers done", 'self.changed(py, "", |host| host.disclose(entries))', 'self.changed(py, "", |host| host.disclose(entries)).or(Ok(()))'),
    ("B", "binding project: a host that cannot decide answers done", 'self.changed(py, "", |host| host.project(field))', 'self.changed(py, "", |host| host.project(field)).or(Ok(()))'),
    ("B", "binding reveal: a host that cannot decide answers done", "self.set(py, |host| host.reveal(endings))", "self.set(py, |host| host.reveal(endings)).or(Ok(()))"),
    ("B", "binding fence: a host that cannot decide answers done", "self.set(py, |host| host.fence(request_id, ask.map(asking)))", "self.set(py, |host| host.fence(request_id, ask.map(asking))).or(Ok(()))"),
    ("B", "binding fail: a host that cannot decide answers done", "            host.fail(handle, request_id, now);\n            Ok(())\n        })", "            host.fail(handle, request_id, now);\n            Ok(())\n        })\n        .or(Ok(()))"),
    ("B", "binding answered: a host that cannot decide answers done", "            host.answered(request_id, outcome, now);\n            Ok(())\n        })", "            host.answered(request_id, outcome, now);\n            Ok(())\n        })\n        .or(Ok(()))"),
    ("B", "binding fields: a host that cannot decide answers no fields", "self.set(py, |host| host.fields(handle))", "self.set(py, |host| host.fields(handle)).or(Ok(Vec::new()))"),
    ("B", "binding state: a host that cannot decide answers no state", "self.set(py, |host| host.state(handle).map(name))", "self.set(py, |host| host.state(handle).map(name)).or(Ok(None))"),
    ("B", "binding pending: a host that cannot decide answers nothing pending", "self.set(py, |host| host.pending().into_iter().collect())", "self.set(py, |host| host.pending().into_iter().collect()).or(Ok(HashMap::new()))"),
    ("B", "binding reveal: unknown ending ignored", 'let endings = endings.ok_or_else(|| PyValueError::new_err("Invalid disclosure policy"))?;', "let endings = endings.unwrap_or_default();"),
    ("B", "binding read: malformed message not recorded", '            run(py, || self.gate.malformed("invoke"))?;\n            return Err(denied());\n        };\n        let fetch', "            return Err(denied());\n        };\n        let fetch"),
    ("B", "binding write: malformed message not recorded", '            run(py, || self.gate.malformed("invoke"))?;\n            return Err(denied());\n        };\n        let store', "            return Err(denied());\n        };\n        let store"),
    ("B", "binding message: a missing field is empty", "let value = message.get_item(key).ok()??;", "let Some(value) = message.get_item(key).ok()? else { continue };"),
    ("B", "binding wait: a wait that is no duration waits for ever", 'Duration::try_from_secs_f64(seconds).map_err(|_| PyValueError::new_err("Invalid wait"))', "Ok(Duration::try_from_secs_f64(seconds).unwrap_or(Duration::MAX))"),
    ("B", "binding record: any phase or reason name", 'found\n        .copied()\n        .ok_or_else(|| PyValueError::new_err("Unknown record name"))', "Ok(found.copied().unwrap_or_else(|| &*Box::leak(value.to_string().into_boxed_str())))"),
    ("B", "binding message: str subclass field", "        if !value.is_exact_instance_of::<PyString>() {\n            return None;\n        }\n", ""),
    ("B", "binding message: extra field", "(message.len() == N).then_some(fields)", "Some(fields)"),
    ("B", "binding message: text that is not Unicode", "*field = value.extract().ok()?;", "*field = value.extract().unwrap_or_default();"),
    ("B", "binding commit: interrupt lost with a denial", "                failed(py, error.clone_ref(py));\n", ""),
    ("B", "binding log: a raising log counts as written", "ask(|py| log.call1(py, (entry(py, event, &strings)?,))).is_some()", "ask(|py| log.call1(py, (entry(py, event, &strings)?,))).is_some() || true"),
    ("B", "binding authorize: unknown phase", 'phase: phase.ok_or_else(|| PyValueError::new_err("Invalid metadata phase"))?,', "phase: phase.unwrap_or(Phase::Launch),"),
    ("B", "binding write: no store", "admitted.filter(|_| !store.is_none(py))", "admitted"),
    ("B", "binding close: unknown outcome cancels", '_ => return Err(PyValueError::new_err("Invalid outcome")),', "_ => Ending::Cancel,"),
    ("B", "binding: steward or owner learns of a bad clock", "Refusal::InvalidTime => Refusal::NotPermitted,", "Refusal::InvalidTime => Refusal::InvalidTime,"),
    ("B", "binding proof: a verifier that raises is no proof", "ask(|py| verify.call0(py)?.extract(py)).ok_or(Unavailable)", "Ok(ask(|py| verify.call0(py)?.extract(py)).flatten())"),
    ("B", "binding answer: an unknown answer is a refusal", 'Some("committed") => Some(Landed::Committed),\n            _ => None,', 'Some("committed") => Some(Landed::Committed),\n            _ => Some(Landed::Revoked),'),
    ("B", "binding worker: a proof that raises is a proof", ".is_truthy()\n        })\n        .ok_or(Unavailable)", ".is_truthy()\n        })\n        .map_or(Ok(true), Ok)"),
    ("B", "binding worker: a replaced instance is the same", '        ask(|py| {\n            self.0\n                .bind(py)\n                .getattr(intern!(py, "instance_id"))?\n                .eq(instance)\n        })\n        .ok_or(Unavailable)', '        ask(|py| {\n            self.0\n                .bind(py)\n                .getattr(intern!(py, "instance_id"))?\n                .eq(instance)\n                .map(|_| true)\n        })\n        .ok_or(Unavailable)'),
    ("B", "binding worker: an instance that cannot be read is the same", '        ask(|py| {\n            self.0\n                .bind(py)\n                .getattr(intern!(py, "instance_id"))?\n                .eq(instance)\n        })\n        .ok_or(Unavailable)', '        ask(|py| {\n            self.0\n                .bind(py)\n                .getattr(intern!(py, "instance_id"))?\n                .eq(instance)\n        })\n        .map_or(Ok(true), Ok)'),
    ("B", "binding clock: a clock that raises reads 0", "ask(|py| Ok(reading(clock.bind(py).call0()?.as_any())))?", "ask(|py| Ok(reading(clock.bind(py).call0()?.as_any()))).unwrap_or(Some(0.0))"),
    ("B", "binding abort: a failed abort counts as done", ".map(drop)\n            .ok_or_else(denied)", ".map(drop)\n            .or(Some(()))\n            .ok_or_else(denied)"),
    ("B", "binding ask: a question that cannot start counts as asked", "ask(|py| question.call1(py, (id,))).is_some()", "ask(|py| question.call1(py, (id,))).is_some() || true"),
    ("B", "binding: waits with the interpreter lock", "Python::attach(|py| py.detach(step))", "step()"),
    ("B", "binding: lets go of the interpreter lock without a wait", "fn run<T>(_py: Python<'_>, call: impl FnOnce() -> T) -> PyResult<T> {\n    let answer = call();", "fn run<T: Send>(py: Python<'_>, call: impl FnOnce() -> T + Send) -> PyResult<T> {\n    let answer = py.detach(call);"),
    # An allowance to delegate (#262).
    ("L", "delegation allow: the owner is the delegator", "request.worker != owner\n            && ", ""),
    ("L", "delegation allow: the owner is a recipient", "\n            && !recipients.contains(owner)", ""),
    ("L", "delegation allow: the delegator is a recipient", "\n            && !recipients.contains(&request.worker)", ""),
    ("L", "delegation allow: no read limit", "request.reads.is_some() && ", ""),
    ("L", "delegation allow: no definition", "request.capability.is_some() && ", ""),
    ("L", "delegation allow: no grants", " && grants >= 1", ""),
    ("L", "delegation allow: no recipient", " || recipients.is_empty()", ""),
    ("H", "delegation allow: one permitted recipient is enough", "recipients.iter().all(may)", "recipients.iter().any(may)"),
    ("H", "delegation allow: recorded like an approval", '            "allow"\n', '            "approve"\n'),
    ("H", "delegation use: the allowance is a grant", "if held.allows() {\n            return Err", "if false {\n            return Err"),
    ("L", "delegation below: under another owner's allowance", ".filter(|held| held.owner.as_ref() == owner)?;", ".filter(|held| held.owner.as_ref() == owner || true)?;"),
    ("L", "delegation below: a third level", "            under: None, // A third level would need every rule here to follow a longer chain.\n", "            ..\n"),
    ("L", "delegation below: a recipient that the upper one does not list", "recipients.is_subset(listed)\n            && ", "(recipients.is_subset(listed) || true)\n            && "),
    ("L", "delegation below: more grants than the upper one", "\n            && grants <= *most", ""),
    ("L", "delegation below: another task", "\n            && held.task() == Some(task)", ""),
    ("L", "delegation below: another effect", "\n            && held.effect() == asked.effect.as_deref()", ""),
    ("L", "delegation below: the upper one is not checked like a request", "self.delegable(&holder, handle, asked, now).ok()", "Some(serial).filter(|_| self.delegable(&holder, handle, asked, now).is_ok() || true)"),
    ("L", "delegation below: an expiry that the owner finds leaves the chain open", "            self.lapse(serial, now);\n            self.audit.settled();\n", "            let _ = now;\n"),
    ("L", "delegation below: takes a route of its own", "                request.adapter = held.receipt_adapter().map(Into::into);\n", ""),
    ("L", "delegation request: another worker's allowance", "if held.worker.as_ref() != worker {", "if false {"),
    ("L", "delegation request: a due expiry is not final", "if open(held.state) && now >= held.deadline {\n            held.state = State::Expired;", "if false {\n            held.state = State::Expired;"),
    ("L", "delegation request: an expiry leaves its grants open", "            self.fell(serial, worker, now);\n", "            let _ = serial;\n"),
    ("L", "delegation request: under a suspended allowance", "for state in [held.state, top] {", "for state in [top, top] {"),
    ("L", "delegation request: below a suspended allowance", "for state in [held.state, top] {", "for state in [held.state, held.state] {"),
    ("L", "delegation request: under a stopped allowance", "if held.stopped() {", "if false {"),
    ("L", "delegation request: while an ending waits", "if held.stopping > 0 {", "if false {"),
    ("L", "delegation request: any recipient", "if !recipients.contains(&asked.worker) {", "if false {"),
    ("L", "delegation request: any action", "held.action_str()", "asked.action.as_str()"),
    ("L", "delegation request: any resource", "held.resource.as_ref()", "asked.resource.as_str()"),
    ("L", "delegation request: any definition", "held.capability()", "asked.capability.as_deref()"),
    ("L", "delegation request: another route is ignored", "\n            || asked.adapter.is_some() && asked.adapter.as_deref() != held.receipt_adapter()", ""),
    ("L", "delegation request: a retry mints again", "match self.asked.keys.get(&named) {", "match None::<&String> {"),
    ("L", "delegation request: steps around a review", "Some(&delegator), true, request", "Some(&delegator), false, request"),
    ("H", "delegation request: a failure to review stops only its worker", "chain.contains(&serial)", "{\n                        let _ = (&chain, serial);\n                        false\n                    }"),
    ("H", "delegation request: a failure to review stops only its level", "self.branch(self.top(above))", "self.branch(above)"),
    ("H", "delegation request: a failure to review stops every allowance", "chain.contains(&serial)", "{\n                        let _ = (&chain, serial);\n                        above.is_some()\n                    }"),
    ("L", "delegation request: answered without its record", "recorded.map(|()| receipt.reference)", "recorded.map_or(Ok(receipt.reference.clone()), |()| Ok(receipt.reference))"),
    ("H", "delegation retry: the same key for another part", "\n            && self.link() == link.as_ref()", ""),
    ("L", "delegation bounds: outlives the allowance", "let within = deadline <= held.deadline;", "let within = true;"),
    ("L", "delegation bounds: each request is compared alone", "drawn += limit.unwrap_or_else(|| self.spent(serial));", "drawn += 0 * limit.unwrap_or_else(|| self.spent(serial));"),
    ("L", "delegation bounds: counts what others issued", "direct.filter(|(_, held)| held.above() == Some(above))", "direct.filter(|(_, held)| held.above().is_some())"),
    ("L", "delegation bounds: any number of reads", "within && fits && self", "within && self"),
    ("L", "delegation bounds: any number of grants", " && self.roomy(above)", ""),
    ("L", "delegation bounds: a chain exceeds the grants of the upper allowance", " && self.roomy(self.top(above))", ""),
    ("L", "delegation bounds: an open grant holds only what it spent", "held.and_then(Approval::reads);", "held.map(|held| held.charges);"),
    ("L", "delegation bounds: an ended grant frees what it spent", "limit.unwrap_or_else(|| self.spent(serial))", "limit.unwrap_or(0)"),
    ("L", "delegation bounds: an ended allowance frees what was spent below it", "|| self.spent(serial)", "|| self.approvals.get(&serial).unwrap().charges"),
    ("L", "delegation bounds: a due grant keeps its reads", "open(h.state) && now >= h.deadline", "false && now >= h.deadline"),
    ("L", "delegation bounds: an expiry leaves open what is below it", "        self.fell(serial, &owner, now);\n", ""),
    ("L", "delegation bounds: an expiry is not recorded", "        self.audit.owe(expired);\n", "        let _ = expired;\n"),
    ("H", "delegation pool: a grant is counted beside its allowance", "allowances.contains(&above)", "false && allowances.contains(&above)"),
    ("H", "delegation pool: a grant of an ended allowance is counted beside the upper one", "                allowances.insert(serial);\n                continue;", "                if open(held.state) {\n                    allowances.insert(serial);\n                }\n                continue;"),
    ("H", "delegation pool: a grant is counted beside the upper allowance", "                allowances.insert(serial);\n                continue;", "                continue;"),
    ("H", "delegation pool: a grant reserves again", "                Some(0)\n", "                request.reads\n"),
    ("H", "delegation flag: a grant follows only its task", "self.branch().or_else(|| self.task())", "self.task()"),
    ("L", "delegation flag: a grant does not share it", "Ok(above.cloned())", "Ok(None)"),
    ("L", "delegation flag: a lower allowance follows only its task", "if under.is_some() { above } else { task }", "if false { above } else { task }"),
    ("L", "delegation flag: a first allowance does not follow its task", "Task::under(owner.into(), parent.ok_or(Refusal::Malformed)?).map(Some)", "match under {\n                    Some(_) => Task::under(owner.into(), parent.ok_or(Refusal::Malformed)?),\n                    None => Task::new(owner.into()),\n                }\n                .map(Some)"),
    ("L", "delegation stop: the end of one grant stops its siblings", "held.allows() && may(held)", "may(held)"),
    ("L", "delegation stop: anybody stops it", "held.allows() && may(held)", "{\n            let _ = &may;\n            held.allows()\n        }"),
    ("G", "delegation close: waits before it stops", "        host.sever(handle, |held| held.owner.as_ref() == owner);\n", ""),
    ("G", "delegation surrender: waits before it stops", "        host.sever(handle, |held| held.worker.as_ref() == worker);\n", ""),
    ("H", "delegation end: does not wait for a grant's write", "held.map(|serial| self.branch(serial)).unwrap_or_default()", "held.into_iter().collect()"),
    ("H", "delegation end: confirmed while a grant's write may land", "self.confirmed(&self.branch(serial))", "self.confirmed(&HashSet::from([serial]))"),
    ("H", "delegation task end: leaves what is below an allowance open", "if !held.task().is_some_and(|own| own.within(task)) {", "if held.above().is_some() || !held.task().is_some_and(|own| own.within(task)) {"),
    ("H", "delegation close: leaves its grants open", "            self.fell(serial, owner, now);\n        }\n        self.confirmed", "            let _ = now;\n        }\n        self.confirmed"),
    ("H", "delegation surrender: leaves its grants open", "self.fell(serial, worker, now);", "let _ = (serial, now);"),
    ("H", "delegation resume: an expiry leaves its grants open", "                self.fell(serial, owner, now);\n", "                let _ = serial;\n"),
    ("H", "delegation suspend: an expiry leaves its grants open", "            self.fell(serial, actor, now);\n", "            let _ = serial;\n"),
    ("L", "delegation end: reaches one level", "branch.contains(&above)", "above == serial"),
    ("L", "delegation end: ends every grant", "if branch.contains(&own) && open(held.state) {", "if open(held.state) {"),
    ("L", "delegation end: ends a grant twice", "if branch.contains(&own) && open(held.state) {", "if branch.contains(&own) {"),
    ("L", "delegation end: a lapsed grant does not expire", "held.state = if now >= held.deadline {", "held.state = if false {"),
    ("L", "delegation end: not recorded", "                let ended = event(Some(held), principal, name(held.state), APPROVED, Some(now));\n                self.audit.owe(ended);\n", "                let _ = principal;\n"),
    ("L", "delegation list: any owner's grants", ".filter(|held| held.owner.as_ref() == owner);", ".filter(|held| held.owner.as_ref() == owner || true);"),
    ("H", "delegation record: leaves out the allowance", "upstream: held.and_then(|held| held.upstream().cloned()),", "upstream: None,"),
    ("B", "binding record: leaves out the allowance", '        (intern!(py, "upstream"), &event.upstream),\n', ""),
]


def run(command, limit, **env):
    """The exit code and output, or no code when it ran past `limit` seconds and was stopped."""
    process = subprocess.Popen(command, cwd=COPY, env={**os.environ, **env}, text=True, start_new_session=True,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        output = process.communicate(timeout=limit)[0]
        return process.returncode, output
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        return None, process.communicate()[0]


def named(code, failed, running):
    if code is None:
        return f"hang: {(running or failed or ['?'])[-1]}"
    more = f" (+{len(failed) - 1})" if len(failed) > 1 else ""
    return (failed[0] + more if failed else "crash") if code else None


def unit(manifest):
    code, output = run(["cargo", "test", "-j2", "--manifest-path", manifest, "--locked", "--offline"], 240,
                       CARGO_TARGET_DIR=str(TARGET / "unit"))
    if "could not compile" in output:
        return "DOES NOT COMPILE " + output[-1200:]
    assert not changed or "Compiling" in output, "The change was not built"
    failed = sorted(set(re.findall(r"^test (\S+) \.\.\. FAILED", output, re.M)))
    return named(code, failed, re.findall(r"^test (\S+) has been running for over", output, re.M))


def binding(cases=()):
    env = {"CARGO_TARGET_DIR": str(TARGET / "ext"), "PYO3_BUILD_EXTENSION_MODULE": "1", "PYO3_PYTHON": PYTHON}
    if sys.platform == "darwin":
        env["RUSTFLAGS"] = "-C link-arg=-undefined -C link-arg=dynamic_lookup"
    build = ["cargo", "build", "-j2", "--manifest-path", "rust/python/Cargo.toml", "--release", "--locked", "--offline"]
    code, output = run(build, 1800, **env)
    if code:
        return "DOES NOT COMPILE " + output[-1200:]
    assert not changed or "Compiling" in output, "The change was not built"
    built = [path for path in (TARGET / "ext/release").glob("lib_ephemeral_authorization.*") if path.suffix in (".dylib", ".so")]
    extension = COPY / "ext"
    extension.mkdir(exist_ok=True)
    (extension / "_ephemeral_authorization.so").unlink(missing_ok=True)  # A new file, so the loader takes the new code.
    shutil.copy(built[0], extension / "_ephemeral_authorization.so")
    path = {"PYTHONPATH": f"{extension}:{COPY / 'src'}:{COPY}:{COPY / 'tests'}"}
    where = run([PYTHON, "-B", "-c", "import _ephemeral_authorization as m; print(m.__file__)"], 60, **path)[1]
    assert where.strip() == str(extension / "_ephemeral_authorization.so"), where
    only = [argument for case in cases for argument in ("-k", case)] or ["-f"]
    code, output = run([PYTHON, "-B", "-m", "unittest", "-v", *only, "rust_binding_suite"], 420, **path)
    ran = re.search(r"^Ran (\d+) ", output, re.M)
    if cases and (not ran or int(ran[1]) < len(cases)):
        return "NO SUCH CASE"
    failed = [f"{case.split('.')[-2]}.{test}" for test, case in re.findall(r"^(?:FAIL|ERROR): (\w+) \(([\w.]+)\)", output, re.M)]
    if cases and code and failed:
        return ", ".join(dict.fromkeys(failed))
    return named(code, failed, re.findall(r"^(\w+) \([\w.]+\)", output, re.M)[-1:])


def check(file, cases=()):
    """The first check that fails, or `None`."""
    stages = [("evaluator", lambda: unit("rust/Cargo.toml"))] * (file == "E")
    stages += [("host", lambda: unit("rust/host/Cargo.toml"))] * (file != "B")
    stages += [("binding", binding)] * ("--unit" not in sys.argv)
    for stage, test in [("binding", lambda: binding(cases))] if cases else stages:
        if failed := test():
            return f"{stage}: {failed}"


if __name__ == "__main__":
    COPY = Path(sys.argv[1]).resolve()
    assert ROOT not in (COPY, *COPY.parents), "The copy must be outside this checkout"
    TARGET = Path(os.environ.get("GUARDS_TARGET", f"{COPY}-target")).resolve()
    PYTHON = os.environ.get("GUARDS_PYTHON", sys.executable)
    skip = shutil.ignore_patterns(".git", "target", "node_modules", ".venv", "ext", "__pycache__")
    # A fresh timestamp on every file, so Cargo never takes an earlier changed build for this one.
    shutil.copytree(ROOT, COPY, ignore=skip, dirs_exist_ok=True, copy_function=shutil.copy)
    sources = {file: (ROOT / path).read_text() for file, path in FILES.items()}
    wrong = [name for file, name, old, new in GUARDS if sources[file].count(old) != 1 or old == new]
    assert not wrong and len({name for _, name, _, _ in GUARDS}) == len(GUARDS), wrong
    wanted = dict(name.partition("=")[::2] for name in sys.argv[2:] if name != "--unit")
    chosen = [guard for guard in GUARDS if not wanted or guard[1] in wanted]
    assert len(chosen) == len(wanted or GUARDS), "Unknown guard"
    if "--unit" in sys.argv:  # No unit test runs the binding.
        chosen = [guard for guard in chosen if guard[0] != "B"]
    changed = False
    cases = {name: case.split(",") for name, case in wanted.items() if case}
    broken = check(min((file for file, *_ in chosen), key="EHAWKGTCDPLB".index), sorted({case for listed in cases.values() for case in listed}))
    assert broken is None, f"The unchanged copy fails: {broken}"
    changed = True
    short = lambda text: " ".join(text.split())[:90] or "(removed)"
    for file, name, old, new in chosen:
        source, started = sources[file], time.time()
        (COPY / FILES[file]).write_text(source.replace(old, new))
        try:
            noticed = check(file, cases.get(name, ())) or ("survived the unit tests" if "--unit" in sys.argv else "SURVIVED")
        finally:
            (COPY / FILES[file]).write_text(source)
        line = source[: source.index(old)].count("\n") + 1
        took = f"{time.time() - started:.0f}"
        print(name, f"{FILES[file]}:{line}", f"{short(old)} => {short(new)}", " ".join(noticed.split()), took, sep="\t", flush=True)
