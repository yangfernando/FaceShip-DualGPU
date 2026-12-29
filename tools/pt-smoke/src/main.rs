//! Headless compatibility check for FaceShip v1.1.4. No rendering, queue submission or dispatch.
use ash::{khr, vk, Device, Entry, Instance};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{collections::BTreeMap, ffi::CStr, io::Cursor, path::PathBuf, time::Instant};

const SOURCE: &str = "3aef36597dd2618f7b76915c980397f8a84993f1";
const SHADER_SHA256: &str = "f377b7601c0370128ed610a17dcbf54f6546fc370b89789c4bba07e22dd24932";
const PCI: [&str; 2] = ["01:00.0", "03:00.0"];
const REQUIRED: [&CStr; 3] = [
    khr::acceleration_structure::NAME,
    khr::ray_query::NAME,
    khr::deferred_host_operations::NAME,
];
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn shader() -> Result<Vec<u32>> {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../upstream/crates/render/shaders/pathtrace.spv");
    let bytes = std::fs::read(path)?;
    let sha = format!("{:x}", Sha256::digest(&bytes));
    if sha != SHADER_SHA256 {
        return Err(format!("unexpected pathtrace.spv SHA-256 {sha}").into());
    }
    Ok(ash::util::read_spv(&mut Cursor::new(bytes))?)
}

fn entries(words: &[u32]) -> Result<Vec<String>> {
    if words.len() < 5 || words[0] != 0x0723_0203 {
        return Err("invalid SPIR-V header".into());
    }
    let mut names = Vec::new();
    let mut rest = &words[5..];
    while let Some(&first) = rest.first() {
        let length = (first >> 16) as usize;
        if length == 0 || length > rest.len() {
            return Err("invalid SPIR-V instruction".into());
        }
        // OpEntryPoint, GLCompute. Interface IDs follow the null-terminated name.
        if first & 0xffff == 15 && length >= 4 && rest[1] == 5 {
            let bytes: Vec<_> = rest[3..length]
                .iter()
                .flat_map(|x| x.to_le_bytes())
                .collect();
            names.push(CStr::from_bytes_until_nul(&bytes)?.to_str()?.to_owned());
        }
        rest = &rest[length..];
    }
    Ok(names)
}

// Upstream trace.rs::Tracer::make. Two arrays of 16 persistent buffers plus a frame buffer.
fn bindings() -> [vk::DescriptorSetLayoutBinding<'static>; 28] {
    use vk::DescriptorType as T;
    std::array::from_fn(|i| {
        let (ty, count) = match i {
            0 | 1 | 7 | 19 | 21 | 22 | 23 | 26 | 27 => (T::STORAGE_BUFFER, 1),
            2 => (T::ACCELERATION_STRUCTURE_KHR, 1),
            3 | 4 => (T::STORAGE_BUFFER, 17),
            5 => (T::SAMPLED_IMAGE, 4096),
            6 => (T::SAMPLER, 512),
            12 => (T::SAMPLED_IMAGE, 1),
            13 => (T::SAMPLER, 1),
            8..=11 | 14..=18 | 20 | 24 | 25 => (T::STORAGE_IMAGE, 1),
            _ => unreachable!(),
        };
        vk::DescriptorSetLayoutBinding::default()
            .binding(i as u32)
            .descriptor_type(ty)
            .descriptor_count(count)
            .stage_flags(vk::ShaderStageFlags::COMPUTE)
    })
}

struct Physical {
    handle: vk::PhysicalDevice,
    uuid: String,
    name: String,
    aliases: Vec<usize>,
}

fn inventory(instance: &Instance) -> Result<BTreeMap<String, Physical>> {
    let mut found = BTreeMap::<String, Physical>::new();
    for (index, handle) in unsafe { instance.enumerate_physical_devices()? }
        .into_iter()
        .enumerate()
    {
        let props = unsafe { instance.get_physical_device_properties(handle) };
        if props.vendor_id != 0x10de || props.api_version < vk::API_VERSION_1_3 {
            continue;
        }
        let extensions = unsafe { instance.enumerate_device_extension_properties(handle)? };
        if !extensions
            .iter()
            .any(|e| e.extension_name_as_c_str().ok() == Some(ash::ext::pci_bus_info::NAME))
        {
            continue;
        }
        let mut bus = vk::PhysicalDevicePCIBusInfoPropertiesEXT::default();
        let mut ids = vk::PhysicalDeviceIDProperties::default();
        let mut props2 = vk::PhysicalDeviceProperties2::default()
            .push_next(&mut ids)
            .push_next(&mut bus);
        unsafe { instance.get_physical_device_properties2(handle, &mut props2) };
        let pci = format!(
            "{:02x}:{:02x}.{}",
            bus.pci_bus, bus.pci_device, bus.pci_function
        );
        if bus.pci_domain != 0 || !PCI.contains(&pci.as_str()) {
            continue;
        }
        let name = props.device_name_as_c_str()?.to_string_lossy().into_owned();
        let uuid: String = ids.device_uuid.iter().map(|b| format!("{b:02x}")).collect();
        if ids.device_uuid == [0; 16] || !name.contains("RTX 5090") {
            return Err(format!("unexpected device {pci} {name} {uuid}").into());
        }
        for (addr, prev) in &found {
            if (addr == &pci) != (prev.uuid == uuid) {
                return Err("ambiguous device identity".into());
            }
        }
        found
            .entry(pci)
            .or_insert(Physical {
                handle,
                uuid,
                name,
                aliases: vec![],
            })
            .aliases
            .push(index);
    }
    Ok(found)
}

