//! One host shared by every channel. A worker's channel can only ask for a read, which the host's gate runs from
//! proof to release. Everything an owner decides arrives on the supervisor's channel.

use crate::json::{Fields, Json};
use crate::lock;
use crate::provider::Provider;
use crate::wire::{agree, end, fields, frame, send, Frame, WORKER_FRAME};
use ephemeral_host::{
    name, valid_alias, Ending, Event, Gate, Host, Narrowing, Refusal, Request, State, Task,
    Unavailable, Worker, Workers,
};
use std::cell::Cell;
use std::collections::HashMap;
use std::io::{self, BufReader, ErrorKind, Read};
use std::os::unix::net::UnixStream;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

/// Events in one `log` reply.
const PAGE: usize = 100;
const MALFORMED: &str = "malformed";
/// Frames outside the protocol that one channel may send. Their records name nobody, so the last one ends it.
const REFUSALS: u32 = 32;
/// This service serves no writes, so an ending has none to wait for.
const PATIENCE: Duration = Duration::ZERO;

/// The process at the other end of one inherited socket.
struct Peer(Arc<UnixStream>);

impl Worker for Peer {
    type Channel = Arc<UnixStream>;
    /// The socket is the instance. A replacement gets another socket and another alias, so nothing here has a
    /// name or a text that two instances could share.
    type Instance = ();

    fn instance(&self) -> Result<(), Unavailable> {
        Ok(())
    }

    fn is(&self, (): &()) -> Result<bool, Unavailable> {
        Ok(true)
    }

    fn proves(&self, channel: &Self::Channel) -> Result<bool, Unavailable> {
        Ok(Arc::ptr_eq(&self.0, channel))
    }
}

impl Drop for Peer {
    /// The channel ends with its binding.
    fn drop(&mut self) {
        end(&self.0);
    }
}

pub struct Service {
    gate: Gate,
    workers: Workers<Peer>,
    // shortcut: the log lives in memory and dies with the process, move it when the Rust host gets a store.
    log: Arc<Mutex<Vec<Event>>>,
    /// (worker, handle) and the last released request with the finding it supports. Used once.
    evidence: Mutex<HashMap<(String, String), (String, bool)>>,
    /// Every task by its reference, also when it has ended, so that its owner can ask again.
    // shortcut: a task stays until the process ends, prune them when one service runs for long.
    tasks: Mutex<HashMap<String, Task>>,
    provider: Provider,
    start: Instant,
}

impl Service {
    /// The organization's policy comes from the supervisor's first frame, all of it stated.
    pub fn open(policy: &mut Fields, channels: &mut HashMap<u32, UnixStream>) -> Option<Arc<Self>> {
        let log = Arc::new(Mutex::new(Vec::new()));
        let written = log.clone();
        let keep = move |event: &Event| {
            lock(&written).push(event.clone());
            true
        };
        let permissions = triples(policy.list("permissions")?)?;
        let mut host = Host::new(permissions, Box::new(keep));
        // The host refuses what the in-process authority refuses, by the same rule.
        host.govern(triples(policy.list("stewards")?)?).ok()?;
        host.require_review(texts(policy.list("reviewed")?)?).ok()?;
        host.project(&policy.text("field")?).ok()?;
        let provider: u32 = policy.whole("provider")?;
        policy.finish()?;
        let start = Instant::now();
        let clock = move || Some(start.elapsed().as_secs_f64());
        let service = Arc::new(Service {
            gate: Gate::new(host, Box::new(clock)),
            workers: Workers::default(),
            log,
            evidence: Mutex::default(),
            tasks: Mutex::default(),
            provider: Provider::new(channels.remove(&provider)?).ok()?,
            start,
        });
        let listener = service.clone();
        thread::spawn(move || listener.provider.listen());
        Some(service)
    }

