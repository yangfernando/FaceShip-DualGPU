"""Plot a single matched draw from a completed and independently verified P4.1 run."""
import json
from pathlib import Path
from xml.sax.saxutils import escape
from overlap import fields, intersection, require
from build import ROOT, digest


def plot():
    folder = ROOT/"runs/p41-4p-56"
    evidence = json.loads((folder/"overlap.json").read_text())
    log = folder/"game.log"
    require(evidence["verified"] and digest(log)==evidence["log_sha256"],"changed evidence")
    samples, tags = {}, set()
    with log.open(encoding="utf-8") as lines:
        for line in lines:
            if line.startswith("[p4-trace] ") and " block=2 draw=500 " in line and " worker=0 " in line:
                tags.add(fields(line)["trace_frame"])
            if line.startswith("[p41-dma] "):
                r = fields(line)
                if r["trace_frame"] in tags:
                    check = intersection(r)
                    start = int(r["bounce_ticks"].partition(",")[0])
                    def spans(k):
                        times = [(int(t)-start)*float(r["period_ns"])/1e6 for t in r[k].split(",")]
                        require(min(times)>=0 and max(times)<=10.5, "axis out of range")
                        return list(zip(times[::2],times[1::2]))
                    key=int(r["mode"]),int(r["worker"])
                    require(key not in samples and r["game_frame"]=="4000","wrong sample")
                    samples[key]=spans("bounce_ticks"),spans("copy_ticks"),check["overlap_us"]/1000
    require(len(samples)==6,"missing queue evidence")
    out=['<svg xmlns="http://www.w3.org/2000/svg" width="1180" height="618" viewBox="0 0 1180 618">',
         '<title>FaceShip P4.1，同一采样序号下两张卡各自的计算和传输时间窗</title>',
         '<rect width="1180" height="618" fill="#f6f8fb"/>',
         '<g font-family="Microsoft YaHei, Noto Sans CJK SC, sans-serif" fill="#182c43">']
    def label(x,y,s,size=16,bold=400,color="#182c43",anchor="start"):
        out.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" font-weight="{bold}" fill="{color}">{escape(s)}</text>')
    def box(x,y,w,h,fill,r=3):
        out.append(f'<rect x="{x:.2f}" y="{y}" width="{w:.2f}" height="{h}" rx="{r}" fill="{fill}"/>')
    label(38,51,"两端异步时，副卡可边算下一段边传上一段",27,700)
    label(38,86,"4K · 每像素 4 条路径 · 主卡 56% · 第 2 组第 501 次绘制",16,400,"#52667b")
    for i,(name,col) in enumerate([("局部弹射","#007c87"),("分段传输","#cd681d")]):
        box(868+137*i,61,23,14,col)
        label(900+137*i,75,name)
    for role,heading in enumerate(("主卡  01:00.0  ·  导入","副卡  03:00.0  ·  导出")):
        x=216+role*471
        label(x,137,heading,18,700)
        for t in range(0,11,2):
            label(x+t*41,169,str(t),14,400,"#52667b","middle")
        for mode,caption in enumerate(("串行传输","仅主卡异步","两端异步")):
            y=188+mode*119
            if not role:
                label(37,y+28,caption,18,700)
                label(37,y+69,"同卡重叠时长",14,400,"#52667b")
            box(x,y-5,431,53,"#e7edf3")
            for t in range(0,11,2):
                box(x+t*41,y-5,1,53,"#ccd6e0",0)
            work,transfer,overlap=samples[mode,role]
            for j,(spans0,col) in enumerate(((work,"#007c87"),(transfer,"#cd681d"))):
                for a,b in spans0:
                    box(x+a*41,y+j*24,(b-a)*41,18,col,2)
            label(x,y+70,f"{overlap:.3f} ms",16,700 if overlap else 400)
    label(38,562,"横轴为毫秒。每张卡从自身的首次弹射开始计时，两列没有共用时间零点。",15,400,"#52667b")
    label(38,591,"数据取自 p41-4p-56 的单次绘制。图中不含前序场景构建、后续降噪和光栅工作。",15,400,"#52667b")
    out.append("</g></svg>")
    (ROOT/"reports/p41-timeline.svg").write_text("\n".join(out),encoding="utf-8")


if __name__=="__main__":
    plot()
