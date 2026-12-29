//! P3: two independent devices, three host staging slots, four bands per transfer.
//! All calls are made from the renderer's submission thread. No Vulkan handles
//! are imported across devices. The two buffer objects alias coherent host pages.
use crate::gpu::{Gpu, Result};
use crate::renderer::FRAMES_IN_FLIGHT;
use ash::vk::{
    self, AccessFlags2 as A, BufferUsageFlags as B, MemoryPropertyFlags as M,
    PipelineStageFlags2 as S,
};
use std::alloc::{Layout, alloc_zeroed, dealloc};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

const COUNT: usize = 4;
const SLOTS: usize = 3;
const TIMEOUT: u64 = 10_000_000_000;
const HOST: vk::ExternalMemoryHandleTypeFlags =
    vk::ExternalMemoryHandleTypeFlags::HOST_ALLOCATION_EXT;

pub fn enabled() -> bool {
    static ON: OnceLock<bool> = OnceLock::new();
    *ON.get_or_init(|| std::env::var("SB4_P3").as_deref() == Ok("1"))
}

// Logical ownership of rows only. SB4_P3_REVERSE independently changes adapters.
pub fn reverse() -> bool {
    static FLIP: OnceLock<bool> = OnceLock::new();
    *FLIP.get_or_init(|| std::env::var("SB4_P3_FLIP").as_deref() == Ok("1"))
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Key {
    pub trace: u64,
    pub game: u64,
    pub resources: u64,
    pub width: u32,
    pub height: u32,
    pub split: u32,
    pub rate: u32,
    pub paths: u32,
    pub phase: u32,
    pub bounces: u32,
}

impl Key {
    fn validate(self) -> Result<()> {
        if self.trace == 0
            || self.width == 0
            || self.width > 65535
            || self.height > 65535
            || self.split == 0
            || self.split >= self.height
            || !matches!(self.rate, 1 | 2)
            || !(1..=4).contains(&self.paths)
            || !(1..=4).contains(&self.bounces)
            || self.phase
                != if self.rate == 2 {
                    [0, 3, 1, 2][(self.trace % 4) as usize]
                } else {
                    0
                }
        {
            return Err(format!("P3 invalid frame key {self:?}"));
        }
        Ok(())
    }

    fn partition(self, flip: bool) -> Vec<(u32, u32)> {
        if self.split == 0 || self.split >= self.height || self.height > 65535 {
            return Vec::new();
        }
        let (lo, hi) = if flip {
            (0, self.split)
        } else {
            (self.split, self.height)
        };
        let n = (hi - lo).min(COUNT as u32);
        let edge = |i| lo + (hi - lo) * i / n;
        (0..n).map(|i| (edge(i), edge(i + 1))).collect()
    }
    pub fn bands(self) -> Vec<(u32, u32)> {
        self.partition(reverse())
    }
    fn slot(self) -> usize {
        ((self.trace - 1) % SLOTS as u64) as usize
    }
    fn bytes(self, (start, end): (u32, u32)) -> u64 {
        u64::from(self.width) * u64::from(end - start) * 16
    }
}

fn err(op: &'static str) -> impl FnOnce(vk::Result) -> String {
    move |e| format!("P3 {op}: {e:?}")
}

struct Pages {
    address: usize,
    layout: Layout,
}
impl Pages {
    fn new(size: u64, alignment: u64) -> Result<Self> {
        let size = size
            .checked_next_multiple_of(alignment)
            .ok_or("P3 staging overflow")?;
        let layout = Layout::from_size_align(size as usize, alignment as usize)
            .map_err(|_| "P3 invalid host layout")?;
        let address = unsafe { alloc_zeroed(layout) } as usize;
        if address == 0 {
            return Err(format!("P3 failed to allocate {size} bytes of host memory"));
        }
        Ok(Self { address, layout })
    }
}
impl Drop for Pages {
    fn drop(&mut self) {
        unsafe { dealloc(self.address as *mut u8, self.layout) }
    }
}

struct Imported {
    d: ash::Device,
    buffer: vk::Buffer,
    mem: vk::DeviceMemory,
    req: vk::MemoryRequirements,
}
impl Drop for Imported {
    fn drop(&mut self) {
        unsafe {
            self.d.destroy_buffer(self.buffer, None);
            self.d.free_memory(self.mem, None);
        }
    }
}
impl Imported {
    fn new(ep: &End, size: u64, usage: B) -> Result<Self> {
        let mut external = vk::ExternalMemoryBufferCreateInfo::default().handle_types(HOST);
        let info = vk::BufferCreateInfo::default()
            .size(size)
            .usage(usage)
            .push_next(&mut external);
        let buffer = unsafe { ep.d.create_buffer(&info, None) }.map_err(err("create buffer"))?;
        let mut dedicated = vk::MemoryDedicatedRequirements::default();
        let mut req = vk::MemoryRequirements2::default().push_next(&mut dedicated);
        unsafe {
            ep.d.get_buffer_memory_requirements2(
                &vk::BufferMemoryRequirementsInfo2::default().buffer(buffer),
                &mut req,
            )
        };
        let object = Self {
            d: ep.d.clone(),
            buffer,
            mem: vk::DeviceMemory::null(),
            req: req.memory_requirements,
        };
        if dedicated.requires_dedicated_allocation != vk::FALSE {
            return Err("P3 host import cannot use a dedicated allocation".into());
        }
        Ok(object)
    }
    fn bind(&mut self, ep: &End, pages: &Pages) -> Result<()> {
        let ptr = pages.address as *mut std::ffi::c_void;
        let mut caps = vk::MemoryHostPointerPropertiesEXT::default();
        unsafe {
            (ep.ext.fp().get_memory_host_pointer_properties_ext)(
                self.d.handle(),
                HOST,
                ptr,
                &mut caps,
            )
        }
        .result()
        .map_err(err("query host allocation"))?;
        let mask = self.req.memory_type_bits & caps.memory_type_bits;
        let index = (0..ep.mem.memory_type_count)
            .filter(|&i| {
                mask & (1 << i) != 0
                    && ep.mem.memory_types[i as usize]
                        .property_flags
                        .contains(M::HOST_VISIBLE | M::HOST_COHERENT)
            })
            .max_by_key(|&i| {
                ep.mem.memory_types[i as usize]
                    .property_flags
                    .contains(M::HOST_CACHED)
            })
            .ok_or("P3 no coherent host pointer memory type")?;
        let mut import = vk::ImportMemoryHostPointerInfoEXT::default()
            .handle_type(HOST)
            .host_pointer(ptr);
        // VUID-VkMemoryAllocateInfo-pNext-02806 excludes MemoryDedicatedAllocateInfo.
        let info = vk::MemoryAllocateInfo::default()
            .allocation_size(pages.layout.size() as u64)
            .memory_type_index(index)
            .push_next(&mut import);
        self.mem = unsafe { self.d.allocate_memory(&info, None) }
            .map_err(err("import host allocation"))?;
        unsafe { self.d.bind_buffer_memory(self.buffer, self.mem, 0) }.map_err(err("bind staging"))
    }
}

// Rust drops fields in declaration order. Both imports must be gone before the pages.
struct Region {
    out: Imported,
    input: Imported,
    _pages: Pages,
    capacity: u64,
}
impl Region {
    fn new(worker: &End, primary: &End, size: u64) -> Result<Self> {
        let x = Imported::new(worker, size, B::TRANSFER_DST)?;
        let y = Imported::new(primary, size, B::TRANSFER_SRC)?;
        let pages = Pages::new(
            x.req.size.max(y.req.size),
            worker.alignment.max(primary.alignment),
        )?;
        // Redeclare the imports after pages so early returns have the same lifetime order.
        let (mut out, mut input) = (x, y);
        out.bind(worker, &pages)?;
        input.bind(primary, &pages)?;
        Ok(Self {
            out,
            input,
            _pages: pages,
            capacity: size,
        })
    }
}

struct End {
    d: ash::Device,
    queue: vk::Queue,
    ext: ash::ext::external_memory_host::Device,
    mem: vk::PhysicalDeviceMemoryProperties,
    alignment: u64,
    pool: vk::CommandPool,
    cmds: Vec<vk::CommandBuffer>,
    signals: Vec<vk::Fence>,
    pending: [bool; SLOTS * COUNT],
}
impl Drop for End {
    fn drop(&mut self) {
        unsafe {
            self.d.destroy_command_pool(self.pool, None);
            for &fence in &self.signals {
                self.d.destroy_fence(fence, None);
            }
        }
    }
}

impl End {
    fn new(gpu: &Gpu) -> Result<Self> {
        let mut host = vk::PhysicalDeviceExternalMemoryHostPropertiesEXT::default();
        let mut caps = vk::ExternalBufferProperties::default();
        let usage = if gpu.p2_worker {
            B::TRANSFER_DST
        } else {
            B::TRANSFER_SRC
        };
        unsafe {
            gpu.instance.get_physical_device_properties2(
                gpu.physical,
                &mut vk::PhysicalDeviceProperties2::default().push_next(&mut host),
            );
            gpu.instance.get_physical_device_external_buffer_properties(
                gpu.physical,
                &vk::PhysicalDeviceExternalBufferInfo::default()
                    .handle_type(HOST)
                    .usage(usage),
                &mut caps,
            );
        }
        let alignment = host.min_imported_host_pointer_alignment;
        let support = caps.external_memory_properties;
        let features = support.external_memory_features;
        if !alignment.is_power_of_two()
            || !support.compatible_handle_types.contains(HOST)
            || !features.contains(vk::ExternalMemoryFeatureFlags::IMPORTABLE)
            || features.contains(vk::ExternalMemoryFeatureFlags::DEDICATED_ONLY)
        {
            return Err(format!("P3 host import unsupported on {}", gpu.p2_pci));
        }
        let pool = unsafe {
            gpu.device.create_command_pool(
                &vk::CommandPoolCreateInfo::default()
                    .flags(vk::CommandPoolCreateFlags::RESET_COMMAND_BUFFER)
                    .queue_family_index(gpu.queue_family),
                None,
            )
        }
        .map_err(err("create pool"))?;
        let mut ep = Self {
            d: gpu.device.clone(),
            queue: gpu.queue,
            ext: ash::ext::external_memory_host::Device::new(&gpu.instance, &gpu.device),
            mem: gpu.memory,
            alignment,
            pool,
            cmds: Vec::new(),
            signals: Vec::new(),
            pending: [false; SLOTS * COUNT],
        };
        ep.cmds = unsafe {
            ep.d.allocate_command_buffers(
                &vk::CommandBufferAllocateInfo::default()
                    .command_pool(pool)
                    .level(vk::CommandBufferLevel::PRIMARY)
                    .command_buffer_count((FRAMES_IN_FLIGHT * (COUNT + 1)) as u32),
            )
        }
        .map_err(err("allocate commands"))?;
        for _ in 0..SLOTS * COUNT {
            ep.signals.push(
                unsafe { ep.d.create_fence(&vk::FenceCreateInfo::default(), None) }
                    .map_err(err("create fence"))?,
            );
        }
        Ok(ep)
    }
    fn matches(&self, gpu: &Gpu) -> bool {
        self.d.handle() == gpu.device.handle() && self.queue == gpu.queue
    }
    fn wait(&mut self, index: usize) -> Result<Duration> {
        if !self.pending[index] {
            return Err(format!("P3 missing outstanding signal {index}"));
        }
        let start = Instant::now();
        unsafe {
            self.d
                .wait_for_fences(&[self.signals[index]], true, TIMEOUT)
        }
        .map_err(err("wait band fence"))?;
        self.pending[index] = false;
        Ok(start.elapsed())
    }

    // Renderer::wait_for_slot(f) has already completed for this device. The
    // renderer submits the continuation on this same queue under its own fence.
    fn begin(&self, f: usize, index: usize) -> Result<vk::CommandBuffer> {
        let cmd = self.cmds[f * (COUNT + 1) + index];
        unsafe {
            self.d
                .reset_command_buffer(cmd, vk::CommandBufferResetFlags::empty())
                .map_err(err("reset commands"))?;
            self.d
                .begin_command_buffer(
                    cmd,
                    &vk::CommandBufferBeginInfo::default()
                        .flags(vk::CommandBufferUsageFlags::ONE_TIME_SUBMIT),
                )
                .map_err(err("begin commands"))?;
        }
        Ok(cmd)
    }
    fn submit(&mut self, cmd: vk::CommandBuffer, index: Option<usize>) -> Result<()> {
        let signal = if let Some(i) = index {
            if self.pending[i] {
                return Err(format!("P3 in-flight signal reuse {i}"));
            }
            let fence = self.signals[i];
            unsafe { self.d.reset_fences(&[fence]) }.map_err(err("reset fence"))?;
            fence
        } else {
            vk::Fence::null()
        };
        let commands = [vk::CommandBufferSubmitInfo::default().command_buffer(cmd)];
        let info = [vk::SubmitInfo2::default().command_buffer_infos(&commands)];
        unsafe {
            self.d
                .end_command_buffer(cmd)
                .map_err(err("end commands"))?;
            self.d
                .queue_submit2(self.queue, &info, signal)
                .map_err(err("submit commands"))?;
        }
        if let Some(i) = index {
            self.pending[i] = true;
        }
        Ok(())
    }
    fn barrier(&self, cmd: vk::CommandBuffer, from: S, write: A, to: S, read: A) {
        let mem = [vk::MemoryBarrier2::default()
            .src_stage_mask(from)
            .src_access_mask(write)
            .dst_stage_mask(to)
            .dst_access_mask(read)];
        unsafe {
            self.d
                .cmd_pipeline_barrier2(cmd, &vk::DependencyInfo::default().memory_barriers(&mem));
        }
    }
    fn copy(
        &self,
        cmd: vk::CommandBuffer,
        images: [vk::Image; 2],
        buffer: vk::Buffer,
        band: (u32, u32),
        width: u32,
        out: bool,
    ) {
        let rows = band.1 - band.0;
        let range = vk::ImageSubresourceLayers::default()
            .aspect_mask(vk::ImageAspectFlags::COLOR)
            .layer_count(1);
        for (plane, image) in images.into_iter().enumerate() {
            let rect = [vk::BufferImageCopy::default()
                .buffer_offset(plane as u64 * u64::from(width) * u64::from(rows) * 8)
                .image_subresource(range)
                .image_offset(vk::Offset3D {
                    x: 0,
                    y: band.0 as i32,
                    z: 0,
                })
                .image_extent(vk::Extent3D {
                    width,
                    height: rows,
                    depth: 1,
                })];
            unsafe {
                if out {
                    self.d.cmd_copy_image_to_buffer(
                        cmd,
                        image,
                        vk::ImageLayout::GENERAL,
                        buffer,
                        &rect,
                    );
                } else {
                    self.d.cmd_copy_buffer_to_image(
                        cmd,
                        buffer,
                        image,
                        vk::ImageLayout::GENERAL,
                        &rect,
                    );
                }
            }
        }
    }

    // A final empty submission fences the renderer's continuation as well as
    // the bridge's own copies. Both devices are still alive when detach runs.
    fn drain(&self) -> Result<()> {
        unsafe {
            let fence = self
                .d
                .create_fence(&vk::FenceCreateInfo::default(), None)
                .map_err(err("create shutdown fence"))?;
            self.d
                .queue_submit2(self.queue, &[vk::SubmitInfo2::default()], fence)
                .map_err(err("queue shutdown fence"))?;
            self.d
                .wait_for_fences(&[fence], true, TIMEOUT)
                .map_err(err("drain queue"))?;
            self.d.destroy_fence(fence, None);
        }
        Ok(())
    }
}

struct Pending {
    key: Key,
    f: usize,
    images: [vk::Image; 2],
    exported: usize,
    consume: Duration,
}
struct State {
    worker: End,
    primary: End,
    slots: [Option<Region>; SLOTS * COUNT],
    pending: Option<Pending>,
    last: u64,
}

pub struct P3Bridge {
    state: Option<State>,
}

pub fn install(primary: &mut Gpu, worker: &mut Gpu) -> Result<()> {
    if !enabled()
        || primary.p3_bridge.is_some()
        || worker.p3_bridge.is_some()
        || primary.p2_worker
        || !worker.p2_worker
        || primary.p2_pci == "unknown"
        || worker.p2_pci == "unknown"
        || primary.p2_uuid == [0; 16]
        || worker.p2_uuid == [0; 16]
        || primary.p2_uuid == worker.p2_uuid
        || primary.p2_pci == worker.p2_pci
        || primary.device.handle() == worker.device.handle()
        || (primary.p2_luid.is_some() && primary.p2_luid == worker.p2_luid)
    {
        return Err("P3 invalid physical device pair or bridge state".into());
    }
    let state = State {
        worker: End::new(worker)?,
        primary: End::new(primary)?,
        slots: std::array::from_fn(|_| None),
        pending: None,
        last: 0,
    };
    eprintln!(
        "[p3-init] mode=import primary={} worker={} slots={SLOTS} bands={COUNT} alignment={} reverse={}",
        primary.p2_pci,
        worker.p2_pci,
        state.worker.alignment.max(state.primary.alignment),
        u8::from(reverse())
    );
    let shared = Arc::new(Mutex::new(P3Bridge { state: Some(state) }));
    primary.p3_bridge = Some(shared.clone());
    worker.p3_bridge = Some(shared);
    Ok(())
}

pub fn detach(gpu: &mut Gpu) {
    let Some(bridge) = gpu.p3_bridge.take() else {
        return;
    };
    let mut guard = bridge.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(state) = guard.state.take() {
        for end in [&state.worker, &state.primary] {
            if let Err(e) = end.drain() {
                // Never free a page that may still be read or written by either GPU.
                eprintln!("[p3-error] {e}, refusing to release in-flight pages");
                std::process::exit(3);
            }
        }
        drop(state);
    }
}

fn locked(gpu: &Gpu) -> Result<std::sync::MutexGuard<'_, P3Bridge>> {
    gpu.p3_bridge
        .as_ref()
        .ok_or("P3 transport missing")?
        .lock()
        .map_err(|_| "P3 state poisoned".into())
}

