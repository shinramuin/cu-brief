use super::*;

fn page(owner: i64, pos: usize) -> Arc<Page> {
    let post = |id| {
        serde_json::json!({
            "id":id,"author":"Alex","own":false,"published":"","url":"",
            "preview":"Привет!","truncated":false,"file_count":0,"files":[]
        })
    };
    Arc::new(
        serde_json::from_value(serde_json::json!({
            "record_id":owner,"anchor_id":3,"channel":"Seminar","root":post(1),
            "total":3,"offset":pos,"limit":2,"anchor_offset":0,"incomplete":false,
            "replies":if pos == 0 {vec![post(2),post(3)]} else {vec![post(4)]}
        }))
        .unwrap(),
    )
}

#[test]
fn a_standalone_post_loads_neighbours_on_demand_and_rechecks_after_collapse() {
    let mut state = State::default();
    state.offer_nearby(3, Some(3));
    assert!(!state.open);
    assert!(state.begin_nearby(Step::Center).is_none());
    state.toggle();
    let req = state.begin_nearby(Step::Center).unwrap();
    assert_eq!(req.args(), ["time-thread", "3", "--nearby", "--limit", "7"]);
    assert!(state.busy());
    assert!(state.begin_nearby(Step::Center).is_none());
    state.toggle();
    state.toggle();
    let next = state.begin_nearby(Step::Center).unwrap();
    state.finish_nearby(req, Ok(nearby(3, &[2, 3, 4])));
    assert!(state.busy());
    state.finish_nearby(next, Ok(nearby(3, &[2, 3, 4])));
    assert!(!state.busy());
    assert!(state.toggle_post(3).is_none());
    assert!(state.toggle_post(1).is_none());
    assert!(state.toggle_post(2).is_some());
    let req = state.begin_nearby(Step::Earlier).unwrap();
    assert_eq!(
        req.args(),
        ["time-thread", "3", "--before", "2", "--limit", "7"]
    );
    assert!(state.expanded.is_none());
    state.finish_nearby(req, Err(String::new()));
    assert!(state.page_error);
    assert!(state.neighbours.is_none());
    assert!(state.begin_nearby(Step::Later).is_none());
    assert!(state.begin_nearby(Step::Center).is_some());
}

fn nearby(record: i64, ids: &[i64]) -> Arc<Neighbours> {
    let posts: Vec<_> = ids
        .iter()
        .map(|id| {
            serde_json::json!({
                "id":id,"author":"Sam","own":false,"published":"2026-12-10","url":"",
                "preview":"Привет!","truncated":false,"file_count":0,"reply":true
            })
        })
        .collect();
    Arc::new(
        serde_json::from_value(serde_json::json!({
            "record_id":record,"anchor_id":3,"limit":7,"posts":posts,
            "earlier":ids.first(),"later":ids.last(),
        }))
        .unwrap(),
    )
}

#[test]
fn a_file_can_switch_to_its_owning_post_and_back_without_losing_the_thread() {
    let mut state = State::default();
    state.reset(Some(page(8, 2)));
    state.offer_nearby(8, Some(3));
    assert!(!state.in_chat);
    let old = state.begin_page(0).unwrap();
    state.switch_view();
    assert!(state.in_chat);
    assert!(state.begin_page(0).is_none());
    let req = state.begin_nearby(Step::Center).unwrap();
    state.finish_page(old, Ok(page(8, 0)));
    state.finish_nearby(req, Ok(nearby(8, &[2, 3, 7])));
    assert!(state.toggle_post(3).is_some());
    assert!(state.toggle_post(4).is_none());
    let next = state.begin_nearby(Step::Later).unwrap();
    assert_eq!(
        next.args(),
        ["time-thread", "8", "--after", "7", "--limit", "7"]
    );
    state.switch_view();
    state.finish_nearby(next, Ok(nearby(8, &[5, 6])));
    assert!(!state.in_chat);
    assert!(state.neighbours.is_none());
    assert!(state.expanded.is_none());
    assert_eq!(state.current.as_ref().unwrap().offset, 2);
    assert!(state.toggle_post(4).is_some());
}

#[test]
fn reject_nearby_pages_with_changed_owner_missing_anchor_or_invalid_boundaries() {
    let mut state = State::default();
    state.offer_nearby(3, Some(3));
    state.toggle();
    for bad in [
        nearby(4, &[3]),
        nearby(3, &[1, 2]),
        nearby(3, &[3, 3]),
        nearby(3, &[]),
    ] {
        let req = state.begin_nearby(Step::Center).unwrap();
        state.finish_nearby(req, Ok(bad));
        assert!(state.page_error);
        assert!(state.neighbours.is_none());
    }
    let mut malformed = nearby(3, &[1, 2, 3]);
    Arc::get_mut(&mut malformed).unwrap().later = Some(999);
    let req = state.begin_nearby(Step::Center).unwrap();
    state.finish_nearby(req, Ok(malformed));
    assert!(state.page_error);
    state.reset(None);
    assert!(state.begin_nearby(Step::Center).is_none());
}

#[test]
fn only_a_different_post_in_this_page_can_expand() {
    let mut state = State::default();
    state.reset(Some(page(3, 0)));
    assert!(state.open);
    assert!(state.toggle_post(4).is_none());
    assert!(state.toggle_post(3).is_none());
    let first = state.toggle_post(1).unwrap();
    let second = state.toggle_post(2).unwrap();
    state.finish_post(first, 1, Err(String::new()));
    assert_eq!(state.expanded, Some(2));
    assert!(state.detail.is_none());
    state.finish_post(second, 2, Err(String::new()));
    assert!(matches!(state.detail, Some(Err(_))));
    assert!(state.toggle_post(2).is_none());
    assert!(state.expanded.is_none());
    // A selected file still permits expanding the post that owns it.
    state.reset(Some(page(8, 0)));
    assert!(state.toggle_post(3).is_some());
    state.toggle();
    assert!(!state.open);
    assert!(state.expanded.is_none());
    assert!(state.toggle_post(3).is_none());
}

#[test]
fn a_refresh_that_shrinks_the_thread_cannot_show_a_backwards_range() {
    let mut state = State::default();
    state.reset(Some(page(3, 0)));
    let request = state.begin_page(2).unwrap();
    let mut smaller = page(3, 2);
    let next = Arc::get_mut(&mut smaller).unwrap();
    next.total = 2;
    next.replies.clear();
    state.finish_page(request, Ok(smaller));
    assert!(state.page_error);
    assert_eq!(state.current.unwrap().offset, 0);
}

#[test]
fn a_late_result_cannot_replace_the_reopened_thread() {
    let mut state = State::default();
    state.reset(Some(page(3, 0)));
    assert!(state.begin_page(0).is_none());
    assert!(state.begin_page(3).is_none());
    let old = state.begin_page(2).unwrap();
    assert!(state.begin_page(2).is_none());
    assert!(state.toggle_post(1).is_none());
    state.reset(None);
    state.reset(Some(page(3, 0)));
    let new = state.begin_page(2).unwrap();
    state.finish_page(old, Ok(page(3, 2)));
    assert_eq!(state.current.as_ref().unwrap().offset, 0);
    assert!(state.busy());
    state.finish_page(new, Ok(page(3, 2)));
    assert_eq!(state.current.as_ref().unwrap().offset, 2);
    assert!(!state.busy());
    let back = state.begin_page(0).unwrap();
    state.finish_page(back, Err(String::new()));
    assert_eq!(state.current.as_ref().unwrap().offset, 2);
    assert!(state.page_error);
    assert!(state.begin_page(0).is_some());
}
