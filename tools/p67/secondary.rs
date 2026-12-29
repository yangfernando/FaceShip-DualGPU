// Only the physical grid changes. A worker packet is still a single P3
// submission and copy, enclosed by the same P4.1 timestamp pair. Preserve
// the original 8-row wave grouping relative to each logical band's origin.
struct P67Secondary {
    target: u32,
    logical: u32,
    lo: u32,
    hi: u32,
    packets: u32,
    count: usize,
    ranges: [(u32,u32);32],
}

impl P67Secondary {
    fn new(target:u32, logical:u32, lo:u32, hi:u32) -> Result<Self> {
        if !matches!(target,1|2|4|8|16|32) || lo>=hi || hi>65535 ||
            !(logical==1 || logical==(hi-lo).min(4)) {
            return Err("P6.7 invalid bounce grid".into());
        }
        Ok(Self {target,logical,lo,hi,packets:0,count:0,ranges:[(0,0);32]})
    }

    fn dispatch(&mut self, a:u32, b:u32, mut launch:impl FnMut(u32,u32)) {
        let groups = (b-a).div_ceil(8);
        let n = self.target.div_ceil(self.logical).min(groups);
        let boundary = |i:u32| (a + 8*(i*groups/n)).min(b);
        for i in 0..n {
            let (lo,hi) = (boundary(i),boundary(i+1));
            // Each launch writes two disjoint row ranges and reads immutable
            // first-hit data. The original barrier follows the entire packet.
            launch(lo,hi);
            if let Some(slot) = self.ranges.get_mut(self.count) { *slot = (lo,hi); }
            self.count += 1;
        }
        self.packets += 1;
    }

    fn finish(&self, trace:u64, game:u64, worker:bool, slot:usize) -> Result<()> {
        if self.packets != self.logical || self.count > self.ranges.len() {
            return Err("P6.7 unexpected physical bounce count".into());
        }
        let mut bands = String::with_capacity(12*self.count);
        let mut row = self.lo;
        use std::fmt::Write as _;
        for &(lo,hi) in &self.ranges[..self.count] {
            if lo != row || hi<=lo || hi>self.hi {
                return Err("P6.7 overlapping or missing bounce rows".into());
            }
            if !bands.is_empty() { bands.push(','); }
            write!(&mut bands,"{lo}-{hi}").unwrap();
            row = hi;
        }
        if row != self.hi { return Err("P6.7 incomplete bounce tail".into()); }
        crate::p66_emit!("[p67-secondary] trace_frame={trace} game_frame={game} worker={} slot={slot} target={} logical={} dispatches={} lo={} hi={} bands={bands}",
                         worker as u8,self.target,self.logical,self.count,self.lo,self.hi);
        Ok(())
    }
}

#[cfg(test)]
mod p67_secondary_tests {
    use super::*;

    #[test]
    fn preserve_packet_grid_and_padding() {
        for (lo,hi) in [(0u32,1u32),(1,3),(4,7),(33,46),(1,398),(1166,2160),(0,1283),(32767,65535)] {
            for packets in [1,(hi-lo).min(4)] {
                for target in [1,2,4,8,16,32] {
                    let mut job = P67Secondary::new(target,packets,lo,hi).unwrap();
                    let mut row = lo;
                    for j in 0..packets {
                        let a = lo+j*(hi-lo)/packets;
                        let b = lo+(j+1)*(hi-lo)/packets;
                        let mut groups = 0;
                        job.dispatch(a,b,|start,end| {
                            assert_eq!((start-a)%8,0);
                            assert_eq!(start,row);
                            assert!(start<end && end<=b);
                            assert_eq!(p2_bounds(start,end), (start|(end<<16)).to_ne_bytes());
                            groups += (end-start).div_ceil(8);
                            row = end;
                        });
                        assert_eq!(groups,(b-a).div_ceil(8));
                        assert_eq!(row,b);
                    }
                    assert_eq!(job.packets,packets);
                    assert!(job.count <= target.max(packets) as usize);
                    if target<=packets { assert_eq!(job.count,packets as usize); }
                }
            }
        }
        assert!(P67Secondary::new(0,1,1,100).is_err());
        assert!(P67Secondary::new(3,4,1,100).is_err());
        assert!(P67Secondary::new(32,4,0,65536).is_err());
    }
}