fn valid_resources(f: usize, cmd: vk::CommandBuffer, images: [vk::Image; 2]) -> Result<()> {
    if f >= FRAMES_IN_FLIGHT
        || cmd == vk::CommandBuffer::null()
        || images.contains(&vk::Image::null())
        || images[0] == images[1]
    {
        return Err("P3 invalid local slot, command or output pair".into());
    }
    Ok(())
}

pub fn export(
    gpu: &Gpu,
    f: usize,
    key: Key,
    i: usize,
    cmd: vk::CommandBuffer,
    images: [vk::Image; 2],
) -> Result<vk::CommandBuffer> {
    valid_resources(f, cmd, images)?;
    key.validate()?;
    let bands = key.bands();
    let band = *bands.get(i).ok_or("P3 bad export band")?;
    let mut bridge = locked(gpu)?;
    let state = bridge.state.as_mut().ok_or("P3 detached")?;
    if !gpu.p2_worker || !state.worker.matches(gpu) {
        return Err("P3 export on wrong device".into());
    }
    if i == 0 {
        if state.pending.is_some() || key.trace != state.last + 1 {
            return Err(format!(
                "P3 export out of order after {}: {key:?}",
                state.last
            ));
        }
        state.pending = Some(Pending {
            key,
            f,
            images,
            exported: 0,
            consume: Duration::ZERO,
        });
    }
    let pending = state.pending.as_mut().ok_or("P3 missing first band")?;
    if pending.key != key
        || pending.f != f
        || pending.exported != i
        || pending.images != images
        || (i > 0 && cmd != state.worker.cmds[f * (COUNT + 1) + i - 1])
    {
        return Err(format!("P3 mismatched export {i}: {key:?}"));
    }
    let index = key.slot() * COUNT + i;
    let size = key.bytes(band);
    if state.worker.pending[index] {
        return Err("P3 export before preceding band was handed off".into());
    }
    // A renderer slot and the host ring have independent lifetimes. Before
    // overwriting these particular bytes, wait for the consumer's previous read.
    if state.primary.pending[index] {
        pending.consume += state.primary.wait(index)?;
    }
    let storage = &mut state.slots[index];
    if storage.as_ref().is_none_or(|r| r.capacity < size) {
        *storage = Some(Region::new(&state.worker, &state.primary, size)?);
        eprintln!("[p3-alloc] slot={} segment={i} capacity={size}", key.slot());
    }
    let region = storage.as_ref().ok_or("P3 missing region")?;
    let worker = &mut state.worker;
    worker.barrier(
        cmd,
        S::COMPUTE_SHADER,
        A::SHADER_WRITE,
        S::ALL_TRANSFER,
        A::TRANSFER_READ,
    );
    worker.copy(cmd, images, region.out.buffer, band, key.width, true);
    worker.barrier(
        cmd,
        S::ALL_TRANSFER,
        A::TRANSFER_WRITE,
        S::HOST,
        A::HOST_READ,
    );
    worker.submit(cmd, Some(index))?;
    pending.exported += 1;
    worker.begin(f, i)
}

