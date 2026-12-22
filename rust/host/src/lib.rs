//! Live approvals for one host generation, held in memory. The evaluator crate stays stateless.
//! Every change needs `&mut Host`, so a caller that shares one serializes its decisions.

#![forbid(unsafe_code)]

#[cfg(test)]
mod tests;

use ephemeral_authorization::valid_alias;
use std::collections::{HashMap, HashSet};

/// What an owner asks the host to approve. Nothing here is trusted until `Host::approve` checks it.
#[derive(Clone, PartialEq)]
pub struct Request {
    pub worker: String,
    pub action: String,
    pub resource: String,
    pub recipient: String,
    pub duration: i64,
    pub request_key: String,
    /// Provider reads this assignment may spend. `None` means no limit.
    pub reads: Option<i64>,
    /// `name@version` of a registered definition. `None` uses the host's projection.
    pub capability: Option<String>,
}

/// The host's record of an approval. No `Debug`: the handle is a bearer secret.
#[derive(Clone, PartialEq)]
pub struct Receipt {
    pub handle: String,
    pub reference: String,
    pub deadline: f64,
    /// Digest of the capability definition pinned at approval.
    pub definition: Option<String>,
}

/// Restricted reasons for the host. A refusal changes nothing.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refusal {
    Malformed,
    NotPermitted,
    KeyReused,
    UnknownCapability,
    InvalidTime,
    NoRandomness,
    Redefined,
}

struct Approval {
    request: Request,
    requester: String,
    receipt: Receipt,
}

pub struct Host {
    /// (owner, worker, resource) the organization lets an owner approve.
    permissions: HashSet<(String, String, String)>,
    capabilities: HashSet<String>,
    /// Every reference ever registered and its digest. Never forgotten.
    defined: HashMap<String, String>,
    /// (owner, request key) and its one approval, kept for the generation so a retry never issues another.
    approvals: HashMap<(String, String), Approval>,
}

impl Host {
    pub fn new(permissions: impl IntoIterator<Item = (String, String, String)>) -> Self {
        Host {
            permissions: permissions.into_iter().collect(),
            capabilities: HashSet::new(),
            defined: HashMap::new(),
            approvals: HashMap::new(),
        }
    }

    /// Replace the registered capabilities, given as (reference, digest). A version never changes
    /// meaning, even after its removal.
    pub fn define(&mut self, definitions: Vec<(String, String)>) -> Result<(), Refusal> {
        let mut defined = self.defined.clone();
        for (reference, digest) in &definitions {
            if !valid_capability(reference) {
                return Err(Refusal::Malformed);
            }
            if defined.entry(reference.clone()).or_insert(digest.clone()) != digest {
                return Err(Refusal::Redefined);
            }
        }
        self.defined = defined;
        self.capabilities = definitions.into_iter().map(|(name, _)| name).collect();
        Ok(())
    }

    /// Issue one assignment per owner and request key. An identical retry returns the first receipt
    /// and reads no clock. `clock` returns finite seconds, or `None` when it cannot be read.
    pub fn approve(
        &mut self,
        owner: &str,
        requester: Option<&str>,
        request: Request,
        clock: impl FnOnce() -> Option<f64>,
    ) -> Result<Receipt, Refusal> {
        if !well_formed(&request) || !requester.is_none_or(valid_alias) {
            return Err(Refusal::Malformed);
        }
        let requester = requester.unwrap_or(owner);
        let scope = (
            owner.into(),
            request.worker.clone(),
            request.resource.clone(),
        );
        // The tool returns its result directly to the calling worker.
        if !self.permissions.contains(&scope) || request.recipient != request.worker {
            return Err(Refusal::NotPermitted);
        }
        let key = (owner.into(), request.request_key.clone());
        if let Some(held) = self.approvals.get(&key) {
            if held.request != request || held.requester != requester {
                return Err(Refusal::KeyReused);
            }
            return Ok(held.receipt.clone());
        }

        let definition = match &request.capability {
            None => None,
            Some(name) if self.capabilities.contains(name) => self.defined.get(name).cloned(),
            Some(_) => return Err(Refusal::UnknownCapability),
        };
        let now = clock().ok_or(Refusal::InvalidTime)?;
        let deadline = now + request.duration as f64;
        // PFL-132: refuse a deadline that no later reading can be compared with, or one already past.
        if !deadline.is_finite() || deadline <= now {
            return Err(Refusal::InvalidTime);
        }
        let receipt = Receipt {
            // 65 characters, so a handle can never pass as an alias and reach the audit log as a name.
            handle: format!("A{}", random_hex::<32>()?),
            reference: random_hex::<12>()?,
            deadline,
            definition,
        };
        let approval = Approval {
            request,
            requester: requester.into(),
            receipt: receipt.clone(),
        };
        self.approvals.insert(key, approval);
        Ok(receipt)
    }

    /// Forget an approval whose record the log refused, before its handle reaches anyone, so a retry
    /// is a new decision. Only the exact handle removes it.
    pub fn withdraw(&mut self, owner: &str, request_key: &str, handle: &str) {
        let key = (owner.into(), request_key.into());
        if self
            .approvals
            .get(&key)
            .is_some_and(|held| held.receipt.handle == handle)
        {
            self.approvals.remove(&key);
        }
    }
}

fn well_formed(request: &Request) -> bool {
    [
        &request.worker,
        &request.resource,
        &request.recipient,
        &request.request_key,
    ]
    .into_iter()
    .all(|alias| valid_alias(alias))
        && matches!(request.action.as_str(), "metadata.read" | "metadata.write")
        && (1..=300).contains(&request.duration)
        && request
            .reads
            .is_none_or(|reads| (1..=1000).contains(&reads))
        && request.capability.as_deref().is_none_or(valid_capability)
}

/// `name@version`, with a version from 1 to 999 in its one canonical form.
fn valid_capability(reference: &str) -> bool {
    reference.split_once('@').is_some_and(|(name, version)| {
        valid_alias(name)
            && (1..=3).contains(&version.len())
            && version.bytes().all(|b| b.is_ascii_digit())
            && !version.starts_with('0')
    })
}

fn random_hex<const N: usize>() -> Result<String, Refusal> {
    let mut bytes = [0; N];
    getrandom::fill(&mut bytes).map_err(|_| Refusal::NoRandomness)?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}
