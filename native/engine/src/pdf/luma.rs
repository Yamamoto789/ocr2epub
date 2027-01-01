//! BGRA to grayscale in one pass, byte for byte what `image` 0.25 returns from `into_luma8`.
//!
//! `image` does this in `f32`, so an integer formula would differ on some colours. Each step here
//! repeats its operations in the same order, including whether multiply-adds are fused.
use image::{DynamicImage, GrayImage, Rgb32FImage};
use std::ffi::OsStr;

const SCALE: f32 = 1.0 / u8::MAX as f32;

/// `image` fuses multiply-adds under exactly these build targets.
const FUSED: bool = cfg!(any(
    all(
        any(target_arch = "x86", target_arch = "x86_64"),
        target_feature = "fma"
    ),
    all(target_arch = "aarch64", target_feature = "neon")
));

/// Converts whole blocks from the start and returns how many pixels it wrote.
/// Calling one is sound only on a CPU that has the kernel's instructions.
type Kernel = unsafe fn(&[u8], &mut [u8], [f32; 3]) -> usize;

/// Grayscale image of a tightly packed BGRA raster. Alpha is ignored.
pub(super) fn gray(width: u32, height: u32, bgra: &[u8]) -> Option<GrayImage> {
    let kernel = if enabled(std::env::var_os("OCR2EPUB_ACCEL").as_deref()) {
        kernels().first().map(|&(_, kernel)| kernel)
    } else {
        None
    };
    let mut out = vec![0; bgra.len() / 4];
    convert(bgra, &mut out, coefficients(), kernel);
    GrayImage::from_raw(width, height, out)
}

/// Matches `cpu` exactly, like `bert::backend`.
fn enabled(setting: Option<&OsStr>) -> bool {
    setting != Some(OsStr::new("cpu"))
}

/// `image` derives its weights from the sRGB primaries, and their last bits depend on the target.
/// Converting pure red, green and blue as floats returns the very values it uses.
fn coefficients() -> [f32; 3] {
    let primaries = vec![1., 0., 0., 0., 1., 0., 0., 0., 1.];
    let primaries = Rgb32FImage::from_raw(3, 1, primaries).expect("three pixels");
    let luma = DynamicImage::ImageRgb32F(primaries).to_luma32f().into_raw();
    [luma[0], luma[1], luma[2]]
}

/// `kernel` must come from `kernels`. Without one, the portable code does all the work.
fn convert(bgra: &[u8], out: &mut [u8], coef: [f32; 3], kernel: Option<Kernel>) {
    assert_eq!(bgra.len(), out.len() * 4, "BGRA raster size mismatch");
    let done = match kernel {
        // SAFETY: `kernels` lists only what this CPU supports.
        Some(kernel) => unsafe { kernel(bgra, out, coef) },
        None => 0,
    };
    portable(&bgra[done * 4..], &mut out[done..], coef);
}

fn portable(bgra: &[u8], out: &mut [u8], [kr, kg, kb]: [f32; 3]) {
    for (px, out) in bgra.chunks_exact(4).zip(out) {
        let [b, g, r] = [px[0], px[1], px[2]].map(|c| f32::from(c) * SCALE);
        let luma = add_product(add_product(r * kr, g, kg), b, kb);
        *out = (luma * 255.).round() as u8;
    }
}

#[inline(always)]
fn add_product(acc: f32, a: f32, b: f32) -> f32 {
    if FUSED {
        a.mul_add(b, acc)
    } else {
        acc + a * b
    }
}

/// Vector kernels this CPU can run, fastest first.
#[cfg(all(target_arch = "aarch64", target_feature = "neon"))]
fn kernels() -> Vec<(&'static str, Kernel)> {
    vec![("neon", neon as Kernel)]
}

/// Vector kernels this CPU can run, fastest first.
#[cfg(all(target_arch = "x86_64", not(target_feature = "fma")))]
fn kernels() -> Vec<(&'static str, Kernel)> {
    let mut found = vec![("sse2", x86::sse2 as Kernel)];
    if is_x86_feature_detected!("avx2") {
        found.insert(0, ("avx2", x86::avx2 as Kernel));
    }
    found
}

/// Builds that enable FMA globally also land here, because the x86 kernels never fuse.
#[cfg(not(any(
    all(target_arch = "aarch64", target_feature = "neon"),
    all(target_arch = "x86_64", not(target_feature = "fma"))
)))]
fn kernels() -> Vec<(&'static str, Kernel)> {
    Vec::new()
}

