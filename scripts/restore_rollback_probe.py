"""Run on an empty disposable PG16 target only."""
import os, subprocess, tempfile
from pathlib import Path
import psycopg
from scripts.restore_drill import snapshot

def main():
    if os.environ.get("GATEWAY_DISPOSABLE")!="YES":raise RuntimeError("disposable target required")
    dsn=os.environ["BACKUP_TARGET_DSN"]
    if snapshot(dsn):raise RuntimeError("empty target required")
    with tempfile.TemporaryDirectory() as tmp:
        archive=Path(tmp)/"probe.sql"
        archive.write_text("CREATE TABLE public.restore_probe(id integer); INSERT INTO public.restore_probe VALUES (1); SELECT 1/0;")
        result=subprocess.run(["psql","-X","--single-transaction","-v","ON_ERROR_STOP=1","-d",dsn,"-f",str(archive)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        assert result.returncode==3
    assert snapshot(dsn)=={}
    print("PG_TRANSACTION_ROLLBACK_PASS")
if __name__=="__main__":main()
