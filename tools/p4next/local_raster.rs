// Only skip draws whose entire scaled scissor is definitely overwritten by a
// later color + alpha + depth clear before any copy can observe those pixels.
// The final framebuffer can survive a frame boundary: never discard its tail.
fn local_dead_draws(frame:&Frame, scale:[f32;2], extent:vk::Extent2D) -> Vec<bool> {
    let mut discard = vec![false;frame.commands.len()];
    let mut replacement: Option<vk::Rect2D> = None;
    for (i,c) in frame.commands.iter().enumerate().rev() {
        match c {
            Command::CopyToTexture(_) | Command::ReadCopy(_) => replacement = None,
            Command::Clear(clear) if clear.clear_color && clear.clear_alpha && clear.depth.is_some() => {
                replacement = scaled_rect(clear.rect,scale,extent);
            }
            Command::Draw(draw) => {
                if let (Some(a),Some(b)) = (replacement,scaled_rect(draw.state.scissor,scale,extent)) {
                    let ends = |r:vk::Rect2D| (i64::from(r.offset.x)+i64::from(r.extent.width),
                                               i64::from(r.offset.y)+i64::from(r.extent.height));
                    discard[i] = a.offset.x<=b.offset.x && a.offset.y<=b.offset.y &&
                                 ends(a).0>=ends(b).0 && ends(a).1>=ends(b).1;
                }
            }
            _ => {}
        }
    }
    discard
}

#[cfg(test)]
mod local_raster_tests {
    use super::*;
    #[test]
    fn retain_copy_inputs_partial_clears_and_persistent_tail() {
        let rect=Rect{x:2,y:4,width:7,height:9};
        let draw=Command::Draw(Draw {
            source:0,topology:Topology::Triangles,first_index:0,index_count:3,
            blocks:Blocks::default(),state:RenderState{scissor:rect,..RenderState::default()},
            textures:[TextureBinding::default();8],geometry:0,six_bits:false,
        });
        let clear=sb4_gx::frame::Clear{rect,color:[0;4],clear_color:true,clear_alpha:true,depth:Some(1.0)};
        let copy=Command::CopyToTexture(TextureCopy {
            id:1,source:rect,format:copy_format::RGBA8,half:false,intensity:false,
            depth:false,alpha:true,width:7,height:9,filter:CopyFilter::default(),detail:CopyDetail::Internal,
        });
        let mut frame=Frame::default();
        frame.commands=vec![
            draw.clone(), copy.clone(), Command::Clear(clear),
            draw.clone(), Command::Clear(sb4_gx::frame::Clear{clear_alpha:false,..clear}), copy.clone(),
            draw.clone(), Command::Clear(sb4_gx::frame::Clear{depth:None,..clear}), copy.clone(),
            draw.clone(), Command::Clear(sb4_gx::frame::Clear{rect:Rect{width:5,..rect},..clear}), copy,
            draw.clone(), Command::Clear(clear), draw,
        ];
        let dead=local_dead_draws(&frame,[1.5,2.0],vk::Extent2D{width:640,height:528});
        assert_eq!(dead.iter().enumerate().filter_map(|(i,&skip)|skip.then_some(i)).collect::<Vec<_>>(),[12]);
    }
}
