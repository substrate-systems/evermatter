//! The files of a pack's zip (`format.read_zip`, `archive_members`), as Python's `zipfile` reads them.
//!
//! The central directory at the end is the truth, and each member must agree with it. The engine reads the zip that
//! Evermatter and the common tools write: one directory that ends with the file, and members that are stored or deflated
//! in places of their own. Every other archive goes back, whether Python reads it or not.

use std::collections::BTreeMap;

use miniz_oxide::deflate::compress_to_vec;
use miniz_oxide::inflate::core::{decompress, inflate_flags, DecompressorOxide};
use miniz_oxide::inflate::TINFLStatus;

use super::yaml_text::holds;
use super::UNPORTED;
use crate::fold;
use crate::protocol::Reason;

/// `format.MAX_ENTRIES`.
const MAX_ENTRIES: usize = 256;
/// `format.MAX_PART_BYTES`.
const MAX_PART_BYTES: usize = 256 * 1024;
/// `format.MAX_TOTAL_BYTES`.
const MAX_TOTAL_BYTES: usize = 1024 * 1024;
/// The content, stored or deflated, and its directory, as in `format.MAX_ZIP_BYTES`.
pub const MAX_ZIP_BYTES: usize = MAX_TOTAL_BYTES + MAX_ENTRIES * 1024;

const END: &[u8] = b"PK\x05\x06";
const END_BYTES: usize = 22;
/// What stands before the end record of a zip with 64-bit sizes, and how long it is.
const LOCATOR: &[u8] = b"PK\x06\x07";
const LOCATOR_BYTES: usize = 20;
const CENTRAL: &[u8] = b"PK\x01\x02";
const CENTRAL_BYTES: usize = 46;
const LOCAL: &[u8] = b"PK\x03\x04";
const LOCAL_BYTES: usize = 30;

/// The flags of a member: how hard the writer tried, sizes that follow the data, and a name in UTF-8.
const EFFORT: usize = 0x6;
const SIZES_FOLLOW: usize = 0x8;
const UTF8_NAME: usize = 0x800;
/// The newest version of the format that `zipfile` opens.
const NEWEST: usize = 63;
const STORED: usize = 0;
const DEFLATED: usize = 8;
/// The kinds of an extra field that change the sizes or the name of a member.
const CHANGING: [usize; 2] = [0x0001, 0x7075];

/// Little-endian fields of a record of the archive.
struct Fields<'a>(&'a [u8]);

impl Fields<'_> {
    fn two(&self, at: usize) -> usize {
        usize::from(u16::from_le_bytes([self.0[at], self.0[at + 1]]))
    }

    fn four(&self, at: usize) -> usize {
        self.two(at) | self.two(at + 2) << 16
    }
}

/// The `length` bytes at `at`, which start with `mark`.
fn record<'a>(data: &'a [u8], at: usize, length: usize, mark: &[u8]) -> Result<Fields<'a>, Reason> {
    let found = at.checked_add(length).and_then(|end| data.get(at..end)).filter(|found| found.starts_with(mark));
    found.map(Fields).ok_or(UNPORTED)
}

fn part(data: &[u8], at: usize, length: usize) -> Result<&[u8], Reason> {
    at.checked_add(length).and_then(|end| data.get(at..end)).ok_or(UNPORTED)
}

/// One entry of the central directory.
struct Entry<'a> {
    name: &'a [u8],
    flags: usize,
    method: usize,
    crc: usize,
    packed: usize,
    size: usize,
    /// Where the member starts.
    at: usize,
}

/// The files of the archive by their names, in the order of the code points. `step` runs before each member is read.
pub fn read(data: &[u8], step: &dyn Fn() -> Result<(), Reason>) -> Result<BTreeMap<String, Vec<u8>>, Reason> {
    holds(data.len() <= MAX_ZIP_BYTES)?;
    let (entries, directory) = entries(data)?;
    let mut files = BTreeMap::new();
    let mut total = 0;
    let mut members = Vec::new();
    for entry in &entries {
        let data_at = member(data, entry)?;
        members.push((entry.at, data_at + entry.packed));
        // Python passes a folder over, whatever its entry says.
        if entry.name.ends_with(b"/") {
            continue;
        }
        total += entry.size;
        holds(entry.size <= MAX_PART_BYTES && total <= MAX_TOTAL_BYTES)?;
        files.insert(path(entry)?, (data_at, entry));
    }
    // No member reaches into another one or into the directory.
    members.sort_unstable();
    members.push((directory, directory));
    holds(members.windows(2).all(|pair| pair[0].1 <= pair[1].0))?;
    let folders = entries.iter().filter(|entry| entry.name.ends_with(b"/")).count();
    holds(files.len() + folders == entries.len())?;
    files
        .into_iter()
        .map(|(name, (at, entry))| {
            step()?;
            Ok((name, content(part(data, at, entry.packed)?, entry)?))
        })
        .collect()
}