#[cfg(all(target_arch = "aarch64", target_feature = "neon"))]
#[target_feature(enable = "neon")]
unsafe fn neon(bgra: &[u8], out: &mut [u8], coef: [f32; 3]) -> usize {
    use std::arch::aarch64::*;

    #[inline]
    #[target_feature(enable = "neon")]
    unsafe fn unit(channel: uint16x4_t) -> float32x4_t {
        vmulq_n_f32(vcvtq_f32_u32(vmovl_u16(channel)), SCALE)
    }

    #[inline]
    #[target_feature(enable = "neon")]
    unsafe fn four(b: uint16x4_t, g: uint16x4_t, r: uint16x4_t, coef: [f32; 3]) -> uint16x4_t {
        let luma = vmulq_n_f32(unit(r), coef[0]);
        let luma = vfmaq_n_f32(luma, unit(g), coef[1]);
        let luma = vfmaq_n_f32(luma, unit(b), coef[2]);
        // Rounds halves away from zero, like `f32::round`.
        vqmovn_u32(vcvtaq_u32_f32(vmulq_n_f32(luma, 255.)))
    }

    #[inline]
    #[target_feature(enable = "neon")]
    unsafe fn eight(b: uint8x8_t, g: uint8x8_t, r: uint8x8_t, coef: [f32; 3]) -> uint8x8_t {
        let (b, g, r) = (vmovl_u8(b), vmovl_u8(g), vmovl_u8(r));
        let low = four(vget_low_u16(b), vget_low_u16(g), vget_low_u16(r), coef);
        let high = four(vget_high_u16(b), vget_high_u16(g), vget_high_u16(r), coef);
        vqmovn_u16(vcombine_u16(low, high))
    }

    // Every load and store stays inside its 64-byte source or 16-byte target chunk.
    for (src, dst) in bgra.chunks_exact(64).zip(out.chunks_exact_mut(16)) {
        let uint8x16x4_t(b, g, r, _) = vld4q_u8(src.as_ptr());
        let low = eight(vget_low_u8(b), vget_low_u8(g), vget_low_u8(r), coef);
        let high = eight(vget_high_u8(b), vget_high_u8(g), vget_high_u8(r), coef);
        vst1q_u8(dst.as_mut_ptr(), vcombine_u8(low, high));
    }
    out.len() / 16 * 16
}

/// Neither kernel fuses multiply-adds, because `image` does not on this target.
#[cfg(all(target_arch = "x86_64", not(target_feature = "fma")))]
mod x86 {
    use super::SCALE;
    use std::arch::x86_64::*;

    /// The largest `f32` below one half. Adding it and truncating equals `f32::round` for every
    /// value from 0 to 255, where adding 0.5 itself would push 0.49999997 up to 1.
    const BELOW_HALF: f32 = 0.5 - f32::EPSILON / 4.;

    #[target_feature(enable = "sse2")]
    pub(super) unsafe fn sse2(bgra: &[u8], out: &mut [u8], coef: [f32; 3]) -> usize {
        #[inline]
        #[target_feature(enable = "sse2")]
        unsafe fn unit(channel: __m128i) -> __m128 {
            let byte = _mm_and_si128(channel, _mm_set1_epi32(0xff));
            _mm_mul_ps(_mm_cvtepi32_ps(byte), _mm_set1_ps(SCALE))
        }

        /// Reads 16 bytes.
        #[inline]
        #[target_feature(enable = "sse2")]
        unsafe fn four(src: *const u8, coef: [f32; 3]) -> __m128i {
            let px = _mm_loadu_si128(src.cast());
            let r = _mm_mul_ps(unit(_mm_srli_epi32::<16>(px)), _mm_set1_ps(coef[0]));
            let g = _mm_mul_ps(unit(_mm_srli_epi32::<8>(px)), _mm_set1_ps(coef[1]));
            let b = _mm_mul_ps(unit(px), _mm_set1_ps(coef[2]));
            let luma = _mm_mul_ps(_mm_add_ps(_mm_add_ps(r, g), b), _mm_set1_ps(255.));
            _mm_cvttps_epi32(_mm_add_ps(luma, _mm_set1_ps(BELOW_HALF)))
        }

        // Every load and store stays inside its 64-byte source or 16-byte target chunk.
        for (src, dst) in bgra.chunks_exact(64).zip(out.chunks_exact_mut(16)) {
            let src = src.as_ptr();
            let low = _mm_packs_epi32(four(src, coef), four(src.add(16), coef));
            let high = _mm_packs_epi32(four(src.add(32), coef), four(src.add(48), coef));
            _mm_storeu_si128(dst.as_mut_ptr().cast(), _mm_packus_epi16(low, high));
        }
        out.len() / 16 * 16
    }

