// Only CPU data derived from a draw's Frame and Blend crosses this boundary.
// In particular, records with arena indices, material slots, samplers and
// Vulkan images are constructed independently by each renderer.
#[derive(Default,PartialEq,Eq)]
struct P61Analysis {
    found: Vec<(usize, usize, [u32;8], bool, bool)>,
    main: Option<[u32;8]>,
    sizes: [usize;trace::PARTS],
    camera_count: usize,
    left: [u32;8],
    shapes: [u32;5],
    mirrors: Vec<usize>,
    left_blends: Vec<((u32,u32),u32)>,
    left_copies: Vec<usize>,
    reflect_only: Vec<usize>,
    unplaced: u32,
    shadows: Vec<usize>,
    player: Option<(u32,Vec<usize>)>,
    told_by: FastMap<(u32,u32),u32>,
    placing_by: FastMap<(u32,u32,u32),u64>,
    far_by: FastMap<(u32,u32),u64>,
}

impl P61Analysis {
    // On selected audit frames recompute every cached pure value from its
    // original register offsets using the primary's own Blend accessors.
    fn matches_reference(&self, mut reference:Self, consts:&[u32], blended:Option<&dyn Blend>) -> bool {
        for &(lights,xf_regs) in self.told_by.keys() {
            let b = Blocks { lights,xf_regs,..Blocks::default() };
            reference.told_by.insert((lights,xf_regs),told_lights(&b,consts,blended,lights_with_camera()));
        }
        for &(xf_regs,matrices,post) in self.placing_by.keys() {
            let b = Blocks { xf_regs,matrices,post,..Blocks::default() };
            reference.placing_by.insert((xf_regs,matrices,post),texture_placing(&b,consts,blended));
        }
        for &(lights,xf_regs) in self.far_by.keys() {
            let b = Blocks { lights,xf_regs,..Blocks::default() };
            reference.far_by.insert((lights,xf_regs),far_lights(&b,consts,blended));
        }
        self == &reference
    }
}

fn p61_audit_scene(frame:u64) -> Result<bool> {
    static SELECTED:std::sync::OnceLock<Result<Vec<u64>>> = std::sync::OnceLock::new();
    let frames = SELECTED.get_or_init(|| {
        let Some(list) = std::env::var_os("SB4_P2_FRAMES") else { return Ok(Vec::new()) };
        let list = list.to_str().ok_or("P6.1 invalid audit selection")?;
        if list.trim().is_empty() { return Ok(Vec::new()); }
        list.split(',').map(|s|s.trim().parse::<u64>()
            .map_err(|_|format!("P6.1 invalid audit frame {s}"))).collect()
    });
    frames.as_ref().map(|list|list.contains(&frame)).map_err(Clone::clone)
}

// Pointer identities are compared only within one nested p3_pair invocation.
// No pointer is retained across draws or converted back to a reference.
#[derive(Clone, Copy, Default, PartialEq, Eq)]
struct P61SceneKey {
    draw: u64,
    game: u64,
    frame: usize,
    blend: Option<usize>,
    blocks: Option<(usize,usize)>,
    before: Option<usize>,
    resources: u64,
    cut: bool,
    repeat: Option<(u32,u32)>,
}

fn p61_blend_id(blended:Option<&dyn Blend>) -> Option<usize> {
    blended.map(|b| b as *const dyn Blend as *const () as usize)
}

struct P61Saved {
    key: P61SceneKey,
    // The logical copy IDs at classification time, before worker raster can
    // change them. Compare the sets themselves, including deletions.
    copies: FastSet<u64>,
    analysis: P61Analysis,
}

#[derive(Default)]
struct P61ScenePair {
    saved: Option<Box<P61Saved>>,
    worker_input: Option<usize>,
    worker: bool,
    primary: bool,
    builds: u32,
    reused: bool,
    audit: bool,
    checked: bool,
    candidates: usize,
    lights: usize,
    placements: usize,
    far: usize,
}

