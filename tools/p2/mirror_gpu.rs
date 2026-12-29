// P2 uses PCI addresses in domain 0, not enumeration indices or display names.
fn p2_identity(instance: &ash::Instance, pd: vk::PhysicalDevice) -> Result<(String, [u8;16], Option<u64>)> {
    let exts = unsafe { instance.enumerate_device_extension_properties(pd) }
        .map_err(vk_err("P2 enumerate PCI capabilities"))?;
    let has_bus = exts.iter().any(|e| unsafe { CStr::from_ptr(e.extension_name.as_ptr()) } == ash::ext::pci_bus_info::NAME);
    let mut id = vk::PhysicalDeviceIDProperties::default();
    let mut bus = vk::PhysicalDevicePCIBusInfoPropertiesEXT::default();
    let mut props = vk::PhysicalDeviceProperties2::default().push_next(&mut id);
    if has_bus {
        props = props.push_next(&mut bus);
    }
    unsafe { instance.get_physical_device_properties2(pd, &mut props) };
    let pci = if !has_bus {
        "unknown".to_owned()
    } else {
        let prefix = if bus.pci_domain == 0 {String::new()} else {format!("{:04x}:",bus.pci_domain)};
        format!("{prefix}{:02x}:{:02x}.{}",bus.pci_bus,bus.pci_device,bus.pci_function)
    };
    let luid = (id.device_luid_valid != 0).then(||u64::from_le_bytes(id.device_luid));
    Ok((pci,id.device_uuid,luid))
}

fn p2_select(instance: &ash::Instance, devices: &[vk::PhysicalDevice], worker: bool) -> Result<Vec<vk::PhysicalDevice>> {
    let target = if worker { "03:00.0" } else { "01:00.0" };
    let mut chosen = Vec::new();
    let mut known = Vec::new();
    for &pd in devices {
        let (pci,uuid,luid) = p2_identity(instance,pd)?;
        if pci == "unknown" {continue;}
        if known.iter().any(|(addr,id)| (addr == &pci) != (id == &uuid)) {
            return Err(format!("P2 conflicting PCI and UUID: {pci}"));
        }
        if pci==target {
            if uuid==[0;16] {return Err(format!("P2 invalid UUID: {pci}"));}
            chosen.push(pd);
            eprintln!("[p2-candidate] worker={worker} pci={pci} luid={luid:016x?} alias={}",chosen.len()-1);
        }
        known.push((pci,uuid));
    }
    if chosen.is_empty() {return Err(format!("P2 physical adapter {target} unavailable"));}
    // Keep aliases eligible for surface tests. A role always resolves to exactly one physical UUID.
    Ok(chosen)
}
