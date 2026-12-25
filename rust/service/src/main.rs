//! The Rust host as its own process: `ephemeral-service FD...`. The supervisor owns stdin and stdout. Every FD
//! is an inherited socket that it later names as the provider's channel or binds to one worker.

#![deny(unsafe_code)]

mod json;
mod provider;
mod service;
mod wire;

use json::{Fields, Json};
use service::{adopt, Service};
use std::io;
use std::process::ExitCode;
use std::sync::{Mutex, MutexGuard, PoisonError};
use wire::{agree, fields, frame, send, Frame, TRUSTED_FRAME};

/// A panic aborts the process (see Cargo.toml), so no lock outlives a change that was cut short.
fn lock<T>(shared: &Mutex<T>) -> MutexGuard<'_, T> {
    shared.lock().unwrap_or_else(PoisonError::into_inner)
}

fn main() -> ExitCode {
    let Ok(mut channels) = adopt(std::env::args().skip(1)) else {
        eprintln!("Expected inherited socket descriptors");
        return ExitCode::from(2);
    };
    let mut supervisor = io::stdin().lock();
    let mut service = None;
    loop {
        let line = match frame(&mut supervisor, TRUSTED_FRAME) {
            Frame::Line(line) => line,
            // Without its supervisor the host ends, and every handle and channel with it.
            Frame::Ended => return ExitCode::SUCCESS,
            Frame::Broken => return ExitCode::FAILURE,
        };
        let (serial, outcome) = match command(&line) {
            None => (Json::Null, Err("malformed")),
            Some((serial, op, mut fields)) => {
                let outcome = match (&service, op.as_str()) {
                    (None, "open") => agree(&mut fields)
                        .and_then(|version| {
                            service = Some(Service::open(&mut fields, &mut channels)?);
                            Some(version)
                        })
                        .ok_or("malformed"),
                    (Some(service), "bind") => {
                        let named = fields.text("alias").zip(fields.whole("channel"));
                        match named.filter(|_| fields.finish().is_some()) {
                            None => Err("malformed"),
                            Some((alias, fd)) => match channels.remove(&fd) {
                                None => Err("unknown_channel"),
                                Some(channel) => service.bind(alias, channel),
                            },
                        }
                    }
                    (Some(service), op) => service.command(op, fields),
                    (None, _) => Err("not_open"),
                };
                (Json::number(serial), outcome)
            }
        };
        let answer = match outcome {
            Ok(result) => ("result", result),
            Err(reason) => ("error", Json::text(reason)),
        };
        if send(
            io::stdout().lock(),
            &Json::object([("serial", serial), answer]),
        )
        .is_err()
        {
            return ExitCode::FAILURE;
        }
    }
}

fn command(line: &[u8]) -> Option<(u64, String, Fields)> {
    let mut fields = fields(line)?;
    Some((fields.whole("serial")?, fields.text("op")?, fields))
}
