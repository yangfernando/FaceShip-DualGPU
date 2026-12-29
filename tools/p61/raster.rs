// All three attachments are initially live over the WHOLE EFB, including
// lines outside the displayed picture. The next frame is never predicted.
// The only operation that kills liveness is an explicit later clear of
// the corresponding channel. Draw coverage is never assumed to be opaque.
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
struct P61Rect(i32,i32,i32,i32);

impl P61Rect {
    // At scale >=1 the extra edge covers the fraction rounded up by efb_extent.
    const ALL: Self = Self(0,0,EFB_WIDTH as i32+1,EFB_HEIGHT as i32+1);

    fn rect(self) -> Rect {
        Rect{x:self.0,y:self.1,width:self.2-self.0,height:self.3-self.1}
    }

    fn from_rect(r: Rect) -> Option<Self> {
        Self::ALL.intersection(Self(r.x,r.y,r.x.saturating_add(r.width),r.y.saturating_add(r.height)))
    }

    fn intersection(self,b:Self) -> Option<Self> {
        let c = Self(self.0.max(b.0),self.1.max(b.1),self.2.min(b.2),self.3.min(b.3));
        (c.0<c.2 && c.1<c.3).then_some(c)
    }

    fn bounds(self,b:Self) -> Self {
        Self(self.0.min(b.0),self.1.min(b.1),self.2.max(b.2),self.3.max(b.3))
    }
}

// Native edges use the same monotone round-and-clamp as both Vulkan
// scissors and clears. Keeping rectangular supersets is always safe.
struct P61Live(Vec<P61Rect>);

impl P61Live {
    fn add(&mut self, r:P61Rect) {
        if self.0.iter().any(|a| a.intersection(r)==Some(r)) {return;}
        self.0.retain(|a|a.intersection(r)!=Some(*a));
        if self.0.len()>=12 {
            let merged=self.0.drain(..).fold(r,P61Rect::bounds);
            self.0.push(merged);
        } else {
            self.0.push(r);
        }
    }

    fn clear(&mut self, rect:P61Rect) {
        for r in std::mem::take(&mut self.0) {
            if let Some(c) = r.intersection(rect) {
                for piece in [
                    P61Rect(r.0,r.1,r.2,c.1), P61Rect(r.0,c.3,r.2,r.3),
                    P61Rect(r.0,c.1,c.0,c.3), P61Rect(c.2,c.1,r.2,c.3)
                ] {
                    if piece.0<piece.2 && piece.1<piece.3 {self.add(piece);}
                }
            } else {self.add(r);}
        }
    }
}

#[derive(Default)]
struct P61Raster {
    eligible: bool,
    clip: Vec<Option<Rect>>,
    total:u32,
    baseline:u32,
    clipped:u32,
    no_write:u32,
    copies:usize,
    reads:usize,
    depth_copies:u32,
    clears:u32,
    presents:u32,
    before:u64,
    after:u64,
}

impl P61Raster {
    // One forward count replaces the two end-of-pass scans in the common
    // no-clear case. Neither the per-command arrays nor live sets are built.
    fn count(frame:&Frame,eligible:bool)->Self {
        let mut p=Self {eligible,..Default::default()};
        for command in &frame.commands {
            match command {
                Command::Draw(_) => p.total += 1,
                Command::Clear(_) => p.clears += 1,
                Command::ReadCopy(_) => p.reads += 1,
                Command::CopyToTexture(c) => {
                    p.copies += 1;
                    p.depth_copies += u32::from(c.depth);
                }
                Command::Present{..} => p.presents += 1,
            }
        }
        p
    }

    fn no_effect(draw:&Draw,traced:Traced)->bool {
        if matches!(traced,Traced::Hidden | Traced::Faded(_)) {return false;}
        let s=&draw.state;
        // These are the dynamic state bits in Renderer::draw. Depth writes
        // require the test to be enabled. Cull mode never applies to lines.
        let never = s.depth & 15 == 1;
        let culled = draw.topology == Topology::Triangles && s.cull == 3;
        let masked = s.blend & (3<<3) == 0 && s.depth & 17 != 17;
        never || culled || masked
    }

