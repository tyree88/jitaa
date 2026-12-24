//! Messages between workers, which only the trusted host carries. Talking gives no other access.
//! Every change needs `&mut Conversations`, and a decision and its record are one call, as for `Host`.

#[cfg(test)]
mod tests;

use crate::audit::{Audit, Log, APPROVED};
use crate::{random_hex, valid_alias, Refusal};
use std::collections::{HashMap, HashSet, VecDeque};

/// Bytes of one message's JSON encoding, so a reply always fits one transport frame.
const LIMIT: usize = 2000;
/// What `Conversation::live` answers until the conversation ends.
const LIVE: [&str; 2] = [APPROVED, "not_accepted"];

type Three = (String, String, String);

/// What an owner permits, or what policy lets the sender open on its own.
#[derive(Debug, Clone, PartialEq)]
pub struct Terms {
    pub owner: String,
    /// The only one who asks.
    pub sender: String,
    /// The only one who replies.
    pub recipient: String,
    pub purpose: String,
    /// Seconds.
    pub duration: i64,
    pub questions: i64,
    pub replies: i64,
}

impl Terms {
    fn bounded(&self) -> bool {
        [&self.owner, &self.sender, &self.recipient, &self.purpose]
            .into_iter()
            .all(|name| valid_alias(name))
            && (1..=300).contains(&self.duration)
            && (1..=10).contains(&self.questions)
            && (0..=10).contains(&self.replies)
    }

    /// The scope that organizational policy names.
    fn scope(&self) -> Three {
        (
            self.owner.clone(),
            self.sender.clone(),
            self.recipient.clone(),
        )
    }

    /// One preapproval, and one live conversation under it, for each of these.
    fn key(&self) -> Three {
        (
            self.sender.clone(),
            self.recipient.clone(),
            self.purpose.clone(),
        )
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Stage {
    /// Opened under a preapproval. The recipient has not accepted yet.
    Invited,
    Open,
    Closed,
    Expired,
}

struct Conversation {
    task: Option<crate::Task>,
    /// Who takes part now, and how many questions and replies are left.
    terms: Terms,
    deadline: f64,
    /// Delivered questions not yet answered.
    asked: i64,
    stage: Stage,
    /// The preapproval a worker opened it under. `None` when an owner permitted it.
    preapproval: Option<Terms>,
    /// Kept back at a handoff until the owner discloses them.
    held: Vec<Message>,
    /// The order of issue.
    serial: u64,
}

impl Conversation {
    fn includes(&self, worker: &str) -> bool {
        worker == self.terms.sender || worker == self.terms.recipient
    }

    /// "approved", or why no message may pass now. A lapse found here is final, even if the clock steps back.
    fn live(&mut self, now: Option<f64>) -> &'static str {
        if self.task.as_ref().is_some_and(|task| !task.live()) {
            return "closed";
        }
        if matches!(self.stage, Stage::Invited | Stage::Open) {
            match usable(now) {
                None => return "invalid_time",
                Some(now) if now >= self.deadline => self.stage = Stage::Expired,
                Some(_) => {}
            }
        }
        match self.stage {
            Stage::Invited => "not_accepted",
            Stage::Open => APPROVED,
            Stage::Closed => "closed",
            Stage::Expired => "expired",
        }
    }
}

#[derive(Default)]
struct Policy {
    /// (owner, sender, recipient) the organization lets an owner permit.
    scopes: HashSet<Three>,
    preapproved: HashMap<Three, Terms>,
}

impl Policy {
    /// "approved", or why policy no longer lets the current pair talk. A handoff may have changed the pair. A
    /// conversation opened under a preapproval also lasts only while that stands.
    fn verdict(&self, held: &Conversation) -> &'static str {
        let entry = held.preapproval.as_ref();
        let stands = entry.is_none_or(|entry| {
            self.preapproved.get(&entry.key()) == Some(entry)
                && self.scopes.contains(&entry.scope())
        });
        match entry {
            _ if stands && self.scopes.contains(&held.terms.scope()) => APPROVED,
            Some(_) => "not_preapproved",
            None => "not_permitted",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Question,
    Reply,
    /// Its text is the purpose.
    Invitation,
}

/// No `Debug`: the text goes to its reader alone.
pub struct Message {
    pub conversation: String,
    pub kind: Kind,
    pub sender: String,
    pub text: String,
}

/// One restricted record of a decision. It never holds message text.
#[derive(Debug, Clone, PartialEq)]
pub struct Exchange {
    /// The reading that decided it, or `None` when there was no usable one.
    pub time: Option<f64>,
    /// A conversation this host knows. An unknown reference is never copied.
    pub conversation: Option<String>,
    pub principal: Option<String>,
    pub phase: &'static str,
    /// "approved", or why it was not.
    pub reason: &'static str,
    /// What a new conversation allows, and its deadline.
    pub opened: Option<(Terms, f64)>,
    /// Undelivered messages dropped by this decision.
    pub withheld: Option<usize>,
    /// (previous, replacement) of a handoff.
    pub moved: Option<(String, String)>,
}

pub struct Conversations {
    audit: Audit<Exchange>,
    policy: Policy,
    conversations: HashMap<String, Conversation>,
    issued: u64,
    /// The last conversation opened under each preapproval.
    open: HashMap<Three, String>,
    inbox: HashMap<String, VecDeque<Message>>,
    /// Executions cleared to retire. They take no new place.
    retired: HashSet<String>,
}

impl Conversations {
    pub fn new(log: Log<Exchange>) -> Self {
        Conversations {
            audit: Audit::new(log),
            policy: Policy::default(),
            conversations: HashMap::new(),
            issued: 0,
            open: HashMap::new(),
            inbox: HashMap::new(),
            retired: HashSet::new(),
        }
    }

