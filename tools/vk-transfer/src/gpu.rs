use super::*;
mod load;
pub use load::LOAD_GROUPS;
use std::alloc::{alloc_zeroed, dealloc, Layout};
use vk::{
    AccessFlags as A, BufferUsageFlags as B, MemoryPropertyFlags as M, PipelineStageFlags as S,
};
const HOST: vk::ExternalMemoryHandleTypeFlags =
    vk::ExternalMemoryHandleTypeFlags::HOST_ALLOCATION_EXT;
const FORMAT: vk::Format = vk::Format::R16G16B16A16_SFLOAT;
const GENERAL: vk::ImageLayout = vk::ImageLayout::GENERAL;

pub struct Page {
    ptr: *mut u8,
    layout: Layout,
}
impl Page {
    pub fn new(size: u64, align: u64) -> Result<Self> {
        let layout =
            Layout::from_size_align(size.next_multiple_of(align) as usize, align as usize)?;
        let ptr = unsafe { alloc_zeroed(layout) };
        ensure!(!ptr.is_null(), "host allocation failed");
        Ok(Self { ptr, layout })
    }
}
impl Drop for Page {
    fn drop(&mut self) {
        unsafe { dealloc(self.ptr, self.layout) }
    }
}

#[derive(Clone, Copy, Default)]
pub struct Buffer {
    pub handle: vk::Buffer,
    mem: vk::DeviceMemory,
    pub data: *mut u8,
    flags: M,
    pub size: u64,
}
impl Buffer {
    unsafe fn sync(&self, d: &ash::Device, read: bool) -> Result<()> {
        if !self.flags.contains(M::HOST_COHERENT) {
            let range = [vk::MappedMemoryRange::default()
                .memory(self.mem)
                .size(vk::WHOLE_SIZE)];
            if read {
                d.invalidate_mapped_memory_ranges(&range)?
            } else {
                d.flush_mapped_memory_ranges(&range)?
            }
        }
        Ok(())
    }
    pub unsafe fn read(&self, g: &Gpu) -> Result<()> {
        self.sync(&g.d, true)
    }
    pub unsafe fn write(&self, g: &Gpu) -> Result<()> {
        self.sync(&g.d, false)
    }
    pub fn properties(&self) -> String {
        format!("{:?}", self.flags)
    }
}

pub struct Gpu {
    d: ash::Device,
    queue: vk::Queue,
    pub family: u32,
    pub load_family: u32,
    pub load_index: u32,
    load_pool: vk::CommandPool,
    load_queue: Option<vk::Queue>,
    load_set: vk::DescriptorSet,
    load_module: vk::ShaderModule,
    sums: Buffer,
    mem: vk::PhysicalDeviceMemoryProperties,
    host: Option<ash::ext::external_memory_host::Device>,
    pool: vk::CommandPool,
    cmds: Vec<vk::CommandBuffer>,
    fences: Vec<vk::Fence>,
    pending: Vec<bool>,
    memories: Vec<vk::DeviceMemory>,
    mapped: Vec<vk::DeviceMemory>,
    buffers: Vec<vk::Buffer>,
    pub image_memory: Vec<String>,
    images: Vec<vk::Image>,
    views: Vec<vk::ImageView>,
    status: Buffer,
    descriptors: vk::DescriptorPool,
    set_layout: vk::DescriptorSetLayout,
    set: vk::DescriptorSet,
    layout: vk::PipelineLayout,
    module: vk::ShaderModule,
    pipelines: Vec<vk::Pipeline>,
}
impl Drop for Gpu {
    fn drop(&mut self) {
        unsafe {
            for i in 0..self.pending.len() {
                if self.pending[i] {
                    let _ = self.wait(i);
                }
            }
            let d = &self.d;
            d.destroy_command_pool(self.load_pool, None);
            d.destroy_command_pool(self.pool, None);
            for &f in &self.fences {
                d.destroy_fence(f, None);
            }
            for &p in &self.pipelines {
                d.destroy_pipeline(p, None);
            }
            d.destroy_shader_module(self.module, None);
            d.destroy_shader_module(self.load_module, None);
            d.destroy_pipeline_layout(self.layout, None);
            d.destroy_descriptor_pool(self.descriptors, None);
            d.destroy_descriptor_set_layout(self.set_layout, None);
            for &v in &self.views {
                d.destroy_image_view(v, None);
            }
            for &i in &self.images {
                d.destroy_image(i, None);
            }
            for &b in &self.buffers {
                d.destroy_buffer(b, None);
            }
            for &m in &self.mapped {
                d.unmap_memory(m);
            }
            for &m in &self.memories {
                d.free_memory(m, None);
            }
            d.destroy_device(None);
        }
    }
}
fn async_family(families: &[vk::QueueFamilyProperties], main: u32) -> Result<u32> {
    ensure!(
        main == 0,
        "--async-compute requires baseline transfer queue family 0"
    );
    families
        .iter()
        .enumerate()
        .find(|(i, f)| {
            *i != main as usize
                && f.queue_count > 0
                && f.queue_flags.contains(vk::QueueFlags::COMPUTE)
                && !f.queue_flags.contains(vk::QueueFlags::GRAPHICS)
        })
        .map(|(i, _)| i as u32)
        .context("--async-compute requires another COMPUTE queue family without GRAPHICS")
}

