use super::*;
use gpu::{Gpu, Page};
use std::time::{Duration, Instant};

fn us(d: Duration) -> f64 {
    d.as_secs_f64() * 1_000_000.0
}

pub unsafe fn bench(
    instance: &ash::Instance,
    src: &Adapter,
    dst: &Adapter,
    a: &Args,
) -> Result<Value> {
    // Keep every host allocation alive until both devices have released it.
    let mut pages = Vec::new();
    let mut from = Gpu::new(instance, src, a, true).context("source device")?;
    let mut to = Gpu::new(instance, dst, a, false).context("destination device")?;
    let import = a.mode == "import";
    let mut ring = Vec::new();
    for _ in 0..SLOTS {
        let mut slot = Vec::new();
        for n in 0..a.segments {
            let size = a.range(n).len() as u64 * a.w() as u64 * 16;
            let x = from.create_buffer(size, vk::BufferUsageFlags::TRANSFER_DST, import)?;
            let y = to.create_buffer(size, vk::BufferUsageFlags::TRANSFER_SRC, import)?;
            let page = if import {
                pages.push(Page::new(
                    x.1.size.max(y.1.size),
                    src.alignment.max(dst.alignment),
                )?);
                pages.last()
            } else {
                None
            };
            slot.push((
                from.bind(x, size, page).context("source staging memory")?,
                to.bind(y, size, page)
                    .context("destination staging memory")?,
            ));
        }
        ring.push(slot);
    }
    let mut results = Vec::new();
    let mut previous = [None; SLOTS];
    for serial in 0..a.warmup + a.frames {
        let idx = serial as usize % SLOTS;
        let slot = &ring[idx];
        let last = previous[idx];
        ensure!(last == serial.checked_sub(SLOTS as u32), "bad ring order");

        // Alternate the paired measurements to avoid a fixed cold/hot ordering.
        let mut concurrent = None;
        let mut compute_us = 0.0;
        if a.overlap > 0 && serial % 2 == 1 {
            concurrent = Some(trial(a, serial, &mut from, &mut to, slot, true)?);
        }
        let t = trial(a, serial, &mut from, &mut to, slot, false)?;
        if a.overlap > 0 {
            to.record_load(a, serial)?;
            let start = Instant::now();
            to.launch_load()?;
            compute_us = us(to.finish_load(a, serial)? - start);
            if concurrent.is_none() {
                concurrent = Some(trial(a, serial, &mut from, &mut to, slot, true)?);
            }
        }
        previous[idx] = Some(serial);
        if serial >= a.warmup {
            let mut row = json!({"frame":serial-a.warmup,"serial":serial,"slot":idx,"previous_serial":last,
                "out_us":t.out,"cpu_us":t.cpu,"in_us":t.input,"total_us":t.total,"verified":a.verify});
            if let Some(pair) = concurrent {
                row["compute_us"] = json!(compute_us);
                row["combined_us"] = json!(pair.combined);
                row["concurrent_transfer_us"] = json!(pair.total);
                row["concurrent_first"] = json!(serial % 2 == 1);
            }
            results.push(row);
        }
    }
    let ranges: Vec<_> = ring[0]
        .iter()
        .enumerate()
        .map(|(i, (x, y))| {
            let r = a.range(i as u32);
            json!({"start_row":r.start,"rows":r.len(),"bytes":x.size,"offsets":[0,x.size/2],
            "src_memory":x.properties(),"dst_memory":y.properties()})
        })
        .collect();
    let mut report = json!({"src":src.pci,"dst":dst.pci,"src_uuid":src.uuid,"dst_uuid":dst.uuid,
        "width":a.width,"height":a.height,"rate":a.rate,"frames":a.frames,"warmup":a.warmup,
        "mode":a.mode,"segments":a.segments,"verify":a.verify,"delay_ms":a.delay_ms,"slots":SLOTS,
        "trace_width":a.w(),"trace_height":a.h(),"start_row":a.split(),"rows":a.h()-a.split(),
        "src_images":from.image_memory,"dst_images":to.image_memory,"bytes":a.bytes(),"ranges":ranges,"results":results});
    if a.overlap > 0 {
        report["overlap"] = json!(a.overlap);
        report["compute_threads"] = json!(gpu::LOAD_GROUPS * 64);
        report["compute_queue"] = json!(to.load_index);
        report["transfer_queue"] = json!(0);
        report["queue_family"] = json!(to.family);
        if a.async_compute {
            report["async_compute"] = json!(true);
            report["compute_family"] = json!(to.load_family);
        }
    }
    Ok(report)
}

struct Timings {
    out: f64,
    cpu: f64,
    input: f64,
    total: f64,
    combined: f64,
}

unsafe fn trial(
    a: &Args,
    serial: u32,
    from: &mut Gpu,
    to: &mut Gpu,
    slot: &[(gpu::Buffer, gpu::Buffer)],
    concurrent: bool,
) -> Result<Timings> {
    from.shader(a, serial, false, false)?;
    if a.verify {
        to.shader(a, serial, true, false)?;
    }
    for (i, &(x, y)) in slot.iter().enumerate() {
        from.record_copy(a, i as u32, x, true)?;
        to.record_copy(a, i as u32, y, false)?;
    }
    from.wait(0)?;
    if a.verify {
        to.wait(0)?;
    }
    let stale = a.inject_stale && serial == a.warmup.max(SLOTS as u32);
    if concurrent {
        to.record_load(a, serial)?;
    }
    let start = Instant::now();
    for n in 1..=slot.len() {
        // Negative test: retain segment 0 of serial-3 in the selected slot.
        if !(stale && n == 1) {
            from.submit(n)?;
        }
    }
    if concurrent {
        to.launch_load()?;
    }
    let mut cpu = Duration::ZERO;
    let mut out = Duration::ZERO;
    let mut first_in = None;
    for (i, &(x, y)) in slot.iter().enumerate() {
        if !(stale && i == 0) {
            from.wait(i + 1)?;
        }
        out = start.elapsed();
        if i == 0 && a.delay_ms > 0 {
            std::thread::sleep(Duration::from_millis(a.delay_ms as u64));
        }
        if a.mode == "copy" {
            let c = Instant::now();
            x.read(from)?;
            std::ptr::copy_nonoverlapping(x.data, y.data, x.size as usize);
            y.write(to)?;
            cpu += c.elapsed();
        }
        first_in.get_or_insert_with(Instant::now);
        to.submit(i + 1)?;
    }
    for n in 1..=slot.len() {
        to.wait(n)?;
    }
    let end = Instant::now();
    let total = us(end - start);
    let input = us(end - first_in.unwrap());
    let combined = if concurrent {
        us(to.finish_load(a, serial)? - start)
    } else {
        0.0
    };
    if a.verify {
        to.check(a, serial)?;
        ensure!(!stale, "stale frame escaped verification");
    }

    Ok(Timings {
        out: us(out),
        cpu: us(cpu),
        input,
        total,
        combined,
    })
}