/// The entries of the central directory, and where it starts.
fn entries(data: &[u8]) -> Result<(Vec<Entry<'_>>, usize), Reason> {
    let end = data.len().checked_sub(END_BYTES).ok_or(UNPORTED)?;
    let last = record(data, end, END_BYTES, END)?;
    let long = end.checked_sub(LOCATOR_BYTES).is_some_and(|at| data[at..].starts_with(LOCATOR));
    let (count, size, start) = (last.two(10), last.four(12), last.four(16));
    // One disk, no comment, and the directory right before the end.
    holds(!long && last.four(4) == 0 && last.two(8) == count && last.two(20) == 0)?;
    holds(count <= MAX_ENTRIES && start.checked_add(size) == Some(end))?;
    let mut found = Vec::new();
    let mut at = start;
    while at < end {
        let fields = record(&data[..end], at, CENTRAL_BYTES, CENTRAL)?;
        let (name, extra, comment) = (fields.two(28), fields.two(30), fields.two(32));
        let entry = Entry {
            name: part(&data[..end], at + CENTRAL_BYTES, name)?,
            flags: fields.two(8),
            method: fields.two(10),
            crc: fields.four(16),
            packed: fields.four(20),
            size: fields.four(24),
            at: fields.four(42),
        };
        extra_fields(part(&data[..end], at + CENTRAL_BYTES + name, extra)?)?;
        part(&data[..end], at + CENTRAL_BYTES + name + extra, comment)?;
        // `stat.S_ISLNK` of the mode in the high half.
        let link = fields.two(40) & 0xf000 == 0xa000;
        let known =
            entry.flags & !(EFFORT | SIZES_FOLLOW | UTF8_NAME) == 0 && [STORED, DEFLATED].contains(&entry.method);
        holds(!link && known && fields.two(6) <= NEWEST && fields.two(34) == 0)?;
        found.push(entry);
        at += CENTRAL_BYTES + name + extra + comment;
    }
    holds(at == end && found.len() == count)?;
    Ok((found, start))
}

/// `zipfile.ZipInfo._decodeExtra`, for the fields that change nothing.
fn extra_fields(mut extra: &[u8]) -> Result<(), Reason> {
    while !extra.is_empty() {
        let field = record(extra, 0, 4, b"")?;
        holds(!CHANGING.contains(&field.two(0)))?;
        extra = extra.get(4 + field.two(2)..).ok_or(UNPORTED)?;
    }
    Ok(())
}

/// Where the data of a member starts. Its own header must say what the directory says.
fn member(data: &[u8], entry: &Entry) -> Result<usize, Reason> {
    let fields = record(data, entry.at, LOCAL_BYTES, LOCAL)?;
    let (name, extra) = (fields.two(26), fields.two(28));
    holds(fields.two(6) == entry.flags && fields.two(8) == entry.method)?;
    if entry.flags & SIZES_FOLLOW == 0 {
        holds((fields.four(14), fields.four(18), fields.four(22)) == (entry.crc, entry.packed, entry.size))?;
    }
    holds(part(data, entry.at + LOCAL_BYTES, name)? == entry.name)?;
    let at = entry.at + LOCAL_BYTES + name + extra;
    part(data, at, entry.packed)?;
    Ok(at)
}

/// `archive_members.validated_member` for a name that Python keeps as it is.
fn path(entry: &Entry) -> Result<String, Reason> {
    let name = std::str::from_utf8(entry.name).map_err(|_| UNPORTED)?;
    // Without the flag a name is in an old code page.
    holds(name.is_ascii() || entry.flags & UTF8_NAME != 0)?;
    let plain = name.split('/').all(|part| !matches!(part, "" | "." | ".."))
        && !name.contains(|c: char| c == '\\' || c.is_control())
        // The letter of a drive.
        && name.chars().nth(1) != Some(':')
        && fold::nfkc(name).as_deref() == Some(name);
    holds(plain)?;
    Ok(name.to_owned())
}

