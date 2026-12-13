//! LMS course navigation is derived from the archive only on request.
//! A task lives in its own scope. Never join it to a lesson by name.
use rusqlite::Connection;
use std::collections::HashMap;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub enum Place {
    #[default]
    All,
    Course(u64),
    Topic(u64, u64),
    Lesson(u64, u64, u64),
}

impl Place {
    pub fn parent(self) -> Option<Self> {
        match self {
            Self::All => None,
            Self::Course(_) => Some(Self::All),
            Self::Topic(c, _) => Some(Self::Course(c)),
            Self::Lesson(c, t, _) => Some(Self::Topic(c, t)),
        }
    }

    pub fn number(self) -> u64 {
        match self {
            Self::All => 0,
            Self::Course(n) | Self::Topic(_, n) | Self::Lesson(_, _, n) => n,
        }
    }

    fn ancestors(self) -> impl Iterator<Item = Self> {
        std::iter::successors(Some(self), |p| p.parent()).take_while(|p| *p != Self::All)
    }
}

#[derive(Clone, Copy, Debug)]
pub enum Choice {
    Browse(Place),
    Select(Place),
    Assignments,
    Close,
}

#[derive(Debug, Clone)]
pub struct Node {
    pub place: Place,
    pub title: String,
    pub records: usize,
    pub assignments: usize,
    pub files: usize,
    /// None for a course known only through personal assignments.
    pub id: Option<i64>,
}

#[derive(Debug, Default)]
pub struct Panel {
    pub trail: Vec<Node>,
    pub children: Vec<Node>,
    pub missing: bool,
}

#[derive(Clone, Copy)]
enum Location {
    Task(u64),
    Course(u64, Option<u64>),
    Topic(u64, u64),
}

fn number(key: &str) -> Option<u64> {
    if !key.as_bytes().iter().all(u8::is_ascii_digit) {
        return None;
    }
    key.parse::<u64>().ok().filter(|n| *n > 0)
}

fn entity(body: &str, prefix: &str) -> Option<u64> {
    body.lines()
        .find_map(|s| s.strip_prefix(prefix))
        .and_then(|v| number(v.trim()))
}

fn segment(key: &str, prefix: &str) -> Option<u64> {
    number(key.strip_prefix(prefix)?.split('/').next()?)
}

pub(crate) fn select(
    db: &Connection,
    place: Place,
    browsing: bool,
) -> rusqlite::Result<(Panel, Vec<i64>)> {
    use Place::*;
    let mut nodes = HashMap::new();
    let mut tasks = HashMap::new();
    let mut lessons = HashMap::new();
    let mut items = Vec::new();
    // Read only the routing fields. In particular do not materialize the text
    // of an entire textbook or any of the user's messages to show this list.
    let mut stmt = db.prepare(
        "SELECT id,scope,key,kind,
            CASE WHEN kind='lesson' THEN parent ELSE '' END,
            CASE WHEN kind IN ('course','theme','lesson') THEN title
                 WHEN kind='assignment' THEN channel ELSE '' END,
            CASE WHEN kind='assignment' AND key='task' THEN substr(body,1,8192) ELSE '' END
         FROM records WHERE source='lms' AND (scope GLOB 'course/*' OR scope GLOB 'task/*')",
    )?;
    let mut rows = stmt.query([])?;
    while let Some(row) = rows.next()? {
        let id = row.get::<_, i64>(0)?;
        let scope = row.get_ref(1)?.as_str()?;
        let key = row.get_ref(2)?.as_str()?;
        let kind = row.get_ref(3)?.as_str()?;
        let mut node = None;
        let location = if let Some(task) = scope.strip_prefix("task/").and_then(number) {
            if kind == "assignment" && key == "task" {
                let body = row.get_ref(6)?.as_str()?;
                if let Some(course) = entity(body, "course: id:") {
                    // Closed courses can disappear from the LMS outline
                    // while their tasks and attached files remain accessible.
                    if let std::collections::hash_map::Entry::Vacant(slot) =
                        nodes.entry(Course(course))
                    {
                        slot.insert(Node {
                            place: Course(course),
                            title: row.get(5)?,
                            records: 0,
                            assignments: 0,
                            files: 0,
                            id: None,
                        });
                    }
                    tasks.insert(task, (course, entity(body, "longread: id:")));
                }
            }
            Location::Task(task)
        } else if let Some(c) = scope.strip_prefix("course/").and_then(number) {
            if let Some(t) = segment(key, "theme/") {
                if kind == "theme" {
                    node = Some(Topic(c, t));
                }
                Location::Topic(c, t)
            } else {
                let lesson = segment(key, "lesson/");
                if kind == "course" && key == scope {
                    node = Some(Course(c));
                }
                if let ("lesson", Some(l), Some(t)) =
                    (kind, lesson, segment(row.get_ref(4)?.as_str()?, "theme/"))
                {
                    node = Some(Lesson(c, t, l));
                    lessons.insert((c, l), t);
                }
                Location::Course(c, lesson)
            }
        } else {
            continue;
        };
        if let Some(place) = node {
            nodes.insert(
                place,
                Node {
                    place,
                    title: row.get(5)?,
                    records: 0,
                    assignments: 0,
                    files: 0,
                    id: Some(id),
                },
            );
        }
        let file = matches!(
            kind,
            "attachment" | "linked attachment" | "archived attachment"
        );
        items.push((id, location, kind == "assignment", file));
    }

    let mut ids = Vec::new();
    let for_course = |c, lesson: Option<u64>| {
        lesson
            .and_then(|l| lessons.get(&(c, l)).map(|&t| Lesson(c, t, l)))
            .unwrap_or(Course(c))
    };
    for (id, location, assignment, file) in items {
        let closest = match location {
            Location::Topic(c, t) => Topic(c, t),
            Location::Course(c, l) => for_course(c, l),
            Location::Task(task) => {
                let Some(&(c, l)) = tasks.get(&task) else {
                    continue;
                };
                for_course(c, l)
            }
        };
        for ancestor in closest.ancestors() {
            if let Some(node) = nodes.get_mut(&ancestor) {
                node.records += 1;
                node.files += usize::from(file);
                node.assignments += usize::from(assignment);
                if ancestor == place && !browsing {
                    ids.push(id);
                }
            }
        }
    }

    let mut panel = Panel::default();
    for at in place.ancestors() {
        if let Some(node) = nodes.get(&at) {
            panel.trail.push(node.clone());
        } else {
            panel.missing = true;
        }
    }
    panel.trail.reverse();
    if panel.missing {
        ids.clear();
    } else {
        panel.children = nodes
            .into_values()
            .filter(|n| n.place.parent() == Some(place))
            .collect();
        // Preserve course outline order as imported, including e.g. Week 2
        // before Week 10. Only the top-level list is sorted alphabetically.
        if place == All {
            panel
                .children
                .sort_by_cached_key(|n| (n.id.is_none(), n.title.to_lowercase(), n.place.number()));
        } else {
            panel.children.sort_by_key(|n| n.id);
        }
    }
    Ok((panel, ids))
}
