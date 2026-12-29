// Included in trace.rs by readback.py. Inactive unless both split dispatch and a
// selected game frame are present. A game frame may produce several tracer draws.
fn p2_selected(frame: u64) -> Result<bool> {
    static FRAMES: std::sync::OnceLock<Result<Vec<u64>>> = std::sync::OnceLock::new();
    let frames = FRAMES.get_or_init(|| {
        let Some(value) = std::env::var_os("SB4_P2_FRAMES") else { return Ok(Vec::new()) };
        let value = value.to_str().ok_or("invalid SB4_P2_FRAMES")?;
        if value.trim().is_empty() {
            return Ok(Vec::new());
        }
        value.split(',').map(|s| s.trim().parse::<u64>()
            .map_err(|_| format!("invalid SB4_P2_FRAMES number: {s}"))).collect()
    });
    match frames {
        Ok(list) => Ok(list.contains(&frame)),
        Err(e) => Err(e.clone()),
    }
}

// Offsets are bytes. Copy tightly packed RGBA16F planes, then the active prefix
// of the hit buffer and the material/light inputs shared by the two dispatches.
const P2_FILES: [&str; 8] = [
    "full_around", "full_specular", "split_around", "split_specular",
    "met", "emits", "gathered", "openness",
];

struct P2Readback {
    host: HostBuffer,
    offsets: [u64; 9],
    extent: vk::Extent3D,
    game_frame: u64,
    trace_frame: u64,
    records: Vec<u8>,
    constants: Vec<u8>,
    metadata: String,
    split: Option<u32>,
}

impl P2Readback {
    fn new(gpu: &Gpu, scene: &Scene, trace_frame: u64, c: &Constants,
           records: &[u8], constants: &[u8]) -> Result<Self> {
        let width = c.width.div_ceil(c.rate);
        let height = c.height.div_ceil(c.rate);
        let plane = u64::from(width) * u64::from(height) * 8;
        let met = u64::from(c.width) * u64::from(c.height) * MET_BYTES;
        let count = scene.records.len() as u64;
        let emits = count * EMITS_SIZE;
        let gathered = emits + (count + 1) * 4;
        let mut offsets = [0; 9];
        for (i, size) in [plane, plane, plane, plane, met, emits, gathered, 32].into_iter().enumerate() {
            offsets[i + 1] = offsets[i] + size;
        }
        let metadata = format!(
            r#""resources":{},"width":{},"rows":{},"rate":{},"paths":{},"bounces":{},"phase":{},"trace_width":{},"trace_height":{},"records":{},"record_bytes":{},"textures":{},"samplers":{},"parts":{:?}"#,
            scene.p2_resources, c.width, c.height, c.rate, c.paths, c.bounces, c.phase,
            width, height, count, std::mem::size_of::<Record>(), scene.views.len(),
            scene.samplers.len(), scene.parts,
        );
        // gpu.rs::create_host_buffer returns a persistently mapped HOST_COHERENT buffer.
        let host = gpu.create_host_buffer(offsets[8], vk::BufferUsageFlags::TRANSFER_DST)?;
        Ok(Self {
            host, offsets, extent: vk::Extent3D { width, height, depth: 1 },
            game_frame: scene.p2_game_frame, trace_frame, records: records.to_vec(),
            constants: constants.to_vec(), metadata, split: None,
        })
    }

