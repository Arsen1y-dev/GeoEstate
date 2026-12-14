"""Read-only process-cold/warm benchmark. Run with the existing ML venv.

Example: .venv_ml/bin/python tests/geoestate_read_benchmark.py --repeats 2
Starts only loopback temp servers, never loads models and does not clear the OS page cache.
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import resource
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROFILE = {
    'map_single': ['/api/v1/market-map/layers?city=moscow&period=7'],
    'map_three': [f'/api/v1/market-map/layers?city={city}&period=7' for city in ('moscow','spb','saratov')],
    'analytics': ['/api/v1/market-analytics?city=moscow&period=30'],
    'analytics90': ['/api/v1/market-analytics?city=moscow&period=90'],
    **{f'districts_{city}': [f'/api/v1/market-map/districts?city={city}&period=7']
       for city in ('moscow','spb','saratov')},
    'radar': ['/api/v1/offer-radar?city=moscow&min_undervalued_pct=15'],
}


def fetch(base, path):
    start = time.perf_counter()
    with urllib.request.urlopen(base + path, timeout=100) as response:
        raw = response.read()
        code = response.status
    return {'path':path,'seconds':round(time.perf_counter()-start,3),'status':code,'bytes':len(raw),
            'sha256':hashlib.sha256(raw).hexdigest()}


def probe(paths):
    with socket.socket() as offered:
        offered.bind(('127.0.0.1',0))
        port = offered.getsockname()[1]
    base=f'http://127.0.0.1:{port}'
    started=time.perf_counter()
    with subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--serve',str(port)],cwd=ROOT,
                         env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1','CLICKHOUSE_HOST':''},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) as child:
        try:
            limit=time.perf_counter()+15
            while True:
                try:
                    with urllib.request.urlopen(base+'/probe',timeout=1) as response:
                        idle_memory=json.load(response)['peak_mib']
                    break
                except (OSError,ValueError):
                    if child.poll() is not None or time.perf_counter()>limit: raise RuntimeError('Temporary benchmark service failed to start')
                    time.sleep(.025)
            launch=round(time.perf_counter()-started,3)
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(paths)) as pool:
                cold=list(pool.map(lambda p: fetch(base,p),paths));warm=list(pool.map(lambda p: fetch(base,p),paths))
            with urllib.request.urlopen(base+'/probe',timeout=5) as response: peak=json.load(response)['peak_mib']
            return {'startup_seconds':launch,'idle_peak_mib':idle_memory,'peak_mib':peak,'cold':cold,'warm':warm}
        finally:
            child.terminate()
            try: child.wait(timeout=10)
            except subprocess.TimeoutExpired: child.kill()


def serve(port):
    sys.path.insert(0,str(ROOT))
    import uvicorn
    from fastapi import FastAPI
    from ml_service.api import market_analytics, market_map, market_districts, radar_readonly, valuation_catalog
    app=FastAPI()
    for module in (market_analytics,market_map,market_districts,radar_readonly,valuation_catalog):app.include_router(module.router)
    @app.get('/probe')
    def resources():
        size=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return {'peak_mib':round(size/(2**20 if sys.platform=='darwin' else 2**10),1)}
    uvicorn.run(app,host='127.0.0.1',port=port,log_level='critical')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serve',type=int)
    parser.add_argument('--repeats',type=int,default=2)
    parser.add_argument('--profiles',nargs='+',choices=PROFILE,default=list(PROFILE))
    options=parser.parse_args()
    if options.serve: serve(options.serve)
    else:
        for profile in options.profiles:
            for run in range(max(1,options.repeats)):
                print(json.dumps({'profile':profile,'run':run+1,**probe(PROFILE[profile])},ensure_ascii=False),flush=True)