/// `source.zip_bytes`: the files in the order of their names, each deflated, of one date and one mode. The compressed
/// bytes are not zlib's; every other byte is `zipfile`'s, for names in ASCII alone.
pub fn write(files: &BTreeMap<String, Vec<u8>>) -> Result<Vec<u8>, Reason> {
    /// 1980-01-01, midnight.
    const DATE: [u8; 4] = [0, 0, 0x21, 0];
    /// The version that writes and the one that a reader needs, and a file that its owner writes and all read.
    const VERSION: u8 = 20;
    const UNIX: u8 = 3;
    const MODE: u32 = 0o644 << 16;
    let four = |size: usize| u32::try_from(size).map(u32::to_le_bytes).map_err(|_| UNPORTED);
    let (mut out, mut directory) = (Vec::new(), Vec::new());
    for (name, bytes) in files {
        holds(name.is_ascii())?;
        let packed = compress_to_vec(bytes, EFFORT_OF_ZLIB);
        let (at, length) = (four(out.len())?, u16::try_from(name.len()).map_err(|_| UNPORTED)?.to_le_bytes());
        let mut head = vec![VERSION, 0, 0, 0, DEFLATED as u8, 0];
        head.extend(DATE);
        head.extend([crc32(bytes).to_le_bytes(), four(packed.len())?, four(bytes.len())?].concat());
        head.extend([length, [0, 0]].concat());
        out.extend([LOCAL, &head, name.as_bytes(), &packed].concat());
        let attributes = [&[0; 6][..], &MODE.to_le_bytes(), &at].concat();
        directory.extend([CENTRAL, &[VERSION, UNIX], &head, &attributes, name.as_bytes()].concat());
    }
    let count = u16::try_from(files.len()).map_err(|_| UNPORTED)?.to_le_bytes();
    let (size, start) = (four(directory.len())?, four(out.len())?);
    out.extend([&directory, END, &[0; 4], &count, &count, &size, &start, &[0; 2]].concat());
    Ok(out)
}

/// The effort that zlib takes when none is asked for.
const EFFORT_OF_ZLIB: u8 = 6;

/// The bytes of a member, which its size and its checksum prove.
fn content(packed: &[u8], entry: &Entry) -> Result<Vec<u8>, Reason> {
    let bytes = if entry.method == STORED {
        packed.to_vec()
    } else {
        // The size is within the bound of a part.
        let mut bytes = vec![0; entry.size];
        let flags = inflate_flags::TINFL_FLAG_USING_NON_WRAPPING_OUTPUT_BUF;
        let (status, read, written) = decompress(&mut DecompressorOxide::new(), packed, &mut bytes, 0, flags);
        holds(status == TINFLStatus::Done && read == packed.len() && written == bytes.len())?;
        bytes
    };
    holds(bytes.len() == entry.size && crc32(&bytes) as usize == entry.crc)?;
    Ok(bytes)
}

