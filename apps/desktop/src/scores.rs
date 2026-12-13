//! An offline snapshot of LMS results. Never infer a final grade or
//! eligibility from a total, a course weight or a task's raw score.
use crate::{
    preferences::Language,
    schedule::Moment,
    search::{find, Hit, Query},
};
use rusqlite::Connection;
use serde::Deserialize;
use std::collections::BTreeSet;

mod work;
pub use work::{CourseFilter, CourseWork, Workload};

#[derive(Debug, Deserialize)]
pub struct Book {
    pub courses: Vec<Course>,
}

#[derive(Debug, Deserialize)]
pub struct Course {
    pub id: u64,
    pub title: String,
    pub total: Option<f64>,
    pub enrollment: Option<String>,
    pub course_blocked: Option<bool>,
    pub activities_blocked: Option<bool>,
    pub blocker_enabled: Option<bool>,
    pub blocker_score: Option<f64>,
    pub official_blockers: Option<Vec<Blocker>>,
    pub pass_threshold: Option<f64>,
    pub syllabus_path: Option<String>,
    pub checked_at: Option<String>,
    pub check_issue: Option<CheckIssue>,
    #[serde(default)]
    pub sources: Sources,
    #[serde(default)]
    pub activities: Vec<Activity>,
    #[serde(default)]
    pub other_assessments: Vec<Assessment>,
}

#[derive(Debug, Copy, Clone, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CheckIssue {
    NotListed,
    #[serde(other)]
    Unavailable,
}

#[derive(Debug, Default, Deserialize)]
pub struct Sources {
    pub performance: Option<i64>,
    pub overview: Option<i64>,
    pub activities: Option<i64>,
    pub syllabus: Option<i64>,
}

#[derive(Debug, Deserialize)]
pub struct Blocker {
    pub name: Option<String>,
    pub needed: Option<u32>,
    pub threshold: Option<f64>,
    pub average_threshold: Option<f64>,
}

#[derive(Debug, Deserialize)]
pub struct Activity {
    pub id: u64,
    pub name: String,
    pub weight: Option<f64>,
    pub best_count: Option<u32>,
    pub graded: Option<u32>,
    pub expected: Option<u32>,
    #[serde(default)]
    pub assessments: Vec<Assessment>,
}

#[derive(Debug, Deserialize)]
pub struct Assessment {
    pub task_id: u64,
    pub record_id: Option<i64>,
    pub title: String,
    pub score: Option<f64>,
    pub max_score: Option<f64>,
    pub normalized_score: Option<f64>,
    pub state: Option<String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Flags {
    Course,
    Activity,
    Both,
    Clear,
    Unknown,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Link {
    Task(u64),
    Overview,
    Performance,
    Activities,
    Syllabus,
}

impl Book {
    pub fn parse(bytes: &[u8]) -> Result<Self, &'static str> {
        let mut book: Self = serde_json::from_slice(bytes).map_err(|_| "invalid score response")?;
        let mut ids = BTreeSet::new();
        for course in &book.courses {
            let mut activities = BTreeSet::new();
            if course.id == 0
                || !ids.insert(course.id)
                || course
                    .activities
                    .iter()
                    .any(|a| a.id == 0 || !activities.insert(a.id))
            {
                return Err("invalid or duplicate course or activity");
            }
        }
        // Keep the LMS title order stable within priority groups.
        book.courses
            .sort_by_key(|course| (course.check_issue.is_none(), !course.blocked()));
        Ok(book)
    }

    pub fn get(&self, id: u64) -> Option<&Course> {
        self.courses.iter().find(|course| course.id == id)
    }

    pub fn visible(&self, blocked_only: bool) -> impl Iterator<Item = &Course> {
        self.courses
            .iter()
            .filter(move |course| !blocked_only || course.blocked())
    }

    /// The last time *all* these results had been checked. An older archive
    /// without independent result timestamps cannot make this claim.
    pub fn oldest_check(&self) -> Option<Moment> {
        let mut courses = self.courses.iter();
        let first = courses.next()?.last_check()?;
        courses.try_fold(first, |oldest, course| {
            Some(oldest.min(course.last_check()?))
        })
    }
}

impl Course {
    pub fn record_id(&self, link: Link) -> Option<i64> {
        match link {
            Link::Overview => self.sources.overview,
            Link::Activities => self.sources.activities,
            Link::Performance => self.sources.performance,
            Link::Syllabus => self.sources.syllabus,
            Link::Task(id) => self.tasks().find(|t| t.task_id == id)?.record_id,
        }
        .filter(|id| *id > 0)
    }

    /// An import can replace rows while the results screen is open. Check
    /// the stable LMS task, course or handbook identity on this same snapshot.
    pub fn record(&self, db: &Connection, link: Link) -> Option<Hit> {
        let id = self.record_id(link)?;
        let tx = db.unchecked_transaction().ok()?;
        let (source, scope, key): (String, String, String) = tx
            .query_row(
                "SELECT source,scope,key FROM records WHERE id=?",
                [id],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .ok()?;
        let course = scope == format!("course/{}", self.id);
        let verified = match link {
            Link::Syllabus => {
                source == "handlog" && self.syllabus_path.as_deref() == Some(key.as_str())
            }
            _ if source != "lms" => false,
            Link::Overview => key == "/performance/student",
            Link::Activities => course && key == "details/activities",
            Link::Performance => course && key == "details/student-performance",
            Link::Task(tid) => scope == format!("task/{tid}") && key == "task",
        };
        if !verified {
            return None;
        }
        find(&tx, &Query::text(&format!("#{id}"))).ok()?.hits.pop()
    }

    pub fn flags(&self) -> Flags {
        match (self.course_blocked, self.activities_blocked) {
            (Some(true), Some(true)) => Flags::Both,
            (Some(true), _) => Flags::Course,
            (_, Some(true)) => Flags::Activity,
            (Some(false), Some(false)) => Flags::Clear,
            _ => Flags::Unknown,
        }
    }

    pub fn blocked(&self) -> bool {
        matches!(self.flags(), Flags::Both | Flags::Course | Flags::Activity)
    }

    pub fn last_check(&self) -> Option<Moment> {
        Moment::parse_from_rfc3339(self.checked_at.as_deref()?).ok()
    }

    pub fn tasks(&self) -> impl Iterator<Item = &Assessment> {
        self.activities
            .iter()
            .flat_map(|group| &group.assessments)
            .chain(&self.other_assessments)
    }
}

impl Assessment {
    pub fn display_score(&self, l: Language) -> Option<String> {
        if !matches!(self.state.as_deref(), Some("evaluated" | "failed")) {
            return None;
        }
        let raw = num(self.score?, l);
        Some(if let Some(max) = self.max_score {
            format!("{raw} / {}", num(max, l))
        } else {
            raw
        })
    }
}

/// Keep exact source scores even when close to a threshold.
pub fn num(n: f64, l: Language) -> String {
    let value = n.to_string();
    if l == Language::Ru {
        value.replace('.', ",")
    } else {
        value
    }
}

pub fn weight(n: f64, l: Language) -> String {
    let percent = (n * 1e8).round() / 1e6;
    format!("{}%", num(percent, l))
}
