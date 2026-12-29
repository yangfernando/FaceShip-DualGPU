                if n == 0 && local {
                    if options.guides || options.debug != 0 || !matches!(options.rate,1|2) {
                        return Err("unsupported local first-hit settings".into());
                    }
                    let r = local_geometry.ok_or("local first-hit geometry missing")?;
                    let rate = options.rate;
                    d.cmd_bind_pipeline(cmd, vk::PipelineBindPoint::COMPUTE, pipeline);
                    d.cmd_push_constants(cmd, self.layout, vk::ShaderStageFlags::COMPUTE,
                        std::mem::offset_of!(Constants,corners) as u32, &p2_bounds(r.lo,r.hi));
                    for (sparse,w,h) in [(0u32,extent.width.div_ceil(rate),r.hi-r.lo),
                                         (1,(extent.width+4)/8,(rows+4)/8)] {
                        if w==0 || h==0 || (sparse==1 && r.sparse==0) {continue;}
                        let mode = sparse | (u32::from(local_audit) << 1);
                        d.cmd_push_constants(cmd, self.layout, vk::ShaderStageFlags::COMPUTE,
                            std::mem::offset_of!(Constants,paths) as u32, &mode.to_ne_bytes());
                        d.cmd_dispatch(cmd,w.div_ceil(8),h.div_ceil(8),1);
                        memory_barrier(compute_to_compute);
                    }
                    push(self.layout, constant_bytes);
                    mark(6);
                    continue;
                }
                if n == 1 && local {
                    mark(7);
                    continue;
                }
                if n == 2 && let Some(audit) = self.local_audits[f].as_ref() {
                    audit.copy(d,cmd,self.openness.buffer,met_buffer,layer_at);
                }