// No GPU work is submitted. The same cleanup path runs after partial creation or failure.
struct Objects {
    device: Device,
    module: vk::ShaderModule,
    set: vk::DescriptorSetLayout,
    layout: vk::PipelineLayout,
}

impl Drop for Objects {
    fn drop(&mut self) {
        unsafe {
            self.device.destroy_pipeline_layout(self.layout, None);
            self.device.destroy_descriptor_set_layout(self.set, None);
            self.device.destroy_shader_module(self.module, None);
            self.device.destroy_device(None);
        }
    }
}

impl Objects {
    fn compile(&mut self, words: &[u32], direct: bool) -> Result<Vec<Value>> {
        let bindings = bindings();
        let flags = bindings.map(|b| match b.binding {
            5 | 6 => vk::DescriptorBindingFlags::PARTIALLY_BOUND,
            _ => vk::DescriptorBindingFlags::empty(),
        });
        let mut binding_flags =
            vk::DescriptorSetLayoutBindingFlagsCreateInfo::default().binding_flags(&flags);
        let set_info = vk::DescriptorSetLayoutCreateInfo::default()
            .bindings(&bindings)
            .push_next(&mut binding_flags);
        self.set = unsafe { self.device.create_descriptor_set_layout(&set_info, None)? };
        // trace.rs::Constants ends with sun_turn at byte 112, a 16-byte vector.
        let ranges = [vk::PushConstantRange::default()
            .stage_flags(vk::ShaderStageFlags::COMPUTE)
            .size(128)];
        let sets = [self.set];
        let layout = vk::PipelineLayoutCreateInfo::default()
            .set_layouts(&sets)
            .push_constant_ranges(&ranges);
        self.layout = unsafe { self.device.create_pipeline_layout(&layout, None)? };
        self.module = unsafe {
            self.device
                .create_shader_module(&vk::ShaderModuleCreateInfo::default().code(words), None)?
        };
        let mut reports = vec![];
        for name in [c"cs_bounce", c"cs_direct"] {
            let plain = name == c"cs_direct";
            if plain && !direct {
                continue;
            }
            let entries = [vk::SpecializationMapEntry {
                constant_id: 0x100,
                offset: 0,
                size: 4,
            }];
            let one = 1u32.to_ne_bytes();
            let spec = vk::SpecializationInfo::default()
                .map_entries(&entries)
                .data(&one);
            let mut stage = vk::PipelineShaderStageCreateInfo::default()
                .stage(vk::ShaderStageFlags::COMPUTE)
                .module(self.module)
                .name(name);
            if plain {
                stage = stage.specialization_info(&spec);
            }
            let info = [vk::ComputePipelineCreateInfo::default()
                .layout(self.layout)
                .stage(stage)];
            let start = Instant::now();
            let result = unsafe {
                self.device
                    .create_compute_pipelines(vk::PipelineCache::null(), &info, None)
            };
            let elapsed = start.elapsed().as_secs_f64() * 1000.0;
            let (pipelines, err) = match result {
                Ok(pipelines) => (pipelines, None),
                Err((partial, err)) => (partial, Some(err)),
            };
            let valid = pipelines.len() == 1 && pipelines[0] != vk::Pipeline::null();
            for pipeline in pipelines {
                unsafe { self.device.destroy_pipeline(pipeline, None) };
            }
            if let Some(err) = err {
                return Err(format!("{name:?}: {err:?}").into());
            }
            if !valid {
                return Err("missing pipeline".into());
            }
            reports.push(json!({"entry":name.to_str()?, "plain_specialization":plain,
                                "pipeline_created":true, "creation_ms":elapsed}));
        }
        Ok(reports)
    }
}

