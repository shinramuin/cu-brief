//! Time observed by this window. A source may be queued for most of a refresh,
//! so its clock starts at the first work event, never at the plan.
use super::{Language, Phase, Pull, SourceProgress, SyncRun};
use crate::schedule::Moment;
use chrono::DateTime;
use std::time::{Duration, Instant};

pub fn duration_label(duration: Duration, l: Language) -> Option<String> {
    let seconds = duration.as_secs();
    let s = l.t(" с", "s");
    let m = l.t(" мин", "m");
    let h = l.t(" ч", "h");
    match seconds {
        0 => None,
        1..60 => Some(format!("{seconds}{s}")),
        60..3600 => Some(format!("{}{m} {:02}{s}", seconds / 60, seconds % 60)),
        _ => Some(format!("{}{h} {:02}{m}", seconds / 3600, seconds / 60 % 60)),
    }
}

impl Pull {
    // On partial, running and stopped runs success belongs to a previous run.
    pub fn success_duration(&self, now: Moment) -> Option<Duration> {
        if self.result != "ok" {
            return None;
        }
        let last = DateTime::parse_from_rfc3339(&self.success).ok()?;
        let start = DateTime::parse_from_rfc3339(&self.started).ok()?;
        if last > now || last <= start {
            return None;
        }
        (last - start).to_std().ok()
    }
}

impl SourceProgress {
    pub fn duration_at(&self, at: Instant) -> Option<Duration> {
        if matches!(self.phase, Phase::Busy | Phase::Skipped | Phase::Queued) {
            return None;
        }
        self.finished
            .unwrap_or(at)
            .checked_duration_since(self.started?)
    }
}

impl SyncRun {
    pub fn current(&self) -> Option<&SourceProgress> {
        self.sources.iter().find(|source| source.active())
    }

    pub fn timing_summary(&self, l: Language) -> Option<String> {
        let end = self.finished?;
        let total = duration_label(end.checked_duration_since(self.started)?, l)?;
        let mut summary = format!("{} {total}", l.t("Всего", "Total"));
        if let Some((source, label)) = self.longest(end, l) {
            summary.push_str(&format!(" · {} {label}", l.source(&source.key)));
        }
        Some(summary)
    }

    fn longest(&self, end: Instant, l: Language) -> Option<(&SourceProgress, String)> {
        let measured = self
            .sources
            .iter()
            .filter_map(|s| Some((s, s.duration_at(end)?)));
        let (source, time) = measured.clone().max_by_key(|(_, d)| *d)?;
        let label = duration_label(time, l)?;
        let second = measured
            .filter(|(s, _)| s.key != source.key)
            .map(|(_, time)| time)
            .max()?;
        (duration_label(second, l).as_ref() != Some(&label)).then_some((source, label))
    }
}

#[cfg(test)]
mod tests {
    use super::super::{Stop, STOPPED};
    use super::*;
    use crate::preferences::Language::{En, Ru};

    fn event(run: &mut SyncRun, secs: u64, json: &str) {
        run.apply_at(
            serde_json::from_str(json).unwrap(),
            run.started + Duration::from_secs(secs),
        );
    }

