mod adapters;
mod gpu;
mod transfer;
use adapters::Adapter;
use anyhow::{bail, ensure, Context, Result};
use ash::{vk, Entry};
use serde_json::{json, Value};

const SLOTS: usize = 3;
#[derive(Debug)]
struct Args {
    src: String,
    dst: String,
    width: u32,
    height: u32,
    rate: u32,
    frames: u32,
    warmup: u32,
    mode: String,
    segments: u32,
    verify: bool,
    delay_ms: u32,
    overlap: u32,
    async_compute: bool,
    inject_stale: bool,
}
impl Args {
    fn parse(args: Vec<String>) -> Result<Self> {
        let mut a = Self {
            src: String::new(),
            dst: String::new(),
            width: 1280,
            height: 720,
            rate: 1,
            frames: 10,
            warmup: 3,
            mode: "copy".into(),
            segments: 1,
            verify: false,
            delay_ms: 0,
            overlap: 0,
            async_compute: false,
            inject_stale: false,
        };
        let mut it = args.into_iter();
        while let Some(k) = it.next() {
            let mut val = || it.next().with_context(|| format!("missing value for {k}"));
            match k.as_str() {
                "--src" => a.src = val()?.to_lowercase(),
                "--dst" => a.dst = val()?.to_lowercase(),
                "--width" => a.width = val()?.parse()?,
                "--height" => a.height = val()?.parse()?,
                "--rate" => a.rate = val()?.parse()?,
                "--frames" => a.frames = val()?.parse()?,
                "--warmup" => a.warmup = val()?.parse()?,
                "--mode" => a.mode = val()?,
                "--segments" => a.segments = val()?.parse()?,
                "--delay-ms" => a.delay_ms = val()?.parse()?,
                "--overlap" => a.overlap = val()?.parse()?,
                "--async-compute" => a.async_compute = true,
                "--verify" => a.verify = true,
                "--inject-stale" => a.inject_stale = true,
                _ => bail!("unknown option: {k}"),
            }
        }
        ensure!(
            !a.src.is_empty() && !a.dst.is_empty() && a.src != a.dst,
            "need distinct --src and --dst PCI addresses"
        );
        ensure!(
            (1..=8192).contains(&a.width) && (1..=8192).contains(&a.height),
            "dimensions must be 1..8192"
        );
        ensure!(
            matches!(a.rate, 1 | 2) && matches!(a.segments, 1 | 2 | 4),
            "rate: 1/2, segments: 1/2/4"
        );
        ensure!(
            a.frames > 0 && a.frames <= 100_000 && a.warmup <= 100_000 && a.delay_ms <= 1000,
            "frame or delay limits"
        );
        ensure!(
            matches!(a.mode.as_str(), "copy" | "import"),
            "mode: copy/import"
        );
        ensure!(a.segments <= a.h() - a.split(), "more segments than rows");
        ensure!(a.overlap <= 32_768, "overlap rounds: 0..32768");
        ensure!(
            !a.async_compute || a.overlap > 0,
            "--async-compute requires positive --overlap"
        );
        ensure!(
            !a.inject_stale || (a.verify && a.frames + a.warmup > SLOTS as u32),
            "--inject-stale requires --verify and at least four total frames"
        );
        Ok(a)
    }
    fn w(&self) -> u32 {
        self.width.div_ceil(self.rate)
    }
    fn h(&self) -> u32 {
        self.height.div_ceil(self.rate)
    }
    fn split(&self) -> u32 {
        self.h() / 2
    }
    fn range(&self, n: u32) -> std::ops::Range<u32> {
        let edge = |i| self.split() + (self.h() - self.split()) * i / self.segments;
        edge(n)..edge(n + 1)
    }
    fn bytes(&self) -> u64 {
        self.w() as u64 * (self.h() - self.split()) as u64 * 16
    }
}

unsafe fn run(instance: &ash::Instance, args: Option<Args>) -> Result<Value> {
    let devs = adapters::enumerate(instance)?;
    let Some(a) = args else {
        return Ok(json!({"devices":devs.iter().map(Adapter::info).collect::<Vec<_>>()}));
    };
    let select = |s: &str| {
        devs.iter()
            .find(|d| d.pci == s)
            .with_context(|| format!("missing PCI device: {s}"))
    };
    let src = select(&a.src)?;
    let dst = select(&a.dst)?;
    ensure!(
        src.uuid != dst.uuid
            && (src.luid.is_empty() || dst.luid.is_empty() || src.luid != dst.luid),
        "refusing to pair duplicate physical devices"
    );
    transfer::bench(instance, src, dst, &a)
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    if args.is_empty() || args == ["--help"] {
        println!("vk-transfer --list | --src 03:00.0 --dst 01:00.0 [--width 1280 --height 720 --rate 1 --frames 10 --warmup 3 --mode copy|import --segments 1|2|4 --delay-ms 0 --overlap 0 --async-compute --verify --inject-stale]");
        return Ok(());
    }
    let opts = if args == ["--list"] {
        None
    } else {
        Some(Args::parse(args)?)
    };
    unsafe {
        let entry = Entry::load()?;
        let app = vk::ApplicationInfo::default().api_version(vk::API_VERSION_1_2);
        let instance = entry.create_instance(
            &vk::InstanceCreateInfo::default().application_info(&app),
            None,
        )?;
        let result = run(&instance, opts);
        instance.destroy_instance(None);
        println!("{}", result?);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn example() -> Args {
        Args::parse(
            "--src 03:00.0 --dst 01:00.0 --width 3840 --height 2160"
                .split_whitespace()
                .map(str::to_string)
                .collect(),
        )
        .unwrap()
    }
    #[test]
    fn async_needs_work() {
        for n in [0, 1] {
            let args = format!("--src 03:00.0 --dst 01:00.0 --overlap {n} --async-compute");
            let result = Args::parse(args.split_whitespace().map(str::to_string).collect());
            assert_eq!(result.is_ok(), n > 0);
        }
    }
    #[test]
    fn overlap_bounds() {
        assert_eq!(example().overlap, 0);
        for n in [0, 1, 4096, 32768, 32769] {
            let args = format!("--src 03:00.0 --dst 01:00.0 --overlap {n}");
            assert_eq!(
                Args::parse(args.split_whitespace().map(str::to_string).collect()).is_ok(),
                n <= 32768
            );
        }
    }
    #[test]
    fn payload() {
        let mut a = example();
        assert_eq!(a.bytes(), 66_355_200);
        a.rate = 2;
        assert_eq!(a.bytes(), 16_588_800);
    }
    #[test]
    fn odd_ranges() {
        let mut a = example();
        for rate in [1, 2] {
            a.rate = rate;
            for height in [17, 719, 721, 1079, 1080, 1081, 2160] {
                a.height = height;
                for segments in [1, 2, 4] {
                    a.segments = segments;
                    let rows = (0..segments).flat_map(|i| a.range(i)).collect::<Vec<_>>();
                    assert_eq!(rows, (a.split()..a.h()).collect::<Vec<_>>());
                }
            }
        }
    }
}
