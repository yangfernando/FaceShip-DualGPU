        if !p63_requested() || crate::p3_bridge::p44_enabled()
           || std::env::var("SB4_LOCAL_WORKER").as_deref()!=Ok("1") {
            return Err("P6.3 comparison requires local worker and a fixed partition".into());
        }
        let cuts=std::env::var("SB4_P63_CUTS").map_err(|_|"missing P6.3 cuts")?
            .split(',').map(|s|s.parse::<u32>().ok().filter(|x|(1..=99).contains(x))
                .ok_or("invalid P6.3 split")).collect::<std::result::Result<Vec<_>,_>>()?;
        if cuts.is_empty() || cuts.len()>8 {return Err("invalid number of splits".into());}
        let reverse=std::env::var("SB4_P63_REORDER").as_deref()==Ok("1");
        let game=config.frame;
        let stages=3*cuts.len();
        let resources=self.p2_resources;
        self.p4_drain()?;
        self.p41_queries()?;
        eprintln!("[p41-begin] game_frame={game} stages={stages}");
        for (i,&split) in cuts.iter().enumerate() {
            for j in 0..2 {
                let early=(j==1) ^ (i%2==1) ^ reverse;
                let index=2*i+j;
                p63_stage(Some((split,true,early)));
                eprintln!("[p63-stage] index={index} split={split} dual=1 early={}",early as u8);
                self.p41_measure(frame,blended,config,index,2,2)?;
            }
        }
        if self.p2_child.is_none() || self.gpu.p3_bridge.is_none() {
            return Err("P6.3 device pair missing".into());
        }
        let worker=self.p2_child.take();
        let bridge=self.gpu.p3_bridge.take();
        let counts=(self.p2_draws,self.p2_traces);
        let single=cuts.iter().enumerate().try_for_each(|(i,&split)| {
            let index=2*cuts.len()+i;
            p63_stage(Some((split,false,false)));
            eprintln!("[p63-stage] index={index} split={split} dual=0 early=0");
            self.p41_measure(frame,blended,config,index,0,1)
        });
        self.gpu.p3_bridge=bridge;
        self.p2_child=worker;
        single?;
        if counts!=(self.p2_draws,self.p2_traces) || self.p2_resources!=resources {
            return Err("P6.3 resource or device drift".into());
        }
        eprintln!("[p41-complete] game_frame={game} stages={stages}");
        Ok(())
    }