impl Gpu {
    pub unsafe fn new(
        instance: &ash::Instance,
        dev: &Adapter,
        a: &Args,
        out: bool,
    ) -> Result<Self> {
        let p = dev.physical;
        let mut exts = vec![];
        if a.mode == "import" {
            ensure!(
                dev.host_import && dev.alignment.is_power_of_two(),
                "host import unavailable {}",
                dev.pci
            );
            let mut props = vk::ExternalBufferProperties::default();
            instance.get_physical_device_external_buffer_properties(
                p,
                &vk::PhysicalDeviceExternalBufferInfo::default()
                    .handle_type(HOST)
                    .usage(if out {
                        B::TRANSFER_DST
                    } else {
                        B::TRANSFER_SRC
                    }),
                &mut props,
            );
            ensure!(
                props
                    .external_memory_properties
                    .external_memory_features
                    .contains(vk::ExternalMemoryFeatureFlags::IMPORTABLE),
                "host allocation cannot be imported on {}",
                dev.pci
            );
            // VUID-VkMemoryAllocateInfo-pNext-02806 forbids dedicated host pointer imports.
            let external = props.external_memory_properties;
            ensure!(
                external.compatible_handle_types.contains(HOST)
                    && !external
                        .external_memory_features
                        .contains(vk::ExternalMemoryFeatureFlags::DEDICATED_ONLY),
                "host import requires incompatible or dedicated memory on {}",
                dev.pci
            );
            exts.push(ash::ext::external_memory_host::NAME.as_ptr());
        }
        let overlap = !out && a.overlap > 0;
        let separate = overlap && a.async_compute;
        let priorities: &[f32] = if overlap && !separate {
            &[1.0, 1.0]
        } else {
            &[1.0]
        };
        let families = instance.get_physical_device_queue_family_properties(p);
        let family = families
            .iter()
            .position(|q| {
                q.queue_flags.contains(vk::QueueFlags::COMPUTE)
                    && q.queue_count as usize >= priorities.len()
            })
            .with_context(|| {
                format!(
                    "need {} compute-capable queues in one family",
                    priorities.len()
                )
            })? as u32;
        let mut queues = vec![vk::DeviceQueueCreateInfo::default()
            .queue_family_index(family)
            .queue_priorities(priorities)];
        let (load_family, load_index) = if separate {
            let selected = async_family(&families, family)?;
            queues.push(
                vk::DeviceQueueCreateInfo::default()
                    .queue_family_index(selected)
                    .queue_priorities(&[1.0]),
            );
            (selected, 0)
        } else {
            (family, 1)
        };
        let features =
            vk::PhysicalDeviceFeatures::default().shader_storage_image_extended_formats(true);
        let d = instance.create_device(
            p,
            &vk::DeviceCreateInfo::default()
                .queue_create_infos(&queues)
                .enabled_extension_names(&exts)
                .enabled_features(&features),
            None,
        )?;
        let queue = d.get_device_queue(family, 0);
        let load_queue = overlap.then(|| d.get_device_queue(load_family, load_index));
        let host =
            (!exts.is_empty()).then(|| ash::ext::external_memory_host::Device::new(instance, &d));
        let mem = instance.get_physical_device_memory_properties(p);
        let mut g = Self {
            d,
            queue,
            family,
            load_family,
            load_index,
            load_pool: Default::default(),
            load_queue,
            load_set: Default::default(),
            load_module: Default::default(),
            sums: Default::default(),
            host,
            mem,
            pool: Default::default(),
            cmds: vec![],
            fences: vec![],
            pending: vec![],
            memories: vec![],
            mapped: vec![],
            buffers: vec![],
            image_memory: vec![],
            images: vec![],
            views: vec![],
            status: Default::default(),
            descriptors: Default::default(),
            set_layout: Default::default(),
            set: Default::default(),
            layout: Default::default(),
            module: Default::default(),
            pipelines: vec![],
        };
        g.pool = g.d.create_command_pool(
            &vk::CommandPoolCreateInfo::default()
                .queue_family_index(family)
                .flags(vk::CommandPoolCreateFlags::RESET_COMMAND_BUFFER),
            None,
        )?;
        g.cmds = g.d.allocate_command_buffers(
            &vk::CommandBufferAllocateInfo::default()
                .command_pool(g.pool)
                .command_buffer_count(a.segments + 1)
                .level(vk::CommandBufferLevel::PRIMARY),
        )?;
        if overlap {
            // Only the last command and its matching fence are used by the load queue.
            // Its sole storage buffer is never accessed by the transfer queue.
            g.load_pool = g.d.create_command_pool(
                &vk::CommandPoolCreateInfo::default()
                    .queue_family_index(load_family)
                    .flags(vk::CommandPoolCreateFlags::RESET_COMMAND_BUFFER),
                None,
            )?;
            g.cmds.extend(
                g.d.allocate_command_buffers(
                    &vk::CommandBufferAllocateInfo::default()
                        .command_pool(g.load_pool)
                        .command_buffer_count(1)
                        .level(vk::CommandBufferLevel::PRIMARY),
                )?,
            );
        }
        for _ in &g.cmds {
            g.fences
                .push(g.d.create_fence(&vk::FenceCreateInfo::default(), None)?);
            g.pending.push(false);
        }
        g.images_and_shader(a)?;
        if overlap {
            g.setup_load()?;
        }
        Ok(g)
    }
    fn memory_type(&self, bits: u32, req: M) -> Result<(u32, M)> {
        (0..self.mem.memory_type_count)
            .map(|i| (i, self.mem.memory_types[i as usize].property_flags))
            .filter(|(i, f)| bits & (1 << i) != 0 && f.contains(req))
            .max_by_key(|(_, f)| {
                if req.contains(M::DEVICE_LOCAL) {
                    (!f.contains(M::HOST_VISIBLE), false, false)
                } else {
                    (
                        f.contains(M::HOST_CACHED),
                        f.contains(M::HOST_COHERENT),
                        !f.contains(M::DEVICE_LOCAL),
                    )
                }
            })
            .with_context(|| format!("no memory for {req:?} in {bits:#x}"))
    }
    pub unsafe fn create_buffer(
        &mut self,
        size: u64,
        usage: B,
        import: bool,
    ) -> Result<(vk::Buffer, vk::MemoryRequirements)> {
        let mut ext = vk::ExternalMemoryBufferCreateInfo::default().handle_types(HOST);
        let mut info = vk::BufferCreateInfo::default().size(size).usage(usage);
        if import {
            info = info.push_next(&mut ext);
        }
        let b = self.d.create_buffer(&info, None)?;
        self.buffers.push(b);
        let mut dedicated = vk::MemoryDedicatedRequirements::default();
        let mut req = vk::MemoryRequirements2::default().push_next(&mut dedicated);
        self.d.get_buffer_memory_requirements2(
            &vk::BufferMemoryRequirementsInfo2::default().buffer(b),
            &mut req,
        );
        let memory = req.memory_requirements;
        ensure!(
            dedicated.requires_dedicated_allocation == vk::FALSE,
            "dedicated buffer allocation required"
        );
        Ok((b, memory))
    }
    pub unsafe fn bind(
        &mut self,
        (handle, req): (vk::Buffer, vk::MemoryRequirements),
        size: u64,
        page: Option<&Page>,
    ) -> Result<Buffer> {
        let mut host_info = vk::ImportMemoryHostPointerInfoEXT::default().handle_type(HOST);
        let mut alloc = vk::MemoryAllocateInfo::default().allocation_size(req.size);
        let mut bits = req.memory_type_bits;
        let mut need = M::HOST_VISIBLE;
        if let Some(page) = page {
            let ext = self.host.as_ref().context("missing import extension")?;
            let mut props = vk::MemoryHostPointerPropertiesEXT::default();
            (ext.fp().get_memory_host_pointer_properties_ext)(
                self.d.handle(),
                HOST,
                page.ptr.cast(),
                &mut props,
            )
            .result()?;
            bits &= props.memory_type_bits;
            need |= M::HOST_COHERENT;
            host_info = host_info.host_pointer(page.ptr.cast());
            alloc = alloc
                .allocation_size(page.layout.size() as u64)
                .push_next(&mut host_info);
        }
        let (index, flags) = self.memory_type(bits, need)?;
        let mem = self
            .d
            .allocate_memory(&alloc.memory_type_index(index), None)?;
        self.memories.push(mem);
        self.d.bind_buffer_memory(handle, mem, 0)?;
        let data = if page.is_none() {
            let ptr = self
                .d
                .map_memory(mem, 0, vk::WHOLE_SIZE, vk::MemoryMapFlags::empty())?;
            self.mapped.push(mem);
            ptr.cast()
        } else {
            std::ptr::null_mut()
        };
        Ok(Buffer {
            handle,
            mem,
            data,
            flags,
            size,
        })
    }
    unsafe fn begin(&self, i: usize) -> Result<vk::CommandBuffer> {
        let cmd = self.cmds[i];
        self.d.begin_command_buffer(
            cmd,
            &vk::CommandBufferBeginInfo::default()
                .flags(vk::CommandBufferUsageFlags::ONE_TIME_SUBMIT),
        )?;
        Ok(cmd)
    }
    pub unsafe fn submit(&mut self, i: usize) -> Result<()> {
        ensure!(
            self.load_queue.is_none() || i + 1 < self.cmds.len(),
            "load command cannot be submitted to the transfer queue"
        );
        self.submit_to(i, self.queue)
    }
    unsafe fn submit_to(&mut self, i: usize, queue: vk::Queue) -> Result<()> {
        ensure!(!self.pending[i], "reuse in-flight command");
        self.d.reset_fences(&[self.fences[i]])?;
        self.d.queue_submit(
            queue,
            &[vk::SubmitInfo::default().command_buffers(&self.cmds[i..=i])],
            self.fences[i],
        )?;
        self.pending[i] = true;
        Ok(())
    }
    pub unsafe fn wait(&mut self, i: usize) -> Result<()> {
        ensure!(self.pending[i], "missing transfer {i}");
        let result = self
            .d
            .wait_for_fences(&[self.fences[i]], true, 10_000_000_000);
        if matches!(result, Err(vk::Result::TIMEOUT)) {
            eprintln!("Vulkan timeout on command {i}, refusing to free live resources");
            std::process::exit(3);
        }
        self.pending[i] = false;
        result?;
        Ok(())
    }
}
fn subresource() -> vk::ImageSubresourceRange {
    vk::ImageSubresourceRange::default()
        .aspect_mask(vk::ImageAspectFlags::COLOR)
        .level_count(1)
        .layer_count(1)
}
impl Gpu {
    unsafe fn images_and_shader(&mut self, a: &Args) -> Result<()> {
        let d = &self.d;
        let cmd = self.begin(0)?;
        for _ in 0..2 {
            let usage = vk::ImageUsageFlags::STORAGE
                | vk::ImageUsageFlags::TRANSFER_SRC
                | vk::ImageUsageFlags::TRANSFER_DST;
            let info = vk::ImageCreateInfo::default()
                .image_type(vk::ImageType::TYPE_2D)
                .format(FORMAT)
                .extent(vk::Extent3D {
                    width: a.w(),
                    height: a.h(),
                    depth: 1,
                })
                .mip_levels(1)
                .array_layers(1)
                .samples(vk::SampleCountFlags::TYPE_1)
                .tiling(vk::ImageTiling::OPTIMAL)
                .usage(usage);
            let image = d.create_image(&info, None)?;
            self.images.push(image);
            let req = d.get_image_memory_requirements(image);
            let (ty, flags) = self.memory_type(req.memory_type_bits, M::DEVICE_LOCAL)?;
            self.image_memory.push(format!("{flags:?}"));
            let mem = d.allocate_memory(
                &vk::MemoryAllocateInfo::default()
                    .allocation_size(req.size)
                    .memory_type_index(ty),
                None,
            )?;
            self.memories.push(mem);
            d.bind_image_memory(image, mem, 0)?;
            self.views.push(
                d.create_image_view(
                    &vk::ImageViewCreateInfo::default()
                        .image(image)
                        .view_type(vk::ImageViewType::TYPE_2D)
                        .format(FORMAT)
                        .subresource_range(subresource()),
                    None,
                )?,
            );
            let barrier = vk::ImageMemoryBarrier::default()
                .image(image)
                .subresource_range(subresource())
                .src_queue_family_index(vk::QUEUE_FAMILY_IGNORED)
                .dst_queue_family_index(vk::QUEUE_FAMILY_IGNORED)
                .old_layout(vk::ImageLayout::UNDEFINED)
                .new_layout(GENERAL)
                .dst_access_mask(A::SHADER_WRITE | A::TRANSFER_WRITE);
            d.cmd_pipeline_barrier(
                cmd,
                S::TOP_OF_PIPE,
                S::ALL_COMMANDS,
                vk::DependencyFlags::empty(),
                &[],
                &[],
                &[barrier],
            );
        }
        d.end_command_buffer(cmd)?;
        self.submit(0)?;
        self.wait(0)?;
        let b = self.create_buffer(12, B::STORAGE_BUFFER, false)?;
        self.status = self.bind(b, 12, None)?;
        let d = &self.d;
        let types = [
            vk::DescriptorType::STORAGE_IMAGE,
            vk::DescriptorType::STORAGE_IMAGE,
            vk::DescriptorType::STORAGE_BUFFER,
        ];
        let bindings: Vec<_> = types
            .iter()
            .enumerate()
            .map(|(i, &t)| {
                vk::DescriptorSetLayoutBinding::default()
                    .binding(i as u32)
                    .descriptor_type(t)
                    .descriptor_count(1)
                    .stage_flags(vk::ShaderStageFlags::COMPUTE)
            })
            .collect();
        self.set_layout = d.create_descriptor_set_layout(
            &vk::DescriptorSetLayoutCreateInfo::default().bindings(&bindings),
            None,
        )?;
        let count = if self.load_queue.is_some() { 2 } else { 1 };
        let sizes = [
            vk::DescriptorPoolSize::default()
                .ty(types[0])
                .descriptor_count(2 * count),
            vk::DescriptorPoolSize::default()
                .ty(types[2])
                .descriptor_count(count),
        ];
        self.descriptors = d.create_descriptor_pool(
            &vk::DescriptorPoolCreateInfo::default()
                .max_sets(count)
                .pool_sizes(&sizes),
            None,
        )?;
        let layouts = [self.set_layout];
        self.set = d.allocate_descriptor_sets(
            &vk::DescriptorSetAllocateInfo::default()
                .descriptor_pool(self.descriptors)
                .set_layouts(&layouts),
        )?[0];
        let images: Vec<_> = self
            .views
            .iter()
            .map(|&v| {
                vk::DescriptorImageInfo::default()
                    .image_view(v)
                    .image_layout(GENERAL)
            })
            .collect();
        let buffer = [vk::DescriptorBufferInfo::default()
            .buffer(self.status.handle)
            .range(12)];
        let write = |i: usize| {
            vk::WriteDescriptorSet::default()
                .dst_set(self.set)
                .dst_binding(i as u32)
                .descriptor_type(types[i])
        };
        d.update_descriptor_sets(
            &[
                write(0).image_info(&images[..1]),
                write(1).image_info(&images[1..]),
                write(2).buffer_info(&buffer),
            ],
            &[],
        );
        let pc = [vk::PushConstantRange::default()
            .stage_flags(vk::ShaderStageFlags::COMPUTE)
            .size(12)];
        self.layout = d.create_pipeline_layout(
            &vk::PipelineLayoutCreateInfo::default()
                .set_layouts(&layouts)
                .push_constant_ranges(&pc),
            None,
        )?;
        let bytes = include_bytes!(concat!(env!("OUT_DIR"), "/pattern.spv"));
        let code = ash::util::read_spv(&mut std::io::Cursor::new(bytes))?;
        self.module =
            d.create_shader_module(&vk::ShaderModuleCreateInfo::default().code(&code), None)?;
        for name in [c"paint", c"check"] {
            let stage = vk::PipelineShaderStageCreateInfo::default()
                .stage(vk::ShaderStageFlags::COMPUTE)
                .module(self.module)
                .name(name);
            let info = vk::ComputePipelineCreateInfo::default()
                .stage(stage)
                .layout(self.layout);
            self.pipelines.push(
                d.create_compute_pipelines(vk::PipelineCache::null(), &[info], None)
                    .map_err(|(_, e)| e)?[0],
            );
        }
        Ok(())
    }
    unsafe fn barrier(&self, cmd: vk::CommandBuffer, src: S, sa: A, dst: S, da: A) {
        let mem = vk::MemoryBarrier::default()
            .src_access_mask(sa)
            .dst_access_mask(da);
        self.d.cmd_pipeline_barrier(
            cmd,
            src,
            dst,
            vk::DependencyFlags::empty(),
            &[mem],
            &[],
            &[],
        );
    }
    pub unsafe fn shader(&mut self, a: &Args, serial: u32, clear: bool, check: bool) -> Result<()> {
        let d = &self.d;
        let cmd = self.begin(0)?;
        if check {
            self.status
                .data
                .cast::<[u32; 3]>()
                .write_unaligned([0, 0, u32::MAX]);
            self.status.write(self)?;
        }
        self.barrier(
            cmd,
            S::ALL_COMMANDS | S::HOST,
            A::MEMORY_WRITE,
            S::COMPUTE_SHADER,
            A::SHADER_READ | A::SHADER_WRITE,
        );
        d.cmd_bind_pipeline(
            cmd,
            vk::PipelineBindPoint::COMPUTE,
            self.pipelines[check as usize],
        );
        d.cmd_bind_descriptor_sets(
            cmd,
            vk::PipelineBindPoint::COMPUTE,
            self.layout,
            0,
            &[self.set],
            &[],
        );
        let constants = [serial, a.split(), clear as u32];
        d.cmd_push_constants(
            cmd,
            self.layout,
            vk::ShaderStageFlags::COMPUTE,
            0,
            std::slice::from_raw_parts(constants.as_ptr().cast(), 12),
        );
        d.cmd_dispatch(cmd, a.w().div_ceil(8), a.h().div_ceil(8), 1);
        self.barrier(
            cmd,
            S::COMPUTE_SHADER,
            A::SHADER_WRITE,
            S::HOST | S::TRANSFER,
            A::HOST_READ | A::TRANSFER_READ | A::TRANSFER_WRITE,
        );
        d.end_command_buffer(cmd)?;
        self.submit(0)
    }
    pub unsafe fn check(&mut self, a: &Args, serial: u32) -> Result<()> {
        self.shader(a, serial, false, true)?;
        self.wait(0)?;
        self.status.read(self)?;
        let [errors, groups, first] = self.status.data.cast::<[u32; 3]>().read_unaligned();
        ensure!(
            groups == a.w().div_ceil(8) * a.h().div_ceil(8),
            "incomplete verification: {groups} groups"
        );
        ensure!(
            errors == 0,
            "verification failed: serial={serial} slot={} bad_pixels={errors} first=({},{})",
            serial as usize % SLOTS,
            first % a.w(),
            first / a.w()
        );
        Ok(())
    }
    pub unsafe fn record_copy(&self, a: &Args, n: u32, b: Buffer, out: bool) -> Result<()> {
        let cmd = self.begin(n as usize + 1)?;
        let rows = a.range(n);
        let sub = vk::ImageSubresourceLayers::default()
            .aspect_mask(vk::ImageAspectFlags::COLOR)
            .layer_count(1);
        if !out {
            self.barrier(cmd, S::HOST, A::HOST_WRITE, S::TRANSFER, A::TRANSFER_READ);
        }
        for (plane, &image) in self.images.iter().enumerate() {
            let region = vk::BufferImageCopy::default()
                .buffer_offset(plane as u64 * b.size / 2)
                .image_subresource(sub)
                .image_offset(vk::Offset3D {
                    x: 0,
                    y: rows.start as i32,
                    z: 0,
                })
                .image_extent(vk::Extent3D {
                    width: a.w(),
                    height: rows.len() as u32,
                    depth: 1,
                });
            if out {
                self.d
                    .cmd_copy_image_to_buffer(cmd, image, GENERAL, b.handle, &[region]);
            } else {
                self.d
                    .cmd_copy_buffer_to_image(cmd, b.handle, image, GENERAL, &[region]);
            }
        }
        if out {
            self.barrier(cmd, S::TRANSFER, A::TRANSFER_WRITE, S::HOST, A::HOST_READ);
        }
        self.d.end_command_buffer(cmd)?;
        Ok(())
    }
}
