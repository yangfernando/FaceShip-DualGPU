            let local = p3_worker && local_worker(gpu);
            let local_audit = p3_active && (p2_selected(scene.p2_game_frame)? ||
                p4_index.is_some_and(|(block, draw)| p4_audit(block, draw, false)));
            let local_geometry = if p3_worker {
                let local_split = p2_split_row(rows.div_ceil(options.rate), p2_percent);
                let r = local_rows(extent.width, rows, options.rate, constants.phase,
                                   local_split, crate::p3_bridge::reverse());
                let full = extent.width * rows;
                let dense = if local {r.dense} else {full};
                let sparse = if local {r.sparse} else {0};
                eprintln!("[p4-local] trace_frame={} game_frame={} worker=1 pci={} enabled={} width={} rows={rows} rate={} phase={} lo={} hi={} dense={dense} sparse={sparse} stats={} primary={} full={full} direct_stores={} layer={} exports={} bytes={}",
                    self.frame,scene.p2_game_frame,gpu.p2_pci,local as u8,extent.width,
                    options.rate,constants.phase,r.lo,r.hi,r.stats,dense+sparse,
                    if local {0} else {full},u8::from(!local && scene.parts[SEE_THROUGH]>0),
                    r.exports,u64::from(r.exports)*16);
                Some(r)
            } else {None};
            if local_audit {
                let host = gpu.create_host_buffer(48,vk::BufferUsageFlags::TRANSFER_DST)?;
                self.local_audits[f] = Some(LocalAudit {
                    host, trace:self.frame, game:scene.p2_game_frame,
                    rows:local_geometry.filter(|_|local),
                });
                if local {
                    // This scratch header belongs exclusively to the skipped layer work.
                    memory_barrier(everything);
                    d.cmd_fill_buffer(cmd,met_buffer,layer_at,16,0);
                    memory_barrier(everything);
                }
            }
