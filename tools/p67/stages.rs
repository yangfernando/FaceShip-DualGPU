        if !p63_requested() || !p64_enabled() || !p67_requested()
           || std::env::var("SB4_LOCAL_WORKER").as_deref()!=Ok("1") {
            return Err("P6.7 requires native early transfer and local worker".into());
        }
        let base=std::env::var("SB4_P2_SPLIT").ok().and_then(|s|s.parse::<u32>().ok())
            .filter(|n|(1..=99).contains(n)).ok_or("invalid P6.7 split")?;
        let labels=std::env::var("SB4_P67_STAGES").map_err(|_|"missing P6.7 stages")?;
        let order:Vec<&str>=labels.split(',').collect();
        if order.is_empty() || order.len()>20 {return Err("invalid stage count".into());}
        let game=config.frame;
        let stages=order.len()+1;
        let resources=self.p2_resources;
        self.p4_drain()?;
        self.p41_queries()?;
        self.tracer.as_mut().ok_or("missing P6.7 tracer")?.p66_drain(&self.gpu)?;
        let w=self.p2_child.as_mut().ok_or("missing P6.7 worker")?;
        w.tracer.as_mut().ok_or("missing worker tracer")?.p66_drain(&w.gpu)?;
        eprintln!("[p41-begin] game_frame={game} stages={stages}");
        for (index,&name) in order.iter().enumerate() {
            let (adaptive,label)=name.strip_prefix('a').map_or((false,name),|s|(true,s));
            let (label,extra)=label.split_once('x').unwrap_or((label,"1"));
            let secondary=extra.parse::<u32>().ok().filter(|&n|matches!(n,1|2|4|8|16|32)).ok_or("bad bounce segments")?;
            let opaque=label.starts_with('o');
            let (compact,num)=if let Some(s)=label.strip_prefix('c').or_else(|| label.strip_prefix('o')) {(true,s)}
                else {(false,label.strip_prefix('s').ok_or("bad light mode")?)};
            let segments=num.parse::<u32>().ok().filter(|&n|matches!(n,1|2|4|8|16)).ok_or("bad direct segments")?;
            p63_stage(Some((base,true,true)));
            p64_stage(if adaptive {P64_ADAPTIVE} else {P64_FIXED});
            p67_stage(Some((segments,compact,secondary,opaque)));
            eprintln!("[p64-stage] index={index} split={base} dual=1 name={name}");
            self.p41_measure(frame,blended,config,index,2,2)?;
        }
        if self.p2_child.is_none() || self.gpu.p3_bridge.is_none() {
            return Err("P6.7 device pair missing".into());
        }
        let worker=self.p2_child.take();
        let bridge=self.gpu.p3_bridge.take();
        let counts=(self.p2_draws,self.p2_traces);
        p63_stage(Some((base,false,false)));
        p64_stage(P64_FIXED);
        p67_stage(Some((1,false,1,false)));
        let index=order.len();
        eprintln!("[p64-stage] index={index} split={base} dual=0 name=single");
        let single=self.p41_measure(frame,blended,config,index,0,1);
        self.gpu.p3_bridge=bridge;
        self.p2_child=worker;
        single?;
        if counts!=(self.p2_draws,self.p2_traces) || self.p2_resources!=resources {
            return Err("P6.7 resource or device drift".into());
        }
        eprintln!("[p41-complete] game_frame={game} stages={stages}");
        Ok(())
    }
