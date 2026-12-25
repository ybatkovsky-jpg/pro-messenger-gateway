"""Requires local Docker and registry access. No provider or DB traffic."""
import json, os, re, subprocess, time, urllib.request

def run(*args):
    return subprocess.check_output(args,text=True).strip()

def main():
    tag="python:3.12-slim-bookworm"
    subprocess.run(["docker","pull",tag],check=True)
    refs=json.loads(run("docker","image","inspect",tag,"--format","{{json .RepoDigests}}"))
    base=next(x for x in refs if re.fullmatch(r"(?:docker.io/library/)?python@sha256:[0-9a-f]{64}",x))
    env=dict(os.environ,PYTHON_BASE=base)
    project="gateway-smoke-"+str(os.getpid())
    cmd=["docker","compose","-p",project]
    try:
        subprocess.run(cmd+["build"],env=env,check=True)
        subprocess.run(cmd+["up","-d"],env=env,check=True)
        cid=run(*cmd,"ps","-q","gateway") if False else subprocess.check_output(cmd+["ps","-q","gateway"],env=env,text=True).strip()
        info=json.loads(run("docker","inspect",cid))[0]
        assert info["Config"]["User"]=="10001:10001"
        assert info["HostConfig"]["ReadonlyRootfs"]
        for _ in range(60):
            if run("docker","inspect","--format","{{.State.Health.Status}}",cid)=="healthy":break
            time.sleep(2)
        else:raise RuntimeError("health timeout")
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open("http://127.0.0.1:18080/health",timeout=3) as response:
            assert json.load(response)=={"status":"ok"}
        print(json.dumps({"base":base,"image":info["Image"],"nonroot":True,"readonly":True,"health":"ok"}))
    finally:
        subprocess.run(cmd+["down"],env=env,check=True)
if __name__=="__main__":main()
