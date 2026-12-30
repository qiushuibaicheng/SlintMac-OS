// SPDX-License-Identifier: GPL-3.0-only
//! Copy the renderer's *physical* damage to persistent LinuxFB memory.
//! The back buffer is cached RAM. Never read the display mapping to find changes.
use std::ops::Range;

pub(crate) fn copy_rect(
    src: &[u8],
    dst: &mut [u8],
    row_bytes: usize,
    pitch: usize,
    x: Range<usize>,
    y: Range<usize>,
) -> usize {
    if x.is_empty() || y.is_empty() {
        return 0;
    }
    debug_assert!(x.end <= row_bytes && row_bytes <= pitch);
    if x.start == 0 && x.end == row_bytes && pitch == row_bytes {
        let span = y.start * pitch..y.end * pitch;
        dst[span.clone()].copy_from_slice(&src[span.clone()]);
        return span.len();
    }
    let bytes = x.len() * y.len();
    for row in y {
        let (s, d) = (row * row_bytes, row * pitch);
        dst[d + x.start..d + x.end].copy_from_slice(&src[s + x.start..s + x.end]);
    }
    bytes
}

pub(crate) fn present(
    src: &[u8],
    dst: &mut [u8],
    pitch: usize,
    bpp: usize,
    height: usize,
    full: bool,
    regions: impl Iterator<Item = (i32, i32, u32, u32)>,
) -> usize {
    let stride = src.len() / height;
    let mut bytes = 0;
    if !full {
        for (x, y, width, rows) in regions {
            // Unexpected bounds must never leave remnants of an old cursor.
            if x < 0
                || y < 0
                || x as u64 + width as u64 > (stride / bpp) as u64
                || y as u64 + rows as u64 > height as u64
            {
                return bytes + copy_rect(src, dst, stride, pitch, 0..stride, 0..height);
            }
            let left = x as usize * bpp;
            bytes += copy_rect(
                src,
                dst,
                stride,
                pitch,
                left..left + width as usize * bpp,
                y as usize..y as usize + rows as usize,
            );
        }
        return bytes;
    }
    copy_rect(src, dst, stride, pitch, 0..stride, 0..height)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn padding_and_last_pixel() {
        for bpp in [2, 4] {
            let width = 7 * bpp;
            for pitch in [width, width + 20] {
                let src = vec![17; width * 5];
                let mut dst = vec![0; pitch * 5];
                assert_eq!(
                    present(
                        &src,
                        &mut dst,
                        pitch,
                        bpp,
                        5,
                        false,
                        [(0, 0, 1, 1), (6, 4, 1, 1)].into_iter()
                    ),
                    2 * bpp
                );
                assert!(dst[..bpp].iter().all(|&v| v == 17));
                assert!(
                    dst[4 * pitch + 6 * bpp..4 * pitch + width]
                        .iter()
                        .all(|&v| v == 17)
                );
                assert_eq!(
                    present(&src, &mut dst, pitch, bpp, 5, false, std::iter::empty()),
                    0
                );
                for rect in [(-1, 0, 3, 1), (0, 0, u32::MAX, 1), (3, 4, 1, 2)] {
                    assert_eq!(
                        present(&src, &mut dst, pitch, bpp, 5, false, [rect].into_iter()),
                        src.len()
                    );
                    for row in dst.chunks_exact(pitch) {
                        assert_eq!(&row[..width], &src[..width]);
                        assert!(row[width..].iter().all(|v| *v == 0));
                    }
                }
            }
        }
    }

    #[test]
    fn moving_cursor_is_identical_to_full_copy() {
        let (pitch, h) = (8192, 1536);
        let mut src = vec![55; pitch * h];
        let mut dst = vec![0; src.len()];
        assert_eq!(
            present(&src, &mut dst, pitch, 4, h, true, std::iter::empty()),
            src.len()
        );
        let mut prev = (0, 0, 0, 0);
        for x in [2, 1930, 2020, 1111, 0] {
            let cur = (x, 1508, 28, 28);
            for (rect, ink) in [(prev, 55), (cur, 230)] {
                let (x, y, w, h) = rect;
                for r in y as usize..y as usize + h as usize {
                    let i = r * pitch + x as usize * 4;
                    src[i..i + w as usize * 4].fill(ink);
                }
            }
            let n = present(&src, &mut dst, pitch, 4, h, false, [prev, cur].into_iter());
            assert!(n <= 2 * 28 * 28 * 4);
            assert_eq!(src.as_slice(), dst.as_slice());
            prev = cur;
        }
    }
}
