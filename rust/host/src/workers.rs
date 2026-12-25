//! Which live worker each alias names. A shared workload identity is never enough: a channel proves one instance.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

/// The proof could not be checked. It says nothing about the caller.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Unavailable;

/// A worker the trusted host started.
pub trait Worker {
    type Channel: ?Sized;
    type Instance;
    /// The instance it is now. A replacement has another.
    fn instance(&self) -> Result<Self::Instance, Unavailable>;
    /// Whether it still is that instance. Its own comparison decides: two instances can look the same as text.
    fn is(&self, instance: &Self::Instance) -> Result<bool, Unavailable>;
    /// Whether this channel is the live instance's own. It may ask a container runtime, so nothing is locked.
    fn proves(&self, channel: &Self::Channel) -> Result<bool, Unavailable>;
}

struct Bound<W: Worker> {
    instance: W::Instance,
    worker: W,
}

/// Aliases and the one instance each was bound to. An alias is never used again, not even after its worker is gone.
pub struct Workers<W: Worker> {
    /// `None` once its worker is unbound.
    bound: Mutex<HashMap<String, Option<Arc<Bound<W>>>>>,
}

impl<W: Worker> Default for Workers<W> {
    fn default() -> Self {
        let bound = Mutex::default();
        Workers { bound }
    }
}

impl<W: Worker> Workers<W> {
    fn bound(&self) -> MutexGuard<'_, HashMap<String, Option<Arc<Bound<W>>>>> {
        // Each change is one insert, so a panic elsewhere leaves nothing half done.
        self.bound.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Bind an alias to the worker that is running now. False if the alias was ever used.
    pub fn bind(&self, alias: &str, worker: W) -> Result<bool, Unavailable> {
        let instance = worker.instance()?;
        let entry = Arc::new(Bound { instance, worker });
        let mut bound = self.bound();
        let fresh = !bound.contains_key(alias);
        if fresh {
            bound.insert(alias.into(), Some(entry));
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
                let entry = Arc::clone(entry.as_ref()?);
                Some((alias.clone(), entry))
            });
            live.collect()
        };
        let mut proven = None;
        for (alias, entry) in bound {
            if entry.worker.is(&entry.instance)? && entry.worker.proves(channel)? {
                if proven.is_some() {
                    return Ok(None);
                }
                proven = Some((alias, entry));
            }
        }
        // It may have been unbound while it was asked.
        Ok(proven.and_then(|(alias, entry)| {
            // `entry` may be the last hold on the worker. It goes after the lock, as in `unbind`.
            let current = self.bound();
            let held = current.get(&alias)?.as_ref()?;
            Arc::ptr_eq(held, &entry).then_some(alias)
        }))
    }
}
