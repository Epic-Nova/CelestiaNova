"""Read bounded, host-local PulseCore snapshots. No network I/O in dashboard requests."""
import math
import os
from pathlib import Path
import re
import time

from server_registry import private_json, require

ROOT = Path('/run/secrets/pulse-traefik')
MAX_AGE = 45
SOURCES = {'traefik.gateway', 'traefik.gateway-tls'}
UNITS = {'state': 'count', 'window': 'seconds', 'requests': 'count', 'http.4xx': 'count',
         'http.5xx': 'count', 'duration.mean': 'seconds', 'duration.p95.upper': 'seconds',
         'duration.p95.above': 'seconds'}


def current(snapshot):
    require(snapshot['version'] == 1 and 1 <= len(snapshot['streams']) <= len(UNITS))
    latest = {}
    source = None
    for series, name, unit, points in snapshot['streams']:
        require(series in SOURCES and (source is None or series == source))
        source = series
        require(UNITS[name] == unit and name not in latest and 1 <= len(points) <= 120)
        at, value = points[-1]
        require(type(at) is int and at > 0 and type(value) in (float, int)
                and math.isfinite(value) and 0 <= value <= 2**53 - 1)
        if unit == 'count':
            require(value == int(value))
            value = int(value)
        latest[name] = (at, value)
    ts = latest['state'][0]
    # PulseCore retains older points for metrics which are now absent. In
    # particular never display an idle period with a previous request's p95.
    return source, ts / 1000, {k: v for k, (t, v) in latest.items() if t == ts}


def resource(host, snapshot, now):
    row = dict(id='pulse:traefik:' + host, section='gateways', name='Traefik · ' + host,
               kind='Ingress telemetry', network='internal', status='unknown', actions=[], attributes=[])

    def field(name, value):
        row['attributes'].append(dict(label=name, value=str(value), depth='auto'))

    field('Source', 'PulseCore · Traefik entry point')
    if snapshot is None:
        return dict(row, detail='No trusted sample · check the local PulseCore collector')
    source, at, samples = current(snapshot)
    require(at <= now + 2)
    field('Entry point', source.split('.')[1])
    field('Observed UTC', time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(at)))
    if now - at > MAX_AGE:
        return dict(row, detail='Stale · last observation is older than 45 seconds', status='degraded')
    field('Age at refresh', f'{max(0, math.ceil(now - at))} s')
    state = samples['state']
    if state == 0:
        return dict(row, detail='Collection failed · no complete Traefik sample', status='degraded')
    if state == 1:
        return dict(row, detail='Warming up · waiting for a second observation')
    if state == 3:
        return dict(row, detail='Waiting for the first HTTP request on this entry point')
    require(state == 2)
    window = samples['window']
    n, client, server = samples['requests'], samples['http.4xx'], samples['http.5xx']
    require(1 <= window <= 100 and client + server <= n)
    field('Window', f'{window:.1f} s')
    field('Requests', n)
    field('Requests/s', f'{n / window:.2f}')
    field('HTTP 4xx', client)
    field('HTTP 5xx', server)
    field('5xx rate', f'{server / n:.2%}' if n else '—')
    if n:
        require(('duration.p95.upper' in samples) != ('duration.p95.above' in samples))
        upper = 'duration.p95.upper' in samples
        bound = samples['duration.p95.upper' if upper else 'duration.p95.above']
        require(0 < bound <= 3600 and samples['duration.mean'] <= 86400)
        field('Mean latency', f'{samples["duration.mean"] * 1000:.2f} ms')
        field('p95 bound', ('≤ ' if upper else '> ') + f'{bound * 1000:g} ms')
    else:
        field('Mean latency', '—')
        field('p95 bound', '—')
    detail = f'{n / window:.2f} req/s · {server} HTTP 5xx' if n else 'No HTTP traffic in this window'
    return dict(row, detail=detail, status='degraded' if server else 'healthy')


def observations():
    # A deployment may run more than one proxy. The host chooses their names
    # and mounts. Neither an operator nor a label can request a target URL.
    try:
        if ROOT.is_symlink():
            raise ValueError
        with os.scandir(ROOT) as entries:
            hosts = []
            for entry in entries:
                require(len(hosts) < 16 and re.fullmatch('[a-z0-9][a-z0-9-]{0,39}', entry.name)
                        and entry.is_dir(follow_symlinks=False))
                hosts.append(entry.name)
    except FileNotFoundError:
        hosts = []
    except (OSError, ValueError):
        yield resource('collector', None, 0)
        return
    if not hosts:
        yield dict(resource('local', None, 0), detail='Not configured · no local Traefik collector')
    for host in sorted(hosts):
        try:
            snapshot = private_json(ROOT / host / 'samples-v1.json', limit=65536)
            yield resource(host, snapshot, time.time())
        except (OSError, KeyError, TypeError, IndexError, ValueError, OverflowError, RecursionError):
            yield resource(host, None, 0)
