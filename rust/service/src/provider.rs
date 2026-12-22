//! The trusted provider behind its own private channel. Its credentials and errors never leave it.

use crate::json::{Fields, Json};
use crate::lock;
use crate::wire::{fields, frame, send, Frame, TRUSTED_FRAME};
use std::collections::HashMap;
use std::io::{self, BufReader};
use std::net::Shutdown;
use std::os::unix::net::UnixStream;
use std::sync::mpsc::{channel, Sender};
use std::sync::Mutex;
use std::time::Duration;

/// Shorter than a client waits, so a worker hears of a hung provider from the host.
const PATIENCE: Duration = Duration::from_secs(10);

/// What one lookup found: the record, and the finding that the adapter says it supports.
type Found = (Fields, Option<bool>);
type Waiting = HashMap<u64, Sender<Option<Found>>>;

pub struct Provider {
    replies: UnixStream,
    requests: Mutex<UnixStream>,
    /// The last serial used, and who waits for which reply.
    calls: Mutex<(u64, Waiting)>,
}

impl Provider {
    pub fn new(stream: UnixStream) -> io::Result<Self> {
        stream.set_write_timeout(Some(PATIENCE))?;
        Ok(Provider {
            replies: stream.try_clone()?,
            requests: Mutex::new(stream),
            calls: Mutex::default(),
        })
    }

    /// Asked while the host is free, so an owner can end access meanwhile.
    pub fn lookup(&self, resource: &str, request_id: &str) -> Option<Found> {
        let (sender, reply) = channel();
        let serial = {
            let mut calls = lock(&self.calls);
            calls.0 += 1;
            let serial = calls.0;
            calls.1.insert(serial, sender);
            serial
        };
        let message = Json::object([
            ("serial", Json::number(serial)),
            ("resource", Json::text(resource)),
            ("request", Json::text(request_id)),
        ]);
        let sent = send(&*lock(&self.requests), &message);
        let found = match sent {
            Ok(()) => reply.recv_timeout(PATIENCE).ok(),
            Err(_) => {
                // Half a request may be on the wire, and the next one would be read as its other half.
                let _ = self.replies.shutdown(Shutdown::Both);
                None
            }
        };
        lock(&self.calls).1.remove(&serial);
        found?
    }

    /// Hand each reply to the read that asked for it. Runs until the provider goes.
    pub fn listen(&self) {
        let mut reader = BufReader::new(&self.replies);
        while let Frame::Line(line) = frame(&mut reader, TRUSTED_FRAME) {
            let Some((serial, found)) = reply(&line) else {
                break;
            };
            // A late reply has nobody waiting and is dropped.
            if let Some(waiting) = lock(&self.calls).1.remove(&serial) {
                let _ = waiting.send(found);
            }
        }
        // One unreadable reply leaves every later one in doubt. Close first, so no new call can wait.
        let _ = self.replies.shutdown(Shutdown::Both);
        lock(&self.calls).1.clear();
    }
}

/// `result` is the record, or null when the lookup failed.
fn reply(line: &[u8]) -> Option<(u64, Option<Found>)> {
    let mut reply = fields(line)?;
    let serial = reply.whole("serial")?;
    let record = Fields::new(reply.take("result")?);
    let finding = match reply.take("finding")? {
        Json::Null => None,
        Json::Bool(finding) => Some(finding),
        _ => return None,
    };
    reply.finish()?;
    Some((serial, record.map(|record| (record, finding))))
}
