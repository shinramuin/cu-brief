//! One progress report per line for the import and connection commands.
use std::io::{BufRead, Read};

// Reports contain source names, stages and counters, never record bodies.
const MAX_REPORT: usize = 16 * 1024;

pub(super) fn drain<T: serde::de::DeserializeOwned>(
    mut output: impl BufRead,
    mut publish: impl FnMut(T),
) -> bool {
    let mut valid = true;
    let mut line = Vec::new();
    loop {
        line.clear();
        let size = match output
            .by_ref()
            .take((MAX_REPORT + 1) as u64)
            .read_until(b'\n', &mut line)
        {
            Ok(0) => return valid,
            Ok(n) => n,
            Err(_) => return false,
        };
        // Even a corrupted report must not close the pipe on a running import.
        // Discard the rest of an oversized line without allocating for it.
        if size > MAX_REPORT {
            valid = false;
            if line.last() != Some(&b'\n') && output.skip_until(b'\n').is_err() {
                return false;
            }
            continue;
        }
        match serde_json::from_slice(&line) {
            Ok(event) => publish(event),
            Err(_) => valid = false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::BufReader;

    fn read(bytes: &[u8]) -> (bool, Vec<u32>) {
        let mut events = Vec::new();
        let ok = drain(BufReader::with_capacity(3, bytes), |event| {
            events.push(event)
        });
        (ok, events)
    }

    #[test]
    fn accepts_crlf_and_an_unterminated_final_record() {
        assert_eq!(read(b"1\r\n2\n3"), (true, vec![1, 2, 3]));
    }

    #[test]
    fn newline_at_the_limit_cannot_swallow_the_next_report() {
        let mut bytes = vec![b' '; MAX_REPORT - 1];
        bytes.extend_from_slice(b"7\n8\n");
        assert_eq!(read(&bytes), (false, vec![8]));
        bytes.remove(0);
        assert_eq!(read(&bytes), (true, vec![7, 8]));
    }

    #[test]
    fn malformed_json_and_invalid_utf8_do_not_close_the_child_pipe() {
        assert_eq!(read(b"1\nbad\n2\n\xff\n3\n"), (false, vec![1, 2, 3]));
    }

    #[test]
    fn overlong_report_is_discarded_in_full_before_reading_the_next_one() {
        // A valid JSON value padded beyond a normal report must never be
        // interpreted as one or more valid events at a buffer boundary.
        let mut bytes = vec![b' '; 128 * 1024];
        bytes.extend_from_slice(b"7\n8\n");
        assert_eq!(read(&bytes), (false, vec![8]));
    }
}
