// Y bands partition the pre-existing workgroup grid, before the worker
// shader adds its first owned row. Only the very last group can be partial.
struct P67Direct {
    worker: bool,
    segments: u32,
    compact: bool,
    width: u32,
    rows: u32,
    lo: u32,
    hi: u32,
    groups_y: u32,
    sparse: u32,
    dispatched: u32,
    extra: u32,
}

impl P67Direct {
    fn new(worker:bool, segments:u32, compact:bool, width:u32, rows:u32, lo:u32, hi:u32) -> Result<Self> {
        if !matches!(segments,1|2|4|8|16) || width==0 || width>65535 || rows>65535 || lo>=hi || hi>rows {
            return Err("P6.7 invalid direct bands".into());
        }
        let groups_y = (if worker { hi-lo } else { rows }).div_ceil(8);
        let probes = |n:u32| (n+4)/8;
        let inside = probes(hi)-probes(lo);
        let sparse = probes(width) * if worker { probes(rows)-inside } else if compact { inside } else { 0 };
        Ok(Self {worker,segments,compact,width,rows,lo,hi,groups_y,sparse,dispatched:0,extra:0})
    }

    fn count(&self) -> u32 { self.groups_y.min(self.segments) }
    fn band(&self, i:u32) -> (u32,u32) {
        (i*self.groups_y/self.count(), (i+1)*self.groups_y/self.count())
    }

    fn dense(&mut self, d:&ash::Device, cmd:vk::CommandBuffer) {
        // Different bands write disjoint pixels. The only shared updates
        // are integer atomic additions. Keep the existing final barrier.
        let x = self.width.div_ceil(8);
        for i in 0..self.count() {
            let (lo,hi) = self.band(i);
            unsafe {
                if lo == 0 {
                    d.cmd_dispatch(cmd,x,hi,1);
                } else {
                    d.cmd_dispatch_base(cmd,0,lo,0,x,hi-lo,1);
                }
            }
            self.dispatched += 1;
        }
    }

    fn finish(&self, trace:u64, game:u64, slot:usize, audit:bool) -> Result<()> {
        if self.dispatched != self.count() || self.extra != u32::from(self.sparse>0) {
            return Err("P6.7 incomplete direct work".into());
        }
        let dense = if self.worker { self.width*(self.hi-self.lo) } else { self.width*self.rows-self.sparse };
        let mut bands = String::with_capacity(12*self.count() as usize);
        use std::fmt::Write as _;
        for i in 0..self.count() {
            if i>0 { bands.push(','); }
            let (a,b) = self.band(i);
            write!(&mut bands,"{a}-{b}").unwrap();
        }
        crate::p66_emit!("[p67-direct] trace_frame={trace} game_frame={game} worker={} slot={slot} segments={} compact={} audit={} reference={} width={} rows={} lo={} hi={} dense={dense} sparse={} groups_y={} dispatches={} bands={bands}",
            self.worker as u8,self.segments,self.compact as u8,audit as u8,(audit && !self.worker) as u8,
            self.width,self.rows,self.lo,self.hi,self.sparse,self.groups_y,self.dispatched+self.extra);
        Ok(())
    }
}

#[cfg(test)]
mod p67_direct_tests {
    use super::*;

    #[test]
    fn partition_covers_original_workgroups() {
        for rows in [2,3,7,8,9,65,2159,2160,2502,65535] {
            for (lo,hi) in [(0,1),(0,rows/2),(1,rows),(rows/2,rows),(rows-1,rows)] {
                for segments in [1,2,4,8,16] {
                    for worker in [false,true] {
                        let job = P67Direct::new(worker,segments,false,3840,rows,lo,hi).unwrap();
                        let mut y = 0;
                        for i in 0..job.count() {
                            let (a,b) = job.band(i);
                            assert_eq!(a,y);
                            assert!(a<b);
                            y = b;
                        }
                        assert_eq!(y,(if worker {hi-lo} else {rows}).div_ceil(8));
                    }
                }
            }
        }
    }

    #[test]
    fn global_statistic_count_preserved() {
        for width in [3,4,7,8,12,17,3840] {
            for rows in 2u32..40 {
                for split in 1..rows {
                    for (lo,hi) in [(0,split),(split,rows)] {
                        let p = P67Direct::new(false,8,true,width,rows,lo,hi).unwrap();
                        let w = P67Direct::new(true,8,true,width,rows,lo,hi).unwrap();
                        let cols = (3..width).step_by(8).count() as u32;
                        assert_eq!(p.sparse,cols*(lo..hi).filter(|y| y%8==3).count() as u32);
                        assert_eq!(p.sparse+w.sparse,cols*(3..rows).step_by(8).count() as u32);
                    }
                }
            }
        }
        for bad in [0,3,5,17] {
            assert!(P67Direct::new(false,bad,false,3840,2160,1,2160).is_err());
        }
    }
}
