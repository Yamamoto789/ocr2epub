//! The best token and its softmax probability, without calling `exp` for every token.
//!
//! Use the fast sum only if its error interval gives a unique rounded probability.
//! Fall back to the original scalar sum at rounding boundaries.
//! The loops are plain enough for the compiler to vectorize on baseline x86-64 and ARM64.

use super::round;
use std::f64::consts::{LN_2, LOG2_E};

const DIGITS: usize = 6;
/// Values per pass of the inner loops: long enough to vectorize, short enough to search again.
const BLOCK: usize = 256;
/// Allowed relative distance between the fast sum and `exact`.
///
/// The series in `exp` is off by at most (ln 2 / 2)^9 / 9! * sqrt 2 < 2.9e-10. Rounding in both
/// sums adds less than 3e-12 for the 21 128 tokens, and the error of the system's `exp` is smaller
/// still.
const SLACK: f64 = 1e-9;
/// Lower limit of an exponent. Even a million tokens at e^-100 are far below `SLACK`.
const FLOOR: f64 = -100.0;

/// Index of the first largest logit and its rounded probability, or `None` if any logit is not
/// finite. Needs at least one logit.
pub(super) fn best(logits: &[f32]) -> Option<(usize, f64)> {
    let top = argmax(logits)?;
    let high = *logits.get(top)?;
    let prob = settle(1.0 / estimate(logits, high))
        .unwrap_or_else(|| round(1.0 / exact(logits, high), DIGITS));
    Some((top, prob))
}

/// Round an estimate, unless a value within `SLACK` of it would round differently.
fn settle(prob: f64) -> Option<f64> {
    let low = round(prob * (1.0 - SLACK), DIGITS);
    (low == round(prob * (1.0 + SLACK), DIGITS)).then_some(low)
}

/// The sum that defines the probability.
fn exact(logits: &[f32], high: f32) -> f64 {
    logits
        .iter()
        .map(|value| f64::from(value - high).exp())
        .sum()
}

fn estimate(logits: &[f32], high: f32) -> f64 {
    let mut sums = [0.0; BLOCK];
    for block in logits.chunks(BLOCK) {
        for (sum, value) in sums.iter_mut().zip(block) {
            *sum += exp(f64::from(value - high));
        }
    }
    sums.iter().sum()
}

/// `e^x` for `x <= 0`, within the error given at `SLACK`. No call, table or branch.
#[inline(always)]
fn exp(x: f64) -> f64 {
    // At 1.5 * 2^52 a number has no fraction bits, so this addition rounds to an integer. The
    // extra 1023 is the exponent bias: the low bits are then the exponent field of 2^k.
    const SHIFT: f64 = 6_755_399_441_056_767.0;
    let x = if x > FLOOR { x } else { FLOOR };
    let shifted = x * LOG2_E + SHIFT;
    let power = f64::from_bits(shifted.to_bits() << 52);
    let r = x - (shifted - SHIFT) * LN_2;
    let sum = fused(r, 1.0 / 40_320.0, 1.0 / 5_040.0);
    let sum = fused(r, sum, 1.0 / 720.0);
    let sum = fused(r, sum, 1.0 / 120.0);
    let sum = fused(r, sum, 1.0 / 24.0);
    let sum = fused(r, sum, 1.0 / 6.0);
    let sum = fused(r, sum, 0.5);
    let sum = fused(r, sum, 1.0);
    let sum = fused(r, sum, 1.0);
    sum * power
}

/// `a * b + c`. One instruction on ARM64, but a slow library call on baseline x86-64.
#[inline(always)]
fn fused(a: f64, b: f64, c: f64) -> f64 {
    if cfg!(target_arch = "aarch64") {
        a.mul_add(b, c)
    } else {
        a * b + c
    }
}

/// Index of the first largest value, or `None` if any value is not finite.
fn argmax(logits: &[f32]) -> Option<usize> {
    let mut top = 0;
    for (index, block) in logits.chunks(BLOCK).enumerate() {
        // Integer maxima vectorize. Float ones do not, because of NaN and signed zeros.
        let (mut widest, mut high) = (0, i32::MIN);
        for value in block {
            let bits = value.to_bits() as i32;
            widest = widest.max(bits & i32::MAX);
            high = high.max(order(bits));
        }
        if widest >= f32::INFINITY.to_bits() as i32 {
            return None;
        }
        // Compare as floats again: -0.0 and 0.0 are a tie, and the first of a tie wins.
        let high = f32::from_bits(order(high) as u32);
        if high > logits[top] {
            top = index * BLOCK + block.iter().position(|value| *value == high)?;
        }
    }
    Some(top)
}