    #[target_feature(enable = "avx2")]
    pub(super) unsafe fn avx2(bgra: &[u8], out: &mut [u8], coef: [f32; 3]) -> usize {
        #[inline]
        #[target_feature(enable = "avx2")]
        unsafe fn unit(channel: __m256i) -> __m256 {
            let byte = _mm256_and_si256(channel, _mm256_set1_epi32(0xff));
            _mm256_mul_ps(_mm256_cvtepi32_ps(byte), _mm256_set1_ps(SCALE))
        }

        /// Reads 32 bytes.
        #[inline]
        #[target_feature(enable = "avx2")]
        unsafe fn eight(src: *const u8, coef: [f32; 3]) -> __m256i {
            let px = _mm256_loadu_si256(src.cast());
            let r = _mm256_mul_ps(unit(_mm256_srli_epi32::<16>(px)), _mm256_set1_ps(coef[0]));
            let g = _mm256_mul_ps(unit(_mm256_srli_epi32::<8>(px)), _mm256_set1_ps(coef[1]));
            let b = _mm256_mul_ps(unit(px), _mm256_set1_ps(coef[2]));
            let luma = _mm256_add_ps(_mm256_add_ps(r, g), b);
            let luma = _mm256_mul_ps(luma, _mm256_set1_ps(255.));
            _mm256_cvttps_epi32(_mm256_add_ps(luma, _mm256_set1_ps(BELOW_HALF)))
        }

        // Packing works per 128-bit half, so the 4-pixel groups come out interleaved.
        let order = _mm256_setr_epi32(0, 4, 1, 5, 2, 6, 3, 7);
        // Every load and store stays inside its 128-byte source or 32-byte target chunk.
        for (src, dst) in bgra.chunks_exact(128).zip(out.chunks_exact_mut(32)) {
            let src = src.as_ptr();
            let low = _mm256_packs_epi32(eight(src, coef), eight(src.add(32), coef));
            let high = _mm256_packs_epi32(eight(src.add(64), coef), eight(src.add(96), coef));
            let luma = _mm256_permutevar8x32_epi32(_mm256_packus_epi16(low, high), order);
            _mm256_storeu_si256(dst.as_mut_ptr().cast(), luma);
        }
        out.len() / 32 * 32
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        hint::black_box,
        time::{Duration, Instant},
    };