fn probe(
    instance: &Instance,
    physical: vk::PhysicalDevice,
    words: &[u32],
    direct: bool,
) -> Result<Value> {
    let props = unsafe { instance.get_physical_device_properties(physical) };
    let limits = props.limits;
    let extensions = unsafe { instance.enumerate_device_extension_properties(physical)? };
    for required in REQUIRED {
        if !extensions
            .iter()
            .any(|e| e.extension_name_as_c_str().ok() == Some(required))
        {
            return Err(format!("missing {required:?}").into());
        }
    }
    let mut accel = vk::PhysicalDeviceAccelerationStructureFeaturesKHR::default();
    let mut rt = vk::PhysicalDeviceRayQueryFeaturesKHR::default();
    let mut f12 = vk::PhysicalDeviceVulkan12Features::default();
    let mut f13 = vk::PhysicalDeviceVulkan13Features::default();
    let mut features = vk::PhysicalDeviceFeatures2::default()
        .push_next(&mut accel)
        .push_next(&mut rt)
        .push_next(&mut f12)
        .push_next(&mut f13);
    unsafe { instance.get_physical_device_features2(physical, &mut features) };
    let core = features.features;
    // gpu.rs::ray_tracing plus Vulkan 1.3 synchronization and dynamic rendering.
    let checks = [
        ("accelerationStructure", accel.acceleration_structure),
        ("rayQuery", rt.ray_query),
        ("bufferDeviceAddress", f12.buffer_device_address),
        (
            "shaderSampledImageArrayNonUniformIndexing",
            f12.shader_sampled_image_array_non_uniform_indexing,
        ),
        (
            "shaderStorageBufferArrayNonUniformIndexing",
            f12.shader_storage_buffer_array_non_uniform_indexing,
        ),
        (
            "descriptorBindingPartiallyBound",
            f12.descriptor_binding_partially_bound,
        ),
        (
            "shaderSampledImageArrayDynamicIndexing",
            core.shader_sampled_image_array_dynamic_indexing,
        ),
        (
            "shaderStorageBufferArrayDynamicIndexing",
            core.shader_storage_buffer_array_dynamic_indexing,
        ),
        ("dynamicRendering", f13.dynamic_rendering),
        ("synchronization2", f13.synchronization2),
    ];
    let minimums = [
        (
            "maxPerStageDescriptorSampledImages",
            limits.max_per_stage_descriptor_sampled_images,
            4096 + 16,
        ),
        (
            "maxPerStageDescriptorSamplers",
            limits.max_per_stage_descriptor_samplers,
            512 + 16,
        ),
        (
            "maxPerStageDescriptorStorageBuffers",
            limits.max_per_stage_descriptor_storage_buffers,
            43,
        ),
        (
            "maxPerStageDescriptorStorageImages",
            limits.max_per_stage_descriptor_storage_images,
            12,
        ),
        (
            "maxStorageBufferRange",
            limits.max_storage_buffer_range,
            1 << 28,
        ),
        ("maxPushConstantsSize", limits.max_push_constants_size, 128),
    ];
    for (name, value) in checks {
        if value != vk::TRUE {
            return Err(format!("unsupported {name}").into());
        }
    }
    for (name, value, minimum) in minimums {
        if value < minimum {
            return Err(format!("{name} = {value} < {minimum}").into());
        }
    }
    let family = unsafe { instance.get_physical_device_queue_family_properties(physical) }
        .iter()
        .position(|q| q.queue_count > 0 && q.queue_flags.contains(vk::QueueFlags::COMPUTE))
        .ok_or("no compute queue")? as u32;
    let queues = [vk::DeviceQueueCreateInfo::default()
        .queue_family_index(family)
        .queue_priorities(&[1.0])];
    let ext = REQUIRED.map(CStr::as_ptr);
    let core_on = vk::PhysicalDeviceFeatures::default()
        .shader_sampled_image_array_dynamic_indexing(true)
        .shader_storage_buffer_array_dynamic_indexing(true)
        .shader_storage_image_extended_formats(
            core.shader_storage_image_extended_formats == vk::TRUE,
        );
    let mut on12 = vk::PhysicalDeviceVulkan12Features::default()
        .buffer_device_address(true)
        .shader_sampled_image_array_non_uniform_indexing(true)
        .shader_storage_buffer_array_non_uniform_indexing(true)
        .descriptor_binding_partially_bound(true);
    let mut on13 = vk::PhysicalDeviceVulkan13Features::default()
        .dynamic_rendering(true)
        .synchronization2(true);
    let mut on_accel =
        vk::PhysicalDeviceAccelerationStructureFeaturesKHR::default().acceleration_structure(true);
    let mut on_rt = vk::PhysicalDeviceRayQueryFeaturesKHR::default().ray_query(true);
    let create = vk::DeviceCreateInfo::default()
        .enabled_extension_names(&ext)
        .queue_create_infos(&queues)
        .enabled_features(&core_on)
        .push_next(&mut on12)
        .push_next(&mut on13)
        .push_next(&mut on_accel)
        .push_next(&mut on_rt);
    let device = unsafe { instance.create_device(physical, &create, None)? };
    let mut objects = Objects {
        device,
        module: vk::ShaderModule::null(),
        set: vk::DescriptorSetLayout::null(),
        layout: vk::PipelineLayout::null(),
    };
    let pipelines = objects.compile(words, direct)?;
    Ok(json!({
        "driver_raw":props.driver_version, "api_raw":props.api_version, "queue_family":family,
        "enabled_features":checks.map(|(name, _)| name),
        "enabled_extensions":REQUIRED.map(|s| s.to_string_lossy().to_string()),
        "limits":minimums.map(|(name, value, minimum)| json!({"name":name,"value":value,"minimum":minimum})),
        "bindings":28, "push_constant_bytes":128, "pipelines":pipelines
    }))
}