/// Map the bits of floats to integers of the same order, and back.
#[inline(always)]
fn order(bits: i32) -> i32 {
    bits ^ (((bits >> 31) as u32) >> 1) as i32
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOKENS: usize = super::super::VOCABULARY;

    /// The straightforward implementation that `best` must reproduce bit for bit.
    fn scalar(logits: &[f32]) -> Option<(usize, f64)> {
        if !logits.iter().all(|value| value.is_finite()) {
            return None;
        }
        let mut top = 0;
        for (index, value) in logits.iter().enumerate() {
            if *value > logits[top] {
                top = index;
            }
        }
        let total: f64 = logits
            .iter()
            .map(|value| f64::from(value - logits[top]).exp())
            .sum();
        Some((top, round(1.0 / total, 6)))
    }

    /// Compare with `scalar` and return the index.
    fn check(logits: &[f32]) -> usize {
        let bits = |(top, prob): (usize, f64)| (top, prob.to_bits());
        let found = best(logits).map(bits);
        assert_eq!(found, scalar(logits).map(bits));
        found.unwrap().0
    }

    /// Reproducible values spread evenly around -5.
    fn noise(seed: u64, size: usize, spread: f32) -> Vec<f32> {
        let mut state = seed;
        let next = |_| {
            state = state
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            let unit = (state >> 40) as f32 / (1 << 24) as f32;
            spread * (unit - 0.5) - 5.0
        };
        (0..size).map(next).collect()
    }

    #[test]
    fn results_match_the_scalar_sum() {
        let sizes = [1, 7, BLOCK - 1, BLOCK, BLOCK + 1, 3 * BLOCK + 5, TOKENS];
        for (seed, size) in (1..).zip(sizes) {
            for spread in [0.0, 0.5, 8.0, 40.0, 1e5] {
                let mut logits = noise(seed, size, spread);
                check(&logits);
                for lead in [-5.0, 3.0, 12.0, 300.0] {
                    logits[size * 2 / 3] = lead;
                    check(&logits);
                }
            }
        }
        // The distance between these overflows to infinity.
        assert_eq!(check(&[f32::MIN, f32::MAX, 0.0, f32::MAX]), 1);
        assert_eq!(check(&[f32::MIN; 3]), 0);
    }

    #[test]
    fn the_first_of_equal_logits_wins() {
        assert_eq!(check(&[2.5; 2 * BLOCK]), 0);
        assert_eq!(check(&[-3.0, -2.0, -2.0]), 1);
        assert_eq!(check(&[-0.0, 0.0]), 0);
        assert_eq!(check(&[0.0, -0.0]), 0);
        assert_eq!(check(&[-1.0, -0.0, 0.0]), 1);
        for (first, second) in [(3, 4), (BLOCK - 1, BLOCK), (5, 2 * BLOCK + 3)] {
            for pair in [(1.0, 1.0), (-0.0, 0.0), (0.0, -0.0)] {
                let mut logits = [-1.0; 3 * BLOCK];
                (logits[first], logits[second]) = pair;
                assert_eq!(check(&logits), first);
            }
        }
    }

    #[test]
    fn every_logit_must_be_finite() {
        assert_eq!(best(&[]), None);
        let size = 2 * BLOCK + 5;
        for site in [0, 1, BLOCK - 1, BLOCK, size - 1] {
            for bad in [f32::NAN, -f32::NAN, f32::INFINITY, f32::NEG_INFINITY] {
                let mut logits = noise(1, size, 8.0);
                logits[site] = bad;
                assert_eq!(best(&logits), None, "{bad} at {site}");
            }
            for good in [f32::MAX, f32::MIN, f32::MIN_POSITIVE] {
                let mut logits = noise(1, size, 8.0);
                logits[site] = good;
                check(&logits);
            }
        }
    }

    #[test]
    fn a_probability_between_two_roundings_uses_the_exact_sum() {
        // One over each size has seven decimals and ends in 5.
        for size in [128, 640, 3_200, 16_000] {
            let logits = vec![1.5; size];
            assert_eq!(settle(1.0 / estimate(&logits, 1.5)), None);
            check(&logits);
        }
        assert_eq!(settle(0.25), Some(0.25));
        assert_eq!(settle(1.0), Some(1.0));
    }

    #[test]
    fn the_fast_exponential_stays_within_its_bound() {
        assert_eq!(exp(0.0), 1.0);
        for step in 0..=200_000 {
            let x = f64::from(step) / -2_000.0;
            let error = (exp(x) / x.exp() - 1.0).abs();
            assert!(error < 2.9e-10, "{error:e} at {x}");
        }
        for x in [-101.0, -1e300, f64::NEG_INFINITY] {
            assert!((0.0..1e-43).contains(&exp(x)));
        }
    }

    /// `cargo test --release -- --ignored --nocapture softmax_speed`
    #[test]
    #[ignore = "a benchmark for release builds"]
    fn softmax_speed() {
        use std::{hint::black_box, time::Instant};
        type Run = fn(&[f32]) -> Option<(usize, f64)>;
        // As many rows as one window has masked characters per batch of 1.
        let rows: Vec<Vec<f32>> = (0..23)
            .map(|seed| {
                let mut row = noise(seed, TOKENS, 16.0);
                row[seed as usize * 900] = 14.0;
                check(&row);
                row
            })
            .collect();
        let runs: [(&str, Run); 3] = [
            ("scalar", scalar),
            ("best", best),
            ("argmax only", |row| Some((argmax(row)?, 0.0))),
        ];
        for (name, run) in runs {
            let mut times: Vec<f64> = (0..101)
                .map(|_| {
                    let start = Instant::now();
                    for row in &rows {
                        black_box(run(black_box(row.as_slice())));
                    }
                    start.elapsed().as_secs_f64() * 1e6 / rows.len() as f64
                })
                .collect();
            times.sort_by(f64::total_cmp);
            println!("{name}: median {:.1} µs per row", times[times.len() / 2]);
        }
    }
}
