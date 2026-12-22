//! One host shared by every channel. A worker's channel can only ask for a read. Everything an owner decides
//! arrives on the supervisor's channel.

use crate::json::{Fields, Json};
use crate::lock;
use crate::provider::Provider;
use crate::wire::{agree, fields, frame, send, Frame, WORKER_FRAME};
use ephemeral_authorization::{Phase, State};
use ephemeral_host::{name, Ending, Event, Host, Narrowing, Refusal, Request, Use};
use std::cell::Cell;
use std::collections::HashMap;
use std::io::{self, BufReader, ErrorKind, Read};
use std::net::Shutdown;
use std::os::unix::net::UnixStream;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Instant;

/// Events in one `log` reply.
const PAGE: usize = 100;
const MALFORMED: &str = "malformed";

pub struct Service {
    host: Mutex<Host>,
    // shortcut: the log lives in memory and dies with the process, move it when the Rust host gets a store.
    log: Arc<Mutex<Vec<Event>>>,
    /// Every alias ever bound, with its channel while it is live. An alias is never used twice.
    bound: Mutex<HashMap<String, Option<UnixStream>>>,
    /// (worker, handle) and the last released request with the finding it supports. Used once.
    evidence: Mutex<HashMap<(String, String), (String, bool)>>,
    provider: Provider,
    /// The one field of a record that a release may contain.
    field: String,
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
        host.govern(triples(policy.list("stewards")?)?);
        host.require_review(texts(policy.list("reviewed")?)?);
        let field = policy.text("field")?;
        let provider: u32 = policy.whole("provider")?;
        policy.finish()?;
        let service = Arc::new(Service {
            host: Mutex::new(host),
            log,
            bound: Mutex::default(),
            evidence: Mutex::default(),
            provider: Provider::new(channels.remove(&provider)?).ok()?,
            field,
            start: Instant::now(),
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
        let copy = channel.try_clone().map_err(|_| "unavailable")?;
        let mut bound = lock(&self.bound);
        if alias.is_empty() || bound.contains_key(&alias) {
            return Err("alias_used");
        }
        bound.insert(alias.clone(), Some(copy));
        let service = self.clone();
        thread::spawn(move || {
            service.serve(&alias, &channel);
            service.retire(&alias);
        });
        Ok(Json::object([("bound", Json::Bool(true))]))
    }

    /// End a binding and its channel. A read in progress then has no proof left and releases nothing.
    fn retire(&self, alias: &str) {
        if let Some(channel) = lock(&self.bound).get_mut(alias).and_then(Option::take) {
            let _ = channel.shutdown(Shutdown::Both);
        }
    }

    fn live(&self, alias: &str) -> bool {
        matches!(lock(&self.bound).get(alias), Some(Some(_)))
    }

    /// Answer one worker, one request at a time, until its channel ends or breaks the framing.
    fn serve(&self, alias: &str, channel: &UnixStream) {
        let mut reader = BufReader::new(channel);
        let mut agreed = false;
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
                lock(&self.host).malformed(Some(self.now()));
            }
            let sent = send(channel, &reply.unwrap_or_else(|| denied(Json::Null)));
            // Without a whole frame or a common version nothing that follows has a known meaning.
            if sent.is_err() || refused && (!agreed || line.is_none()) {
                return;
            }
        }
    }

    /// `None` when the request itself does not fit the protocol.
    fn answer(&self, alias: &str, channel: &UnixStream, mut request: Fields) -> Option<Json> {
        let serial: u64 = request.whole("serial")?;
        let handle = request.text("handle")?;
        let action = request.text("action")?;
        let resource = request.text("resource")?;
        request.finish()?;
        let serial = Json::number(serial);
        let key = (alias.to_string(), handle.clone());
        lock(&self.evidence).remove(&key);
        let supported = Cell::new(None);
        let released = self.read(
            || (self.live(alias) && quiet(channel)).then(|| alias.to_string()),
            &handle,
            &action,
            &resource,
            |resource, id| {
                let (record, finding) = self.provider.lookup(resource, id)?;
                supported.set(finding.map(|finding| (id.to_string(), finding)));
                Some(record)
            },
        );
        let Some(result) = released else {
            return Some(denied(serial));
        };
        // Before the reply, so that a supervisor who hears from the worker can already publish.
        if let Some(evidence) = supported.take() {
            lock(&self.evidence).insert(key, evidence);
        }
        Some(Json::object([("serial", serial), ("result", result)]))
    }

    /// Prove, decide, look up, prove and decide again. Every read passes here and only here, so that the host
    /// crate's own mediated read (#129) can take the place of this one function.
    fn read(
        &self,
        prove: impl Fn() -> Option<String>,
        handle: &str,
        action: &str,
        resource: &str,
        provider: impl FnOnce(&str, &str) -> Option<Fields>,
    ) -> Option<Json> {
        let request_id = &request_id()?;
        let decide = |phase| {
            let worker = &prove().unwrap_or_default();
            let ask = Use {
                phase,
                worker,
                action,
                resource,
                request_id,
                adapter: None,
            };
            let mut host = lock(&self.host);
            host.authorize(handle, ask, Some(self.now())).ok()
        };
        decide(Phase::Invoke)?;
        // The host is not locked here, so an owner can end access while the provider works.
        let found = provider(resource, request_id);
        let Some(value) = found.and_then(|mut record| record.take(&self.field)) else {
            lock(&self.host).fail(handle, request_id, Some(self.now()));
            return None;
        };
        decide(Phase::Release)?;
        Some(Json::object([(self.field.as_str(), value)]))
    }

    /// One owner command. The supervisor authenticates the owner it names, and only it holds this channel.
    pub fn command(&self, op: &str, mut fields: Fields) -> Result<Json, &'static str> {
        match op {
            "approve" => self.approve(fields),
            "retire" => {
                let alias = fields.text("alias");
                only(alias, &fields).map(|alias| {
                    self.retire(&alias);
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
                let mut host = lock(&self.host);
                let now = Some(self.now());
                host.narrow(Narrowing::Restrict, &actor, &level, &resource, now)
                    .map_err(refusal)?;
                Ok(Json::object([("restricted", Json::Bool(true))]))
            }
            "review" => {
                let named = fields.text("owner").zip(fields.text("handle"));
                let (owner, handle) = only(named, &fields)?;
                let mut host = lock(&self.host);
                host.review(&owner, &handle, Some(self.now()))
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
        let mut host = lock(&self.host);
        host.close(owner, handle, how, Some(self.now()))
            .map_err(refusal)
    }

    fn approve(&self, mut fields: Fields) -> Result<Json, &'static str> {
        let reads = match fields.take("reads") {
            None => None,
            Some(Json::Number(reads)) => Some(reads.parse().map_err(|_| MALFORMED)?),
            Some(_) => return Err(MALFORMED),
        };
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
        };
        only(Some(()), &fields)?;
        // Also refuses a retired worker, even for a retry of an old approval.
        if !self.live(&request.worker) {
            return Err("unbound");
        }
        let mut host = lock(&self.host);
        let receipt = host
            .approve(&owner, None, false, request, || Some(self.now()))
            .map_err(refusal)?;
        // The host's clock means nothing to another process, so say how long is left.
        let remaining = (receipt.deadline - self.now()).max(0.0);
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
        let evidence = lock(&self.evidence).remove(&(worker.clone(), handle.clone()));
        if evidence != Some((request, claim)) || !self.live(&worker) {
            return Err("unsupported");
        }
        let state = self.close(&owner, &handle, Ending::Complete)?;
        Ok(Json::object([
            ("published", Json::Bool(state == State::Completed)),
            ("state", Json::text(name(state))),
        ]))
    }

    fn now(&self) -> f64 {
        self.start.elapsed().as_secs_f64()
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
        let _ = channel.shutdown(Shutdown::Both);
    }
    quiet
}

/// These fields and no others.
fn only<T>(value: Option<T>, fields: &Fields) -> Result<T, &'static str> {
    value.filter(|_| fields.finish().is_some()).ok_or(MALFORMED)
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

fn request_id() -> Option<String> {
    let mut bytes = [0; 12];
    getrandom::fill(&mut bytes).ok()?;
    Some(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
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