    /// Replace who may talk, given as (owner, sender, recipient). It counts at the next send and delivery.
    pub fn allow(&mut self, scopes: impl IntoIterator<Item = (String, String, String)>) {
        self.policy.scopes = scopes.into_iter().collect();
    }

    /// Replace what senders may open on their own. Two entries for one key would be ambiguous.
    pub fn preapprove(&mut self, entries: Vec<Terms>) -> Result<(), Refusal> {
        let mut preapproved = HashMap::new();
        for entry in entries {
            if !entry.bounded()
                || entry.sender == entry.recipient
                || preapproved.insert(entry.key(), entry).is_some()
            {
                return Err(Refusal::Malformed);
            }
        }
        self.policy.preapproved = preapproved;
        Ok(())
    }

    /// How many conversations and undelivered messages it holds.
    pub fn sizes(&self) -> (usize, usize) {
        let held = self.conversations.values().map(|c| c.held.len());
        let queued = self.inbox.values().map(VecDeque::len);
        (self.conversations.len(), held.chain(queued).sum())
    }

    /// An owner opens one bounded, directed conversation that policy allows. Returns its reference.
    pub fn permit(&mut self, terms: Terms, now: Option<f64>) -> Result<String, Refusal> {
        self.permit_in(terms, None, now)
    }

    /// A task can shorten a permission, never supply it.
    pub fn permit_in(
        &mut self,
        terms: Terms,
        task: Option<crate::Task>,
        now: Option<f64>,
    ) -> Result<String, Refusal> {
        if !terms.bounded() {
            return Err(Refusal::Malformed);
        }
        let time = usable(now).ok_or(Refusal::InvalidTime)?;
        if !self.policy.scopes.contains(&terms.scope())
            || terms.sender == terms.recipient
            || self.retiring(&terms)
        {
            return Err(self.denied(None, &terms.owner, "permit", "not_permitted", now));
        }
        if let Some(scope) = task.as_ref().filter(|task| !task.admits(&terms.owner)) {
            let reason = if scope.live() {
                "not_permitted"
            } else {
                "closed"
            };
            return Err(self.denied(None, &terms.owner, "permit", reason, now));
        }
        let event = self.event(None, &terms.owner, "permit", APPROVED, now);
        let reference = self.begin(event, terms, Stage::Open, time)?;
        // Still under the same exclusive borrow. Invitations remain independent.
        let held = self
            .conversations
            .get_mut(&reference)
            .ok_or(Refusal::Unavailable)?;
        held.task = task;
        Ok(reference)
    }

    /// Its owner ends a conversation at once and drops its undelivered messages. `Unconfirmed` means that it ended
    /// and its record is still owed: revoke it again to write it.
    pub fn revoke(
        &mut self,
        owner: &str,
        reference: &str,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        if !self.owned(owner, reference) {
            return Err(self.denied(Some(reference), owner, "revoke", "not_owner", now));
        }
        self.end(reference, owner, "revoke", now);
        let settled = self.audit.settled();
        settled.then_some(()).ok_or(Refusal::Unconfirmed)
    }

