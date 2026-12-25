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
    /// The label and the live flag of every task above it, outermost first. It is fixed here, so no cycle can be built.
    above: Vec<(String, Arc<AtomicBool>)>,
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
            above: Vec::new(),
        })
    }

    /// A task that ends with `parent` and with every task above it. It grants nothing and gets nothing from them.
    pub fn under(owner: String, parent: &Task) -> Result<Self, Refusal> {
        if !parent.admits(&owner) {
            return Err(Refusal::NotPermitted);
        }
        let mut above = parent.above.clone();
        above.push((parent.label.clone(), parent.live.clone()));
        Ok(Self {
            above,
            ..Self::new(owner)?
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

    pub(crate) fn parents(&self) -> Vec<String> {
        self.above.iter().map(|(label, _)| label.clone()).collect()
    }

    /// One store on the flag of a task stops it and everything below it. No flag comes back.
    pub fn live(&self) -> bool {
        let mut above = self.above.iter();
        self.live.load(Ordering::Acquire) && above.all(|(_, live)| live.load(Ordering::Acquire))
    }

    /// Whether ending `task` ends this one: the same task, or one below it.
    pub(crate) fn within(&self, task: &Task) -> bool {
        let mut above = self.above.iter();
        self == task || above.any(|(_, live)| Arc::ptr_eq(live, &task.live))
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
            .filter(|(_, held)| held.task.as_ref().is_some_and(|task| task.within(self)))
            .map(|(serial, _)| *serial)
            .collect()
    }
}
