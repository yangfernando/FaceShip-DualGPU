"""Install P4.1 transfer-family selection and disjoint trace dispatch in a private P4 archive."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"P4.1 expected unique anchor {key[:96]!r}")
    return text.replace(key, value)


def device(text):
    text = once(text, "pub struct Gpu {", """pub struct Gpu {
    pub p41_copy: Option<(vk::Queue, u32, u32)>,""")
    text = once(text, "            p3_bridge: None,", """            p3_bridge: None,
            p41_copy,""")
    text = once(text, "        let beside: Vec<(u32, u32)> = fg_picked.into_iter().flatten().chain(apart).collect();",
                """        let mut beside: Vec<(u32, u32)> = fg_picked.into_iter().flatten().chain(apart).collect();
        let p41_family = if p2_mirror && crate::p3_bridge::enabled() {
            if !has(ash::ext::calibrated_timestamps::NAME) {
                return Err(format!("P4.1: {p2_pci} lacks VK_EXT_calibrated_timestamps"));
            }
            if !props.limits.timestamp_period.is_finite() || props.limits.timestamp_period <= 0.0 {
                return Err(format!("P4.1: invalid timestamp period on {p2_pci}"));
            }
            let family = p41_copy_family(&families, queue_family)?;
            if beside.contains(&(family, 0)) {
                return Err("P4.1 transfer queue already used by presentation".into());
            }
            // Same device and image configuration for the serial and async controls.
            beside.push((family, 0));
            Some(family)
        } else { None };""")
    anchor = "            device_exts.push(ash::ext::external_memory_host::NAME.as_ptr());"
    text = once(text, anchor, anchor + """
            if p41_family.is_some() {
                device_exts.push(ash::ext::calibrated_timestamps::NAME.as_ptr());
            }""")
    anchor = "        let queue = unsafe { device.get_device_queue(queue_family, 0) };"
    text = once(text, anchor, anchor + """
        let p41_copy = p41_family.map(|family| {
            let q = unsafe { device.get_device_queue(family, 0) };
            let c = families[family as usize];
            let transfer_bits = c.timestamp_valid_bits;
            let gran = c.min_image_transfer_granularity;
            eprintln!("[p41-queue] worker={} pci={p2_pci} requested={} graphics={queue_family} transfer={family} graphics_bits={timestamp_bits} transfer_bits={transfer_bits} flags={} granularity={},{},{} calibrated=1 queue_index=0",
                p2_worker as u8, crate::renderer::p41_requested(), c.queue_flags.as_raw(),
                gran.width, gran.height, gran.depth);
            (q, family, transfer_bits)
        });""")
    # Keep every existing allocation exclusive. Only the two explicitly flagged
    # storage targets use the new entry point with transfer=true.
    anchor = """        let info = vk::ImageCreateInfo::default()
            .image_type(vk::ImageType::TYPE_2D)"""
    text = once(text, anchor, """        self.p41_image(alloc, format, extent, levels, samples, usage, aspect, false)
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn p41_image(
        &self, alloc: &mut Allocator, format: vk::Format, extent: vk::Extent2D,
        levels: u32, samples: vk::SampleCountFlags, usage: vk::ImageUsageFlags,
        aspect: vk::ImageAspectFlags, transfer: bool,
    ) -> Result<Image> {
        let mut info = vk::ImageCreateInfo::default()
            .image_type(vk::ImageType::TYPE_2D)""")
    anchor = "        let image = unsafe { self.device.create_image(&info, None) }.map_err(vk_err(\"create image\"))?;"
    text = once(text, anchor, """        let indices;
        if transfer && let Some((_, family, _)) = self.p41_copy {
            if family == self.queue_family || levels != 1 || samples != vk::SampleCountFlags::TYPE_1
                || format != vk::Format::R16G16B16A16_SFLOAT
                || !usage.contains(vk::ImageUsageFlags::STORAGE | vk::ImageUsageFlags::TRANSFER_SRC | vk::ImageUsageFlags::TRANSFER_DST) {
                return Err("P4.1 incompatible shared trace target".into());
            }
            indices = [self.queue_family, family];
            info = info.sharing_mode(vk::SharingMode::CONCURRENT).queue_family_indices(&indices);
        }
""" + anchor)
    return text + "\n" + (HERE / "async_trace_queue.rs").read_text(encoding="utf-8")


def trace(text):
    text = once(text, """    fn image(&mut self, gpu: &Gpu, alloc: &mut Allocator, extent: vk::Extent2D) -> Result<Image> {
        let image = gpu.create_image(
            alloc,
            vk::Format::R16G16B16A16_SFLOAT,
            extent,
            1,""", """    fn image(&mut self, gpu: &Gpu, alloc: &mut Allocator, extent: vk::Extent2D) -> Result<Image> {
        self.p41_target(gpu, alloc, extent, false)
    }

    fn p41_target(&mut self, gpu: &Gpu, alloc: &mut Allocator, extent: vk::Extent2D, transfer: bool) -> Result<Image> {
        let image = gpu.p41_image(
            alloc,
            vk::Format::R16G16B16A16_SFLOAT,
            extent,
            1,
            vk::SampleCountFlags::TYPE_1,""")
    text = once(text, """            vk::ImageAspectFlags::COLOR,
        )?;
        self.fresh.push(image.image);""", """            vk::ImageAspectFlags::COLOR,
            transfer,
        )?;
        self.fresh.push(image.image);""")
    text = once(text, """            self.images(gpu, alloc, [size, traced, traced, wide, size, size, size, size, size, size, size])?;""",
                """            self.p41_images(gpu, alloc, [size, traced, traced, wide, size, size, size, size, size, size, size], true)?;""")
    text = once(text, """        let mut made: Vec<Image> = Vec::with_capacity(N);
        for size in sizes {
            match self.image(gpu, alloc, size) {""", """        self.p41_images(gpu, alloc, sizes, false)
    }

    fn p41_images<const N: usize>(&mut self, gpu: &Gpu, alloc: &mut Allocator, sizes: [vk::Extent2D; N], light: bool) -> Result<[Image; N]> {
        let mut made: Vec<Image> = Vec::with_capacity(N);
        for (index, size) in sizes.into_iter().enumerate() {
            // The light target array is [direct, around, specular, see_through, ...].
            match self.p41_target(gpu, alloc, size, light && matches!(index, 1 | 2)) {""")
    anchor = "            // New pictures hold nothing: no light, and no surface (a distance of none), wherever"
    text = once(text, anchor, """            if let Some((_, transfer, _)) = gpu.p41_copy {
                for (name, image) in [("around", &targets.around), ("specular", &targets.specular)] {
                    if new.contains(&image.image) {
                        eprintln!("[p41-image] worker={} pci={} name={name} width={} height={} graphics={} transfer={transfer} sharing=concurrent format=rgba16f layout=general",
                            gpu.p2_worker as u8, gpu.p2_pci, image.extent.width, image.extent.height, gpu.queue_family);
                    }
                }
            }
""" + anchor)
    text = once(text, "                                dispatch_band(p3_cmd, lo, hi);",
                """                                bridge::p41_stamp(gpu, f, key, p3_cmd, i, true)?;
                                dispatch_band(p3_cmd, lo, hi);
                                bridge::p41_stamp(gpu, f, key, p3_cmd, i, false)?;""")
    text = once(text, """                            dispatch_band(cmd, master_lo, master_hi);
                            memory_barrier(compute_to_compute);
                            clock.mark(d, cmd, f, 1);""",
                """                            // The prefix contains prior-frame barriers, first-use layout
                            // transitions, clears and any sparse reference readback. Signal copy
                            // readiness only after these commands. The continuation must rebind.
                            let local = bridge::p41_primary(gpu, f, key, cmd)?;
                            bridge::p41_stamp(gpu, f, key, local, 0, true)?;
                            dispatch_band(local, master_lo, master_hi);
                            bridge::p41_stamp(gpu, f, key, local, 0, false)?;
                            d.cmd_pipeline_barrier2(local, &vk::DependencyInfo::default().memory_barriers(&[compute_to_compute]));
                            clock.mark(d, local, f, 1);""")
    return once(text, "bridge::merge(gpu, f, received, cmd, planes)?",
                "bridge::merge(gpu, f, received, local, planes)?")


def patch(tree: Path):
    tree = tree.resolve()
    root = HERE.parents[1]
    if (tree / ".git").exists() or any(tree == root / "build" / p / "src" for p in ("p2", "p3", "p4")):
        raise ValueError("P4.1 requires an isolated copy")
    src = tree / "crates/render/src"
    changes = {}
    for file, transform in [("gpu.rs", device), ("trace.rs", trace)]:
        path = src / file
        if not path.resolve().is_relative_to(tree):
            raise ValueError("Unexpected source location")
        changes[path] = transform(path.read_text(encoding="utf-8"))
    for path, data in changes.items():
        path.write_text(data, encoding="utf-8", newline="\n")
