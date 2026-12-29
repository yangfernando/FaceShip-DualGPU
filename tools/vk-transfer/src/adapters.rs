use super::*;
use std::ffi::CStr;
pub struct Adapter {
    pub physical: vk::PhysicalDevice,
    name: String,
    pub pci: String,
    pub uuid: String,
    pub luid: String,
    pub host_import: bool,
    pub alignment: u64,
    aliases: Vec<usize>,
    driver: u32,
}
impl Adapter {
    pub fn info(&self) -> Value {
        json!({"pci":self.pci,"name":self.name,"uuid":self.uuid,"luid":self.luid,
            "host_import":self.host_import,"host_alignment":self.alignment,
            "aliases":self.aliases,"driver_raw":self.driver})
    }
}
fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}
fn insert(devs: &mut Vec<Adapter>, a: Adapter) -> Result<()> {
    if let Some(other) = devs.iter_mut().find(|x| x.pci == a.pci || x.uuid == a.uuid) {
        ensure!(
            other.uuid == a.uuid && other.pci == a.pci,
            "ambiguous PCI/UUID: {} {}",
            a.pci,
            a.uuid
        );
        other.aliases.extend(a.aliases);
    } else {
        devs.push(a);
    }
    Ok(())
}

pub unsafe fn enumerate(instance: &ash::Instance) -> Result<Vec<Adapter>> {
    let mut devs = Vec::new();
    for (index, physical) in instance
        .enumerate_physical_devices()?
        .into_iter()
        .enumerate()
    {
        let ext = instance.enumerate_device_extension_properties(physical)?;
        let has = |name: &CStr| {
            ext.iter()
                .any(|e| CStr::from_ptr(e.extension_name.as_ptr()) == name)
        };
        if !has(ash::ext::pci_bus_info::NAME) {
            continue;
        }
        let host_import = has(ash::ext::external_memory_host::NAME);
        let mut bus = vk::PhysicalDevicePCIBusInfoPropertiesEXT::default();
        let mut id = vk::PhysicalDeviceIDProperties::default();
        let mut host = vk::PhysicalDeviceExternalMemoryHostPropertiesEXT::default();
        let mut props = vk::PhysicalDeviceProperties2::default()
            .push_next(&mut bus)
            .push_next(&mut id);
        if host_import {
            props = props.push_next(&mut host);
        }
        instance.get_physical_device_properties2(physical, &mut props);
        let name = CStr::from_ptr(props.properties.device_name.as_ptr())
            .to_string_lossy()
            .to_string();
        let driver = props.properties.driver_version;
        let mut pci = format!(
            "{:02x}:{:02x}.{:x}",
            bus.pci_bus, bus.pci_device, bus.pci_function
        );
        if bus.pci_domain != 0 {
            pci = format!("{:04x}:{pci}", bus.pci_domain);
        }
        ensure!(id.device_uuid != [0; 16], "invalid deviceUUID for {pci}");
        let luid = if id.device_luid_valid != 0 {
            hex(&id.device_luid)
        } else {
            String::new()
        };
        insert(
            &mut devs,
            Adapter {
                physical,
                name,
                pci,
                uuid: hex(&id.device_uuid),
                luid,
                host_import,
                driver,
                alignment: host.min_imported_host_pointer_alignment,
                aliases: vec![index],
            },
        )?;
    }
    Ok(devs)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn dedup() {
        let dev = |pci: &str, uuid: &str, i| Adapter {
            physical: vk::PhysicalDevice::null(),
            name: "5090".into(),
            pci: pci.into(),
            uuid: uuid.into(),
            luid: String::new(),
            host_import: false,
            driver: 1,
            alignment: 0,
            aliases: vec![i],
        };
        let mut devices = vec![];
        insert(&mut devices, dev("01:00.0", "aa", 0)).unwrap();
        insert(&mut devices, dev("01:00.0", "aa", 1)).unwrap();
        insert(&mut devices, dev("03:00.0", "bb", 3)).unwrap();
        assert_eq!(devices.len(), 2);
        assert_eq!(devices[0].aliases, [0, 1]);
        assert!(insert(&mut devices, dev("03:00.0", "aa", 4)).is_err());
    }
}
