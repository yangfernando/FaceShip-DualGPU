                    if n != 2 {
                        d.cmd_dispatch(cmd, extent.width.div_ceil(8 * rate), rows.div_ceil(8 * rate), 1);
                    } else {
                        let p2_width = extent.width.div_ceil(rate);
                        let p2_height = rows.div_ceil(rate);
                        let p2_set_rows = |word: [u8; 4]| {
                            d.cmd_push_constants(cmd, self.layout, vk::ShaderStageFlags::COMPUTE,
                                                 std::mem::offset_of!(Constants, corners) as u32, &word);
                        };
                        if let Some(p2_timer) = self.p2_split_timer.as_mut() {
                            let p2_split = p2_split_row(p2_height, p2_percent);
                            let p2_audit = false; // P2_AUDIT_SELECT
                            if p2_audit {
                                p2_set_rows([0; 4]);
                                d.cmd_dispatch(cmd, p2_width.div_ceil(8), p2_height.div_ceil(8), 1);
                                memory_barrier(compute_to_compute);
                                // P2_READBACK_FULL
                                // Full-frame output is no longer needed. Poison both images so a
                                // missed write cannot be hidden behind its matching reference.
                                memory_barrier(everything);
                                let poison = vk::ClearColorValue { float32: [-65504.0; 4] };
                                for image in [targets.around.image, targets.specular.image] {
                                    d.cmd_clear_color_image(cmd, image, vk::ImageLayout::GENERAL, &poison, &[whole]);
                                }
                                memory_barrier(everything);
                            }
                            d.cmd_reset_query_pool(cmd, p2_timer.pool, f as u32 * 3, 3);
                            p2_timer.mark(d, cmd, f, 0);
                            for (i, (lo, hi)) in [(0, p2_split), (p2_split, p2_height)].into_iter().enumerate() {
                                if lo < hi {
                                    p2_set_rows(p2_bounds(lo, hi));
                                    d.cmd_dispatch(cmd, p2_width.div_ceil(8), (hi - lo).div_ceil(8), 1);
                                    // Serialise disjoint writes here for an isolated cost per band.
                                    memory_barrier(compute_to_compute);
                                }
                                p2_timer.mark(d, cmd, f, i as u32 + 1);
                            }
                            p2_timer.pending[f] = Some(P2Dispatch {
                                trace_frame: self.frame, game_frame: scene.p2_game_frame, paths: constants.paths,
                                width: p2_width, height: p2_height,
                                rate, phase: constants.phase, split: p2_split, audit: p2_audit,
                            });
                            if p2_audit {
                                // P2_READBACK_SPLIT
                            }
                        } else {
                            p2_set_rows([0; 4]);
                            d.cmd_dispatch(cmd, p2_width.div_ceil(8), p2_height.div_ceil(8), 1);
                        }
                        p2_set_rows(constants.corners.to_ne_bytes());
                    }