    /// Give one channel to a fresh alias. From here on the channel is the worker's identity.
    pub fn bind(
        self: &Arc<Self>,
        alias: String,
        channel: UnixStream,
    ) -> Result<Json, &'static str> {
        let channel = Arc::new(channel);
        // The form that an approval accepts, because the alias becomes the principal of every record.
        if !valid_alias(&alias) {
            return Err(MALFORMED);
        }
        if self.workers.bind(&alias, Peer(channel.clone())) != Ok(true) {
            return Err("alias_used");
        }
        let service = self.clone();
        thread::spawn(move || {
            service.serve(&alias, &channel);
            service.workers.unbind(&alias);
        });
        Ok(Json::object([("bound", Json::Bool(true))]))
    }

    /// Answer one worker, one request at a time, until its channel ends or breaks the framing.
    fn serve(&self, alias: &str, channel: &Arc<UnixStream>) {
        let mut reader = BufReader::new(&**channel);
        let mut agreed = false;
        let mut refusals = 0;
        loop {
            let line = match frame(&mut reader, WORKER_FRAME) {
                Frame::Ended => return,
                Frame::Line(line) if reader.buffer().is_empty() => Some(line),
                _ => None,
            };
            let message = line.as_deref().and_then(fields);
            let reply = match message {
                Some(mut offer) if !agreed => {
                    let version = agree(&mut offer);
                    agreed = version.is_some() && offer.finish().is_some();
                    version.filter(|_| agreed)
                }
                Some(request) => self.answer(alias, channel, request),
                None => None,
            };
            let refused = reply.is_none();
            if refused {
                self.gate.malformed("invoke");
                refusals += 1;
            }
            let sent = send(&**channel, &reply.unwrap_or_else(|| denied(Json::Null)));
            // Without a whole frame or a common version nothing that follows has a known meaning.
            if sent.is_err() || refused && (!agreed || line.is_none() || refusals == REFUSALS) {
                return;
            }
        }
    }

    /// `None` when the request itself does not fit the protocol.
    fn answer(&self, alias: &str, channel: &Arc<UnixStream>, mut request: Fields) -> Option<Json> {
        let serial: u64 = request.whole("serial")?;
        let handle = request.text("handle")?;
        let action = request.text("action")?;
        let resource = request.text("resource")?;
        let task = optional(&mut request, "task").ok()?;
        request.finish()?;
        let serial = Json::number(serial);
        let key = (alias.to_string(), handle.clone());
        lock(&self.evidence).remove(&key);
        let supported = Cell::new(None);
        let released = self.gate.read(
            || match quiet(channel) {
                true => self.workers.verify(channel),
                false => Ok(None),
            },
            || None,
            &handle,
            &action,
            &resource,
            task.as_deref(),
            |resource, id| {
                let (record, finding) = self.provider.lookup(resource, id).ok_or(())?;
                supported.set(finding.map(|finding| (id.to_string(), finding)));
                Ok::<_, ()>(record.all())
            },
        );
        let Ok(result) = released else {
            return Some(denied(serial));
        };
        // Before the reply, so that a supervisor who hears from the worker can already publish.
        if let Some(evidence) = supported.take() {
            lock(&self.evidence).insert(key, evidence);
        }
        let result = ("result", Json::Object(result));
        Some(Json::object([("serial", serial), result]))
    }

    /// One owner command. The supervisor authenticates the owner it names, and only it holds this channel.
    pub fn command(&self, op: &str, mut fields: Fields) -> Result<Json, &'static str> {
        match op {
            "approve" => self.approve(fields),
            "start_task" => {
                let owner = only(fields.text("owner"), &fields)?;
                let (reference, task) = Task::named(owner).map_err(refusal)?;
                lock(&self.tasks).insert(reference.clone(), task);
                Ok(Json::object([("task", Json::Text(reference))]))
            }
            "end_task" => {
                let named = fields.text("owner").zip(fields.text("task"));
                let (owner, reference) = only(named, &fields)?;
                let task = self.task(&reference)?;
                let ended = self.gate.end_task(&owner, &task, PATIENCE);
                ended.map_err(refusal)?;
                Ok(Json::object([("ended", Json::Bool(true))]))
            }
            "retire" => {
                let alias = fields.text("alias");
                only(alias, &fields).map(|alias| {
                    self.workers.unbind(&alias);
                    Json::object([("retired", Json::Bool(true))])
                })
            }
            "cancel" => {
                let named = fields.text("owner").zip(fields.text("handle"));
                let (owner, handle) = only(named, &fields)?;
                let state = self.close(&owner, &handle, Ending::Cancel)?;
                Ok(Json::object([("state", Json::text(name(state)))]))
            }
            "restrict" => {
                let named = fields.text("actor").zip(fields.text("level"));
                let named = named.zip(fields.text("resource"));
                let ((actor, level), resource) = only(named, &fields)?;
                let how = Narrowing::Restrict;
                self.gate
                    .narrow(how, &actor, &level, &resource, PATIENCE)
                    .map_err(refusal)?;
                Ok(Json::object([("restricted", Json::Bool(true))]))
            }
            "review" => {
                let named = fields.text("owner").zip(fields.text("handle"));
                let (owner, handle) = only(named, &fields)?;
                self.gate
                    .timed(|host, now| host.review(&owner, &handle, now))
                    .and_then(|reviewed| reviewed)
                    .map_err(refusal)?;
                Ok(Json::object([("reviewed", Json::Bool(true))]))
            }
            "publish" => self.publish(fields),
            "log" => {
                let after = only(fields.whole::<usize>("after"), &fields)?;
                let log = lock(&self.log);
                let page = log.iter().skip(after).take(PAGE).map(entry).collect();
                Ok(Json::object([("events", Json::List(page))]))
            }
            _ => Err(MALFORMED),
        }
    }

    fn close(&self, owner: &str, handle: &str, how: Ending) -> Result<State, &'static str> {
        let closed = self.gate.close(owner, handle, how, PATIENCE);
        closed.map_err(refusal)
    }

    /// The host decides whether the owner may use it. An unknown reference gets the answer of another owner's task.
    fn task(&self, reference: &str) -> Result<Task, &'static str> {
        let task = lock(&self.tasks).get(reference).cloned();
        task.ok_or("not_permitted")
    }

    fn approve(&self, mut fields: Fields) -> Result<Json, &'static str> {
        let reads = match fields.take("reads") {
            None => None,
            Some(Json::Number(reads)) => Some(reads.parse().map_err(|_| MALFORMED)?),
            Some(_) => return Err(MALFORMED),
        };
        let task = optional(&mut fields, "task")?;
        let owner = fields.text("owner").ok_or(MALFORMED)?;
        let mut text = |name| fields.text(name).ok_or(MALFORMED);
        let request = Request {
            worker: text("worker")?,
            action: text("action")?,
            resource: text("resource")?,
            recipient: text("recipient")?,
            request_key: text("request_key")?,
            duration: fields.whole("duration").ok_or(MALFORMED)?,
            reads,
            capability: None,
            adapter: None,
            effect: None,
        };
        only(Some(()), &fields)?;
        // No write is served here, so none is approved.
        if request.action != "metadata.read" {
            return Err(MALFORMED);
        }
        // Also refuses a retired worker, even for a retry of an old approval.
        if !self.workers.live(&request.worker) {
            return Err("unbound");
        }
        let task = task.map(|reference| self.task(&reference)).transpose()?;
        let approved = self.gate.approve_in(&owner, None, false, request, task);
        let receipt = approved.map_err(refusal)?;
        // The host's clock means nothing to another process, so say how long is left.
        let remaining = (receipt.deadline - self.start.elapsed().as_secs_f64()).max(0.0);
        Ok(Json::object([
            ("handle", Json::Text(receipt.handle)),
            ("reference", Json::Text(receipt.reference)),
            ("remaining", Json::number(remaining)),
        ]))
    }

    /// Publish a finding that the released record supports, and complete its assignment. The host orders the
    /// completion against an ending, so a finding whose access ended first stays unpublished.
    fn publish(&self, mut fields: Fields) -> Result<Json, &'static str> {
        let owner = fields.text("owner").ok_or(MALFORMED)?;
        let worker = fields.text("worker").ok_or(MALFORMED)?;
        let handle = fields.text("handle").ok_or(MALFORMED)?;
        let request = fields.text("request").ok_or(MALFORMED)?;
        let Some(Json::Bool(claim)) = fields.take("claim") else {
            return Err(MALFORMED);
        };
        only(Some(()), &fields)?;
        let key = (worker, handle);
        // Held until the completion is decided, so that no later request of this worker comes between.
        let mut evidence = lock(&self.evidence);
        // First, so that another owner uses nothing up and does not learn whether its claim matched.
        let owns = self.gate.with(|host| host.owns(&owner, &key.1));
        if !owns.map_err(refusal)? {
            return Err("not_permitted");
        }
        // The owner uses the evidence up, also with a wrong claim: its second guess would be right.
        if evidence.remove(&key) != Some((request, claim)) || !self.workers.live(&key.0) {
            return Err("unsupported");
        }
        let state = self.close(&owner, &key.1, Ending::Complete)?;
        Ok(Json::object([
            ("published", Json::Bool(state == State::Completed)),
            ("state", Json::text(name(state))),
        ]))
    }
}