/// The checksum of a zip's member.
fn crc32(bytes: &[u8]) -> u32 {
    const TABLE: [u32; 256] = {
        let mut table = [0; 256];
        let mut at = 0;
        while at < 256 {
            let (mut value, mut bit) = (at as u32, 0);
            while bit < 8 {
                value = if value & 1 == 1 { 0xedb8_8320 ^ value >> 1 } else { value >> 1 };
                bit += 1;
            }
            table[at] = value;
            at += 1;
        }
        table
    };
    !bytes.iter().fold(!0, |crc, byte| TABLE[(crc as u8 ^ byte) as usize] ^ crc >> 8)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A zip of stored members, whose bytes a test changes.
    fn zip(files: &[(&str, &[u8])]) -> Vec<u8> {
        let (mut out, mut directory) = (Vec::new(), Vec::new());
        for (name, bytes) in files {
            let at = out.len() as u32;
            let sizes = [crc32(bytes), bytes.len() as u32, bytes.len() as u32].map(u32::to_le_bytes).concat();
            let head =
                [&[20, 0, 0, 8, 0, 0, 0, 0, 0, 0][..], &sizes, &(name.len() as u16).to_le_bytes(), &[0, 0]].concat();
            out.extend([LOCAL, &head, name.as_bytes(), bytes].concat());
            directory.extend([CENTRAL, &[20, 0], &head, &[0; 10], &at.to_le_bytes(), name.as_bytes()].concat());
        }
        let count = (files.len() as u16).to_le_bytes();
        let start = (out.len() as u32).to_le_bytes();
        let size = (directory.len() as u32).to_le_bytes();
        [&out[..], &directory, END, &[0; 4], &count, &count, &size, &start, &[0; 2]].concat()
    }

    fn names(data: &[u8]) -> Option<Vec<String>> {
        read(data, &|| Ok(())).ok().map(|files| files.into_keys().collect())
    }

    #[test]
    fn a_member_is_what_the_directory_and_its_checksum_say() {
        assert_eq!(crc32(b"123456789"), 0xcbf4_3926);
        let good = zip(&[("b.md", b"two"), ("a/õ.md", b"one"), ("a/", b""), ("B.md", b"")]);
        assert_eq!(
            names(&good),
            Some(vec!["B.md".into(), "a/õ.md".into(), "b.md".into()]),
            "by code point, without the folder"
        );
        assert_eq!(names(&zip(&[])), Some(vec![]));
        // Each byte of the headers that the engine reads, and each byte of the content, decides.
        let free = |at: usize| {
            let names = ["b.md", "a/õ.md", "a/", "B.md"].map(str::len);
            let mut starts = Vec::new();
            let mut from = 0;
            for (name, bytes) in names.iter().zip([3, 3, 0, 0]) {
                // The version that a member needs, and its time.
                starts.extend([from + 4, from + 5, from + 10, from + 11, from + 12, from + 13]);
                from += LOCAL_BYTES + name + bytes;
            }
            for name in names {
                // The writer, the lower byte of the version, the time, and the attributes but for the kind of the file.
                starts.extend([4, 5, 6, 12, 13, 14, 15, 36, 37, 38, 39, 40, 41].map(|field| from + field));
                from += CENTRAL_BYTES + name;
            }
            starts.contains(&at)
        };
        for at in 0..good.len() {
            let mut bad = good.clone();
            bad[at] ^= 0x10;
            assert!(
                free(at) || names(&bad) != names(&good) || read(&bad, &|| Ok(())) != read(&good, &|| Ok(())),
                "byte {at}"
            );
        }
        for end in 0..good.len() {
            assert_eq!(names(&good[..end]), None, "cut at {end}");
        }
        assert_eq!(names(&[&good[..], b"\n"].concat()), None, "bytes behind the end");
        assert_eq!(names(&[b"x", &good[..]].concat()), None, "bytes before the start");
        assert_eq!(read(&good, &|| Err(Reason::Deadline)), Err(Reason::Deadline));
    }

    #[test]
    fn a_name_that_python_changes_or_refuses_goes_back() {
        for name in ["", "/a", "a//b", "./a", "a/../b", "..", "a\\b", "C:a", "a\nb", "e\u{301}", "ﬁ", "\0"] {
            assert_eq!(names(&zip(&[(name, b"x")])), None, "{name:?}");
        }
        assert_eq!(names(&zip(&[("a", b"x"), ("a", b"x")])), None, "one name twice");
        assert_eq!(names(&zip(&[("ab:c d", b"x")])), Some(vec!["ab:c d".into()]));
    }

    #[test]
    fn each_bound_holds_at_the_bound_and_not_above() {
        let many = |count: usize| {
            let names: Vec<_> = (0..count).map(|at| format!("f{at}")).collect();
            zip(&names.iter().map(|name| (name.as_str(), &b""[..])).collect::<Vec<_>>())
        };
        assert!(names(&many(MAX_ENTRIES)).is_some() && names(&many(MAX_ENTRIES + 1)).is_none());
        let part = vec![b'a'; MAX_PART_BYTES + 1];
        assert!(names(&zip(&[("a", &part[1..])])).is_some() && names(&zip(&[("a", &part)])).is_none());
        let parts = [("a", &part[1..]), ("b", &part[1..]), ("c", &part[1..]), ("d", &part[1..])];
        assert!(names(&zip(&parts)).is_some() && names(&zip(&[&parts[..], &[("e", b"a")]].concat())).is_none());
    }

    #[test]
    fn a_deflated_member_ends_where_it_says() {
        // "hammer" and nothing, as raw deflate streams with fixed codes.
        let hammer = [0xcb, 0x48, 0xcc, 0xcd, 0x4d, 0x2d, 0x02, 0x00];
        let entry = |crc: u32, size: usize| Entry {
            name: b"a",
            flags: 0,
            method: DEFLATED,
            crc: crc as usize,
            packed: 0,
            size,
            at: 0,
        };
        let crc = crc32(b"hammer");
        assert_eq!(content(&hammer, &entry(crc, 6)), Ok(b"hammer".to_vec()));
        assert_eq!(content(&[3, 0], &entry(0, 0)), Ok(Vec::new()));
        for (packed, crc, size) in [
            (&hammer[..], crc, 5),
            (&hammer[..], crc, 7),
            (&hammer[..], crc ^ 1, 6),
            (&hammer[..], crc32(b"hamme"), 5),
            (&hammer[..7], crc, 6),
            (&[&hammer[..], &[0]].concat(), crc, 6),
            (&[7, 0], 0, 0),
            (&[], 0, 0),
        ] {
            assert_eq!(content(packed, &entry(crc, size)), Err(UNPORTED), "{packed:?} {size}");
        }
    }
}
