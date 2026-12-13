//! Each local search owns a short-lived SQLite connection and cancellation signal.
use super::{find, Query, Results, SearchError};
use rusqlite::{Connection, InterruptHandle};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, OnceLock,
};

#[derive(Default)]
pub(super) struct Cancellation {
    requested: AtomicBool,
    reader: OnceLock<InterruptHandle>,
}

impl Cancellation {
    pub(super) fn cancel(&self) {
        // Prefix scans can spend a long time in FTS between progress callbacks.
        // Interrupt that statement now, and keep the flag for gaps between reads.
        self.requested.store(true, Ordering::Release);
        if let Some(reader) = self.reader.get() {
            reader.interrupt();
        }
    }

    fn requested(&self) -> bool {
        self.requested.load(Ordering::Acquire)
    }
}

pub struct Job {
    pub query: Query,
    pub revision: u64,
    pub(super) cancel: Arc<Cancellation>,
}

impl Job {
    pub fn cancelled(&self) -> bool {
        self.cancel.requested()
    }

    pub fn run(self) -> Result<Results, SearchError> {
        if self.cancelled() {
            return Err(SearchError::Unavailable);
        }
        let db = crate::schedule::open().map_err(|_| SearchError::Unavailable)?;
        self.prepare_reader(&db)?;
        find(&db, &self.query)
    }

    fn prepare_reader(&self, db: &Connection) -> Result<(), SearchError> {
        self.cancel.reader.get_or_init(|| db.get_interrupt_handle());
        // A request may have arrived while opening the database.
        if self.cancelled() {
            return Err(SearchError::Unavailable);
        }
        let cancel = self.cancel.clone();
        db.progress_handler(2000, Some(move || cancel.requested()));
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use crate::search::SearchState;
    use rusqlite::{Connection, ErrorCode};
    use std::{sync::mpsc::channel, thread, time::Duration};

    #[test]
    fn changing_the_query_interrupts_only_its_active_reader_between_callbacks() {
        let mut state = SearchState::default();
        state.invalidate(false);
        let job = state.begin().unwrap();
        let (started, ready) = channel();
        let (resume, wait) = channel();
        let timeout = Duration::from_secs(5);
        let reader = thread::spawn(move || {
            let db = Connection::open_in_memory().unwrap();
            job.prepare_reader(&db).unwrap();
            // Stand in for a slow FTS operation that does not poll the flag.
            let mut first = Some(started);
            db.progress_handler(
                64,
                Some(move || {
                    if let Some(signal) = first.take() {
                        signal.send(()).unwrap();
                        wait.recv_timeout(timeout).unwrap();
                    }
                    false
                }),
            );
            db.query_row(
                "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<50000)
                 SELECT sum(i) FROM n",
                [],
                |row| row.get::<_, i64>(0),
            )
        });
        ready.recv_timeout(timeout).unwrap();
        state.invalidate(false);
        resume.send(()).unwrap();
        let error = reader.join().unwrap().unwrap_err();
        assert_eq!(
            error.sqlite_error_code(),
            Some(ErrorCode::OperationInterrupted)
        );
        // More keystrokes may arrive after SQLite closes and before finish().
        state.invalidate(false);
        let other = Connection::open_in_memory().unwrap();
        assert_eq!(
            other
                .query_row("SELECT 1", [], |r| r.get::<_, i32>(0))
                .unwrap(),
            1
        );
    }

    #[test]
    fn cancelled_before_the_connection_opens_never_starts_a_read() {
        let mut state = SearchState::default();
        state.invalidate(false);
        let job = state.begin().unwrap();
        state.leave();
        assert!(job
            .prepare_reader(&Connection::open_in_memory().unwrap())
            .is_err());
    }
}