    fn copy(&mut self, d: &ash::Device, cmd: vk::CommandBuffer, targets: &Targets,
            split: u32, sources: Option<[vk::Buffer; 4]>) {
        use vk::{AccessFlags2 as A, PipelineStageFlags2 as S};
        let before = vk::MemoryBarrier2::default()
            .src_stage_mask(S::ALL_COMMANDS).src_access_mask(A::MEMORY_WRITE)
            .dst_stage_mask(S::ALL_TRANSFER).dst_access_mask(A::TRANSFER_READ);
        let after = vk::MemoryBarrier2::default()
            .src_stage_mask(S::ALL_TRANSFER).src_access_mask(A::TRANSFER_READ | A::TRANSFER_WRITE)
            .dst_stage_mask(S::ALL_COMMANDS | S::HOST)
            .dst_access_mask(A::MEMORY_READ | A::MEMORY_WRITE | A::HOST_READ);
        let layers = vk::ImageSubresourceLayers::default()
            .aspect_mask(vk::ImageAspectFlags::COLOR).layer_count(1);
        let first = if sources.is_some() { 0 } else { 2 };
        // GENERAL is valid for both transfer and storage. No layout or ownership
        // change is needed on this same queue. Finish reads before the poison clear.
        unsafe {
            d.cmd_pipeline_barrier2(cmd, &vk::DependencyInfo::default().memory_barriers(&[before]));
            for (i, image) in [targets.around.image, targets.specular.image].into_iter().enumerate() {
                let region = vk::BufferImageCopy::default().buffer_offset(self.offsets[first+i])
                    .image_subresource(layers).image_extent(self.extent);
                d.cmd_copy_image_to_buffer(cmd, image, vk::ImageLayout::GENERAL, self.host.buffer, &[region]);
            }
            if let Some(buffers) = sources {
                for (i, source) in buffers.into_iter().enumerate() {
                    let dst_offset = self.offsets[4+i];
                    let size = self.offsets[5+i] - dst_offset;
                    if size != 0 {
                        d.cmd_copy_buffer(cmd, source, self.host.buffer, &[vk::BufferCopy {src_offset: 0, dst_offset, size}]);
                    }
                }
            } else {
                self.split = Some(split);
            }
            d.cmd_pipeline_barrier2(cmd, &vk::DependencyInfo::default().memory_barriers(&[after]));
        }
    }

    // Called only after the parent renderer's slot fence or final device idle.
    fn write(&mut self, gpu: &Gpu, slot: usize) -> std::io::Result<()> {
        use std::io::Write;
        let split = self.split.ok_or_else(|| std::io::Error::other("incomplete split capture"))?;
        let role = if gpu.p2_worker { "worker" } else { "primary" };
        let uuid: String = gpu.p2_uuid.iter().map(|b| format!("{b:02x}")).collect();
        let prefix = format!("p2/{role}-g{}-t{}", self.game_frame, self.trace_frame);
        std::fs::create_dir_all("p2")?;
        let save = |suffix: &str, data: &[u8]| -> std::io::Result<()> {
            let mut f = std::fs::File::create_new(format!("{prefix}.{suffix}"))?;
            f.write_all(data)?;
            f.flush()
        };
        let at = self.offsets.map(|i| i as usize);
        // For a miss cs_direct writes ONLY Met.record. Do not retain or compare
        // the other 16 bytes, which may belong to a previous draw.
        for hit in self.host.words_mut(at[4], (at[5]-at[4])/4).chunks_exact_mut(5) {
            if hit[0] == NO_RECORD {
                hit[1..].fill(0);
            }
        }
        let data = self.host.read(at[8]);
        let equal = data[..at[2]] == data[at[2]..at[4]];
        for (i, name) in P2_FILES.iter().enumerate() {
            save(&format!("{name}.bin"), &data[at[i]..at[i+1]])?;
        }
        save("records.bin", &self.records)?;
        save("constants.bin", &self.constants)?;
        let json = format!(
            r#"{{"schema":"faceship.p2.v1","role":"{role}","pci":"{}","uuid":"{uuid}","game_frame":{},"trace_frame":{},"slot":{slot},{},"split_y":{split},"full_split_equal":{equal}}}"#,
            gpu.p2_pci, self.game_frame, self.trace_frame, self.metadata,
        );
        // The metadata is the completion marker, written after every binary.
        save("json", json.as_bytes())?;
        eprintln!("[p2-readback] {prefix} full_split_equal={equal}");
        Ok(())
    }
}

impl Tracer {
    fn p2_retire(&mut self, gpu: &Gpu, slot: usize) -> Result<()> {
        if let Some(mut pending) = self.p2_readback[slot].take() {
            let result = pending.write(gpu, slot);
            gpu.destroy_host_buffer(&mut pending.host);
            result.map_err(|e| format!("[p2-readback] write failed: {e}"))?;
        }
        Ok(())
    }

    // mirror.py calls this only after a successful wait_idle on this device.
    pub fn p2_flush(&mut self, gpu: &Gpu) {
        self.p2_drain_timestamps(gpu);
        for slot in 0..FRAMES_IN_FLIGHT {
            if let Err(e) = self.p2_retire(gpu, slot) {
                eprintln!("{e}");
            }
        }
    }
}
