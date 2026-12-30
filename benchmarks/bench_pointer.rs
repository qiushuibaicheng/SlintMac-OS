// SPDX-License-Identifier: GPL-3.0-only
//! RAM-only benchmark, with the same Rust routines as the LinuxFB backend.
//! No physical framebuffer, input device, terminal or compositor is opened.
#[path = "../native/fb_damage.rs"]
mod fb_damage;
#[path = "../native/pointer_batch.rs"]
mod pointer_batch;

use pointer_batch::PointerBatch;
use std::hint::black_box;
use std::time::{Duration, Instant};

fn run(full: bool) {
    const PITCH: usize = 2048 * 4;
    const H: usize = 1536;
    const SIDE: usize = 48;
    let mut src = vec![0x78; PITCH * H];
    let mut dst = vec![0x78; PITCH * H];
    let mut old = (0i32, 0i32, 0u32, 0u32);
    let mut ns = Vec::with_capacity(240);
    let mut writes = 0;
    for i in 0..250 {
        let cur = (i * 53 % 2001, i * 17 % 1489, SIDE as u32, SIDE as u32);
        for ((x, y, w, h), v) in [(old, 0x78), (cur, 0xc1)] {
            for r in y as usize..y as usize + h as usize {
                let off = r * PITCH + x as usize * 4;
                src[off..off + w as usize * 4].fill(v);
            }
        }
        let start = Instant::now();
        let n = fb_damage::present(
            black_box(&src),
            black_box(&mut dst),
            PITCH,
            4,
            H,
            full,
            [old, cur].into_iter(),
        );
        let elapsed = start.elapsed();
        if i >= 10 {
            writes += n;
            ns.push(elapsed.as_nanos());
        }
        if i % 31 == 0 || i == 249 {
            assert!(src == dst);
        }
        old = cur;
    }
    ns.sort_unstable();
    println!(
        "RAM only, full={full} bytes_per_update={} p50_us={:.2} p95_us={:.2}",
        writes / ns.len(),
        ns[120] as f64 / 1000.,
        ns[227] as f64 / 1000.
    );
}

fn main() {
    let mut batch = PointerBatch::new();
    let start = Instant::now();
    let mut count = 0;
    for i in 0..1000 {
        let t = start + Duration::from_millis(i);
        batch.push(i);
        if batch.poll(t).is_some() {
            count += 1;
        }
        assert!(
            batch
                .timeout(t, None)
                .is_none_or(|delay| delay <= Duration::from_millis(17))
        );
    }
    assert_eq!(count, 60);
    assert_eq!(batch.flush(), Some(999));
    println!("synthetic second: 1000 samples, {count} moves + final flush before button");
    run(true);
    run(false);
}
