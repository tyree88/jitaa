//! One local task shared by the grants that depend on it.

use crate::{random_hex, Host, Refusal};
use std::collections::HashSet;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

#[derive(Clone)]
pub struct Task {
    owner: String,
    /// Its name in the records only.
    label: String,
    /// What a caller in another process calls it. It proves nothing, and no record holds it.
    reference: Option<String>,
    live: Arc<AtomicBool>,
}

// Two tasks of the same owner are independent, even when both are live.
impl PartialEq for Task {
    fn eq(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.live, &other.live)
    }
}

impl Task {
    pub fn new(owner: String) -> Result<Self, Refusal> {
        Ok(Self {
            owner,
            label: random_hex::<12>()?,
            reference: None,
            live: Arc::new(AtomicBool::new(true)),
        })
    }

    /// A task with a reference of its own, for callers that cannot hold the task itself.
    pub fn named(owner: String) -> Result<(String, Self), Refusal> {
        let reference = random_hex::<12>()?;
        let task = Self {
            reference: Some(reference.clone()),
            ..Self::new(owner)?
        };
        Ok((reference, task))
    }

    pub(crate) fn reference(&self) -> Option<&str> {
        self.reference.as_deref()
    }

    pub(crate) fn label(&self) -> &str {
        &self.label
    }

    pub fn live(&self) -> bool {
        self.live.load(Ordering::Acquire)
    }

    pub(crate) fn admits(&self, owner: &str) -> bool {
        self.owner == owner && self.live()
    }

    pub(crate) fn stop(&self, owner: &str) -> Result<(), Refusal> {
        if self.owner != owner {
            return Err(Refusal::NotPermitted);
        }
        self.live.store(false, Ordering::Release);
        Ok(())
    }

    pub(crate) fn serials(&self, host: &Host) -> HashSet<u64> {
        host.approvals
            .iter()
            .filter(|(_, held)| held.task.as_ref() == Some(self))
            .map(|(serial, _)| *serial)
            .collect()
    }
}