    /// The host's check before a planned retirement: true only when the worker is in no live conversation and no
    /// message waits for it or for its place. A message left in a lapsed conversation counts until its owner
    /// revokes that. Once cleared, the worker takes no new place, so nothing reaches it before its exit.
    pub fn retire(&mut self, worker: &str, now: Option<f64>) -> bool {
        let waiting = self.inbox.get(worker).is_some_and(|q| !q.is_empty());
        if usable(now).is_none() || waiting {
            return false;
        }
        let mut places: Vec<_> = self.conversations.values_mut().collect();
        places.retain(|held| held.includes(worker));
        // In order of issue, so which lapses this call makes final never depends on a hash.
        places.sort_by_key(|held| held.serial);
        if places
            .into_iter()
            .any(|held| !held.held.is_empty() || LIVE.contains(&held.live(now)))
        {
            return false;
        }
        self.retired.insert(worker.into());
        true
    }

    /// The owner moves one participant's place to `replacement`, the execution its channel proves now. The deadline
    /// and the counts stay. Waiting messages are held for a fresh decision, and nothing else carries over.
    pub fn handoff(
        &mut self,
        owner: &str,
        reference: &str,
        previous: &str,
        replacement: Option<&str>,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        let held = self.conversations.get_mut(reference);
        let decided = match held.filter(|held| held.terms.owner == owner) {
            None => Err("not_owner"),
            Some(held) if !held.includes(previous) => Err("not_participant"),
            Some(held) => match (held.live(now), replacement) {
                (live, _) if !LIVE.contains(&live) => Err(live),
                (_, None) => Err("unverified"),
                (_, Some(replacement)) if self.retired.contains(replacement) => Err("retired"),
                (_, Some(replacement)) => {
                    let mut terms = held.terms.clone();
                    let place = if previous == terms.sender {
                        &mut terms.sender
                    } else {
                        &mut terms.recipient
                    };
                    *place = replacement.into();
                    let permitted = replacement != previous
                        && terms.sender != terms.recipient
                        && self.policy.scopes.contains(&terms.scope());
                    permitted
                        .then_some((terms, replacement))
                        .ok_or("not_permitted")
                }
            },
        };
        let (terms, replacement) = decided
            .map_err(|reason| self.denied(Some(reference), owner, "handoff", reason, now))?;
        self.recorded(&Exchange {
            moved: Some((previous.into(), replacement.into())),
            ..self.event(Some(reference), owner, "handoff", APPROVED, now)
        })?;
        let Some(held) = self.conversations.get_mut(reference) else {
            return Err(Refusal::NotPermitted);
        };
        if previous == held.terms.recipient {
            held.asked = 0; // The replacement may answer only questions it is shown.
        }
        held.terms = terms;
        if let Some(queue) = self.inbox.get_mut(previous) {
            let (moved, kept): (Vec<_>, _) = queue
                .drain(..)
                .partition(|message| message.conversation == reference);
            held.held.extend(moved);
            *queue = kept.into();
        }
        Ok(())
    }

    /// The owner's fresh decision to deliver held messages to the current participants.
    pub fn disclose(
        &mut self,
        owner: &str,
        reference: &str,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        let held = self.conversations.get_mut(reference);
        let reason = match held.filter(|held| held.terms.owner == owner) {
            None => "not_owner",
            Some(held) if held.held.is_empty() => "nothing_held",
            Some(held) => match held.live(now) {
                live if LIVE.contains(&live) => self.policy.verdict(held),
                ended => ended,
            },
        };
        if reason != APPROVED {
            return Err(self.denied(Some(reference), owner, "disclose", reason, now));
        }
        self.recorded(&self.event(Some(reference), owner, "disclose", APPROVED, now))?;
        if let Some(held) = self.conversations.get_mut(reference) {
            for message in held.held.drain(..) {
                let reader = match message.kind {
                    Kind::Reply => &held.terms.sender,
                    Kind::Question | Kind::Invitation => &held.terms.recipient,
                };
                let queue = self.inbox.entry(reader.clone()).or_default();
                queue.push_back(message);
            }
        }
        Ok(())
    }

