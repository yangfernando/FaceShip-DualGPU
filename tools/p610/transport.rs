// The header is two u32s. Each group of 32 pixels adds four u32s, then
// every retained RGBA16F value adds eight bytes without conversion.
fn p610_bytes(n: u64, count: u64) -> Result<u64> {
    let limit = n.checked_mul(2).ok_or("P6.10 sample count overflow")?;
    if count > limit || count > u64::from(u32::MAX) {
        return Err(format!("P6.10 invalid count {count} for {n} pixels"));
    }
    n.div_ceil(32)
        .checked_mul(16)
        .and_then(|bytes| bytes.checked_add(8))
        .and_then(|bytes| bytes.checked_add(count.checked_mul(8)?))
        .ok_or_else(|| "P6.10 wire length overflow".into())
}

fn p610_capacity(width: u32, rows: u32) -> Result<u64> {
    let pixels = u64::from(width) * u64::from(rows);
    p610_bytes(pixels, pixels.checked_mul(2).ok_or("P6.10 packet overflow")?)
}

fn p610_received_bytes(n: u64, count: u64, hybrid: bool) -> Result<u64> {
    if hybrid && count < n {
        return Err(format!("P6.10 incomplete hybrid payload: {count} of {n} base entries"));
    }
    p610_bytes(n, count)
}

fn p610_active() -> bool {
    crate::renderer::p610_enabled()
        && crate::renderer::p63_enabled()
        && crate::renderer::p41_mode() == 2
}

fn p610_check_import(gpu: &Gpu, size: u64) -> Result<()> {
    if !gpu.p2_worker || size > u64::from(gpu.limits.max_storage_buffer_range) {
        return Err(format!("P6.10 invalid storage import on {}: {size}", gpu.p2_pci));
    }
    let mut caps = vk::ExternalBufferProperties::default();
    unsafe {
        gpu.instance.get_physical_device_external_buffer_properties(
            gpu.physical,
            &vk::PhysicalDeviceExternalBufferInfo::default()
                .handle_type(HOST)
                .usage(B::TRANSFER_DST | B::STORAGE_BUFFER),
            &mut caps,
        );
    }
    let support = caps.external_memory_properties;
    let flags = support.external_memory_features;
    if !support.compatible_handle_types.contains(HOST)
        || !flags.contains(vk::ExternalMemoryFeatureFlags::IMPORTABLE)
        || flags.contains(vk::ExternalMemoryFeatureFlags::DEDICATED_ONLY)
    {
        return Err(format!("P6.10 storage import unsupported on {}", gpu.p2_pci));
    }
    Ok(())
}

impl Region {
    // Called only after the producer DMA fence has signaled. Both imports
    // require HOST_COHERENT and the producer barriers make the writes visible.
    // Do not create a CPU slice over in-flight data or touch the payload.
    fn p610_header(&self, n: u64, hybrid: bool) -> Result<(u64,u64)> {
        let ptr = self._pages.address as *const u32;
        if !self.p610_storage || self.capacity < 8 || !ptr.is_aligned() {
            return Err("P6.10 invalid host header storage".into());
        }
        let (count, reserved) = unsafe {
            (u64::from(ptr.read_volatile()), ptr.add(1).read_volatile())
        };
        let bytes = p610_received_bytes(n, count, hybrid)?;
        if reserved != 0 || bytes > self.capacity {
            return Err(format!("P6.10 malformed header: reserved={reserved} bytes={bytes}"));
        }
        Ok((count, bytes))
    }
}

#[cfg(test)]
mod p610_transport_tests {
    use super::*;

    #[test]
    fn partial_groups_and_dense_capacity() {
        for n in [1u64, 31, 32, 33, 63, 64, 65, 3840 * 539] {
            let base = 8 + 16 * ((n + 31) / 32);
            assert_eq!(p610_bytes(n,0).unwrap(), base);
            assert_eq!(p610_bytes(n,n).unwrap(), base + n*8);
            assert_eq!(p610_bytes(n,2*n).unwrap(), base + n*16);
            assert!(p610_bytes(n,2*n+1).is_err());
            assert!(p610_received_bytes(n,n-1,true).is_err());
            assert_eq!(p610_received_bytes(n,n,true).unwrap(), base+n*8);
            assert_eq!(p610_received_bytes(n,0,false).unwrap(),base);
            assert!(p610_received_bytes(n,2*n+1,true).is_err());
        }
        assert_eq!(p610_capacity(3840,540).unwrap(),34_214_408);
        assert!(p610_capacity(u32::MAX,u32::MAX).is_err());
        assert!(p610_bytes(u64::MAX,0).is_err());
    }
}
