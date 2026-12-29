//! Scheduler for a single authorized service pool. The gateway owns all
//! identities and HTTP, TLS and token decisions. Only slot numbers reach Rust.
#![deny(unsafe_op_in_unsafe_fn)]

use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::Mutex;
use std::time::{Duration, Instant};

const CAPACITY: usize = 128;
const UNAVAILABLE: u32 = u32::MAX;

#[derive(Clone, Copy, Default)]
#[repr(C)]
pub struct Candidate {
    term: u64,
    revision: u64,
    slot: u32,
    weight: u32,
}

#[derive(Default, Clone, Copy)]
struct Node {
    generation: (u64, u64),
    in_flight: u32,
    latency_us: u64,
    observations: u8,
    credit: i64,
    failures: u8,
    blocked_until: Option<Instant>,
}

struct Pool {
    nodes: [Node; CAPACITY],
    limit: u32,
}

impl Pool {
    fn new(limit: u32) -> Self {
        Self {
            nodes: [Node::default(); CAPACITY],
            limit,
        }
    }

    fn reserve(&mut self, candidates: &[Candidate], now: Instant) -> u32 {
        // Smooth weighted round-robin, with each share reduced by both
        // outstanding work and measured latency. The floor keeps LAN jitter
        // insignificant. Collect two observations before applying a penalty.
        let mut selected = UNAVAILABLE;
        let mut best = i64::MIN;
        let mut total = 0;
        for row in candidates {
            let node = &mut self.nodes[row.slot as usize];
            let generation = (row.term, row.revision);
            if node.generation != generation {
                *node = Node {
                    generation,
                    ..Node::default()
                };
            }
            if node.in_flight >= self.limit
                || node
                    .blocked_until
                    .is_some_and(|until| now < until || node.in_flight > 0)
            {
                continue;
            }
            let latency = if node.observations < 2 {
                10_000
            } else {
                node.latency_us.max(10_000)
            };
            let cost = latency * (u64::from(node.in_flight) + 1);
            let weight = if node.failures == 0 { row.weight } else { 1 };
            let share = (u64::from(weight) * 1_000_000_000 / cost).max(1) as i64;
            // Keep historical credit bounded when the available set changes.
            node.credit = node.credit.clamp(-2_000_000_000, 2_000_000_000) + share;
            total += share;
            if node.credit > best {
                selected = row.slot;
                best = node.credit;
            }
        }
        if selected != UNAVAILABLE {
            let node = &mut self.nodes[selected as usize];
            node.credit -= total;
            node.in_flight += 1;
        }
        selected
    }

    fn finish(&mut self, row: Candidate, latency_us: u64, failed: bool, now: Instant) {
        let node = &mut self.nodes[row.slot as usize];
        if node.generation != (row.term, row.revision) || node.in_flight == 0 {
            return; // A late response from a replaced instance.
        }
        node.in_flight -= 1;
        if failed {
            node.credit = 0;
            node.failures = (node.failures + 1).min(6);
            node.blocked_until = Some(now + Duration::from_millis(200 << (node.failures - 1)));
        } else {
            // A pre-failure in-flight response must not close the breaker early.
            if node.blocked_until.is_some_and(|until| now < until) {
                return;
            }
            node.failures = 0;
            node.blocked_until = None;
            let sample = latency_us.clamp(1, 30_000_000);
            node.latency_us = if node.observations == 0 {
                sample
            } else {
                (node.latency_us * 7 + sample) / 8
            };
            node.observations = node.observations.saturating_add(1);
        }
    }
}

pub struct Scheduler(Mutex<Pool>);

#[no_mangle]
pub extern "C" fn nova_gateway_scheduler_new(limit: u32) -> *mut Scheduler {
    if !(1..=256).contains(&limit) {
        return std::ptr::null_mut();
    }
    catch_unwind(|| Box::into_raw(Box::new(Scheduler(Mutex::new(Pool::new(limit))))))
        .unwrap_or(std::ptr::null_mut())
}

/// # Safety
/// `ptr` must denote a live scheduler created here. `rows` is an immutable
/// contiguous C array of `len` initialized records for the duration of this call.
#[no_mangle]
pub unsafe extern "C" fn nova_gateway_reserve(
    ptr: *const Scheduler,
    rows: *const Candidate,
    len: usize,
) -> u32 {
    if ptr.is_null() || rows.is_null() || !(1..=CAPACITY).contains(&len) {
        return UNAVAILABLE;
    }
    catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: See the C ABI contract above. Neither reference escapes.
        let state = unsafe { &*ptr };
        let rows = unsafe { std::slice::from_raw_parts(rows, len) };
        let mut seen = 0u128;
        for row in rows {
            if row.slot >= CAPACITY as u32
                || !(1..=100).contains(&row.weight)
                || seen & (1u128 << row.slot) != 0
            {
                return UNAVAILABLE;
            }
            seen |= 1u128 << row.slot;
        }
        state
            .0
            .lock()
            .map_or(UNAVAILABLE, |mut pool| pool.reserve(rows, Instant::now()))
    }))
    .unwrap_or(UNAVAILABLE)
}