fn us(t: Duration) -> f64 {
    t.as_secs_f64() * 1_000_000.0
}

pub fn merge(
    gpu: &Gpu,
    f: usize,
    key: Key,
    cmd: vk::CommandBuffer,
    images: [vk::Image; 2],
) -> Result<vk::CommandBuffer> {
    valid_resources(f, cmd, images)?;
    key.validate()?;
    let bands = key.bands();
    let mut bridge = locked(gpu)?;
    let state = bridge.state.as_mut().ok_or("P3 detached")?;
    if gpu.p2_worker || !state.primary.matches(gpu) {
        return Err("P3 merge on wrong device".into());
    }
    let pending = state.pending.as_ref().ok_or("P3 merge without worker")?;
    // Check ALL metadata and all band states before touching the primary command,
    // including the injected stale-key case. Never consume a prior frame as a fallback.
    if pending.key != key || pending.exported != bands.len() {
        return Err(format!(
            "P3 stale frame key mismatch: worker={:?} primary={key:?} bands={}",
            pending.key, pending.exported
        ));
    }
    let slot = key.slot();
    let base = slot * COUNT;
    for (i, &band) in bands.iter().enumerate() {
        if !state.worker.pending[base + i]
            || state.primary.pending[base + i]
            || state.slots[base + i]
                .as_ref()
                .is_none_or(|r| r.capacity < key.bytes(band))
        {
            return Err(format!("P3 invalid ownership slot={slot} band={i}"));
        }
    }
    let master = &mut state.primary;
    let start = Instant::now();
    master.submit(cmd, None)?;
    let mut ready = Duration::ZERO;
    let mut bytes = 0u64;
    for (i, &band) in bands.iter().enumerate() {
        let index = base + i;
        let region = state.slots[index].as_ref().ok_or("P3 missing import")?;
        let copy = master.begin(f, i)?;
        // Host-coherent imports share the physical pages. The producer's transfer
        // barrier and fence complete before this queue submission makes them readable.
        master.barrier(
            copy,
            S::HOST | S::ALL_COMMANDS,
            A::HOST_WRITE | A::MEMORY_WRITE,
            S::ALL_TRANSFER,
            A::TRANSFER_READ | A::TRANSFER_WRITE,
        );
        master.copy(copy, images, region.input.buffer, band, key.width, false);
        ready += state.worker.wait(index)?;
        master.submit(copy, Some(index))?;
        bytes += key.bytes(band);
    }
    let next = master.begin(f, bands.len())?;
    master.barrier(
        next,
        S::ALL_TRANSFER | S::COMPUTE_SHADER,
        A::TRANSFER_WRITE | A::SHADER_WRITE,
        S::ALL_COMMANDS,
        A::MEMORY_READ | A::MEMORY_WRITE,
    );
    let elapsed = start.elapsed();
    let consume = pending.consume;
    eprintln!(
        "[p3-bridge] trace_frame={} game_frame={} slot={slot} worker_f={} primary_f={f} width={} height={} split={} reverse={} segments={} bytes={bytes} ready_wait_us={:.3} consume_wait_us={:.3} merge_submit_us={:.3} host_wait_us={:.3} resources={} paths={} rate={} phase={} bounces={}",
        key.trace,
        key.game,
        pending.f,
        key.width,
        key.height,
        key.split,
        u8::from(reverse()),
        bands.len(),
        us(ready),
        us(consume),
        us(elapsed),
        us(ready + consume),
        key.resources,
        key.paths,
        key.rate,
        key.phase,
        key.bounces
    );
    state.last = key.trace;
    state.pending = None;
    Ok(next)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn example() -> Key {
        Key {
            trace: 1,
            game: 73,
            resources: 9,
            width: 3840,
            height: 2160,
            split: 1080,
            rate: 1,
            phase: 0,
            paths: 1,
            bounces: 4,
        }
    }
    #[test]
    fn coverage_and_bytes() {
        for h in [2, 3, 7, 9, 359, 720, 1081, 2160, 65535] {
            for y in [1, h / 2, h - 1] {
                for flip in [false, true] {
                    let k = Key {
                        height: h,
                        split: y,
                        ..example()
                    };
                    k.validate().unwrap();
                    let bands = k.partition(flip);
                    let (lo, hi) = if flip { (0, y) } else { (y, h) };
                    assert_eq!(bands.len(), (hi - lo).min(4) as usize);
                    assert_eq!(bands[0].0, lo);
                    assert_eq!(bands.last().unwrap().1, hi);
                    assert!(bands.iter().all(|(a, b)| a < b));
                    assert!(bands.windows(2).all(|p| p[0].1 == p[1].0));
                    assert_eq!(
                        bands.iter().map(|&b| k.bytes(b)).sum::<u64>(),
                        k.bytes((lo, hi))
                    );
                }
            }
        }
        assert_eq!(example().bytes((1080, 2160)), 66_355_200);
    }
    #[test]
    fn sequence_and_budget() {
        let mut k = example();
        for n in 1..=12 {
            k.trace = n;
            assert_eq!(k.slot(), (n as usize - 1) % 3);
            k.rate = 2;
            k.phase = [0, 3, 1, 2][(n % 4) as usize];
            k.validate().unwrap();
            k.phase ^= 1;
            assert!(k.validate().is_err());
        }
        let k = example();
        assert_ne!(k, Key { resources: 8, ..k });
        assert_ne!(k, Key { game: 72, ..k });
        assert_ne!(k, Key { paths: 2, ..k });
        assert_ne!(k, Key { phase: 1, ..k });
    }
}
