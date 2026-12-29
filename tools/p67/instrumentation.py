"""Format high-frequency diagnostic messages once per line."""
from pathlib import Path
import re

def batch(tree):
    src=tree/"crates/render/src"
    if not src.resolve().is_relative_to(Path(__file__).resolve().parents[2]/"build/p67"):
        raise ValueError("isolated profiler tree required")
    files=("renderer.rs","trace.rs","p3_bridge.rs")
    total=0
    for name in files:
        p=src/name
        text,n=re.subn(r'eprintln!(?=\(\s*"\[p66-(?:cpu|queue|clock|gpu|probe|place)\])',
                       'crate::p66_emit!',p.read_text(encoding="utf-8"))
        total+=n
        text=re.sub(r'eprintln!(?=\(\s*"\[p(?:2|3|4|41|44|45|5|62|63|64|67)-)', 'crate::p66_emit!',text)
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


def patch(tree):
    import gpu, cpu, gpu_probe
    src=tree/"crates/render/src"
    if not src.resolve().is_relative_to(Path(__file__).resolve().parents[2]/"build/p67"):
        raise ValueError("P6.7 requires an isolated source tree")
    for name,transform in (('trace.rs',lambda s:gpu_probe.instrument(gpu.instrument(s))),
                           ('renderer.rs',cpu.renderer),('p3_bridge.rs',cpu.bridge)):
        p=src/name
        p.write_text(transform(p.read_text(encoding="utf-8")),encoding="utf-8",newline="\n")
    batch(tree)