    /// A sender opens a conversation that policy preapproves. The message is (recipient, purpose). Returns the
    /// reference. It waits for the recipient, who learns of it like of any message.
    ///
    /// For this and every other worker's call, `worker` is what its channel proved and `message` what it sent. Pass
    /// `None` for a channel that proves nobody and for a message that does not have these fields.
    pub fn invite(
        &mut self,
        worker: Option<&str>,
        message: Option<(&str, &str)>,
        now: Option<f64>,
    ) -> Result<String, Refusal> {
        let formed = message.filter(|(to, purpose)| valid_alias(to) && valid_alias(purpose));
        let (worker, (recipient, purpose)) = self.admit("invite", worker, formed, now)?;
        let key = (worker.into(), recipient.into(), purpose.into());
        let entry = self.policy.preapproved.get(&key);
        let entry = entry.filter(|entry| self.policy.scopes.contains(&entry.scope()));
        let before = self.open.get(&key).cloned();
        let decided = match (usable(now), entry.cloned()) {
            (None, _) => Err("invalid_time"),
            (_, None) => Err("not_preapproved"),
            (_, Some(entry)) if self.retiring(&entry) => Err("retired"),
            _ if before
                .as_ref()
                .and_then(|last| self.conversations.get_mut(last))
                .is_some_and(|last| LIVE.contains(&last.live(now))) =>
            {
                Err("already_open")
            }
            (Some(time), Some(entry)) => Ok((time, entry)),
        };
        let (time, entry) =
            decided.map_err(|reason| self.denied(None, worker, "invite", reason, now))?;
        // The ended conversation this one replaces is forgotten. Its undelivered messages stay on the record.
        let withheld = before.as_ref().map_or(0, |last| self.waiting(last));
        let event = Exchange {
            withheld: Some(withheld),
            ..self.event(None, worker, "invite", APPROVED, now)
        };
        let reference = self.begin(event, entry, Stage::Invited, time)?;
        if let Some(last) = before {
            self.discard(&last);
            self.conversations.remove(&last);
        }
        self.open.insert(key, reference.clone());
        self.send(recipient, &reference, Kind::Invitation, worker, purpose);
        Ok(reference)
    }

    /// The invited recipient opens the conversation. Accepting twice or after it ended is refused.
    pub fn accept(
        &mut self,
        worker: Option<&str>,
        reference: Option<&str>,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        let formed = reference.filter(|reference| well_formed(reference));
        let (worker, reference) = self.admit("accept", worker, formed, now)?;
        let reason = match self.conversations.get_mut(reference) {
            None => "unknown_conversation",
            Some(held) if worker != held.terms.recipient || held.stage == Stage::Open => {
                "not_invited"
            }
            Some(held) => match held.live(now) {
                "not_accepted" => self.policy.verdict(held),
                ended => ended,
            },
        };
        if reason != APPROVED {
            return Err(self.denied(Some(reference), worker, "accept", reason, now));
        }
        self.recorded(&self.event(Some(reference), worker, "accept", APPROVED, now))?;
        if let Some(held) = self.conversations.get_mut(reference) {
            held.stage = Stage::Open;
        }
        // Accepting answers the invitation, so it is no longer delivered.
        if let Some(queue) = self.inbox.get_mut(worker) {
            queue.retain(|m| m.conversation != reference || m.kind != Kind::Invitation);
        }
        Ok(())
    }

    /// Either participant declines or ends a conversation that no owner permitted. Its undelivered messages are
    /// dropped. It ends even when its record is still owed.
    pub fn leave(
        &mut self,
        worker: Option<&str>,
        reference: Option<&str>,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        let formed = reference.filter(|reference| well_formed(reference));
        let (worker, reference) = self.admit("leave", worker, formed, now)?;
        let refused = match self.conversations.get(reference) {
            None => Some("unknown_conversation"),
            Some(held) if !held.includes(worker) => Some("not_participant"),
            Some(held) if held.preapproval.is_none() => Some("owner_permitted"),
            Some(_) => None,
        };
        if let Some(reason) = refused {
            return Err(self.denied(Some(reference), worker, "leave", reason, now));
        }
        let ended = self.end(reference, worker, "leave", now);
        ended.then_some(()).ok_or(Refusal::NotPermitted)
    }

    /// The sender asks one question. The message is (reference, text). It is checked again before delivery.
    pub fn ask(
        &mut self,
        worker: Option<&str>,
        message: Option<(&str, &str)>,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        self.say("ask", Kind::Question, worker, message, now)
    }

    /// The recipient answers a delivered question. The message is (reference, text).
    pub fn reply(
        &mut self,
        worker: Option<&str>,
        message: Option<(&str, &str)>,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        self.say("reply", Kind::Reply, worker, message, now)
    }

