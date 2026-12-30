// SPDX-License-Identifier: GPL-3.0-only
//! One pending mouse position. Coordinates are already accelerated and clamped
//! by libinput and the window adapter. Never queue clicks, wheel, keys or touch.
use std::time::{Duration, Instant};

const PERIOD: Duration = Duration::from_nanos(16_666_667);

pub(crate) struct PointerBatch<P> {
    next: Option<Instant>,
    last: Option<P>,
}

impl<P> PointerBatch<P> {
    pub(crate) fn new() -> Self {
        Self {
            next: None,
            last: None,
        }
    }

    pub(crate) fn push(&mut self, pos: P) {
        self.last = Some(pos);
    }

    // Flush before an ordering boundary, including a touch on another device.
    pub(crate) fn flush(&mut self) -> Option<P> {
        self.next = None;
        self.last.take()
    }

    pub(crate) fn poll(&mut self, now: Instant) -> Option<P> {
        if self.next.is_some_and(|deadline| now < deadline) {
            return None;
        }
        let pos = self.last.take()?;
        // Advance the deadline, not the observation time, to avoid rounding
        // 16.67 ms to the next mouse packet every frame. Never play catch-up.
        self.next = Some(match self.next {
            Some(deadline) if deadline + PERIOD > now => deadline + PERIOD,
            _ => now + PERIOD,
        });
        Some(pos)
    }

    pub(crate) fn timeout(&self, now: Instant, other: Option<Duration>) -> Option<Duration> {
        if self.last.is_none() {
            return other;
        }
        let wait = self
            .next
            .map_or(Duration::ZERO, |t| t.saturating_duration_since(now));
        Some(other.map_or(wait, |d| d.min(wait)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn one_second_of_motion_with_release_and_idle() {
        for hz in [125, 500, 1000, 8000] {
            let mut q = PointerBatch::new();
            let start = Instant::now();
            let mut shown = Vec::new();
            for i in 0..hz {
                let now = start + Duration::from_nanos(i * 1_000_000_000 / hz);
                q.push(i);
                if let Some(p) = q.poll(now) {
                    shown.push(p);
                }
            }
            assert_eq!(shown[0], 0);
            assert_eq!(shown.len(), 60);
            assert_eq!(q.flush(), Some(hz - 1));
            assert_eq!(q.timeout(start, None), None);
            assert_eq!(q.poll(start + PERIOD * 100), None);
        }
    }

    #[test]
    fn final_short_move_wakes_loop_without_delaying_touch() {
        let mut q = PointerBatch::new();
        let t = Instant::now();
        q.push(1);
        assert_eq!(q.poll(t), Some(1));
        q.push(2);
        q.push(3);
        assert_eq!(q.poll(t), None);
        assert_eq!(q.timeout(t, Some(PERIOD / 2)), Some(PERIOD / 2));
        assert_eq!(q.timeout(t, None), Some(PERIOD));
        assert_eq!(q.poll(t + PERIOD), Some(3));
        q.push(4);
        assert_eq!(q.flush(), Some(4));
        assert_eq!(q.flush(), None);
        q.push(5);
        assert_eq!(q.poll(t + PERIOD), Some(5));
        assert_eq!(q.timeout(t, None), None);
    }
}
