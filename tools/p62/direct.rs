// The selector can change at a completed benchmark phase. Do not cache it.
pub(crate) fn p62_enabled() -> bool {
    crate::p3_bridge::enabled() && crate::renderer::p62_enabled()
}

fn p62_bounds(rows:u32, pct:u32, flipped:bool) -> Result<(u32,u32)> {
    if !(2..=65535).contains(&rows) || !(1..=99).contains(&pct) {
        return Err("P6.2 direct partition out of range".into());
    }
    let split=p2_split_row(rows,pct);
    Ok(if flipped {(0,split)} else {(split,rows)})
}

#[cfg(test)]
mod p62_direct_tests {
    use super::*;
    #[test]
    fn primary_and_worker_are_complements() {
        for rows in [2,3,7,9,719,1081,2160,65535] {
            for percent in [1,37,50,62,99] {
                let (lo,hi) = p62_bounds(rows,percent,false).unwrap();
                let (a,b) = p62_bounds(rows,percent,true).unwrap();
                assert_eq!((a,b,hi),(0,lo,rows));
                assert!(lo>0 && hi>lo);
                assert_eq!(u32::from_ne_bytes(p2_bounds(lo,hi)),lo|(hi<<16));
            }
        }
        assert!(p62_bounds(1,50,false).is_err());
        assert!(p62_bounds(720,100,false).is_err());
    }
}