    #[test]
    fn only_observed_work_counts_and_late_events_cannot_extend_it() {
        let mut run = SyncRun::default();
        let start = run.started;
        let at = |s| start + Duration::from_secs(s);
        event(&mut run, 1, r#"{"sources":["lms","time","mail","yandex"]}"#);
        event(
            &mut run,
            2,
            r#"{"source":"lms","stage":"done","records":0}"#,
        );
        event(
            &mut run,
            3,
            r#"{"source":"time","stage":"reading","records":0}"#,
        );
        event(
            &mut run,
            8,
            r#"{"source":"time","stage":"files","records":5}"#,
        );
        assert!(run.get("lms").unwrap().duration_at(at(10)).is_none());
        assert!(run.get("mail").unwrap().duration_at(at(10)).is_none());
        assert_eq!(run.current().unwrap().key, "time");
        assert_eq!(
            run.current().unwrap().duration_at(at(10)),
            Some(Duration::from_secs(7))
        );
        assert!(run.timing_summary(En).is_none());
        event(
            &mut run,
            69,
            r#"{"source":"time","stage":"partial","records":5}"#,
        );
        event(
            &mut run,
            70,
            r#"{"source":"time","stage":"reading","records":7}"#,
        );
        event(
            &mut run,
            72,
            r#"{"source":"mail","stage":"reading","records":0}"#,
        );
        event(
            &mut run,
            78,
            r#"{"source":"mail","stage":"busy","records":0}"#,
        );
        event(
            &mut run,
            79,
            r#"{"source":"yandex","stage":"local","records":0}"#,
        );
        run.finish_at(Err("closed".into()), at(84));
        run.finish_at(Ok(()), at(912));
        assert!(run.current().is_none());
        assert_eq!(
            run.get("time").unwrap().duration_at(at(940)),
            Some(Duration::from_secs(66))
        );
        assert!(run.get("mail").unwrap().duration_at(at(940)).is_none());
        let last = run.get("yandex").unwrap();
        assert_eq!(last.phase, Phase::Interrupted);
        assert_eq!(last.duration_at(at(940)), Some(Duration::from_secs(5)));
        assert_eq!(
            run.timing_summary(En).as_deref(),
            Some("Total 1m 24s · Time 1m 06s")
        );
        assert_eq!(
            run.timing_summary(Ru).as_deref(),
            Some("Всего 1 мин 24 с · Time 1 мин 06 с")
        );
    }

    #[test]
    fn a_tie_at_the_display_precision_does_not_blame_one_source() {
        let mut run = SyncRun::default();
        event(&mut run, 0, r#"{"sources":["lms","time"]}"#);
        event(
            &mut run,
            0,
            r#"{"source":"lms","stage":"reading","records":0}"#,
        );
        event(
            &mut run,
            2,
            r#"{"source":"lms","stage":"done","records":0}"#,
        );
        event(
            &mut run,
            2,
            r#"{"source":"time","stage":"reading","records":0}"#,
        );
        let last = run.started + Duration::from_millis(4900);
        run.apply_at(
            serde_json::from_str(r#"{"source":"time","stage":"done","records":0}"#).unwrap(),
            last,
        );
        run.finish_at(Ok(()), last);
        assert_eq!(run.timing_summary(En).as_deref(), Some("Total 4s"));
    }

    #[test]
    fn stopping_freezes_only_the_active_source_and_reports_elapsed_time() {
        let mut run = SyncRun::default();
        event(&mut run, 0, r#"{"sources":["lms","time"]}"#);
        event(
            &mut run,
            3,
            r#"{"source":"lms","stage":"reading","records":0}"#,
        );
        run.stop = Stop::Acknowledged;
        run.finish_at(Err(STOPPED.into()), run.started + Duration::from_secs(12));
        assert_eq!(run.timing_summary(En).as_deref(), Some("Total 12s"));
        assert_eq!(
            run.get("lms")
                .unwrap()
                .duration_at(run.started + Duration::from_secs(30)),
            Some(Duration::from_secs(9))
        );
        assert!(run
            .get("time")
            .unwrap()
            .duration_at(run.started + Duration::from_secs(30))
            .is_none());
    }

    #[test]
    fn only_a_matching_success_timestamp_can_describe_an_earlier_run() {
        let mut p = Pull {
            source: "lms".into(),
            result: "ok".into(),
            started: "2026-12-10T00:59:58Z".into(),
            success: "2026-12-10T04:00:12+03:00".into(),
        };
        let now = crate::schedule::moscow("2026-12-10T02:05:00Z").unwrap();
        assert_eq!(p.success_duration(now), Some(Duration::from_secs(14)));
        for state in ["running", "partial", "stopped", "failed", "busy", ""] {
            p.result = state.into();
            assert!(p.success_duration(now).is_none());
        }
        p.result = "ok".into();
        for stamp in [
            "",
            "invalid",
            "2026-12-10T01:00:00",
            "2026-12-10T02:05:01Z",
            "2026-12-10T00:59:57Z",
            "2026-12-10T00:59:58Z",
        ] {
            p.success = stamp.into();
            assert!(p.success_duration(now).is_none());
        }
    }

    #[test]
    fn duration_labels_distinguish_lengths_from_clock_times() {
        assert_eq!(duration_label(Duration::from_millis(999), En), None);
        assert_eq!(
            duration_label(Duration::from_secs(4), Ru).as_deref(),
            Some("4 с")
        );
        assert_eq!(
            duration_label(Duration::from_secs(3662), Ru).as_deref(),
            Some("1 ч 01 мин")
        );
        assert_eq!(
            duration_label(Duration::from_secs(3600), En).as_deref(),
            Some("1h 00m")
        );
    }
}
