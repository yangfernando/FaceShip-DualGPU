fn p5_valid_profile(path: &std::path::Path) -> bool {
    path.is_absolute() && path.file_name() == Some(std::ffi::OsStr::new("mgpu.txt"))
}

fn p5_profile_path(host: &Host) -> Option<std::path::PathBuf> {
    host.running?;
    let path = std::path::PathBuf::from(std::env::var_os("SB4_P5_PROFILE")?);
    p5_valid_profile(&path).then_some(path)
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct P5Preferences {
    dual: bool,
    split: u8,
    adaptive: bool,
    paths: u8,
    bounces: u8,
}

impl P5Preferences {
    fn initial(get: impl Fn(&str) -> Option<String>) -> Self {
        let value = |key: &str, low, high| {
            get(key).and_then(|v| v.parse::<u8>().ok()).filter(|v| (low..=high).contains(v))
        };
        let dual = match get("SB4_P5_PREF_MODE").as_deref() {
            Some("single") => false,
            Some("mgpu") => true,
            _ => get("SB4_P3").as_deref() == Some("1"),
        };
        Self {
            dual,
            split: value("SB4_P5_PREF_SPLIT",1,99).or_else(||value("SB4_P2_SPLIT",1,99)).unwrap_or(56),
            adaptive: value("SB4_P5_PREF_ADAPTIVE",0,1).or_else(||value("SB4_ADAPTIVE",0,1)).unwrap_or(1) != 0,
            paths: value("SB4_PT_PATHS",1,8).unwrap_or(4),
            bounces: value("SB4_P4_BOUNCES",1,8).unwrap_or(4),
        }
    }

    fn encode(self) -> String {
        format!("mode={}\nsplit={}\nadaptive={}\npaths={}\nbounces={}\n",
                if self.dual {"mgpu"} else {"single"}, self.split,
                self.adaptive as u8, self.paths, self.bounces)
    }

    fn save(self, path: &std::path::Path) -> std::io::Result<()> {
        use std::{fs, io::Write, sync::atomic::{AtomicU64, Ordering}};
        static NEXT: AtomicU64 = AtomicU64::new(0);
        if !p5_valid_profile(path) || !(1..=99).contains(&self.split)
            || !(1..=8).contains(&self.paths) || !(1..=8).contains(&self.bounces) {
            return Err(std::io::Error::other("Invalid P5 profile path or values"));
        }
        let tmp = path.with_file_name(format!(".mgpu-{}-{}.tmp",std::process::id(),NEXT.fetch_add(1,Ordering::Relaxed)));
        let mut file = fs::File::create_new(&tmp)?;
        let written = file.write_all(self.encode().as_bytes()).and_then(|()|file.sync_all());
        drop(file);
        let saved = written.and_then(|()|fs::rename(&tmp,path));
        if saved.is_err() { let _ = fs::remove_file(&tmp); }
        saved
    }
}

#[derive(Clone)]
struct P5Menu {
    preferred: P5Preferences,
    running_dual: bool,
    fallback: bool,
    saved: Option<bool>,
}

fn p5_preferences(ui:&Ui, cx:&Cx, rows:&mut Rows, path:&std::path::Path) {
    let key=Id::new(("p5-profile",path));
    let mut state = ui.ctx().data(|d| d.get_temp::<P5Menu>(key)).unwrap_or_else(|| {
        let preferred=P5Preferences::initial(|name|std::env::var(name).ok());
        let running_dual=std::env::var("SB4_P3").as_deref()==Ok("1");
        P5Menu {preferred,running_dual,fallback:preferred.dual && !running_dual,saved:None}
    });
    let status = if state.fallback {
        "Running on one GPU. The second GPU was unavailable."
    } else if state.running_dual {
        "Path tracing is running on two GPUs."
    } else {
        "Path tracing is running on one GPU."
    };
    rows.note(ui,cx,status,if state.fallback {color::WARN} else {color::DIM});
    rows.heading(ui,cx,"Next start");
    let before=state.preferred;
    let p=&mut state.preferred;
    if let Some(i)=page::choice_row(ui,cx,rows,"Rendering","p5_gpu_mode",
                                    &["One GPU","Two GPUs"],Some(usize::from(p.dual)),true) {
        p.dual=i==1;
    }
    if let Some(i)=page::choice_row(ui,cx,rows,"Split adjustment","p5_adaptive",
                                    &["Fixed","Adaptive"],Some(usize::from(p.adaptive)),p.dual) {
        p.adaptive=i==1;
    }
    let mut split=f32::from(p.split);
    page::slider_row(ui,cx,rows,if p.adaptive {"Initial top share"} else {"Top share"},
                     "p5_split",&mut split,(1.0,99.0,1.0,1.0),|v|format!("{v:.0}%"),p.dual);
    p.split=split.round().clamp(1.0,99.0) as u8;
    let mut paths=f32::from(p.paths);
    page::slider_row(ui,cx,rows,"Paths per sample","p5_paths",&mut paths,
                     (1.0,8.0,1.0,1.0),|v|format!("{v:.0}"),true);
    p.paths=paths.round().clamp(1.0,8.0) as u8;
    let mut bounces=f32::from(p.bounces);
    page::slider_row(ui,cx,rows,"Light bounces","p5_bounces",&mut bounces,
                     (1.0,8.0,1.0,1.0),|v|format!("{v:.0}"),true);
    p.bounces=bounces.round().clamp(1.0,8.0) as u8;
    if *p != before {
        match p.save(path) {
            Ok(()) => {
                state.saved=Some(true);
                eprintln!("[p5-profile] saved=1 mode={} split={} adaptive={} paths={} bounces={}",
                          if p.dual {"mgpu"} else {"single"},p.split,p.adaptive as u8,p.paths,p.bounces);
            }
            Err(error) => {
                eprintln!("[p5-profile] saved=0 error={error}");
                *p=before;
                state.saved=Some(false);
            }
        }
    }
    let (note,ink)=match state.saved {
        Some(false) => ("Could not save mgpu.txt. Your previous choices are unchanged.",color::WARN),
        Some(true) => ("Saved. These five choices apply the next time you start with the profile.",color::GOOD),
        None => ("These five choices are saved separately and apply at the next start.",color::FAINT),
    };
    rows.note(ui,cx,note,ink);
    ui.ctx().data_mut(|d|d.insert_temp(key,state));
}

#[cfg(test)]
mod p5_profile_tests {
    use super::*;

    #[test]
    fn fallback_preserves_next_start_choices() {
        let prefs=P5Preferences::initial(|k|match k {
            "SB4_P5_PREF_MODE"=>Some("mgpu".into()),
            "SB4_P5_PREF_SPLIT"=>Some("63".into()),
            "SB4_P5_PREF_ADAPTIVE"=>Some("1".into()),
            "SB4_P2_SPLIT"|"SB4_ADAPTIVE"=>Some("0".into()),
            "SB4_PT_PATHS"=>Some("8".into()),
            _=>None,
        });
        assert_eq!(prefs.encode(),"mode=mgpu\nsplit=63\nadaptive=1\npaths=8\nbounces=4\n");
    }

    #[test]
    fn valid_file_only_and_previous_profile_survives_invalid_settings() {
        let root=std::env::temp_dir().join(format!("p5-test-{}-{}",std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        std::fs::create_dir(&root).unwrap();
        let path=root.join("mgpu.txt");
        let mut p=P5Preferences::initial(|_|None);
        assert!(p.save(std::path::Path::new("mgpu.txt")).is_err());
        assert!(p.save(&root.join("other.txt")).is_err());
        p.save(&path).unwrap();
        p.bounces=8;
        p.save(&path).unwrap();
        let old=p.encode();
        p.paths=0;
        assert!(p.save(&path).is_err());
        assert_eq!(std::fs::read_to_string(&path).unwrap(), old);
        std::fs::remove_file(path).unwrap();
        std::fs::remove_dir(root).unwrap();
    }
}
