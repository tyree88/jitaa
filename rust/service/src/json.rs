//! The JSON this protocol needs, decoded strictly. No JSON crate is in the locked offline set. A duplicate
//! field, an unpaired surrogate, a lenient number or trailing bytes make the whole frame invalid.

use std::collections::HashMap;
use std::fmt::{self, Display, Formatter};

const DEPTH: usize = 8;

#[derive(Debug, Clone, PartialEq)]
pub enum Json {
    Null,
    Bool(bool),
    /// As written, so a released value keeps its exact digits.
    Number(String),
    Text(String),
    List(Vec<Json>),
    Object(Vec<(String, Json)>),
}

impl Json {
    pub fn text(value: &str) -> Json {
        Json::Text(value.into())
    }

    pub fn number(value: impl Display) -> Json {
        Json::Number(value.to_string())
    }

    pub fn object<const N: usize>(fields: [(&str, Json); N]) -> Json {
        Json::Object(fields.map(|(name, value)| (name.into(), value)).into())
    }
}

/// The fields of one object, taken by name. `finish` fails while any is left, so an unknown field is refused.
pub struct Fields(Vec<(String, Json)>);

impl Fields {
    pub fn new(value: Json) -> Option<Self> {
        match value {
            Json::Object(fields) => Some(Fields(fields)),
            _ => None,
        }
    }

    pub fn take(&mut self, name: &str) -> Option<Json> {
        let at = self.0.iter().position(|(field, _)| field == name)?;
        Some(self.0.swap_remove(at).1)
    }

    pub fn text(&mut self, name: &str) -> Option<String> {
        match self.take(name)? {
            Json::Text(value) => Some(value),
            _ => None,
        }
    }

    pub fn whole<T: std::str::FromStr>(&mut self, name: &str) -> Option<T> {
        match self.take(name)? {
            Json::Number(value) => value.parse().ok(),
            _ => None,
        }
    }

    pub fn list(&mut self, name: &str) -> Option<Vec<Json>> {
        match self.take(name)? {
            Json::List(items) => Some(items),
            _ => None,
        }
    }

    /// Every field by name, for a reader that picks the ones it may pass on.
    pub fn all(self) -> HashMap<String, Json> {
        self.0.into_iter().collect()
    }

    pub fn finish(&self) -> Option<()> {
        self.0.is_empty().then_some(())
    }
}

pub fn decode(bytes: &[u8]) -> Option<Json> {
    let mut input = Input {
        text: std::str::from_utf8(bytes).ok()?,
        at: 0,
    };
    let value = input.value(DEPTH)?;
    input.space();
    (input.at == input.text.len()).then_some(value)
}

struct Input<'a> {
    text: &'a str,
    at: usize,
}