fn main() -> Result<()> {
    let mut selected = PCI.to_vec();
    let mut direct = false;
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--direct" => direct = true,
            "--pci" => {
                let pci = args.next().ok_or("missing --pci value")?;
                selected = vec![*PCI
                    .iter()
                    .find(|&&x| x == pci)
                    .ok_or("expected 01:00.0 or 03:00.0")?];
            }
            _ => return Err("usage: pt-smoke [--pci 01:00.0|03:00.0] [--direct]".into()),
        }
    }
    let words = shader()?;
    let names = entries(&words)?;
    if !names.iter().any(|s| s == "cs_bounce")
        || (direct && !names.iter().any(|s| s == "cs_direct"))
    {
        return Err("missing compute entry".into());
    }
    let entry = unsafe { Entry::load()? };
    let app = vk::ApplicationInfo::default()
        .api_version(vk::API_VERSION_1_3)
        .application_name(c"pt-smoke");
    let instance = unsafe {
        entry.create_instance(
            &vk::InstanceCreateInfo::default().application_info(&app),
            None,
        )?
    };
    let result = inventory(&instance).map(|adapters| {
        selected
            .iter()
            .map(|&pci| {
                let Some(card) = adapters.get(pci) else {
                    return json!({"pci":pci,"ok":false,"error":"missing NVIDIA adapter"});
                };
                let mut data =
                    json!({"pci":pci, "name":card.name, "uuid":card.uuid,"aliases":card.aliases});
                match probe(&instance, card.handle, &words, direct) {
                    Ok(details) => {
                        data["ok"] = json!(true);
                        data["probe"] = details;
                    }
                    Err(err) => {
                        data["ok"] = json!(false);
                        data["error"] = json!(err.to_string());
                    }
                }
                data
            })
            .collect::<Vec<_>>()
    });
    unsafe { instance.destroy_instance(None) };
    let devices = result?;
    let success = devices.iter().all(|d| d["ok"] == true);
    println!(
        "{}",
        serde_json::to_string_pretty(&json!({
            "upstream_commit":SOURCE, "shader_sha256":SHADER_SHA256, "compute_entries":names,
            "dispatched":false,"devices":devices,"ok":success
        }))?
    );
    if !success {
        return Err("pipeline compatibility check failed".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn read_upstream_without_loading_vulkan() {
        let entries = entries(&shader().unwrap()).unwrap();
        for name in ["cs_bounce", "cs_direct", "cs_scene", "cs_layer", "cs_sky"] {
            assert!(entries.iter().any(|n| n == name));
        }
    }

    #[test]
    fn reject_invalid_spirv() {
        assert!(entries(&[]).is_err());
        assert!(entries(&[0x0723_0203, 0, 0, 0, 0, 0]).is_err());
        assert!(entries(&[0x0723_0203, 0, 0, 0, 0, 0x0004_000f, 5]).is_err());
    }

    #[test]
    fn descriptor_counts() {
        use vk::DescriptorType as T;
        let set = bindings();
        for (ty, expected) in [
            (T::STORAGE_BUFFER, 43),
            (T::STORAGE_IMAGE, 12),
            (T::SAMPLED_IMAGE, 4097),
            (T::SAMPLER, 513),
            (T::ACCELERATION_STRUCTURE_KHR, 1),
        ] {
            assert_eq!(
                set.iter()
                    .filter(|b| b.descriptor_type == ty)
                    .map(|b| b.descriptor_count)
                    .sum::<u32>(),
                expected
            );
        }
    }
}