    fn plan(frame:&Frame,traced:&[Traced],scale:[f32;2],extent:vk::Extent2D,
            eligible:bool,dead:&mut Vec<bool>)->Self {
        let full = scaled_rect(P61Rect::ALL.rect(),scale,extent);
        let eligible = eligible && full.is_some_and(|r| r.extent==extent);
        let mut out = Self {
            eligible,baseline:dead.iter().filter(|v|**v).count() as u32,
            ..Default::default()
        };
        if eligible {
            dead.resize(frame.commands.len(),false);
            out.clip.resize(frame.commands.len(),None);
        }
        let area = |r:Rect| scaled_rect(r,scale,extent)
            .map_or(0,|s|u64::from(s.extent.width)*u64::from(s.extent.height));
        let mut live = [();3].map(|_|P61Live(vec![P61Rect::ALL]));
        for (i,c) in frame.commands.iter().enumerate().rev() {
            match c {
                Command::Present{..} => out.presents+=1,
                Command::ReadCopy(_) => {
                    out.reads+=1;
                    // A worker normally has no guest readbacks. Be conservative.
                    for l in &mut live {l.add(P61Rect::ALL);}
                }
                Command::CopyToTexture(copy) => {
                    out.copies+=1;
                    out.depth_copies+=u32::from(copy.depth);
                    // Retain every texel on the selected attachment, including
                    // any sampler/filter halo outside the logical source rect.
                    // fs_copy_color forces alpha to 1 if !copy.alpha.
                    if copy.depth {
                        live[2].add(P61Rect::ALL);
                    } else {
                        live[0].add(P61Rect::ALL);
                        if copy.alpha {live[1].add(P61Rect::ALL);}
                    }
                }
                Command::Clear(clear) => {
                    out.clears+=1;
                    if !eligible {continue;}
                    if let Some(mut region) = P61Rect::from_rect(clear.rect)
                        && let Some(scaled) = scaled_rect(clear.rect,scale,extent)
                    {
                        // Extend only past a clamped physical edge. This avoids
                        // mistaking an unshown EFB line for a discarded line.
                        if scaled.offset.x as u32+scaled.extent.width==extent.width {
                            region.2=P61Rect::ALL.2;
                        }
                        if scaled.offset.y as u32+scaled.extent.height==extent.height {
                            region.3=P61Rect::ALL.3;
                        }
                        let writes = [clear.clear_color,clear.clear_alpha,clear.depth.is_some()];
                        for (l,write) in live.iter_mut().zip(writes) {
                            if write {l.clear(region);}
                        }
                    }
                }
                Command::Draw(draw) => {
                    out.total+=1;
                    if !eligible {continue;}
                    let state=&draw.state;
                    let before=area(state.scissor);
                    out.before+=before;
                    if dead[i] {continue;}
                    let fade=matches!(traced.get(i),Some(Traced::Faded(_)));
                    let writes=[state.blend&8!=0, state.blend&16!=0 || fade,
                                state.depth&17==17];
                    if !writes.iter().any(|v|*v) || before==0 || draw.index_count==0 {
                        dead[i]=true;
                        out.no_write+=1;
                        continue;
                    }
                    let Some(scissor) = P61Rect::from_rect(state.scissor) else {
                        dead[i]=true;
                        out.no_write+=1;
                        continue;
                    };
                    let retained = live.iter().zip(writes).filter(|(_,write)|*write)
                        .flat_map(|(l,_)|l.0.iter())
                        .filter_map(|r|r.intersection(scissor))
                        .filter(|r|area(r.rect())>0)
                        .reduce(P61Rect::bounds);
                    let Some(kept)=retained else {
                        dead[i]=true;
                        continue;
                    };
                    let after=area(kept.rect());
                    out.after+=after;
                    if after<before {
                        out.clip[i]=Some(kept.rect());
                        out.clipped+=1;
                    }
                    // Depth tests can influence any retained color/alpha
                    // output. Blending can consume the destination alpha.
                    // Inputs to later texture sampling are made live at the
                    // copy command, never assumed independent of earlier draws.
                    if state.depth&1!=0 {live[2].add(kept);}
                    if (writes[0] || writes[1]) && (state.blend&3!=0 || fade) {
                        live[0].add(kept);
                        live[1].add(kept);
                    }
                }
            }
        }
        out
    }

    fn log(&self,game:u64,draw:u64,slot:usize,omitted:u32,copies:usize) {
        crate::p66_emit!(
            "[p61-raster] game_frame={game} draw={draw} slot={slot} worker=1 eligible={} total={} kept={} omitted={omitted} baseline={} extra={} clipped={} no_write={} cleared={} copies={copies} depth_copies={} clears={} presents={} area_before={} area_after={}",
            self.eligible as u8,self.total,self.total-omitted,self.baseline,omitted-self.baseline,
            self.clipped,self.no_write,omitted-self.no_write,self.depth_copies,self.clears,self.presents,
            self.before,self.after
        );
    }
}

#[cfg(test)]
mod p61_raster_tests {
    use super::*;

