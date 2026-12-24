//! One local task shared by the grants that depend on it.

use crate::{Host, Refusal};
use std::collections::HashSet;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

#[derive(Clone)]
pub struct Task {
    owner: String,
    live: Arc<AtomicBool>,
}

// Two tasks of the same owner are independent, even when both are live.
impl PartialEq for Task {
    fn eq(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.live, &other.live)
    }
}

impl Task {
    pub fn new(owner: String) -> Self {
        Self {
            owner,
            live: Arc::new(AtomicBool::new(true)),
        }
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
