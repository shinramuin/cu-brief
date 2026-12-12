/// Serializes a background operation and coalesces invalidations while it runs.
/// The operation is active until its result has actually been applied to the UI.
#[derive(Default)]
pub(super) enum RefreshState {
    #[default]
    Idle,
    Running,
    Pending,
}

impl RefreshState {
    pub fn active(&self) -> bool {
        !matches!(self, Self::Idle)
    }

    pub fn request(&mut self) -> bool {
        let start = !self.active();
        *self = if start { Self::Running } else { Self::Pending };
        start
    }

    /// Return true if a newer request arrived before this result was applied.
    pub fn finish(&mut self) -> bool {
        matches!(std::mem::take(self), Self::Pending)
    }
}

#[cfg(test)]
mod refresh_tests {
    use super::RefreshState;

    #[test]
    fn refresh_requests_during_a_read_schedule_one_follow_up() {
        let mut state = RefreshState::default();
        assert!(state.request());
        assert!(!state.request());
        assert!(!state.request());
        assert!(state.finish());
        assert!(state.request());
        assert!(!state.finish());
        assert!(!state.active());
    }
}