    fn rect(y:i32,h:i32) -> Rect {Rect{x:0,y,width:640,height:h}}
    fn draw(r:Rect,blend:u32,depth:u32)->Command {
        Command::Draw(Draw {
            source:0,topology:Topology::Triangles,first_index:0,index_count:3,
            blocks:Blocks::default(),state:RenderState{scissor:r,blend,depth,..RenderState::default()},
            textures:[TextureBinding::default();8],geometry:0,six_bits:false,
        })
    }
    fn clear(r:Rect,color:bool,alpha:bool,depth:bool)->Command {
        Command::Clear(sb4_gx::frame::Clear {
            rect:r,color:[0;4],clear_color:color,clear_alpha:alpha,depth:depth.then_some(1.0),
        })
    }
    fn copy(r:Rect,depth:bool)->Command {
        Command::CopyToTexture(TextureCopy {
            id:1,source:r,format:copy_format::RGBA8,half:false,intensity:false,
            depth,alpha:true,width:640,height:456,filter:CopyFilter::default(),detail:CopyDetail::Internal,
        })
    }
    fn plan(commands:Vec<Command>,traced:&[Traced])->(P61Raster,Vec<bool>) {
        let mut frame=Frame::default();
        frame.commands=commands;
        let scale=[1.5,2.0];
        let extent=efb_extent(scale);
        let mut dead=local_dead_draws(&frame,scale,extent);
        (P61Raster::plan(&frame,traced,scale,extent,true,&mut dead),dead)
    }
    #[test]
    fn cross_frame_tail_survives_partial_color_and_depth_clear() {
        let r=rect(0,456);
        let (p,d)=plan(vec![draw(rect(0,528),8,17),draw(r,16,0),draw(r,8,17),
                           clear(r,true,false,true),draw(r,8,0)],&[]);
        assert_eq!(p.clip[0],Some(rect(456,72)));
        assert_eq!(d,[false,false,true,false,false]);
        assert_eq!(p.clipped,1);
        assert!(p.after<p.before);
    }
    #[test]
    fn observe_only_the_copied_attachment_and_keep_test_inputs() {
        let r=rect(0,456);
        let (_,d)=plan(vec![draw(r,8,0),copy(r,true),clear(r,true,false,false)],&[]);
        assert!(d[0]);
        let (_,d)=plan(vec![draw(r,8,0),copy(r,false),clear(r,true,false,false)],&[]);
        assert!(!d[0]);
        let (_,d)=plan(vec![draw(r,0,17),draw(r,8,1),copy(r,false),clear(r,true,true,true)],&[]);
        assert!(!d[0] && !d[1]);
        let (_,d)=plan(vec![draw(r,16,0),draw(r,9,0),clear(r,false,true,false)],&[]);
        assert!(!d[0]);
    }
    #[test]
    fn no_write_and_shadow_alpha_are_distinct() {
        let r=rect(0,456);
        let (p,d)=plan(vec![draw(r,0,0),draw(r,8,0),clear(r,true,false,false)],
                       &[Traced::No,Traced::Faded(1)]);
        assert_eq!(d,[true,false,false]);
        assert_eq!(p.no_write,1);
    }
    #[test]
    fn fragmented_live_sets_never_discard_an_uncovered_pixel() {
        let mut live=P61Live(vec![P61Rect(0,0,64,16)]);
        for i in 0..24 {live.clear(P61Rect(2*i+1,0,2*i+2,16));}
        assert!(live.0.len()<=12);
        for x in (0..64).step_by(2) {
            let pixel=P61Rect(x,0,x+1,1);
            assert!(live.0.iter().any(|r|r.intersection(pixel).is_some()));
        }
    }

    #[test]
    fn no_clear_keeps_state_and_skips_only_proven_empty_draws() {
        let r=rect(0,456);
        let Command::Draw(mut d)=draw(r,8,1) else {unreachable!()};
        assert!(P61Raster::no_effect(&d, Traced::No)); // NEVER
        d.state.depth=0;
        assert!(!P61Raster::no_effect(&d, Traced::No));
        d.state.cull=3;
        assert!(P61Raster::no_effect(&d, Traced::No));
        d.topology=Topology::Lines;
        assert!(!P61Raster::no_effect(&d, Traced::No));
        d.state.blend=0;
        for traced in [Traced::Hidden,Traced::Faded(1)] {
            assert!(!P61Raster::no_effect(&d,traced));
        }
        assert!(P61Raster::no_effect(&d,Traced::No));
        d.state.depth=31;
        assert!(!P61Raster::no_effect(&d,Traced::No)); // ALWAYS + depth write
        let mut frame=Frame::default();
        frame.commands=vec![Command::Draw(d),copy(r,true),copy(r,false)];
        let p=P61Raster::count(&frame,true);
        assert_eq!((p.total,p.copies,p.depth_copies,p.clears),(1,2,1,0));
        assert!(p.clip.is_empty() && p.before==0 && p.after==0);
    }
}
