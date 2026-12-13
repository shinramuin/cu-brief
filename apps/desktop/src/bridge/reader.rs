//! One lazy child for read-only entry, score, thread and review queries. Concurrent
//! callers queue off the UI thread. No network listener or background import.
use std::{
    io::{BufRead, BufReader, Read, Write},
    process::{Child, Command, Stdio},
    sync::{
        mpsc::{self, Receiver, RecvTimeoutError, SyncSender},
        OnceLock,
    },
    thread,
    time::{Duration, Instant},
};

const MAX_REPLY: usize = 8 * 1024 * 1024;
const IDLE: Duration = Duration::from_secs(60);
const DEADLINE: Duration = Duration::from_secs(25);

#[derive(Debug, PartialEq)]
enum Reply {
    Data(Vec<u8>),
    Failed,
    OneShot,
}

struct Job {
    line: Vec<u8>,
    deadline: Instant,
    reply: SyncSender<Reply>,
}

fn allowed(args: &[&str]) -> bool {
    matches!(
        args,
        ["entry", _]
            | ["scores"]
            | [
                "time-thread",
                _,
                "--offset" | "--before" | "--after",
                _,
                "--limit",
                _
            ]
            | ["time-thread", _, "--nearby", "--limit", _]
            | [
                "review-messages",
                "--hours",
                _,
                "--source",
                _,
                "--offset",
                _,
                "--limit",
                _
            ]
    )
}

pub(crate) fn query(args: &[&str]) -> Result<Vec<u8>, String> {
    // Keep the legacy fallback just as narrow as the pipe.
    if !allowed(args) {
        return Err("Неизвестный запрос к архиву.".into());
    }
    static READER: OnceLock<Reader> = OnceLock::new();
    let reader = READER.get_or_init(|| {
        Reader::new(
            || {
                let mut command = Command::new(super::cli());
                command.env("PYTHONIOENCODING", "utf-8").arg("local-reader");
                command
            },
            IDLE,
        )
    });
    match reader.call(args) {
        Reply::Data(result) => Ok(result),
        Reply::Failed => Err("Не удалось прочитать локальный архив.".into()),
        Reply::OneShot => super::invoke(args),
    }
}

struct Reader(SyncSender<Job>);

impl Reader {
    fn new(command: impl Fn() -> Command + Send + 'static, idle: Duration) -> Self {
        let (send, jobs) = mpsc::sync_channel::<Job>(8);
        thread::spawn(move || {
            let mut session: Option<Session> = None;
            let mut supported = true;
            loop {
                let next = if session.is_some() {
                    jobs.recv_timeout(idle)
                } else {
                    jobs.recv().map_err(|_| RecvTimeoutError::Disconnected)
                };
                let job = match next {
                    Ok(job) => job,
                    Err(RecvTimeoutError::Disconnected) => return,
                    Err(RecvTimeoutError::Timeout) => {
                        session = None;
                        continue;
                    }
                };
                if Instant::now() >= job.deadline {
                    continue;
                }
                if supported && session.is_none() {
                    session = Session::start(command(), job.deadline);
                    // A desktop build can be paired with an older CLI. Probe once.
                    supported = session.is_some();
                }
                if Instant::now() >= job.deadline {
                    continue;
                }
                let result = match &mut session {
                    None => Reply::OneShot,
                    Some(child) => match child.request(&job) {
                        Some(reply) => reply,
                        None => {
                            session = None;
                            Reply::Failed
                        }
                    },
                };
                let _ = job.reply.send(result);
            }
        });
        Self(send)
    }

    fn call(&self, args: &[&str]) -> Reply {
        let Ok(mut line) = serde_json::to_vec(args) else {
            return Reply::Failed;
        };
        line.push(b'\n');
        if line.len() > 512 {
            return Reply::Failed;
        }
        let (reply, result) = mpsc::sync_channel(1);
        let deadline = Instant::now() + DEADLINE;
        if self
            .0
            .try_send(Job {
                line,
                deadline,
                reply,
            })
            .is_err()
        {
            return Reply::Failed;
        }
        result.recv_timeout(DEADLINE).unwrap_or(Reply::Failed)
    }
}

fn frame(output: &mut impl BufRead) -> Option<Vec<u8>> {
    let mut line = Vec::new();
    output
        .take((MAX_REPLY + 1) as u64)
        .read_until(b'\n', &mut line)
        .ok()?;
    (line.pop() == Some(b'\n')).then_some(line)
}

struct Session {
    child: Child,
    frames: Receiver<Vec<u8>>,
    healthy: bool,
}