/// # Safety
/// `ptr` is a live scheduler. Finish exactly once per successful reservation.
#[no_mangle]
pub unsafe extern "C" fn nova_gateway_finish(
    ptr: *const Scheduler,
    row: Candidate,
    latency_us: u64,
    failed: u32,
) {
    if ptr.is_null() || row.slot >= CAPACITY as u32 {
        return;
    }
    let _ = catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: The gateway destroys the scheduler after its workers join.
        let state = unsafe { &*ptr };
        if let Ok(mut pool) = state.0.lock() {
            pool.finish(row, latency_us, failed != 0, Instant::now());
        }
    }));
}

/// # Safety
/// Exactly once for each successful constructor, after all workers have joined.
#[no_mangle]
pub unsafe extern "C" fn nova_gateway_scheduler_free(ptr: *mut Scheduler) {
    if !ptr.is_null() {
        // SAFETY: Unique ownership returns to Rust for destruction.
        drop(unsafe { Box::from_raw(ptr) });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Barrier};

    fn row(slot: u32) -> Candidate {
        Candidate {
            term: 1,
            revision: 1,
            weight: 100,
            slot,
        }
    }

    #[test]
    fn proportional_rollout() {
        let now = Instant::now();
        let mut pool = Pool::new(8);
        let rows = [
            row(0),
            Candidate {
                weight: 25,
                ..row(1)
            },
        ];
        let mut counts = [0usize; 2];
        for _ in 0..500 {
            let slot = pool.reserve(&rows, now) as usize;
            pool.finish(rows[slot], 1000, false, now);
            counts[slot] += 1;
        }
        assert_eq!(counts, [400, 100]);
    }

    #[test]
    fn prefers_healthy_fast_nodes_while_sampling_the_slow_one() {
        let now = Instant::now();
        let mut pool = Pool::new(8);
        let rows = [row(0), row(1)];
        let mut counts = [0usize; 2];
        for _ in 0..1000 {
            let slot = pool.reserve(&rows, now) as usize;
            pool.finish(rows[slot], [5000, 500000][slot], false, now);
            counts[slot] += 1;
        }
        assert!(counts[1] > 4 && counts[1] < 30, "{counts:?}");
    }

    #[test]
    fn bounded_outstanding_work_and_one_recovery_probe() {
        let now = Instant::now();
        let mut pool = Pool::new(2);
        let rows = [row(0)];
        assert_eq!(pool.reserve(&rows, now), 0);
        assert_eq!(pool.reserve(&rows, now), 0);
        assert_eq!(pool.reserve(&rows, now), UNAVAILABLE);
        pool.finish(rows[0], 10, true, now);
        pool.finish(rows[0], 11, false, now);
        assert_eq!(pool.reserve(&rows, now), UNAVAILABLE);
        let later = now + Duration::from_secs(1);
        assert_eq!(pool.reserve(&rows, later), 0);
        assert_eq!(pool.reserve(&rows, later), UNAVAILABLE);
        pool.finish(rows[0], 20, false, later);
        assert_eq!(pool.reserve(&rows, later), 0);
        assert_eq!(pool.reserve(&rows, later), 0);
    }

    #[test]
    fn late_completion_cannot_penalize_replacement() {
        let now = Instant::now();
        let mut pool = Pool::new(1);
        let old = row(0);
        let new = Candidate { revision: 2, ..old };
        assert_eq!(pool.reserve(&[old], now), 0);
        assert_eq!(pool.reserve(&[new], now), 0);
        pool.finish(old, 500000, true, now);
        assert_eq!(pool.reserve(&[new], now), UNAVAILABLE);
        pool.finish(new, 1, false, now);
        assert_eq!(pool.reserve(&[new], now), 0);
    }

    #[test]
    fn ffi_rejects_malformed_rows_and_obeys_concurrent_limits() {
        let scheduler = Arc::new(Scheduler(Mutex::new(Pool::new(2))));
        let ready = Arc::new(Barrier::new(16));
        for rows in [
            [row(1), row(1)],
            [row(0), row(128)],
            [
                row(0),
                Candidate {
                    weight: 0,
                    ..row(1)
                },
            ],
        ] {
            let reject = unsafe { nova_gateway_reserve(&*scheduler, rows.as_ptr(), rows.len()) };
            assert_eq!(reject, UNAVAILABLE);
        }
        let workers: Vec<_> = (0..16)
            .map(|_| {
                let pool = scheduler.clone();
                let ready = ready.clone();
                std::thread::spawn(move || {
                    let rows = [row(0), row(1)];
                    let slot = unsafe { nova_gateway_reserve(&*pool, rows.as_ptr(), rows.len()) };
                    ready.wait();
                    if slot != UNAVAILABLE {
                        unsafe { nova_gateway_finish(&*pool, rows[slot as usize], 1000, 0) };
                    }
                    slot
                })
            })
            .collect();
        let slots: Vec<_> = workers
            .into_iter()
            .map(|worker| worker.join().unwrap())
            .collect();
        for n in 0..2 {
            assert_eq!(slots.iter().filter(|&&slot| slot == n).count(), 2);
        }
    }
}
