"""Install isolated live and per-benchmark controls after P6.7."""
from pathlib import Path

HERE=Path(__file__).resolve().parent


def change(s,a,b):
    if s.count(a)!=1:
        raise ValueError(f"unrecognized control in P6.7: {a}")
    return s.replace(a,b)


def patch(tree):
    file=tree/"crates/render/src/renderer.rs"
    if not file.resolve().is_relative_to(HERE.parents[1]/"build/p68"):
        raise ValueError("unexpected build root")
    s=file.read_text(encoding="utf-8")
    s=change(s,"p67_stage(None);","p68_stage(None); p67_stage(None);")
    s=change(s,"let (adaptive,label)=name.strip_prefix('a').map_or((false,name),|s|(true,s));",
             """let (variant,base) = match name.split_once('@') {
                Some((v,n)) => (v, n.parse::<u32>().ok().filter(|n|(1..=99).contains(n)).ok_or("bad stage split")?),
                None => (name,base),
            };
            let (flags,label) = match variant.as_bytes().first() {
                Some(b'a') => (0, &variant[1..]),
                Some(b'b') => (1, &variant[1..]),
                Some(b'd') => (2, &variant[1..]),
                Some(b't') => (3, &variant[1..]),
                _ => (0, variant),
            };
            let adaptive = label != variant;""")
    s=change(s,"p67_stage(Some((segments,compact,secondary,opaque)));",
             """if flags & 2 != 0 && segments < 4 {return Err("invalid adaptive bands".into());}
            p68_stage(Some(flags));
            p67_stage(Some((segments,compact,secondary,opaque)));""")
    s=change(s,"p67_stage(Some((1,false,1,false)));","p68_stage(Some(0)); p67_stage(Some((1,false,1,false)));")
    s=change(s,'matches!(n,1|2|4|8|16)).ok_or("bad direct segments")',
             'matches!(n,1|2|4|8|16|32|64)).ok_or("bad direct segments")')
    s=change(s,'assert!(matches!(n,1|2|4|8|16));','assert!(matches!(n,1|2|4|8|16|32|64));')
    s+=(HERE/"mode.rs").read_text(encoding="utf-8-sig")
    file.write_text(s,encoding="utf-8",newline="\n")
