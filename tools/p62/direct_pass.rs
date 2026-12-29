                if n == 0 && p62_active {
                    if p62_audit {
                        memory_barrier(everything);
                        // Words 4..7 are reserved by the layer work header. The layer pass
                        // writes words 0..3, and variable-sized data starts at word 16.
                        d.cmd_fill_buffer(cmd,met_buffer,layer_at+16,16,0);
                        if !p3_worker {
                            // Reference uses the original direct code and the whole Met
                            // image. Compute its bounce here, before replacing remote rows
                            // with first-hit-only data for the real partition.
                            d.cmd_bind_pipeline(cmd,vk::PipelineBindPoint::COMPUTE,direct);
                            d.cmd_dispatch(cmd,extent.width.div_ceil(8),rows.div_ceil(8),1);
                            memory_barrier(compute_to_compute);
                            d.cmd_bind_pipeline(cmd,vk::PipelineBindPoint::COMPUTE,bounce);
                            d.cmd_push_constants(cmd,self.layout,vk::ShaderStageFlags::COMPUTE,
                                std::mem::offset_of!(Constants,corners) as u32,&[0;4]);
                            d.cmd_dispatch(cmd,extent.width.div_ceil(8),rows.div_ceil(8),1);
                            memory_barrier(compute_to_compute);
                            let rb = self.p2_readback[f].as_mut().ok_or("missing P6.2 reference storage")?;
                            rb.copy(d,cmd,targets,p2_split_row(rows,p2_percent),Some([
                                met_buffer,emits_info[0].buffer,gathered_info[0].buffer,self.openness.buffer,
                            ]));
                            // P62_REFERENCE_DIRECT
                            memory_barrier(everything);
                            // Undo only the original direct statistics. cs_sky ran once;
                            // open, known, roofed and all other history must be retained.
                            for offset in [0u64,16] {
                                d.cmd_fill_buffer(cmd,self.openness.buffer,offset,8,0);
                            }
                            for image in [targets.shade.image,targets.highlight.image,
                                          targets.guide[(self.frame & 1) as usize].image,targets.motion.image] {
                                d.cmd_clear_color_image(cmd,image,vk::ImageLayout::GENERAL,
                                    &vk::ClearColorValue {float32:[-65504.0;4]},&[whole]);
                            }
                        }
                        d.cmd_clear_color_image(cmd,targets.direct.image,vk::ImageLayout::GENERAL,
                            &vk::ClearColorValue {float32:[-65504.0;4]},&[whole]);
                        memory_barrier(everything);
                    }
                    if !p3_worker {
                        d.cmd_bind_pipeline(cmd,vk::PipelineBindPoint::COMPUTE,direct);
                        d.cmd_push_constants(cmd,self.layout,vk::ShaderStageFlags::COMPUTE,
                            std::mem::offset_of!(Constants,corners) as u32,&p2_bounds(p62_lo,p62_hi));
                        d.cmd_push_constants(cmd,self.layout,vk::ShaderStageFlags::COMPUTE,
                            std::mem::offset_of!(Constants,paths) as u32,&p62_flags.to_ne_bytes());
                        d.cmd_dispatch(cmd,extent.width.div_ceil(8),rows.div_ceil(8),1);
                        memory_barrier(compute_to_compute);
                        push(self.layout,constant_bytes);
                        mark(6);
                        continue;
                    }
                }
