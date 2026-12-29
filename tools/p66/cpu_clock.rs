// Grab a DEVICE reading using the extension already required by P4.1.
// The two host stamps bound the call in the same clock as p5-present.
// Neither the GPU timestamp nor vk's deviation is a CPU timestamp.
fn p66_clock(gpu: &Gpu, trace: u64) {
    static CALIBRATE: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    if !*CALIBRATE.get_or_init(|| std::env::var("SB4_P66_CALIBRATE").as_deref() != Ok("0")) {
        return;
    }
    let Some((_, _, transfer_bits)) = gpu.p41_copy else { return };
    let ext = ash::ext::calibrated_timestamps::Device::new(&gpu.instance, &gpu.device);
    let domains = [vk::CalibratedTimestampInfoEXT::default().time_domain(vk::TimeDomainEXT::DEVICE)];
    let begin = sb4_perf::now_us();
    let result = unsafe { ext.get_calibrated_timestamps(&domains) };
    let end = sb4_perf::now_us();
    let bits = transfer_bits.min(gpu.timestamp_bits);
    match result {
        Ok((ticks, deviation)) => {
            let tick = ticks[0] & (u64::MAX >> (64 - bits));
            eprintln!(
                "[p66-clock] worker={} pci={} trace_frame={trace} begin_us={begin} end_us={end} tick={tick} deviation_ns={deviation} bits={bits} period_ns={}",
                gpu.p2_worker as u8, gpu.p2_pci, gpu.limits.timestamp_period
            );
        }
        Err(e) => eprintln!(
            "[p66-clock-error] worker={} pci={} trace_frame={trace} error={e:?}",
            gpu.p2_worker as u8, gpu.p2_pci,
        ),
    }
}