impl Input<'_> {
    fn peek(&self) -> Option<u8> {
        self.text.as_bytes().get(self.at).copied()
    }

    fn skip(&mut self, byte: u8) -> bool {
        let found = self.peek() == Some(byte);
        self.at += usize::from(found);
        found
    }

    fn space(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\r' | b'\n')) {
            self.at += 1;
        }
    }

    fn word(&mut self, word: &str, value: Json) -> Option<Json> {
        let found = self.text.as_bytes()[self.at..].starts_with(word.as_bytes());
        self.at += word.len();
        found.then_some(value)
    }

    fn value(&mut self, depth: usize) -> Option<Json> {
        self.space();
        match self.peek()? {
            b'n' => self.word("null", Json::Null),
            b't' => self.word("true", Json::Bool(true)),
            b'f' => self.word("false", Json::Bool(false)),
            b'"' => self.string().map(Json::Text),
            b'[' => self.list(depth.checked_sub(1)?),
            b'{' => self.object(depth.checked_sub(1)?),
            _ => self.number(),
        }
    }

    fn list(&mut self, depth: usize) -> Option<Json> {
        self.at += 1;
        let mut items = Vec::new();
        self.space();
        if self.skip(b']') {
            return Some(Json::List(items));
        }
        loop {
            items.push(self.value(depth)?);
            self.space();
            if self.skip(b']') {
                return Some(Json::List(items));
            }
            self.skip(b',').then_some(())?;
        }
    }

    fn object(&mut self, depth: usize) -> Option<Json> {
        self.at += 1;
        let mut fields: Vec<(String, Json)> = Vec::new();
        self.space();
        if self.skip(b'}') {
            return Some(Json::Object(fields));
        }
        loop {
            self.space();
            let name = self.string()?;
            // PFL-032: keeping either of two values would let a reader and the host see different requests.
            if fields.iter().any(|(field, _)| *field == name) {
                return None;
            }
            self.space();
            self.skip(b':').then_some(())?;
            fields.push((name, self.value(depth)?));
            self.space();
            if self.skip(b'}') {
                return Some(Json::Object(fields));
            }
            self.skip(b',').then_some(())?;
        }
    }

    fn string(&mut self) -> Option<String> {
        self.skip(b'"').then_some(())?;
        let mut value = String::new();
        loop {
            let next = self.text[self.at..].chars().next()?;
            self.at += next.len_utf8();
            match next {
                '"' => return Some(value),
                '\\' => value.push(self.escape()?),
                '\0'..='\u{1f}' => return None,
                _ => value.push(next),
            }
        }
    }

    fn escape(&mut self) -> Option<char> {
        let byte = self.peek()?;
        self.at += 1;
        Some(match byte {
            b'"' | b'\\' | b'/' => byte.into(),
            b'b' => '\u{8}',
            b'f' => '\u{c}',
            b'n' => '\n',
            b'r' => '\r',
            b't' => '\t',
            b'u' => {
                let high = self.unit()?;
                if !(0xd800..0xdc00).contains(&high) {
                    // Also refuses a low surrogate that no high one precedes.
                    return char::from_u32(high);
                }
                (self.skip(b'\\') && self.skip(b'u')).then_some(())?;
                let low = self
                    .unit()?
                    .checked_sub(0xdc00)
                    .filter(|low| *low < 0x400)?;
                return char::from_u32(0x10000 + ((high - 0xd800) << 10) + low);
            }
            _ => return None,
        })
    }

    fn unit(&mut self) -> Option<u32> {
        let digits = self.text.get(self.at..self.at + 4)?;
        self.at += 4;
        let hex = digits.bytes().all(|byte| byte.is_ascii_hexdigit());
        hex.then(|| u32::from_str_radix(digits, 16).ok())?
    }

    fn digits(&mut self) -> Option<()> {
        let from = self.at;
        while matches!(self.peek(), Some(b'0'..=b'9')) {
            self.at += 1;
        }
        (self.at > from).then_some(())
    }

    fn number(&mut self) -> Option<Json> {
        let from = self.at;
        self.skip(b'-');
        if !self.skip(b'0') {
            self.digits()?;
        }
        if self.skip(b'.') {
            self.digits()?;
        }
        if self.skip(b'e') || self.skip(b'E') {
            let _ = self.skip(b'+') || self.skip(b'-');
            self.digits()?;
        }
        Some(Json::Number(self.text[from..self.at].into()))
    }
}

impl Display for Json {
    fn fmt(&self, out: &mut Formatter<'_>) -> fmt::Result {
        match self {
            Json::Null => out.write_str("null"),
            Json::Bool(value) => write!(out, "{value}"),
            Json::Number(value) => out.write_str(value),
            Json::Text(value) => quoted(out, value),
            Json::List(items) => {
                for (index, item) in items.iter().enumerate() {
                    write!(out, "{}{item}", if index == 0 { "[" } else { "," })?;
                }
                out.write_str(if items.is_empty() { "[]" } else { "]" })
            }
            Json::Object(fields) => {
                for (index, (name, value)) in fields.iter().enumerate() {
                    out.write_str(if index == 0 { "{" } else { "," })?;
                    quoted(out, name)?;
                    write!(out, ":{value}")?;
                }
                out.write_str(if fields.is_empty() { "{}" } else { "}" })
            }
        }
    }
}

