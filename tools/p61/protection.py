"""Verify isolated startup fallback and injected frame mismatch from the final build."""
import json
import re
import build


def require(condition,reason):
    if not condition:
        raise ValueError(reason)


def verify(label,sha):
    folder=build.ROOT/"runs"/f"p61-{label}-02"
    result,plan=(json.loads((folder/file).read_text(encoding="utf-8")) for file in ("report.json","plan.json"))
    log=(folder/"game.log").read_text(encoding="utf-8",errors="replace")
    opt=plan["options"]
    require(plan["exe_sha256"]==sha==plan["build"]["exe"] and result["requested"]==opt,
            "changed executable or request")
    require(opt["scene"] and opt["raster"] and opt["compress"] and opt["hybrid"] and opt["bands"] and opt["balance"] and opt["rate"]==1 and not opt["fg"],"wrong mode")
    info=dict(run=folder.name,log_sha256=build.digest(folder/"game.log"),exit_code=result["exit_code"])
    if label=="fallback":
        require(opt["fail_probe"] and result["passed"] and not result["dual"]
                and result["fallback"]=="injected worker probe failure" and result["scheduler"]=="single" and not any(result["prune"].values()) and not result["compress"] and not result["hybrid"]
                and result["policy"]==dict(balance=False,bands=False)
                and not any(tag in log for tag in ("[p3-bridge]","[p61-","[p610-","[p3-error]"))
                and "path tracing is off" not in log and result["actual"]["traced"]>0,
                "fallback did not preserve single-device tracing")
        info.update(traced=result["actual"]["traced"],fallback=result["fallback"])
    else:
        require(opt["stale"]==128 and result["dual"] and not result["passed"] and result["exit_code"]==1,
                "injection must cause controlled failure")
        # The renderer and the outer process report the same error.
        failures=re.findall(r"^\[p3-error\] game=\d+ draw=\d+ (P3 stale frame key mismatch: .+)$",log,re.M)
        require(log.count("[p3-inject] stale trace_frame=128 ")==1 and len(failures)==1
                and log.count("[p3-error] ")==1 and failures[0].count("trace: 128,")==2
                and "[p3-stopped] "+failures[0] in log
                and all(re.search(rf"^\[p3-detach\] reason=error role={role} pci=\S+ drained=true$",log,re.M)
                        for role in ("primary","worker"))
                and "[p3-exit] reason=render_error detached=true saved=true code=1" in log,
                "both devices must drain and exit after mismatch")
        joins=list(map(int,re.findall(r"^\[p3-bridge\] trace_frame=(\d+) ",log,re.M)))
        require(joins==list(range(1,128)), "stale join or earlier loss")
        from check import verify_wire
        require(verify_wire(log,True,hybrid=True)["packets"]==127*4,"incomplete compressed joins")
        info.update(last_join=joins[-1],rejected=128)
    return info


if __name__=="__main__":
    exe=build.digest(build.EXE)
    data=dict(exe=exe,checks=[verify(k,exe) for k in ("fallback","stale")])
    output=build.ROOT/"runs/p61-summary"
    output.mkdir(exist_ok=True)
    file=output/"protection.json"
    if file.exists():
        require(json.loads(file.read_text())==data,"archived results changed")
    else:
        with file.open("x",encoding="utf-8") as f:
            json.dump(data,f,indent=2)
    print(data)