impl Session {
    fn start(mut cmd: Command, deadline: Instant) -> Option<Session> {
        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .ok()?;
        let mut output = BufReader::new(child.stdout.take()?);
        let (send, frames) = mpsc::sync_channel(1);
        thread::spawn(move || {
            while let Some(line) = frame(&mut output) {
                if send.send(line).is_err() {
                    break;
                }
            }
        });
        let mut session = Session {
            child,
            frames,
            healthy: false,
        };
        if session.receive(deadline)? != b"CU-READER/1" {
            return None;
        }
        session.healthy = true;
        Some(session)
    }

    fn receive(&self, deadline: Instant) -> Option<Vec<u8>> {
        self.frames
            .recv_timeout(deadline.saturating_duration_since(Instant::now()))
            .ok()
    }

    fn request(&mut self, job: &Job) -> Option<Reply> {
        self.healthy = false;
        self.child.stdin.as_mut()?.write_all(&job.line).ok()?;
        let line = self.receive(job.deadline)?;
        let result = match line.as_slice() {
            b"!" => Reply::Failed,
            b"~" => Reply::OneShot,
            [b'{' | b'[', ..] | b"null" => Reply::Data(line),
            _ => return None,
        };
        self.healthy = true;
        Some(result)
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        // EOF asks our private reader to exit cleanly. Reap only this child.
        self.child.stdin.take();
        if !self.healthy {
            let _ = self.child.kill();
        }
        let _ = self.child.wait();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn time_reads_accept_only_the_supported_page_shapes() {
        assert!(allowed(&["time-thread", "3", "--nearby", "--limit", "7"]));
        for flag in ["--before", "--after", "--offset"] {
            assert!(allowed(&["time-thread", "3", flag, "1", "--limit", "7"]));
        }
        assert!(!allowed(&[
            "time-thread",
            "3",
            "--sync",
            "2",
            "--limit",
            "7"
        ]));
        assert!(!allowed(&[
            "time-thread",
            "3",
            "--nearby",
            "2",
            "--limit",
            "7"
        ]));
    }

    #[test]
    fn bounded_frames_reject_oversized_or_partial_output_without_invalidating_utf8() {
        let mut bytes = Cursor::new("Ответ\n{}\nunfinished");
        assert_eq!(frame(&mut bytes).unwrap(), "Ответ".as_bytes());
        assert_eq!(frame(&mut bytes).unwrap(), b"{}");
        assert!(frame(&mut bytes).is_none());
        assert!(frame(&mut Cursor::new(vec![b'x'; MAX_REPLY + 1])).is_none());
    }

    #[cfg(unix)]
    fn helper(script: &'static str, idle: Duration) -> Reader {
        Reader::new(
            move || {
                let mut command = Command::new("sh");
                command.args(["-c", script]);
                command
            },
            idle,
        )
    }

    #[test]
    #[cfg(unix)]
    fn idle_reader_exits_and_next_call_starts_cleanly() {
        let client = helper(
            r#"echo CU-READER/1; n=0; while read -r line; do n=$((n+1)); echo "[$n]"; done"#,
            Duration::from_millis(180),
        );
        assert_eq!(client.call(&["entry", "2"]), Reply::Data(b"[1]".to_vec()));
        assert_eq!(client.call(&["scores"]), Reply::Data(b"[2]".to_vec()));
        std::thread::sleep(Duration::from_millis(420));
        assert_eq!(client.call(&["scores"]), Reply::Data(b"[1]".to_vec()));
    }

    #[test]
    #[cfg(unix)]
    fn unsupported_protocol_uses_existing_cli_and_missing_rows_do_not_retry() {
        let old = helper("exit 2", Duration::from_secs(2));
        assert_eq!(old.call(&["scores"]), Reply::OneShot);
        let client = helper(
            r#"echo CU-READER/1; read -r line; echo '!'; read -r line; echo '~'; read -r line; echo '{}'"#,
            Duration::from_secs(2),
        );
        assert_eq!(client.call(&["entry", "99"]), Reply::Failed);
        assert_eq!(client.call(&["entry", "3"]), Reply::OneShot);
        assert_eq!(client.call(&["entry", "4"]), Reply::Data(b"{}".to_vec()));
    }

    #[test]
    fn a_write_action_cannot_use_the_fallback() {
        assert!(query(&["sync"]).is_err());
        assert!(query(&["open-original", "42"]).is_err());
    }

    #[test]
    #[cfg(unix)]
    fn simultaneous_readers_never_receive_another_request_result() {
        let client = helper(
            r#"echo CU-READER/1; while IFS= read -r line; do printf '%s\n' "$line"; done"#,
            Duration::from_secs(3),
        );
        std::thread::scope(|s| {
            for id in ["1", "2", "3", "4"] {
                let reader = &client;
                s.spawn(move || {
                    let args = ["entry", id];
                    assert_eq!(
                        reader.call(&args),
                        Reply::Data(serde_json::to_vec(&args).unwrap())
                    );
                });
            }
        });
    }
}
