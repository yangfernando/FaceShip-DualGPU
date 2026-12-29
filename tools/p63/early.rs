// Physical slot COUNT is the optional direct-only packet. A graphics command
// at the same index is already reserved on each device: the worker uses it to
// resume after the prefix, the primary for its own bounce.
const P63_PACKETS: usize = COUNT + 1;

fn p63_rows(key: Key) -> (u32, u32) {
    if reverse() {
        (0, key.split)
    } else {
        (key.split, key.height)
    }
}

fn p63_images(images: &[vk::Image], early: bool, packet: usize) -> &[vk::Image] {
    if !early {
        images
    } else if packet == COUNT {
        &images[2..]
    } else {
        &images[..2]
    }
}

// Keep physical DMA indices unchanged for the four bounce packets. Timestamp
// indices are chronological, so one query read covers every nonempty packet.
fn p63_order(early: bool, packet: usize) -> usize {
    match (early, packet) {
        (true, COUNT) => 0,
        (true, i) => i + 1,
        (false, i) => i,
    }
}

pub(crate) fn p63_export_direct(
    gpu: &Gpu,
    f: usize,
    key: Key,
    cmd: vk::CommandBuffer,
    images: [vk::Image; 3],
) -> Result<vk::CommandBuffer> {
    if !crate::renderer::p63_enabled() || !crate::renderer::p63_requested()
        || !crate::trace::p62_enabled() || crate::renderer::p41_mode() != 2
    {
        return Err("P6.3 requires native direct lighting and DMA on both GPUs".into());
    }
    p63_export(gpu, f, key, COUNT, cmd, images)
}

pub fn export(
    gpu: &Gpu,
    f: usize,
    key: Key,
    i: usize,
    cmd: vk::CommandBuffer,
    images: [vk::Image; 3],
) -> Result<vk::CommandBuffer> {
    if i >= COUNT {
        return Err("P6.3 invalid bounce index".into());
    }
    p63_export(gpu, f, key, i, cmd, images)
}

#[cfg(test)]
mod p63_tests {
    use super::*;

    #[test]
    fn direct_then_bounce_query_order() {
        let images = [vk::Image::null(); 3];
        for n in 1..=COUNT {
            let mut k = 0;
            for i in std::iter::once(COUNT).chain(0..n) {
                assert_eq!(p63_order(true, i), k);
                k += 1;
                let expected = if i == COUNT { &images[2..] } else { &images[..2] };
                let active = p63_images(&images, true, i);
                assert_eq!(active.as_ptr(), expected.as_ptr());
                assert_eq!(active.len(), expected.len());
                assert!(2 * COUNT + 2 * k <= P41_STRIDE);
            }
            assert_eq!(p63_order(false, n - 1), n - 1);
            for planes in [2, 3] {
                assert_eq!(p63_images(&images[..planes], false, n - 1).len(), planes);
            }
        }
    }

    #[test]
    fn direct_overlap_is_counted_once() {
        let bounce = [10, 20, 23, 40];
        let combined = [8, 15, 16, 24, 31, 48];
        assert_eq!(p41_time(&bounce, &combined, 64, 1000.).unwrap(), (27., 32., 19.));
        assert_eq!(p41_time(&bounce, &combined[..2], 64, 1000.).unwrap(), (27., 7., 5.));
        assert_eq!(p41_time(&bounce, &combined[2..], 64, 1000.).unwrap(), (27., 25., 14.));
    }
}
