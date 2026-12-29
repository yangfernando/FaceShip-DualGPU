// Streamline DLSSGOptions v5 supports a fixed number of inserted images.
// The DLSSGState limit counts the extra images, not the application image.
fn p5_generated_frames(requested:u32,limit:u32)->Result<u32,String> {
    if !(2..=4).contains(&requested) || requested-1>limit {
        return Err(format!("unsupported fixed DLSS-G multiplier {requested}, driver permits {limit} generated frames"));
    }
    Ok(requested-1)
}

#[cfg(test)]
mod p5_generation_tests {
    use super::*;
    #[test]
    fn limits_are_generated_frames_per_application_frame() {
        for requested in 0..=5 {
            for limit in 0..=4 {
                let result=p5_generated_frames(requested,limit);
                assert_eq!(result.is_ok(),(2..=4).contains(&requested) && requested<=limit+1);
                if let Ok(count)=result {assert_eq!(count+1,requested);}
            }
        }
    }
}