/// The one failure a worker can see.
fn denied(serial: Json) -> Json {
    Json::object([("serial", serial), ("error", Json::text("Access denied"))])
}

/// The peer is still there and has sent nothing out of turn. Either ends the channel, because a reply could
/// then reach nobody or be taken for the answer to another request.
fn quiet(mut channel: &UnixStream) -> bool {
    let probe = channel
        .set_nonblocking(true)
        .and_then(|()| channel.read(&mut [0]));
    let waiting = matches!(probe, Err(error) if error.kind() == ErrorKind::WouldBlock);
    let quiet = channel.set_nonblocking(false).is_ok() && waiting;
    if !quiet {
        end(channel);
    }
    quiet
}

/// These fields and no others.
fn only<T>(value: Option<T>, fields: &Fields) -> Result<T, &'static str> {
    value.filter(|_| fields.finish().is_some()).ok_or(MALFORMED)
}

/// A text that may be left out. A null is refused, so that it is never taken for naming nothing.
fn optional(fields: &mut Fields, name: &str) -> Result<Option<String>, &'static str> {
    match fields.take(name) {
        None => Ok(None),
        Some(Json::Text(text)) => Ok(Some(text)),
        Some(_) => Err(MALFORMED),
    }
}

fn texts(items: Vec<Json>) -> Option<Vec<String>> {
    let text = |item| match item {
        Json::Text(text) => Some(text),
        _ => None,
    };
    items.into_iter().map(text).collect()
}