impl P61ScenePair {
    fn consume(&mut self, key:P61SceneKey, copies:&FastSet<u64>) -> Option<P61Analysis> {
        let prior = self.saved.take()?;
        if prior.key != key || prior.copies != *copies { return None; }
        self.reused = true;
        let a = prior.analysis;
        self.lights = a.told_by.len();
        self.placements = a.placing_by.len();
        self.far = a.far_by.len();
        Some(a)
    }

    fn report(self, game:u64, draw:u64, commands:usize, traced:bool) {
        crate::p66_emit!("[p61-scene] game_frame={game} draw={draw} commands={commands} worker={} primary={} builds={} reused={} fallback={} candidates={} lights={} placements={} far={} traced={} audit={} checked={}",
            self.worker as u8,self.primary as u8,self.builds,self.reused as u8,
            (self.primary && !self.reused) as u8,self.candidates,self.lights,self.placements,self.far,
            traced as u8,self.audit as u8,self.checked as u8);
    }
}

#[cfg(test)]
mod p61_scene_tests {
    use super::*;

    fn populated(key:P61SceneKey) -> P61ScenePair {
        let mut a = P61Analysis::default();
        a.told_by.insert((1,2),9);
        a.placing_by.insert((2,3,4),11);
        a.far_by.insert((5,6),12);
        let copies = [8u64,9].into_iter().collect();
        P61ScenePair { worker:true, saved:Some(Box::new(P61Saved {key,copies,analysis:a})), ..Default::default() }
    }

    #[test]
    fn single_consumer_even_when_no_camera() {
        let key = P61SceneKey::default();
        let mut pair = populated(key);
        let copies = [9u64,8].into_iter().collect();
        let first = pair.consume(key,&copies).unwrap();
        assert!(first.main.is_none());
        assert_eq!(first.told_by[&(1,2)],9);
        assert_eq!((pair.lights,pair.placements,pair.far),(1,1,1));
        assert!(pair.consume(key,&copies).is_none());
        assert!(P61ScenePair::default().consume(key,&copies).is_none());
    }

    #[test]
    fn mismatches_discard_without_reuse() {
        let key = P61SceneKey::default();
        let copies = [8u64,9].into_iter().collect();
        for other in [
            P61SceneKey {draw:1,..key},P61SceneKey {game:1,..key},P61SceneKey {frame:1,..key},
            P61SceneKey {blend:Some(1),..key},P61SceneKey {blocks:Some((3,4)),..key},
            P61SceneKey {before:Some(1),..key},P61SceneKey {resources:9,..key},
            P61SceneKey {cut:true,..key},P61SceneKey {repeat:Some((0,0)),..key},
        ] {
            let mut pair = populated(key);
            assert!(pair.consume(other,&copies).is_none());
            assert!(!pair.reused && pair.saved.is_none());
            assert!(pair.consume(key,&copies).is_none());
        }
        let mut pair = populated(key);
        let different = [8u64,10].into_iter().collect();
        assert!(pair.consume(key,&different).is_none());
        assert!(pair.saved.is_none() && !pair.reused);
    }

    #[test]
    fn independent_reference_checks_caches_and_camera() {
        let mut a = P61Analysis::default();
        let b = Blocks::default();
        let words = vec![0u32;1024];
        let key = (b.lights,b.xf_regs);
        a.far_by.insert(key,far_lights(&b,&words,None));
        a.placing_by.insert((b.xf_regs,b.matrices,b.post),texture_placing(&b,&words,None));
        assert!(a.matches_reference(P61Analysis::default(),&words,None));
        *a.far_by.get_mut(&key).unwrap() ^= 1;
        assert!(!a.matches_reference(P61Analysis::default(),&words,None));
        *a.far_by.get_mut(&key).unwrap() ^= 1;
        a.main = Some([0;8]);
        assert!(!a.matches_reference(P61Analysis::default(),&words,None));
    }
}
