//! The wire frame: a 4-byte big-endian length, then that many bytes of one UTF-8 JSON object.

use std::cell::RefCell;
use std::fmt;
use std::io::{self, Read, Write};
use std::os::unix::io::{AsRawFd, RawFd};
use std::os::unix::net::UnixStream;
use std::time::{Duration, Instant};

use serde_json::{Map, Value};

/// The largest frame a client may send. A request carries tool arguments and small per-request inputs,
/// never page bodies, so a larger length means a broken or hostile peer.
pub const MAX_REQUEST_BYTES: usize = 16 << 20;
const CELL_FRAME_BYTES: usize = 8 << 20;

/// The shortest wait of one read. A socket takes no wait of nothing.
const SHORTEST: Duration = Duration::from_millis(1);

#[derive(Debug)]
pub enum FrameError {
    Io(io::Error),
    /// The stream ended inside a frame.
    Truncated,
    /// The length prefix exceeds the limit; the body was not read.
    TooLarge(usize),
    /// The body is not one UTF-8 JSON object.
    NotAnObject,
}

impl fmt::Display for FrameError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            FrameError::Io(error) => write!(f, "frame i/o failed: {error}"),
            FrameError::Truncated => f.write_str("the stream ended inside a frame"),
            FrameError::TooLarge(length) => {
                write!(f, "a frame of {length} bytes exceeds the limit")
            }
            FrameError::NotAnObject => f.write_str("a frame body is not one JSON object"),
        }
    }
}

/// What a read of the next frame found.
#[derive(Debug, PartialEq)]
pub enum Next {
    Frame(Vec<u8>),
    /// The peer closed the connection between two frames.
    Ended,
    /// The time ran out before the frame had arrived whole.
    Late,
}

/// One connection, which carries whole frames both ways.
pub struct Line {
    stream: UnixStream,
    /// The bytes of a frame that has not arrived whole. A read that ran out of time leaves them for the next one.
    held: RefCell<Vec<u8>>,
}

impl Line {
    pub fn new(stream: UnixStream) -> Line {
        Line { stream, held: RefCell::new(Vec::new()) }
    }

    pub fn fd(&self) -> RawFd {
        self.stream.as_raw_fd()
    }

    /// The body of the next frame. Without `until`, it waits until the peer sends one or closes. A frame that has come is
    /// read even after `until`: whoever waits for it was at other work, and the peer was in time.
    pub fn next(&self, max: usize, until: Option<Instant>) -> Result<Next, FrameError> {
        let max = if crate::store::private_temp() { max.min(CELL_FRAME_BYTES) } else { max };
        let mut held = self.held.borrow_mut();
        let mut chunk = [0u8; 1 << 14];
        loop {
            if let Some(header) = held.first_chunk::<4>() {
                let length = u32::from_be_bytes(*header) as usize;
                if length > max {
                    return Err(FrameError::TooLarge(length));
                }
                let (start, end) = (header.len(), header.len() + length);
                if held.len() >= end {
                    let rest = held.split_off(end);
                    return Ok(Next::Frame(std::mem::replace(&mut *held, rest).split_off(start)));
                }
            }
            let left = until.map(|until| until.saturating_duration_since(Instant::now()));
            let over = left.is_some_and(|left| left.is_zero());
            self.stream.set_read_timeout(left.map(|left| left.max(SHORTEST))).map_err(FrameError::Io)?;
            match (&self.stream).read(&mut chunk) {
                Ok(0) if held.is_empty() => return Ok(Next::Ended),
                Ok(0) => return Err(FrameError::Truncated),
                Ok(read) => held.extend_from_slice(&chunk[..read]),
                Err(error) => match error.kind() {
                    io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut if over => return Ok(Next::Late),
                    io::ErrorKind::Interrupted | io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut => {}
                    _ => return Err(FrameError::Io(error)),
                },
            }
        }
    }

    pub fn send(&self, body: &[u8]) -> io::Result<()> {
        if crate::store::private_temp() && body.len() > CELL_FRAME_BYTES {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "a cell frame exceeds its bound"));
        }
        write_frame(&mut &self.stream, body)
    }
}

/// Write one frame: the length prefix and the body in a single write, so a frame is never interleaved.
fn write_frame<W: Write>(writer: &mut W, body: &[u8]) -> io::Result<()> {
    let length = u32::try_from(body.len())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "a frame body exceeds 4 GiB"))?;
    let mut frame = Vec::with_capacity(4 + body.len());
    frame.extend_from_slice(&length.to_be_bytes());
    frame.extend_from_slice(body);
    writer.write_all(&frame)?;
    writer.flush()
}

