"""Format only the new diagnostics once so stderr gets one write per record."""
from pathlib import Path
import re

def patch(tree):
    src=tree/"crates/render/src"
    if not src.resolve().is_relative_to(Path(__file__).resolve().parents[2]/"build/p66"):
        raise ValueError("isolated profiler tree required")
    files=("renderer.rs","trace.rs","p3_bridge.rs")
    total=0
    for name in files:
        p=src/name
        text,n=re.subn(r'eprintln!(?=\(\s*"\[p66-(?:cpu|queue|clock|gpu|probe|place)\])',
                       'crate::p66_emit!',p.read_text(encoding="utf-8"))
        total+=n
        if name=="renderer.rs":
            text=text.replace("const P64_LEGACY:u32=2;","")
        p.write_text(text,encoding="utf-8",newline="\n")
    if total!=6:
        raise ValueError(f"expected six high-frequency profiler emitters, got {total}")
    with (src/"lib.rs").open("a",encoding="utf-8",newline="\n") as f:
        f.write("""
#[doc(hidden)]
#[macro_export]
macro_rules! p66_emit {
    ($($a:tt)*) => {{
        let mut line = format!($($a)*);
        line.push('\\n');
        std::io::Write::write_all(&mut std::io::stderr().lock(),line.as_bytes())
            .expect("P6.6 diagnostic write failed");
    }}
}
""")