    /// xorshift64*, seeded per test so failures repeat.
    struct Random(u64);
    impl Random {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 >> 12;
            self.0 ^= self.0 << 25;
            self.0 ^= self.0 >> 27;
            self.0.wrapping_mul(0x2545_f491_4f6c_dd1d)
        }
        fn bytes(&mut self, len: usize) -> Vec<u8> {
            (0..len).map(|_| (self.next() >> 56) as u8).collect()
        }
    }

    /// What `Pdf::gray` did before: swizzle to RGB in place, then let `image` convert.
    fn reference(width: u32, height: u32, mut pixels: Vec<u8>) -> GrayImage {
        let count = pixels.len() / 4;
        for i in 0..count {
            let [b, g, r] = [pixels[i * 4], pixels[i * 4 + 1], pixels[i * 4 + 2]];
            pixels[i * 3..i * 3 + 3].copy_from_slice(&[r, g, b]);
        }
        pixels.truncate(count * 3);
        let rgb = image::RgbImage::from_raw(width, height, pixels).unwrap();
        DynamicImage::ImageRgb8(rgb).into_luma8()
    }

    fn all_kernels() -> Vec<(&'static str, Option<Kernel>)> {
        let vector = kernels().into_iter().map(|(name, k)| (name, Some(k)));
        std::iter::once(("portable", None)).chain(vector).collect()
    }

    /// Compares every kernel with `image` and checks that none writes past its output.
    fn check(bgra: &[u8], coef: [f32; 3]) {
        const GUARD: usize = 64;
        let count = bgra.len() / 4;
        let expected = reference(count as u32, 1, bgra.to_vec()).into_raw();
        for (name, kernel) in all_kernels() {
            let mut out = vec![0xa5; count + GUARD];
            convert(bgra, &mut out[..count], coef, kernel);
            if let Some(i) = (0..count).find(|&i| out[i] != expected[i]) {
                panic!(
                    "{name}, pixel {i} of {count}, BGRA {:?}: got {}, image gives {}",
                    &bgra[i * 4..i * 4 + 4],
                    out[i],
                    expected[i]
                );
            }
            assert!(out[count..].iter().all(|&b| b == 0xa5), "{name} overran");
        }
    }

    #[test]
    fn random_pixels_match_image_at_every_tail_length() {
        let mut random = Random(0x9e37_79b9_7f4a_7c15);
        let coef = coefficients();
        // Past two of the widest blocks, from every alignment of the source.
        for count in 1..=100 {
            for offset in 0..4 {
                let bytes = random.bytes(offset + count * 4);
                check(&bytes[offset..], coef);
            }
        }
        check(&random.bytes(4 * 100_003), coef);
    }

    #[test]
    fn grays_and_saturated_colours_match_image() {
        let mut bgra: Vec<u8> = (0..=255).flat_map(|v| [v, v, v, 255 - v]).collect();
        for corner in 0..8u8 {
            let [b, g, r] = [1, 2, 4].map(|bit| if corner & bit == 0 { 0 } else { 255 });
            bgra.extend([b, g, r, corner]);
        }
        check(&bgra, coefficients());
    }

    #[test]
    fn whole_pages_match_the_previous_pipeline() {
        let mut random = Random(0xd1b5_4a32_d192_ed03);
        for (width, height) in [(1, 1), (7, 5), (33, 31), (641, 97)] {
            let bgra = random.bytes((width * height * 4) as usize);
            let page = gray(width, height, &bgra).unwrap();
            assert_eq!(page.dimensions(), (width, height));
            assert!(page == reference(width, height, bgra), "{width}x{height}");
        }
    }

    #[test]
    fn only_cpu_turns_the_kernels_off() {
        assert!(!enabled(Some(OsStr::new("cpu"))));
        assert!(enabled(Some(OsStr::new("auto"))));
        assert!(enabled(Some(OsStr::new(""))));
        assert!(enabled(None));
    }

    /// Proves parity for all 16,777,216 colours. Run it in release on each target:
    /// cargo test --release pdf::luma -- --ignored --nocapture
    #[test]
    #[ignore = "slow without --release"]
    fn every_colour_matches_image() {
        let coef = coefficients();
        for red in 0..=255u8 {
            let bgra: Vec<u8> = (0..=u16::MAX)
                .flat_map(|gb| {
                    let [g, b] = gb.to_be_bytes();
                    [b, g, red, b ^ g]
                })
                .collect();
            check(&bgra, coef);
        }
    }

    /// cargo test --release pdf::luma -- --ignored --nocapture --test-threads=1
    #[test]
    #[ignore = "benchmark, meaningful only with --release"]
    fn benchmark() {
        // A4 at 300 dpi.
        const WIDTH: u32 = 2480;
        const HEIGHT: u32 = 3508;
        const RUNS: usize = 15;

        fn report(name: &str, mut run: impl FnMut() -> Duration) {
            run();
            let mut times: Vec<Duration> = (0..RUNS).map(|_| run()).collect();
            times.sort();
            let median = times[RUNS / 2].as_secs_f64();
            println!(
                "{name:<22} median {:8.3} ms  best {:8.3} ms  {:8.1} Mpx/s",
                median * 1e3,
                times[0].as_secs_f64() * 1e3,
                f64::from(WIDTH * HEIGHT) / median / 1e6
            );
        }

        let bgra = Random(0x2545_f491_4f6c_dd1d).bytes((WIDTH * HEIGHT * 4) as usize);
        println!("{WIDTH}x{HEIGHT}, {RUNS} runs");
        report("previous (RGB, image)", || {
            // The old pipeline worked in place, so copying its input is not timed.
            let pixels = black_box(bgra.clone());
            let start = Instant::now();
            black_box(reference(WIDTH, HEIGHT, pixels));
            start.elapsed()
        });
        for (name, kernel) in all_kernels() {
            report(name, || {
                let start = Instant::now();
                let mut out = vec![0; bgra.len() / 4];
                convert(black_box(&bgra), &mut out, coefficients(), kernel);
                black_box(out);
                start.elapsed()
            });
        }
    }
}
