// One recorder per device. All writes happen on the existing submission
// thread under the P3 bridge lock. No queues, fences or waits are added.
#[derive(Default)]
struct P66Queue {
    active: bool,
    last: [u64; 2],
    prefix: [u64; 2],
    bounce: [u64; 2],
    join: [u64; 2],
    waits: [[u64; 2]; P63_PACKETS],
    graphics: [[u64; 2]; P63_PACKETS],
    dma: [[u64; 2]; P63_PACKETS],
}

impl P66Queue {
    fn start(&mut self) {
        self.active = crate::renderer::p66_enabled();
        if self.active {
            *self = Self { active: true, ..Default::default() };
        }
    }

    fn tick(&self) -> u64 {
        if self.active { sb4_perf::now_us() } else { 0 }
    }

    fn finish(&self, gpu: &Gpu, key: Key, f: usize, early: bool, bands: usize) {
        if !self.active {
            return;
        }
        let packets = bands + usize::from(early);
        // Format directly into stderr's single locked line, after the last
        // scheduled submission. Vector positions follow issue order.
        eprintln!(
            "[p66-queue] worker={} pci={} trace_frame={} game_frame={} slot={f} ring={} packets={packets} early={} prefix_begin_us={} prefix_end_us={} bounce_begin_us={} bounce_end_us={} wait_begin_us={} wait_end_us={} graphics_begin_us={} graphics_end_us={} dma_begin_us={} dma_end_us={} join_begin_us={} join_end_us={}",
            gpu.p2_worker as u8, gpu.p2_pci, key.trace, key.game, key.slot(), early as u8,
            self.prefix[0], self.prefix[1], self.bounce[0], self.bounce[1],
            P66Column(&self.waits[..packets], 0), P66Column(&self.waits[..packets], 1),
            P66Column(&self.graphics[..packets], 0), P66Column(&self.graphics[..packets], 1),
            P66Column(&self.dma[..packets], 0), P66Column(&self.dma[..packets], 1),
            self.join[0], self.join[1],
        );
    }
}

struct P66Column<'a>(&'a [[u64; 2]], usize);

impl std::fmt::Display for P66Column<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        for (i, row) in self.0.iter().enumerate() {
            if i != 0 { f.write_str(",")?; }
            write!(f, "{}", row[self.1])?;
        }
        Ok(())
    }
}
