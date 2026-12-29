// Each band is tightly packed as [around | specular | optional direct].
// The stage may change after draining both devices. Never cache this decision.
fn p62_planes() -> usize {
    if crate::trace::p62_enabled() { 3 } else { 2 }
}

fn p62_bytes(width: u32, rows: u32, planes: usize) -> u64 {
    u64::from(width) * u64::from(rows) * 8 * planes as u64
}

#[cfg(test)]
mod p62_transport_tests {
    use super::*;

    #[test]
    fn packed_planes_fit_adaptive_slots() {
        assert_eq!(p62_bytes(3840, 1080, 3), 99_532_800);
        assert_eq!(p62_bytes(3840, 1080, 2), 66_355_200);
        for height in [2u32, 3, 5, 720, 1081, 2160, 65535] {
            let capacity = p62_bytes(3840, height.div_ceil(COUNT as u32), 3);
            for split in [1, height / 2, height - 1] {
                let key = Key {
                    trace: 1,
                    game: 1,
                    resources: 1,
                    width: 3840,
                    height,
                    split,
                    rate: 1,
                    paths: 1,
                    phase: 0,
                    bounces: 1,
                };
                for flip in [false, true] {
                    let bands = key.partition(flip);
                    let rows = if flip { split } else { height - split };
                    for planes in [2, 3, 2] {
                        let mut total = 0;
                        for &(lo, hi) in &bands {
                            let size = p62_bytes(key.width, hi - lo, planes);
                            assert!(size <= capacity);
                            total += size;
                        }
                        assert_eq!(total, p62_bytes(key.width, rows, planes));
                    }
                }
            }
        }
    }
}
