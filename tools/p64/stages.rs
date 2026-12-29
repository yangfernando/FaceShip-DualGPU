        if !p63_requested() || !p64_enabled()
           || std::env::var("SB4_LOCAL_WORKER").as_deref()!=Ok("1") {
            return Err("P6.4 comparison needs local worker and native early transfer".into());
        }
        let parse_split=|key:&str| std::env::var(key).ok().and_then(|s|s.parse::<u32>().ok())
            .filter(|n|(1..=99).contains(n)).ok_or_else(||format!("invalid {key}"));
        let base=parse_split("SB4_P2_SPLIT")?;
        let seed=parse_split("SB4_P64_START")?;
        let mut order=[
            ("fixed",base,P64_FIXED),
            ("legacy",base,P64_LEGACY),
            ("offset",seed,P64_ADAPTIVE),
            ("adaptive",base,P64_ADAPTIVE),
        ];
        if std::env::var("SB4_P64_REORDER").as_deref()==Ok("1") {
            order.reverse();
        }
        let game=config.frame;
        let stages=order.len()+1;
        let resources=self.p2_resources;
        self.p4_drain()?;
        self.p41_queries()?;
        eprintln!("[p41-begin] game_frame={game} stages={stages}");
        for (index,&(name,split,mode)) in order.iter().enumerate() {
            p63_stage(Some((split,true,true)));
            p64_stage(mode);
            eprintln!("[p64-stage] index={index} split={split} dual=1 name={name}");
            self.p41_measure(frame,blended,config,index,2,2)?;
        }
        if self.p2_child.is_none() || self.gpu.p3_bridge.is_none() {
            return Err("P6.4 device pair missing".into());
        }
        let worker=self.p2_child.take();
        let bridge=self.gpu.p3_bridge.take();
        let counts=(self.p2_draws,self.p2_traces);
        p63_stage(Some((base,false,false)));
        p64_stage(P64_FIXED);
        let index=order.len();
        eprintln!("[p64-stage] index={index} split={base} dual=0 name=single");
        let single=self.p41_measure(frame,blended,config,index,0,1);
        self.gpu.p3_bridge=bridge;
        self.p2_child=worker;
        single?;
        if counts!=(self.p2_draws,self.p2_traces) || self.p2_resources!=resources {
            return Err("P6.4 resource or device drift".into());
        }
        eprintln!("[p41-complete] game_frame={game} stages={stages}");
        Ok(())
    }
