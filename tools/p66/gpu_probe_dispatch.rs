                        // Only the frozen non-audit primary can enter this branch. All
                        // three probes use exactly the same pipeline and descriptor set.
                        if p66_probe != 0 {
                            let pool = p66_pool.ok_or("P6.6 missing direct query pool")?;
                            let first = p66_pair(f);
                            let (lo,hi) = if p66_probe == 2 { (0,rows) } else { (p62_lo,p62_hi) };
                            let flags = constants.flags | if p66_probe == 3 { 2048u32 << 8 } else { 0 };
                            d.cmd_reset_query_pool(cmd,pool,first,2);
                            for (offset,word) in [
                                (std::mem::offset_of!(Constants,corners),p2_bounds(lo,hi)),
                                (std::mem::offset_of!(Constants,paths),p62_flags.to_ne_bytes()),
                                (std::mem::offset_of!(Constants,flags),flags.to_ne_bytes()),
                            ] {
                                d.cmd_push_constants(cmd,self.layout,vk::ShaderStageFlags::COMPUTE,
                                                     offset as u32,&word);
                            }
                            d.cmd_write_timestamp2(cmd,vk::PipelineStageFlags2::ALL_COMMANDS,pool,first);
                            d.cmd_dispatch(cmd,extent.width.div_ceil(8),rows.div_ceil(8),1);
                            memory_barrier(compute_to_compute);
                            d.cmd_write_timestamp2(cmd,vk::PipelineStageFlags2::ALL_COMMANDS,pool,first+1);
                            // cs_sky atomically exchanged these four counters to zero.
                            // Leave open, known, roofed and unused untouched. No audit
                            // writes to layer_work are enabled in these stages.
                            memory_barrier(everything);
                            for offset in [0u64,16] {
                                d.cmd_fill_buffer(cmd,self.openness.buffer,offset,8,0);
                            }
                            memory_barrier(everything);
                            // The real pass below overwrites Met and the primary outputs.
                            // As usual only the worker import writes the remote direct rows.
                            push(self.layout,constant_bytes);
                        }
