//! The host's record of its own decisions, written in the same call as the change each one describes.

use std::collections::VecDeque;

pub(crate) const APPROVED: &str = "approved";

/// One restricted record. It holds aliases and public references only: never a handle, a request key,
/// message text, a configuration value or an error from the log.
#[derive(Debug, Clone, PartialEq)]
pub struct Event {
    /// The reading that decided the change, or `None` when there was no usable one.
    pub time: Option<f64>,
    /// A use keeps the ID that its provider call got. Any other act has a fresh one.
    pub request_id: String,
    /// The host's label of the task that the assignment belongs to.
    pub task: Option<String>,
    /// The labels of the tasks above that one, outermost first.
    pub parents: Vec<String>,
    /// The public reference of the assignment.
    pub assignment: Option<String>,
    /// The public reference of the allowance that it was issued under.
    pub upstream: Option<String>,
    pub principal: Option<String>,
    pub worker: Option<String>,
    pub operation: Option<String>,
    pub approved_resource: Option<String>,
    /// What was asked for, if policy knows that resource. An unknown name is never copied.
    pub requested_resource: Option<String>,
    pub phase: &'static str,
    /// "approved", or why it was not.
    pub reason: &'static str,
    /// Digest of the pinned definition.
    pub capability: Option<String>,
    pub adapter: Option<String>,
    pub requester: Option<String>,
    /// The owner's name for the external effect that the assignment may cause.
    pub effect: Option<String>,
}

impl Event {
    pub fn allowed(&self) -> bool {
        self.reason == APPROVED
    }
}

/// Writes one record and says whether it is written. The host calls it while it decides, so it must not wait
/// for anything that needs the host.
pub type Log<E = Event> = Box<dyn FnMut(&E) -> bool + Send + Sync>;

pub(crate) struct Audit<E = Event> {
    log: Log<E>,
    /// Records of changes that stand but that the log has not taken yet, oldest first.
    owed: VecDeque<E>,
}

impl<E> Audit<E> {
    pub fn new(log: Log<E>) -> Self {
        let owed = VecDeque::new();
        Audit { log, owed }
    }

    /// Write what is owed, in order. False while the log refuses one.
    pub fn settled(&mut self) -> bool {
        while let Some(event) = self.owed.front() {
            if !(self.log)(event) {
                return false;
            }
            self.owed.pop_front();
        }
        true
    }

    /// Write a record that must come first: whatever it allows may happen only if this is true.
    pub fn written(&mut self, event: &E) -> bool {
        self.settled() && (self.log)(event)
    }

    /// Keep the record of a change that stands whatever the log does. It is written before any later one. Apply
    /// every change of a call before `settled` writes, so an interrupted log cannot stop an ending halfway.
    pub fn owe(&mut self, event: E) {
        self.owed.push_back(event);
    }
}

impl Audit {
    pub fn owed(&self) -> impl Iterator<Item = &'static str> + '_ {
        self.owed.iter().map(|event| event.phase)
    }
}