/// Decode a frame body as one JSON object.
pub fn decode_object(body: &[u8]) -> Result<Map<String, Value>, FrameError> {
    match serde_json::from_slice::<Value>(body) {
        Ok(Value::Object(object)) => Ok(object),
        _ => Err(FrameError::NotAnObject),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn framed(body: &[u8]) -> Vec<u8> {
        let mut out = Vec::new();
        write_frame(&mut out, body).unwrap();
        out
    }

    #[test]
    fn a_frame_is_a_big_endian_length_then_the_body() {
        let bytes = framed(br#"{"op":"hello"}"#);
        assert_eq!(&bytes[..4], &[0, 0, 0, 14]);
        assert_eq!(&bytes[4..], br#"{"op":"hello"}"#);
    }

    /// A line whose peer sent `bytes`, and the peer.
    fn sent(bytes: &[u8]) -> (Line, UnixStream) {
        let (ours, mut theirs) = UnixStream::pair().unwrap();
        theirs.write_all(bytes).unwrap();
        (Line::new(ours), theirs)
    }

    fn object(next: Next) -> Value {
        let Next::Frame(body) = next else { panic!("{next:?}") };
        Value::Object(decode_object(&body).unwrap())
    }

    #[test]
    fn consecutive_frames_read_back_in_order_then_end_cleanly() {
        let mut bytes = framed(br#"{"id":"a"}"#);
        bytes.extend(framed("{\"id\":\"b\",\"text\":\"caf\u{e9} \u{1f33f}\"}".as_bytes()));
        let (line, peer) = sent(&bytes);
        assert_eq!(object(line.next(MAX_REQUEST_BYTES, None).unwrap()), json!({"id": "a"}));
        assert_eq!(
            object(line.next(MAX_REQUEST_BYTES, None).unwrap()),
            json!({"id": "b", "text": "caf\u{e9} \u{1f33f}"})
        );
        drop(peer);
        assert_eq!(line.next(MAX_REQUEST_BYTES, None).unwrap(), Next::Ended);
    }

    #[test]
    fn a_stream_that_ends_inside_the_header_or_the_body_is_truncated() {
        let whole = framed(br#"{"id":"a"}"#);
        for cut in [2, 4 + 3] {
            let (line, peer) = sent(&whole[..cut]);
            drop(peer);
            assert!(matches!(line.next(MAX_REQUEST_BYTES, None), Err(FrameError::Truncated)));
        }
    }

    #[test]
    fn an_oversized_length_is_refused_before_its_body_arrives() {
        let (line, _peer) = sent(&((MAX_REQUEST_BYTES as u32) + 1).to_be_bytes());
        assert!(matches!(
            line.next(MAX_REQUEST_BYTES, None),
            Err(FrameError::TooLarge(length)) if length == MAX_REQUEST_BYTES + 1
        ));
    }

    /// Catches a wait that loses the start of the frame it gave up on, so that the connection reads nonsense after it.
    #[test]
    fn a_read_that_ran_out_of_time_leaves_the_frame_whole() {
        let bytes = framed(br#"{"id":"a"}"#);
        let (line, mut peer) = sent(&bytes[..7]);
        let soon = || Some(Instant::now() + Duration::from_millis(5));
        assert_eq!(line.next(MAX_REQUEST_BYTES, soon()).unwrap(), Next::Late);
        peer.write_all(&bytes[7..]).unwrap();
        assert_eq!(object(line.next(MAX_REQUEST_BYTES, None).unwrap()), json!({"id": "a"}));
    }

    /// Catches an answer that came in time and is thrown away, because the request was at other work until its time was over.
    #[test]
    fn a_frame_that_has_come_is_read_after_its_time() {
        let (line, _peer) = sent(&framed(br#"{"id":"a"}"#));
        let over = Some(Instant::now());
        assert_eq!(object(line.next(MAX_REQUEST_BYTES, over).unwrap()), json!({"id": "a"}));
        assert_eq!(line.next(MAX_REQUEST_BYTES, over).unwrap(), Next::Late);
    }

    #[test]
    fn only_a_utf8_json_object_decodes() {
        for body in [&b"[1,2]"[..], b"\"text\"", b"{\"id\":", b"\xff\xfe{}", b""] {
            assert!(
                matches!(decode_object(body), Err(FrameError::NotAnObject)),
                "{body:?}"
            );
        }
        assert!(decode_object(b"{}").unwrap().is_empty());
    }
}
