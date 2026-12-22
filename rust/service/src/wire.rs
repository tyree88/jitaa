//! Frames of the protocol: one JSON object per line, measured before it is decoded.

use crate::json::{self, Fields, Json};
use std::io::{self, BufRead, Read, Write};

pub const VERSION: u64 = 1;
/// Bytes in one frame with its newline. A worker's request is a handle, two names and a serial.
pub const WORKER_FRAME: u64 = 256;
pub const TRUSTED_FRAME: u64 = 64 * 1024;

pub enum Frame {
    Line(Vec<u8>),
    Ended,
    /// Too long, cut off or unreadable. The rest of the stream cannot be trusted to start a frame.
    Broken,
}

pub fn frame(reader: &mut impl BufRead, limit: u64) -> Frame {
    let mut line = Vec::new();
    match Read::take(&mut *reader, limit).read_until(b'\n', &mut line) {
        Ok(0) => Frame::Ended,
        Ok(_) if line.ends_with(b"\n") => Frame::Line(line),
        _ => Frame::Broken,
    }
}

pub fn fields(line: &[u8]) -> Option<Fields> {
    Fields::new(json::decode(line)?)
}

pub fn send(mut channel: impl Write, message: &Json) -> io::Result<()> {
    channel.write_all(format!("{message}\n").as_bytes())?;
    channel.flush()
}

/// The version to speak, if the peer offered it.
pub fn agree(offer: &mut Fields) -> Option<Json> {
    let version = Json::number(VERSION);
    offer.list("versions")?.contains(&version).then_some(())?;
    Some(Json::object([("version", version)]))
}