fn quoted(out: &mut Formatter<'_>, value: &str) -> fmt::Result {
    out.write_str("\"")?;
    for next in value.chars() {
        match next {
            '"' | '\\' => write!(out, "\\{next}")?,
            // Escaping every control keeps one value on one line, so it cannot end a frame. The short forms keep
            // a released value from growing past the frame it arrived in.
            '\u{8}' => out.write_str("\\b")?,
            '\t' => out.write_str("\\t")?,
            '\n' => out.write_str("\\n")?,
            '\u{c}' => out.write_str("\\f")?,
            '\r' => out.write_str("\\r")?,
            '\0'..='\u{1f}' => write!(out, "\\u{:04x}", next as u32)?,
            _ => write!(out, "{next}")?,
        }
    }
    out.write_str("\"")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_decoded_value_is_written_back_the_same() {
        let line = r#"{"a":[],"b":{},"c":[1,-0.50,2e+3,true,false,null],"d":{"é\u0001\b\t\n\f\r\\\"":"x"}}"#;
        assert_eq!(decode(line.as_bytes()).unwrap().to_string(), line);
        let spaced = decode(b" { \"a\" : [ 1 , \"\\ud83d\\ude00\\/\\n\" ] }\r\n").unwrap();
        let text = Json::text("\u{1f600}/\n");
        let list = Json::List(vec![Json::number(1), text]);
        assert_eq!(spaced, Json::object([("a", list)]));
    }

    #[test]
    fn a_malformed_frame_has_no_value() {
        for line in [
            &b""[..],
            b" ",
            b"{",
            b"{}}",
            b"{} {}",
            b"{\"a\":1,}",
            b"{\"a\":1,\"a\":1}",
            // The same name, spelled with an escape.
            b"{\"a\":1,\"\\u0061\":2}",
            b"{\"a\" 1}",
            b"{a:1}",
            b"{'a':1}",
            b"[1,]",
            b"[1 2]",
            b"[",
            b"01",
            b"-",
            b"+1",
            b"1.",
            b".5",
            b"1e",
            b"0x1",
            b"NaN",
            b"Infinity",
            b"nul",
            b"truex",
            b"\"",
            b"\"\n\"",
            b"\"\0\"",
            b"\"\\x\"",
            b"\"\\u12\"",
            b"\"\\u+123\"",
            b"\"\\ud800\"",
            b"\"\\udc00\"",
            b"\"\\ud800\\u0041\"",
            b"\"\\ud800\\ud800\"",
            b"\"\xff\"",
            b"\"\\u00\xc3\xa9\"",
            b"\xef\xbb\xbf{}",
            b"[[[[[[[[[1]]]]]]]]]",
        ] {
            let shown = String::from_utf8_lossy(line);
            assert_eq!(decode(line), None, "accepted {shown}");
        }
        assert!(decode(b"[[[[[[[[1]]]]]]]]").is_some());
    }

    #[test]
    fn a_field_is_taken_once_with_its_type() {
        let decoded = decode(br#"{"a":"x","n":18446744073709551615,"b":-1,"c":1.0}"#);
        let mut fields = Fields::new(decoded.unwrap()).unwrap();
        assert_eq!(fields.whole("n"), Some(u64::MAX));
        assert_eq!(fields.whole::<u64>("b"), None);
        assert_eq!(fields.whole::<u64>("c"), None);
        assert_eq!(fields.finish(), None);
        assert_eq!(fields.text("a").as_deref(), Some("x"));
        assert_eq!(fields.text("a"), None);
        assert_eq!(fields.finish(), Some(()));
        assert!(Fields::new(Json::List(vec![])).is_none());
    }
}
