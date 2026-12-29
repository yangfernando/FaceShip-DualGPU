        if !p63_requested() || !p64_enabled() || !p66_requested()
           || std::env::var("SB4_LOCAL_WORKER").as_deref()!=Ok("1") {
            return Err("P6.6 comparison needs local worker and native early transfer".into());
        }
        let base=std::env::var("SB4_P2_SPLIT").ok().and_then(|s|s.parse::<u32>().ok())
            .filter(|n|(1..=99).contains(n)).ok_or("invalid P6.6 split")?;
        let mut order=vec![
            ("plain",P64_FIXED,4u32),
            ("fixed",P64_FIXED,0),
            ("adaptive",P64_ADAPTIVE,0),
        ];
        if std::env::var("SB4_P66_PROBES").as_deref()==Ok("1") {
            order.extend([("reference",P64_FIXED,1),("hit_guide",P64_FIXED,2),("no_shadow",P64_FIXED,3)]);
        }
        if std::env::var("SB4_P64_REORDER").as_deref()==Ok("1") {
            order.reverse();
        }
        let game=config.frame;
        let stages=order.len()+2;
        let resources=self.p2_resources;
        self.p4_drain()?;
        self.p41_queries()?;
        self.tracer.as_mut().ok_or("missing P6.6 tracer")?.p66_drain(&self.gpu)?;
        let w=self.p2_child.as_mut().ok_or("missing P6.6 worker")?;
        w.tracer.as_mut().ok_or("missing P6.6 worker tracer")?.p66_drain(&w.gpu)?;
        eprintln!("[p41-begin] game_frame={game} stages={stages}");
        for (index,&(name,mode,probe)) in order.iter().enumerate() {
            p63_stage(Some((base,true,true)));
            p64_stage(mode);
            p66_stage(probe);
            eprintln!("[p64-stage] index={index} split={base} dual=1 name={name}");
            self.p41_measure(frame,blended,config,index,2,2)?;
        }
        if self.p2_child.is_none() || self.gpu.p3_bridge.is_none() {
            return Err("P6.6 device pair missing".into());
        }
        let worker=self.p2_child.take();
        let bridge=self.gpu.p3_bridge.take();
        let counts=(self.p2_draws,self.p2_traces);
        p63_stage(Some((base,false,false)));
        p64_stage(P64_FIXED);
        p66_stage(0);
        let index=order.len();
        eprintln!("[p64-stage] index={index} split={base} dual=0 name=single");
        let single=self.p41_measure(frame,blended,config,index,0,1).and_then(|()|{
            let next=index+1;
            eprintln!("[p64-stage] index={next} split=0 dual=0 name=whole");
            self.p41_measure(frame,blended,config,next,0,0)
        });
        self.gpu.p3_bridge=bridge;
        self.p2_child=worker;
        single?;
        if counts!=(self.p2_draws,self.p2_traces) || self.p2_resources!=resources {
            return Err("P6.6 resource or device drift".into());
        }
        eprintln!("[p41-complete] game_frame={game} stages={stages}");
        Ok(())
    }
