type P3Rows = (u32, u32);

fn p3_validate_bands(height: u32, split: u32, flip: bool, bands: &[P3Rows]) -> Result<(P3Rows, P3Rows)> {
    if height > u16::MAX as u32 || split == 0 || split >= height || bands.is_empty() || bands.len() > 4 {
        return Err("invalid P3 partition extent or segment count".into());
    }
    let (master, worker) = if flip { ((split, height), (0, split)) } else { ((0, split), (split, height)) };
    let mut next = worker.0;
    for &(lo, hi) in bands {
        if lo != next || hi <= lo || hi > worker.1 {
            return Err("overlapping or incomplete P3 worker segment".into());
        }
        next = hi;
    }
    if next != worker.1 {
        return Err("incomplete P3 worker coverage".into());
    }
    Ok((master, worker))
}

fn p3_inject_stale(frame: u64) -> Result<bool> {
    static AT: std::sync::OnceLock<Result<Option<u64>>> = std::sync::OnceLock::new();
    let at = AT.get_or_init(|| {
        let Some(value) = std::env::var_os("SB4_P3_INJECT_STALE") else { return Ok(None) };
        value.to_str().and_then(|v| v.parse::<u64>().ok()).filter(|&v| v > 0).map(Some)
            .ok_or_else(|| "SB4_P3_INJECT_STALE must be a positive trace frame".to_owned())
    });
    match at {
        Ok(n) => Ok(*n == Some(frame)),
        Err(msg) => Err(msg.clone()),
    }
}

#[cfg(test)]
mod p3_dispatch_tests {
    use super::*;

    #[test]
    fn normal_reverse_and_bad_segments() {
        let bands = [(5, 6), (6, 8), (8, 11), (11, 13)];
        assert_eq!(p3_validate_bands(13, 5, false, &bands).unwrap(), ((0, 5), (5, 13)));
        assert_eq!(p3_validate_bands(13, 5, true, &[(0, 3), (3, 5)]).unwrap(), ((5, 13), (0, 5)));
        assert!(p3_validate_bands(13, 5, true, &bands).is_err());
        assert!(p3_validate_bands(13, 5, false, &[(5, 9), (8, 13)]).is_err());
        assert!(p3_validate_bands(13, 5, false, &[(5, 9), (10, 13)]).is_err());
        assert!(p3_validate_bands(13, 5, false, &[(5, 12)]).is_err());
        assert!(p3_validate_bands(1, 0, false, &[(0, 1)]).is_err());
    }
}
