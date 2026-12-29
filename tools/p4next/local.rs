// The switch is read once, before the tracer's compiler thread is created.
pub(crate) fn local_worker(gpu: &Gpu) -> bool {
    static LOCAL: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    gpu.p2_worker && crate::p3_bridge::enabled() &&
        *LOCAL.get_or_init(|| std::env::var("SB4_LOCAL_WORKER").as_deref() == Ok("1"))
}

#[derive(Clone, Copy, Debug)]
struct LocalRows {
    lo: u32,
    hi: u32,
    dense: u32,
    sparse: u32,
    stats: u32,
    exports: u32,
}

fn local_rows(w:u32, h:u32, rate:u32, phase:u32, split:u32, flip:bool) -> LocalRows {
    let (lo, hi) = if flip { (0, split) } else { (split, h.div_ceil(rate)) };
    let cols = (w - phase % rate).div_ceil(rate);
    let rows = (h - phase / rate).div_ceil(rate);
    let dense = cols * hi.min(rows).saturating_sub(lo);
    let probes = |n: u32| (n + 4) / 8;
    let stats = probes(w) * probes(h);
    let overlap = if rate == 1 || phase == 3 {
        probes(w) * (probes((hi * rate).min(h)) - probes(lo * rate))
    } else { 0 };
    LocalRows {lo,hi,dense,sparse:stats-overlap,stats,exports:w.div_ceil(rate)*(hi-lo)}
}

struct LocalAudit {
    host: HostBuffer,
    trace: u64,
    game: u64,
    rows: Option<LocalRows>,
}

impl LocalAudit {
    fn copy(&self, d:&ash::Device, cmd:vk::CommandBuffer, open:vk::Buffer, met:vk::Buffer, at:u64) {
        use vk::{AccessFlags2 as A, PipelineStageFlags2 as S};
        let barrier = |src, read, dst, write| {
            let m = [vk::MemoryBarrier2::default().src_stage_mask(src).src_access_mask(read)
                   .dst_stage_mask(dst).dst_access_mask(write)];
            unsafe {d.cmd_pipeline_barrier2(cmd,&vk::DependencyInfo::default().memory_barriers(&m))};
        };
        barrier(S::COMPUTE_SHADER, A::SHADER_WRITE, S::ALL_TRANSFER, A::TRANSFER_READ);
        unsafe {
            d.cmd_copy_buffer(cmd,open,self.host.buffer,&[vk::BufferCopy {src_offset:0,dst_offset:0,size:32}]);
            if self.rows.is_some() {
                d.cmd_copy_buffer(cmd,met,self.host.buffer,&[vk::BufferCopy {src_offset:at,dst_offset:32,size:16}]);
            }
        }
        barrier(S::ALL_TRANSFER,A::TRANSFER_READ|A::TRANSFER_WRITE,S::HOST|S::ALL_COMMANDS,
                A::HOST_READ|A::MEMORY_WRITE|A::MEMORY_READ);
    }
}

impl Tracer {
    fn local_retire(&mut self, gpu:&Gpu, f:usize) -> Result<()> {
        let Some(mut item) = self.local_audits[f].take() else { return Ok(()) };
        let mut words = [0u32;12];
        let len = if item.rows.is_some() {48} else {32};
        let data = item.host.read(len);
        let valid = data.len()==len;
        for (dst,bytes) in words.iter_mut().zip(data.chunks_exact(4)) {
            *dst=u32::from_le_bytes(bytes.try_into().unwrap());
        }
        gpu.destroy_host_buffer(&mut item.host);
        if !valid {return Err("short local worker counters".into());}
        let open = words[..8].iter().map(u32::to_string).collect::<Vec<_>>().join(",");
        eprintln!("[p4-local-audit] worker={} trace_frame={} game_frame={} dense={} sparse={} stats={} hits={} openness={open}",
            gpu.p2_worker as u8,item.trace,item.game,words[8],words[9],words[10],words[11]);
        if let Some(r) = item.rows {
            if words[8..11] != [r.dense,r.sparse,r.stats] || words[11]>r.dense+r.sparse {
                return Err("P4 local GPU counter mismatch".into());
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod local_worker_tests {
    use super::*;
    #[test]
    fn sparse_overlap_and_phase_edges() {
        for (w,h) in [(1u32,3u32),(4,7),(9,17),(12,19),(31,28),(132,77)] {
            for rate in [1u32,2] {
                for phase in 0..rate*rate {
                    for flip in [false,true] {
                        for split in 1..h.div_ceil(rate) {
                            let r=local_rows(w,h,rate,phase,split,flip);
                            let mut n=[0u32;3];
                            for y in 0..h {
                                for x in 0..w {
                                    let local = (r.lo..r.hi).contains(&(y/rate)) &&
                                        x%rate == phase%rate && y%rate == phase/rate;
                                    let probe = x%8==3 && y%8==3;
                                    n[0]+=u32::from(local);
                                    n[1]+=u32::from(probe && !local);
                                    n[2]+=u32::from(probe);
                                }
                            }
                            assert_eq!([r.dense,r.sparse,r.stats],n);
                        }
                    }
                }
            }
        }
    }
}
