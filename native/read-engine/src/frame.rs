//! The wire frame: a 4-byte big-endian length, then that many bytes of one UTF-8 JSON object.

use std::fmt;
use std::io::{self, Read, Write};

use serde_json::{Map, Value};

/// The largest frame a client may send. A request carries tool arguments and small per-request inputs,
/// never page bodies, so a larger length means a broken or hostile peer.
pub const MAX_REQUEST_BYTES: usize = 16 << 20;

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

/// Read one frame body. `Ok(None)` is a clean end of stream between frames.
pub fn read_frame<R: Read>(reader: &mut R, max: usize) -> Result<Option<Vec<u8>>, FrameError> {
    let mut header = [0u8; 4];
    let mut filled = 0;
    while filled < header.len() {
        match reader.read(&mut header[filled..]) {
            Ok(0) if filled == 0 => return Ok(None),
            Ok(0) => return Err(FrameError::Truncated),
            Ok(read) => filled += read,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
            Err(error) => return Err(FrameError::Io(error)),
        }
    }
    let length = u32::from_be_bytes(header) as usize;
    if length > max {
        return Err(FrameError::TooLarge(length));
    }
    let mut body = vec![0u8; length];
    reader
        .read_exact(&mut body)
        .map_err(|error| match error.kind() {
            io::ErrorKind::UnexpectedEof => FrameError::Truncated,
            _ => FrameError::Io(error),
        })?;
    Ok(Some(body))
}

/// Write one frame: the length prefix and the body in a single write, so a frame is never interleaved.
pub fn write_frame<W: Write>(writer: &mut W, body: &[u8]) -> io::Result<()> {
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
    use std::io::Cursor;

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

    #[test]
    fn consecutive_frames_read_back_in_order_then_end_cleanly() {
        let mut stream = framed(br#"{"id":"a"}"#);
        stream.extend(framed(
            "{\"id\":\"b\",\"text\":\"caf\u{e9} \u{1f33f}\"}".as_bytes(),
        ));
        let mut reader = Cursor::new(stream);
        let first =
            decode_object(&read_frame(&mut reader, MAX_REQUEST_BYTES).unwrap().unwrap()).unwrap();
        let second =
            decode_object(&read_frame(&mut reader, MAX_REQUEST_BYTES).unwrap().unwrap()).unwrap();
        assert_eq!(Value::Object(first), json!({"id": "a"}));
        assert_eq!(
            Value::Object(second),
            json!({"id": "b", "text": "caf\u{e9} \u{1f33f}"})
        );
        assert!(read_frame(&mut reader, MAX_REQUEST_BYTES)
            .unwrap()
            .is_none());
    }

    #[test]
    fn a_stream_that_ends_inside_the_header_or_the_body_is_truncated() {
        let whole = framed(br#"{"id":"a"}"#);
        for cut in [2, 4 + 3] {
            let mut reader = Cursor::new(whole[..cut].to_vec());
            assert!(matches!(
                read_frame(&mut reader, MAX_REQUEST_BYTES),
                Err(FrameError::Truncated)
            ));
        }
    }

    #[test]
    fn an_oversized_length_is_refused_before_its_body_is_read() {
        let mut stream = ((MAX_REQUEST_BYTES as u32) + 1).to_be_bytes().to_vec();
        stream.extend_from_slice(b"{}");
        let mut reader = Cursor::new(stream);
        assert!(matches!(
            read_frame(&mut reader, MAX_REQUEST_BYTES),
            Err(FrameError::TooLarge(length)) if length == MAX_REQUEST_BYTES + 1
        ));
        assert_eq!(reader.position(), 4);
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
