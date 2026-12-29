// This benchmark is for the verified graphics family 0 / transfer family 1
// topology. Do not silently run an async-labelled case on the graphics queue.
fn p41_copy_family(families: &[vk::QueueFamilyProperties], graphics: u32) -> Result<u32> {
    let g = families.get(graphics as usize).ok_or("P4.1 missing graphics queue")?;
    let flags = vk::QueueFlags::GRAPHICS | vk::QueueFlags::COMPUTE;
    if graphics != 0 || !g.queue_flags.contains(flags) || g.queue_count == 0
        || !(36..=64).contains(&g.timestamp_valid_bits) {
        return Err("P4.1 requires timestamped graphics + compute on family 0".into());
    }
    let c = families.get(1).ok_or("P4.1 missing transfer family 1")?;
    let grain = c.min_image_transfer_granularity;
    if c.queue_count == 0 || !c.queue_flags.contains(vk::QueueFlags::TRANSFER)
        || c.queue_flags.intersects(flags) || !(36..=64).contains(&c.timestamp_valid_bits)
        || (grain.width, grain.height, grain.depth) != (1, 1, 1) {
        return Err(format!("P4.1 requires a timestamped transfer-only family 1 with 1x1x1 granularity, got {c:?}"));
    }
    Ok(1)
}

#[cfg(test)]
mod p41_queue_tests {
    use super::*;

    fn family(flags: vk::QueueFlags) -> vk::QueueFamilyProperties {
        vk::QueueFamilyProperties {
            queue_flags: flags, queue_count: 1, timestamp_valid_bits: 64,
            min_image_transfer_granularity: vk::Extent3D { width: 1, height: 1, depth: 1 },
        }
    }

    #[test]
    fn transfer_is_independent_and_supports_partial_rows() {
        use vk::QueueFlags as Q;
        let g = family(Q::GRAPHICS | Q::COMPUTE | Q::TRANSFER);
        let c = family(Q::TRANSFER | Q::SPARSE_BINDING);
        assert_eq!(p41_copy_family(&[g, c], 0).unwrap(), 1);
        assert!(p41_copy_family(&[g], 0).is_err());
        assert!(p41_copy_family(&[g, g], 0).is_err());
        assert!(p41_copy_family(&[g, family(Q::COMPUTE | Q::TRANSFER)], 0).is_err());
        assert!(p41_copy_family(&[g, vk::QueueFamilyProperties { timestamp_valid_bits: 0, ..c }], 0).is_err());
        assert!(p41_copy_family(&[g, vk::QueueFamilyProperties { queue_count: 0, ..c }], 0).is_err());
        let mut coarse = c;
        coarse.min_image_transfer_granularity.height = 4;
        assert!(p41_copy_family(&[g, coarse], 0).is_err());
    }
}
