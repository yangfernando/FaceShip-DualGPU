                    if n == 2 && p3_active {
                        use crate::p3_bridge as bridge;
                        let width = extent.width.div_ceil(rate);
                        let height = rows.div_ceil(rate);
                        let split = p2_split_row(height, p2_percent);
                        let flip = bridge::reverse();
                        let key = bridge::Key {
                            trace: self.frame, game: scene.p2_game_frame, resources: scene.p2_resources,
                            width, height, split, rate, phase: constants.phase,
                            paths: constants.paths, bounces: constants.bounces,
                        };
                        let bands = key.bands();
                        let ((master_lo, master_hi), (worker_lo, worker_hi)) =
                            p3_validate_bands(height, split, flip, &bands)?;
                        let audit = p2_selected(key.game)?;
                        let full = audit && !p3_worker;
                        let planes = [targets.around.image, targets.specular.image];
                        let clock = self.p2_split_timer.as_mut().ok_or("missing P3 timestamp pool")?;
                        let layout = self.layout;
                        // Pipeline, descriptor set and all 128 push-constant bytes belong
                        // to a command buffer, so every continuation must bind them again.
                        let dispatch_band = |cb: vk::CommandBuffer, lo: u32, hi: u32| {
                            d.cmd_bind_pipeline(cb, vk::PipelineBindPoint::COMPUTE, pipeline);
                            d.cmd_bind_descriptor_sets(cb, vk::PipelineBindPoint::COMPUTE, layout, 0, &[set], &[]);
                            d.cmd_push_constants(cb, layout, vk::ShaderStageFlags::COMPUTE, 0, constant_bytes);
                            d.cmd_push_constants(cb, layout, vk::ShaderStageFlags::COMPUTE,
                                std::mem::offset_of!(Constants, corners) as u32, &p2_bounds(lo, hi));
                            d.cmd_dispatch(cb, width.div_ceil(8), (hi-lo).div_ceil(8), 1);
                        };
                        if full {
                            // Reference uses the unpartitioned entry. No reference pass
                            // runs on the worker or on any non-audited draw.
                            d.cmd_push_constants(cmd, layout, vk::ShaderStageFlags::COMPUTE,
                                std::mem::offset_of!(Constants, corners) as u32, &[0; 4]);
                            d.cmd_dispatch(cmd, width.div_ceil(8), height.div_ceil(8), 1);
                            memory_barrier(compute_to_compute);
                            let rb = self.p2_readback[f].as_mut().ok_or("missing P3 audit capture")?;
                            rb.copy(d, cmd, targets, split, Some([
                                met_buffer, emits_info[0].buffer, gathered_info[0].buffer, self.openness.buffer,
                            ]));
                        }
                        if audit {
                            // Poison both local outputs. A hole in either the producer
                            // dispatch or the import remains detectable at the receiver.
                            memory_barrier(everything);
                            for image in planes {
                                d.cmd_clear_color_image(cmd, image, vk::ImageLayout::GENERAL,
                                    &vk::ClearColorValue { float32: [-65504.0; 4] }, &[whole]);
                            }
                            memory_barrier(everything);
                        }
                        d.cmd_reset_query_pool(cmd, clock.pool, f as u32 * 3, 3);
                        clock.mark(d, cmd, f, 0);
                        if p3_worker {
                            for (i, &(lo, hi)) in bands.iter().enumerate() {
                                dispatch_band(p3_cmd, lo, hi);
                                if i + 1 == bands.len() {
                                    clock.mark(d, p3_cmd, f, 1);
                                }
                                // export records the write->copy barrier and submits
                                // this producer's command before the next band is traced.
                                p3_cmd = bridge::export(gpu, f, key, i, p3_cmd, planes)?;
                                eprintln!("[p3-segment] trace_frame={} game_frame={} slot={f} index={i} lo={lo} hi={hi}",
                                    key.trace, key.game);
                            }
                        } else {
                            dispatch_band(cmd, master_lo, master_hi);
                            memory_barrier(compute_to_compute);
                            clock.mark(d, cmd, f, 1);
                            let mut received = key;
                            if p3_inject_stale(key.trace)? {
                                received.game ^= 1;
                                eprintln!("[p3-inject] stale trace_frame={} game_frame={} expected={}",key.trace,key.game,received.game);
                            }
                            p3_cmd = bridge::merge(gpu, f, received, cmd, planes)?;
                        }
                        // Neither the old mark() nor memory_barrier() closure can be
                        // used here. Both capture the original, now submitted, cmd.
                        d.cmd_pipeline_barrier2(p3_cmd, &vk::DependencyInfo::default().memory_barriers(&[everything]));
                        clock.mark(d, p3_cmd, f, 2);
                        clock.pending[f] = Some(P2Dispatch {
                            trace_frame: key.trace, game_frame: key.game, width, height,
                            split, rate, phase: key.phase, paths: key.paths, audit,
                        });
                        if full {
                            let rb = self.p2_readback[f].as_mut().ok_or("missing P3 merge capture")?;
                            rb.copy(d, p3_cmd, targets, split, None);
                        }
                        eprintln!("[p3-dispatch] worker={} pci={} game_frame={} trace_frame={} slot={f} trace_width={width} trace_height={height} split_y={split} master_lo={master_lo} master_hi={master_hi} worker_lo={worker_lo} worker_hi={worker_hi} paths={} rate={rate} phase={} bounces={} dispatches={} audit={} full={} flip={}",
                            p3_worker as u8, gpu.p2_pci, key.game, key.trace, key.paths, key.phase,
                            key.bounces, if p3_worker {bands.len()} else {1}, audit as u8, full as u8, flip as u8);
                        continue;
                    }