    fn say(
        &mut self,
        phase: &'static str,
        kind: Kind,
        worker: Option<&str>,
        message: Option<(&str, &str)>,
        now: Option<f64>,
    ) -> Result<(), Refusal> {
        let formed = message.filter(|(reference, text)| {
            well_formed(reference) && (1..=LIMIT).contains(&encoded(text))
        });
        let (worker, (reference, text)) = self.admit(phase, worker, formed, now)?;
        let reason = self.check(reference, worker, kind, now);
        if reason != APPROVED {
            return Err(self.denied(Some(reference), worker, phase, reason, now));
        }
        self.recorded(&self.event(Some(reference), worker, phase, APPROVED, now))?;
        let Some(held) = self.conversations.get_mut(reference) else {
            return Err(Refusal::NotPermitted);
        };
        let reader = if kind == Kind::Question {
            held.terms.questions -= 1;
            held.terms.recipient.clone()
        } else {
            held.terms.replies -= 1;
            held.asked -= 1;
            held.terms.sender.clone()
        };
        self.send(&reader, reference, kind, worker, text);
        Ok(())
    }

    fn check(
        &mut self,
        reference: &str,
        worker: &str,
        kind: Kind,
        now: Option<f64>,
    ) -> &'static str {
        let Some(held) = self.conversations.get_mut(reference) else {
            return "unknown_conversation";
        };
        if !held.includes(worker) {
            return "not_participant";
        }
        let (speaker, left) = match kind {
            Kind::Question => (&held.terms.sender, held.terms.questions),
            _ => (&held.terms.recipient, held.terms.replies),
        };
        if worker != speaker {
            return "wrong_direction";
        }
        match held.live(now) {
            APPROVED => {}
            ended => return ended,
        }
        match self.policy.verdict(held) {
            APPROVED if left < 1 => "exhausted",
            APPROVED if kind == Kind::Reply && held.asked < 1 => "nothing_to_answer",
            verdict => verdict,
        }
    }

    /// Deliver this worker's next message whose conversation still allows it, and drop the others before it. The
    /// record of each comes first, so a refused one takes nothing out. `formed` says that its message was empty.
    pub fn receive(
        &mut self,
        worker: Option<&str>,
        formed: bool,
        now: Option<f64>,
    ) -> Result<Option<Message>, Refusal> {
        let (worker, ()) = self.admit("receive", worker, formed.then_some(()), now)?;
        if usable(now).is_none() {
            return Err(self.denied(None, worker, "receive", "invalid_time", now));
        }
        while let Some(next) = self.inbox.get(worker).and_then(VecDeque::front) {
            let (reference, kind) = (next.conversation.clone(), next.kind);
            let reason = match self.conversations.get_mut(&reference) {
                None => "unknown_conversation",
                Some(held) => match held.live(now) {
                    APPROVED => self.policy.verdict(held),
                    // An invitation is delivered while it waits for an answer.
                    "not_accepted" if kind == Kind::Invitation => self.policy.verdict(held),
                    ended => ended,
                },
            };
            self.recorded(&self.event(Some(&reference), worker, "deliver", reason, now))?;
            let message = self.inbox.get_mut(worker).and_then(VecDeque::pop_front);
            if reason == APPROVED {
                if let Some(held) = self.conversations.get_mut(&reference) {
                    held.asked += i64::from(kind == Kind::Question);
                }
                return Ok(message);
            }
        }
        Ok(None)
    }

    /// The caller and its message, or the record of why neither counts.
    fn admit<'a, T>(
        &mut self,
        phase: &'static str,
        worker: Option<&'a str>,
        message: Option<T>,
        now: Option<f64>,
    ) -> Result<(&'a str, T), Refusal> {
        let Some(worker) = worker else {
            return Err(self.denied(None, "", phase, "unverified", now));
        };
        message
            .map(|message| (worker, message))
            .ok_or_else(|| self.denied(None, worker, phase, "malformed_request", now))
    }

    /// Record what a new conversation allows, then start it. Without its record there is none.
    fn begin(
        &mut self,
        event: Exchange,
        terms: Terms,
        stage: Stage,
        now: f64,
    ) -> Result<String, Refusal> {
        let reference = random_hex::<12>()?;
        let deadline = now + terms.duration as f64;
        self.recorded(&Exchange {
            conversation: Some(reference.clone()),
            opened: Some((terms.clone(), deadline)),
            ..event
        })?;
        self.issued += 1;
        let conversation = Conversation {
            task: None,
            deadline,
            asked: 0,
            stage,
            preapproval: (stage == Stage::Invited).then(|| terms.clone()),
            terms,
            held: Vec::new(),
            serial: self.issued,
        };
        self.conversations.insert(reference.clone(), conversation);
        Ok(reference)
    }