fn triples(items: Vec<Json>) -> Option<Vec<(String, String, String)>> {
    let triple = |item| {
        let Json::List(parts) = item else { return None };
        let [a, b, c] = texts(parts)?.try_into().ok()?;
        Some((a, b, c))
    };
    items.into_iter().map(triple).collect()
}

fn refusal(refusal: Refusal) -> &'static str {
    match refusal {
        Refusal::Malformed => MALFORMED,
        Refusal::NotPermitted => "not_permitted",
        Refusal::KeyReused => "key_reused",
        Refusal::UnknownCapability => "unknown_capability",
        Refusal::InvalidTime => "invalid_time",
        Refusal::NoRandomness => "no_randomness",
        Refusal::Redefined => "redefined",
        Refusal::Unrecorded => "unrecorded",
        Refusal::Unconfirmed => "unconfirmed",
        Refusal::MayLand => "may_land",
        Refusal::InFlight => "in_flight",
        Refusal::Unavailable => "unavailable",
    }
}

/// The fields of a Python event, under the same names.
fn entry(event: &Event) -> Json {
    let text = |value: &Option<String>| value.as_deref().map_or(Json::Null, Json::text);
    let decision = if event.allowed() { "allow" } else { "deny" };
    Json::object([
        ("time", event.time.map_or(Json::Null, Json::number)),
        ("request_id", Json::text(&event.request_id)),
        ("assignment", text(&event.assignment)),
        ("principal", text(&event.principal)),
        ("worker", text(&event.worker)),
        ("operation", text(&event.operation)),
        ("approved_resource", text(&event.approved_resource)),
        ("requested_resource", text(&event.requested_resource)),
        ("phase", Json::text(event.phase)),
        ("decision", Json::text(decision)),
        ("reason", Json::text(event.reason)),
        ("capability", text(&event.capability)),
        ("adapter", text(&event.adapter)),
        ("requester", text(&event.requester)),
        ("task", text(&event.task)),
    ])
}

/// Take the inherited sockets named on the command line, before anything else is open.
pub fn adopt(names: impl Iterator<Item = String>) -> io::Result<HashMap<u32, UnixStream>> {
    use std::os::fd::FromRawFd;
    use std::os::unix::fs::FileTypeExt;
    let invalid = || io::Error::from(ErrorKind::InvalidInput);
    let mut channels = HashMap::new();
    for name in names {
        let fd: u32 = name.parse().map_err(|_| invalid())?;
        let kind = std::fs::metadata(format!("/dev/fd/{fd}"))?.file_type();
        if fd < 3 || channels.contains_key(&fd) || !kind.is_socket() {
            return Err(invalid());
        }
        let raw = i32::try_from(fd).map_err(|_| invalid())?;
        // SAFETY: the descriptor is an open socket, the parent passed it to this process, and each number is
        // taken once, before any thread or file of our own exists.
        #[allow(unsafe_code)]
        let channel = unsafe { UnixStream::from_raw_fd(raw) };
        channel.set_nonblocking(false)?;
        channels.insert(fd, channel);
    }
    Ok(channels)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `Host::retire` gives `InFlight` while a call that the host admitted has not returned. Every owner command
    /// passes a refusal of the host through `refusal`, and `main` writes its name under `error`, never `result`.
    #[test]
    fn a_refusal_for_a_call_in_flight_reaches_the_owner_as_an_error() {
        assert_eq!(refusal(Refusal::InFlight), "in_flight");
        assert_ne!(refusal(Refusal::InFlight), refusal(Refusal::MayLand));
    }
}
