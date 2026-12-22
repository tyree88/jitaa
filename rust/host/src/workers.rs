//! Which live worker each alias names. A shared workload identity is never enough: a channel proves one instance.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

/// The proof could not be checked. It says nothing about the caller.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Unavailable;

/// A worker the trusted host started.
pub trait Worker {
    type Channel: ?Sized;
    /// The instance it is now. A replacement has another.
    fn instance(&self) -> Result<String, Unavailable>;
    /// Whether this channel is the live instance's own. It may ask a container runtime, so nothing is locked.
    fn proves(&self, channel: &Self::Channel) -> Result<bool, Unavailable>;
}

struct Bound<W> {
    instance: String,
    worker: Arc<W>,
}

/// Aliases and the one instance each was bound to. An alias is never used again, not even after its worker is gone.
pub struct Workers<W> {
    /// `None` once its worker is unbound.
    bound: Mutex<HashMap<String, Option<Bound<W>>>>,
}

impl<W> Default for Workers<W> {
    fn default() -> Self {
        let bound = Mutex::default();
        Workers { bound }
    }
}

impl<W: Worker> Workers<W> {
    fn bound(&self) -> MutexGuard<'_, HashMap<String, Option<Bound<W>>>> {
        // Each change is one insert, so a panic elsewhere leaves nothing half done.
        self.bound.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Bind an alias to the worker that is running now. False if the alias was ever used.
    pub fn bind(&self, alias: &str, worker: W) -> Result<bool, Unavailable> {
        let instance = worker.instance()?;
        let worker = Arc::new(worker);
        let mut bound = self.bound();
        let fresh = !bound.contains_key(alias);
        if fresh {
            bound.insert(alias.into(), Some(Bound { instance, worker }));
        }
        Ok(fresh)
    }

    /// The alias proves nothing from here on. A read in flight finishes without its result.
    pub fn unbind(&self, alias: &str) {
        let gone = self.bound().get_mut(alias).and_then(Option::take);
        drop(gone); // With nothing locked, because the worker's own cleanup may call back.
    }

    /// Whether the alias names a worker now.
    pub fn live(&self, alias: &str) -> bool {
        matches!(self.bound().get(alias), Some(Some(_)))
    }

    /// The one alias this channel proves, or `None` for no proof or more than one.
    pub fn verify(&self, channel: &W::Channel) -> Result<Option<String>, Unavailable> {
        let bound: Vec<_> = {
            let bound = self.bound();
            let live = bound.iter().filter_map(|(alias, entry)| {
                let entry = entry.as_ref()?;
                let worker = Arc::clone(&entry.worker);
                Some((alias.clone(), entry.instance.clone(), worker))
            });
            live.collect()
        };
        let mut proven = None;
        for (alias, instance, worker) in bound {
            if worker.instance()? == instance && worker.proves(channel)? {
                if proven.is_some() {
                    return Ok(None);
                }
                proven = Some((alias, worker));
            }
        }
        // It may have been unbound while it was asked.
        let current = self.bound();
        Ok(proven.and_then(|(alias, worker)| {
            let entry = current.get(&alias)?.as_ref()?;
            Arc::ptr_eq(&entry.worker, &worker).then_some(alias)
        }))
    }
}