    /// End a conversation and drop its undelivered messages. False if it had ended before. It only takes away, so
    /// neither a broken clock nor a refused record stops it.
    fn end(&mut self, reference: &str, actor: &str, phase: &'static str, now: Option<f64>) -> bool {
        let withheld = self.waiting(reference);
        let mut ended = false;
        if let Some(held) = self.conversations.get_mut(reference) {
            ended = !matches!(held.live(now), "closed" | "expired");
            if ended {
                held.stage = Stage::Closed;
            }
        }
        self.discard(reference);
        let reason = if ended { APPROVED } else { "already_ended" };
        let event = Exchange {
            withheld: Some(withheld),
            ..self.event(Some(reference), actor, phase, reason, now)
        };
        if ended || withheld > 0 {
            self.audit.owe(event);
            self.audit.settled();
        } else {
            self.audit.written(&event);
        }
        ended
    }

    /// Undelivered messages of one conversation, queued or held.
    fn waiting(&self, reference: &str) -> usize {
        let held = self.conversations.get(reference);
        let queued = self.inbox.values().flatten();
        held.map_or(0, |held| held.held.len())
            + queued.filter(|m| m.conversation == reference).count()
    }

    fn discard(&mut self, reference: &str) {
        if let Some(held) = self.conversations.get_mut(reference) {
            held.held.clear();
        }
        for queue in self.inbox.values_mut() {
            queue.retain(|message| message.conversation != reference);
        }
    }

    fn send(&mut self, reader: &str, reference: &str, kind: Kind, sender: &str, text: &str) {
        let queue = self.inbox.entry(reader.into()).or_default();
        queue.push_back(Message {
            conversation: reference.into(),
            kind,
            sender: sender.into(),
            text: text.into(),
        });
    }

    fn owned(&self, owner: &str, reference: &str) -> bool {
        let held = self.conversations.get(reference);
        held.is_some_and(|held| held.terms.owner == owner)
    }

    fn retiring(&self, terms: &Terms) -> bool {
        self.retired.contains(&terms.sender) || self.retired.contains(&terms.recipient)
    }

    fn event(
        &self,
        reference: Option<&str>,
        principal: &str,
        phase: &'static str,
        reason: &'static str,
        now: Option<f64>,
    ) -> Exchange {
        let known = reference.filter(|reference| self.conversations.contains_key(*reference));
        Exchange {
            time: usable(now),
            conversation: known.map(Into::into),
            principal: (!principal.is_empty()).then(|| principal.into()),
            phase,
            reason,
            opened: None,
            withheld: None,
            moved: None,
        }
    }

    /// Record a denial. It holds whether or not the log takes it.
    fn denied(
        &mut self,
        reference: Option<&str>,
        principal: &str,
        phase: &'static str,
        reason: &'static str,
        now: Option<f64>,
    ) -> Refusal {
        let event = self.event(reference, principal, phase, reason, now);
        self.audit.written(&event);
        Refusal::NotPermitted
    }

    /// Write the record of something that needs it first.
    fn recorded(&mut self, event: &Exchange) -> Result<(), Refusal> {
        let written = self.audit.written(event);
        written.then_some(()).ok_or(Refusal::Unrecorded)
    }
}

/// A reading that can date a decision. From 2^53 a float skips whole seconds, so a deadline could round late.
fn usable(now: Option<f64>) -> Option<f64> {
    now.filter(|now| now.abs() < 9_007_199_254_740_992.0)
}

/// Whether this looks like a reference this host could have issued.
fn well_formed(reference: &str) -> bool {
    let hex = |b| matches!(b, b'0'..=b'9' | b'a'..=b'f');
    reference.len() == 24 && reference.bytes().all(hex)
}

/// Bytes of this text in ASCII JSON, without its quotes. Python's `json.dumps` writes the same.
fn encoded(text: &str) -> usize {
    let bytes = |c: char| match c {
        '"' | '\\' | '\n' | '\r' | '\t' | '\u{8}' | '\u{c}' => 2,
        ' '..='~' => 1,
        _ => 6 * c.len_utf16(),
    };
    text.chars().map(bytes).sum()
}
