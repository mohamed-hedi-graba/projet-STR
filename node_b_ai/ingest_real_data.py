"""Off-Kaggle Phase 1: acquire official BTS and CBP data as resumable Parquet partitions."""

import argparse
import json
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


HUBS = ('ATL', 'JFK', 'ORD', 'LAX', 'MIA', 'DFW', 'EWR', 'IAD', 'SFO', 'BOS')
BTS_BASE = 'https://transtats.bts.gov/PREZIP/'
BTS_PREFIX = 'On_Time_Reporting_Carrier_On_Time_Performance_1987_present'
CBP_API = 'https://awt.cbp.gov/api/waitTime'
HISTORICAL = {b'feature_availability': b'historical_only'}
BTS_TEXT = {'Origin': 'origin', 'Dest': 'dest', 'Reporting_Airline': 'op_unique_carrier',
            'Flight_Number_Reporting_Airline': 'flight_number'}
BTS_CLOCK = {'CRSDepTime': 'crs_dep_time', 'CRSArrTime': 'crs_arr_time', 'DepTime': 'dep_time',
             'ArrTime': 'arr_time', 'WheelsOff': 'wheels_off', 'WheelsOn': 'wheels_on'}
BTS_FLOAT = {'DepDelay': 'dep_delay', 'ArrDelay': 'arr_delay', 'TaxiOut': 'taxi_out',
             'CRSElapsedTime': 'crs_elapsed_time', 'ActualElapsedTime': 'actual_elapsed_time',
             'Distance': 'distance'}
BTS_BOOL = {'Cancelled': 'cancelled', 'Diverted': 'diverted'}
BTS_FIELDS = {'FlightDate': 'flight_date'} | BTS_TEXT | BTS_CLOCK | BTS_FLOAT | BTS_BOOL
BTS_ALIASES = {'Reporting_Airline': ('Operating_Airline', 'OP_UNIQUE_CARRIER'),
               'Flight_Number_Reporting_Airline': ('Flight_Number_Operating_Airline', 'OP_CARRIER_FL_NUM')}
BTS_SCHEMA = pa.schema([
    pa.field('flight_date', pa.date32(), nullable=False),
    *(pa.field(name, pa.string(), nullable=(name == 'flight_number')) for name in BTS_TEXT.values()),
    *(pa.field(name, pa.uint16()) for name in BTS_CLOCK.values()),
    *(pa.field(name, pa.float32(), metadata=HISTORICAL if name == 'taxi_out' else None)
      for name in BTS_FLOAT.values()),
    *(pa.field(name, pa.bool_(), nullable=False) for name in BTS_BOOL.values()),
])
CBP_TEXT = {'AirportCode': 'airport_code', 'SiteId': 'terminal_id', 'TerminalName': 'terminal_name',
            'HourRange': 'hour_range'}
CBP_WAIT = {'AverageWait': 'avg_wait_min', 'MaxWait': 'max_wait_min',
            'UsaPassengerAverageWait': 'us_citizen_avg_wait_min',
            'NonUsaPassengerAverageWait': 'non_us_citizen_avg_wait_min'}
CBP_COUNTS = {'TotalPassengerCount': 'total_passengers', 'FlightCount': 'flights_count',
              'BoothsUsed': 'booths_used'}
CBP_FIELDS = CBP_TEXT | CBP_WAIT | CBP_COUNTS | {'FlightDate': 'flight_date', 'LastUpdated': 'source_last_updated'}
CBP_SCHEMA = pa.schema([
    *(pa.field(name, pa.string(), nullable=False) for name in CBP_TEXT.values()),
    pa.field('flight_date', pa.date32(), nullable=False), pa.field('hour_of_day', pa.uint8(), nullable=False),
    *(pa.field(name, pa.float32()) for name in CBP_WAIT.values()),
    *(pa.field(name, pa.int16(), metadata=HISTORICAL if name == 'booths_used' else None)
      for name in CBP_COUNTS.values()),
    pa.field('source_last_updated', pa.string()),
])


def source_session():
    retry = Retry(total=4, backoff_factor=1.5, backoff_jitter=0.5,
                  status_forcelist=(429, 500, 502, 503, 504), allowed_methods={'GET', 'POST'})
    session = requests.Session()
    session.mount('https://', HTTPAdapter(max_retries=retry))
    return session


def preflight(url, *, head=False):
    command = ['curl', '--max-time', '5', '--fail', '--silent', '--show-error']
    if head:
        command.append('--head')
    return subprocess.check_output([*command, url], stderr=subprocess.STDOUT)


def verified_file(path, schema, rows):
    parquet = pq.ParquetFile(path)
    if not parquet.schema_arrow.equals(schema) or parquet.metadata.num_rows != rows:
        raise ValueError(f'Parquet schema or row count mismatch: {path}')
    for field in schema:
        if field.metadata and parquet.schema_arrow.field(field.name).metadata != field.metadata:
            raise ValueError(f'Parquet field metadata mismatch: {path}: {field.name}')
    with path.open('rb') as stream:
        return {'rows': rows, 'bytes': path.stat().st_size, 'sha256': file_digest(stream, 'sha256').hexdigest()}


def atomic_json(path, payload):
    with TemporaryDirectory(dir=path.parent) as temp:
        staged = Path(temp) / path.name
        staged.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
        staged.replace(path)


def partition(out, checkpoints, name, request, schema, acquire):
    output = out / f'{name}.parquet'
    checkpoint = checkpoints / f'{name}.json'
    if checkpoint.exists():
        saved = json.loads(checkpoint.read_text())
        if saved['request'] == request:
            if saved['status'] == 'no_data' and not output.exists():
                return saved
            if output.exists() and saved['status'] == 'saved':
                try:
                    actual = verified_file(output, schema, saved['rows'])
                    if actual['sha256'] == saved['sha256']:
                        return saved
                except (OSError, ValueError):
                    pass
    with TemporaryDirectory(dir=checkpoints) as temp:
        staged = Path(temp) / output.name
        for attempt in range(3):
            try:
                info = acquire(staged)
                break
            except (requests.RequestException, BadZipFile):
                if attempt == 2:
                    raise
                time.sleep(2 ** (attempt + 1))
        record = dict(info, request=request, status='no_data')
        if info['rows']:
            record.update(verified_file(staged, schema, info['rows']), status='saved', file=output.name)
            staged.replace(output)
        elif output.exists():
            raise ValueError(f'Empty source response would replace an existing partition: {output}')
        atomic_json(checkpoint, record)
    return record


def strict_dates(values, first, last):
    days = pd.to_datetime(values, format='%Y-%m-%d', errors='raise').dt.date
    if not days.between(first, last).all():
        raise ValueError(f'Report contains dates outside {first} to {last}')
    return days


def bts_month(period, parquet_path):
    year, month = period.year, period.month
    url = f'{BTS_BASE}{BTS_PREFIX}_{year}_{month}.zip'
    alternate = f'{BTS_BASE}{BTS_PREFIX.replace("1987_present", "(1987_present)")}_{year}_{month}.zip'
    zip_path = parquet_path.with_suffix('.zip')
    with source_session() as session:
        for url in (url, alternate):
            with session.get(url, stream=True, timeout=(6, 65)) as response:
                if response.status_code == 404 and url != alternate:
                    continue
                response.raise_for_status()
                with zip_path.open('wb') as target:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        target.write(chunk)
                break
    first, last = period.start_time.date(), period.end_time.date()
    days = set()
    stats = dict(source=url, rows=0, source_rows=0, inbound=0, outbound=0, flight_number_nulls=0, taxi_out_nulls=0,
                 takeoff=0, taxi_out_nulls_takeoff=0, gate_departure=0, taxi_out_nulls_gate_departure=0)
    with ZipFile(zip_path) as archive:
        [filename] = [name for name in archive.namelist() if name.lower().endswith('.csv')]
        with archive.open(filename) as stream:
            fields = pd.read_csv(stream, nrows=0, encoding='utf-8-sig').columns
        normalized = {re.sub(r'[^a-z0-9]', '', field.lower()): field for field in fields}
        aliases = {}
        for raw, canonical in BTS_FIELDS.items():
            candidates = (raw, *BTS_ALIASES.get(raw, ()), canonical)
            actual = next((normalized[key] for name in candidates
                           if (key := re.sub(r'[^a-z0-9]', '', name.lower())) in normalized), None)
            if actual is None:
                raise ValueError(f'Missing BTS field {raw} in {filename}')
            aliases[actual] = canonical
        stats['source_aliases'] = aliases
        with archive.open(filename) as stream, pq.ParquetWriter(parquet_path, BTS_SCHEMA, compression='zstd') as writer:
            chunks = pd.read_csv(stream, usecols=list(aliases), dtype='string', chunksize=120_000, encoding='utf-8-sig')
            for chunk in chunks:
                stats['source_rows'] += len(chunk)
                rows = chunk.rename(columns=aliases)
                rows = rows.loc[rows['origin'].isin(HUBS) | rows['dest'].isin(HUBS)].copy()
                rows['flight_date'] = strict_dates(rows['flight_date'], first, last)
                days.update(rows['flight_date'])
                for name in BTS_CLOCK.values():
                    rows[name] = pd.to_numeric(rows[name], errors='raise').astype('UInt16')
                    clock = rows[name].dropna()
                    if not (clock.eq(2400) | (clock.lt(2400) & clock.mod(100).lt(60))).all():
                        raise ValueError(f'Invalid BTS clock in {name}')
                for name in BTS_FLOAT.values():
                    rows[name] = pd.to_numeric(rows[name], errors='raise').astype('Float32')
                for name in BTS_BOOL.values():
                    values = pd.to_numeric(rows[name], errors='raise')
                    if not values.isin([0, 1]).all():
                        raise ValueError(f'Invalid BTS flag in {name}')
                    rows[name] = values.astype(bool)
                taxi = rows['taxi_out']
                if not taxi.dropna().ge(0).all():
                    raise ValueError('Negative TaxiOut')
                takeoff = rows['wheels_off'].notna()
                gate_departure = rows['dep_time'].notna()
                stats['rows'] += len(rows)
                stats['inbound'] += int(rows['dest'].isin(HUBS).sum())
                stats['outbound'] += int(rows['origin'].isin(HUBS).sum())
                stats['flight_number_nulls'] += int(rows['flight_number'].isna().sum())
                stats['taxi_out_nulls'] += int(taxi.isna().sum())
                stats['takeoff'] += int(takeoff.sum())
                stats['taxi_out_nulls_takeoff'] += int(taxi[takeoff].isna().sum())
                stats['gate_departure'] += int(gate_departure.sum())
                stats['taxi_out_nulls_gate_departure'] += int(taxi[gate_departure].isna().sum())
                writer.write_table(pa.Table.from_pandas(rows, schema=BTS_SCHEMA, preserve_index=False))
    if stats['taxi_out_nulls_takeoff']:
        raise ValueError(f"TaxiOut missing for {stats['taxi_out_nulls_takeoff']} recorded takeoffs")
    if len(days) != period.days_in_month or stats['takeoff'] == 0:
        raise ValueError(f'Incomplete BTS month: {len(days)} observed days, {stats["takeoff"]} takeoffs')
    return dict(stats, month=str(period), first_date=str(min(days)), last_date=str(max(days)))


def coverage(days, first, last):
    expected = set(pd.date_range(first, last).date)
    return {'first_date': str(min(days)) if days else None, 'last_date': str(max(days)) if days else None,
            'observed_days': len(days), 'missing_dates': sorted(map(str, expected - days))}


def cbp_month(hub, period, first, last, facilities, parquet_path):
    start, end = max(first, period.start_time.date()), min(last, period.end_time.date())
    raw = []
    if start <= end:
        with source_session() as session:
            response = session.post(CBP_API, json={'Id': hub, 'FromDate': str(start), 'ToDate': str(end)},
                                    timeout=(6, 45))
            response.raise_for_status()
            raw = response.json()['Items']
            if not isinstance(raw, list):
                raise ValueError(f'CBP data did not return a row list: {hub} {period}')
        time.sleep(0.3)
    report = {'source': CBP_API, 'airport_code': hub, 'month': str(period), 'rows': len(raw),
              'requested_from': str(start) if start <= end else None,
              'requested_through': str(end) if start <= end else None, 'terminals': []}
    month_first, month_last = period.start_time.date(), period.end_time.date()
    if not raw:
        return report | coverage(set(), month_first, month_last)
    rows = pd.DataFrame(raw).rename(columns=CBP_FIELDS)
    for name in ('booths_used', 'source_last_updated', 'terminal_id'):
        if name not in rows:
            rows[name] = pd.NA
    if not rows['airport_code'].eq(hub).all():
        raise ValueError(f'CBP report includes another hub: {hub}')
    rows['terminal_id'] = rows['terminal_id'].astype('string').replace('', pd.NA)
    rows['terminal_id'] = rows['terminal_id'].fillna(rows['terminal_name'].map(facilities))
    rows['flight_date'] = strict_dates(rows['flight_date'], start, end)
    hour = rows['hour_range'].str.extract(r'^\s*(\d{1,2}):?00\s*-\s*(\d{1,2}):?00\s*$')
    hour = hour.astype(int)
    valid_hour = hour[0].between(0, 23) & hour[1].between(0, 24) & hour[1].mod(24).eq((hour[0] + 1).mod(24))
    if not valid_hour.all():
        raise ValueError('Invalid CBP one-hour range')
    rows['hour_of_day'] = hour[0].astype('uint8')
    key = ['airport_code', 'terminal_id', 'flight_date', 'hour_of_day']
    if rows.duplicated(key).any():
        raise ValueError('Duplicate CBP facility/date/hour keys')
    for fields, dtype in ((CBP_WAIT, 'Float32'), (CBP_COUNTS, 'Int16')):
        for name in fields.values():
            rows[name] = pd.to_numeric(rows[name], errors='raise').astype(dtype)
            if not rows[name].dropna().ge(0).all():
                raise ValueError(f'Negative CBP observation: {name}')
    for (terminal_id, terminal), group in rows.groupby(['terminal_id', 'terminal_name']):
        report['terminals'].append({'id': terminal_id, 'name': terminal, 'rows': len(group)}
                                   | coverage(set(group['flight_date']), month_first, month_last))
    table = pa.Table.from_pandas(rows, schema=CBP_SCHEMA, preserve_index=False)
    pq.write_table(table, parquet_path, compression='zstd')
    return report | coverage(set(rows['flight_date']), month_first, month_last)


def ingest(root, source, workers):
    out = root / source
    checkpoints = root / 'checkpoints' / source
    for directory in (out, checkpoints):
        directory.mkdir(parents=True, exist_ok=True)
    if source == 'bts':
        preflight(f'{BTS_BASE}{BTS_PREFIX}_2026_9.zip', head=True)
        periods = pd.period_range('2022-01', '2026-09', freq='M')
        schema = BTS_SCHEMA
        details = {'source': BTS_BASE}
        jobs = [(f'bts_{p.year}_{p.month:02}', {'month': str(p)}, bts_month, (p,)) for p in periods]
    else:
        portal = json.loads(preflight(CBP_API))
        dates = portal['FlightDateRange']
        first = max(date.fromisoformat(dates['MinFlightDate']), date(2023, 12, 1))
        last = min(date.fromisoformat(dates['MaxFlightDate']), date(2026, 12, 31))
        periods = pd.period_range('2023-12', '2026-12', freq='M')
        facilities = {hub: {item['Terminal']: item['Id'] for item in portal['Airports'] if item['IATA'] == hub}
                      for hub in HUBS}
        if missing := [hub for hub in HUBS if not facilities[hub]]:
            raise ValueError(f'Official CBP airport list does not include {missing}')
        schema = CBP_SCHEMA
        details = {'source': CBP_API, 'portal_dates': dates, 'terminals_by_hub': facilities}
        jobs = [(f'cbp_{hub}_{p.year}_{p.month:02}',
                 {'airport_code': hub, 'month': str(p), 'from': str(max(first, p.start_time.date())),
                  'through': str(min(last, p.end_time.date()))}, cbp_month, (hub, p, first, last, facilities[hub]))
                for p in periods for hub in HUBS]

    def run(job):
        name, request, download, args = job
        return partition(out, checkpoints, name, request, schema, lambda path: download(*args, path))

    records = {}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        pending = {executor.submit(run, job): job for job in jobs}
        for future in as_completed(pending):
            name, request, *_ = pending[future]
            try:
                result = future.result()
            except Exception as exc:
                result = {'request': request, 'status': 'failed', 'rows': 0, 'error': f'{type(exc).__name__}: {exc}'}
            records[name] = result
            print(f'{name}: {result["status"]}: {result.get("error", result["rows"])}', flush=True)
    summary = dict(details, acquired_at=datetime.now(timezone.utc).isoformat(), hubs=HUBS,
                   partitions=dict(sorted(records.items())))
    atomic_json(out / f'{source}_coverage.json', summary)
    return not any(row['status'] == 'failed' for row in records.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', choices=('bts', 'cbp'))
    parser.add_argument('--output', type=Path, required=True, help='Host output directory, outside Kaggle')
    parser.add_argument('--workers', type=int, help='Concurrent requests (default: BTS 5, CBP 3)')
    args = parser.parse_args()
    workers = args.workers if args.workers is not None else (5 if args.source == 'bts' else 3)
    if workers < 1:
        parser.error('--workers must be positive')
    raise SystemExit(0 if ingest(args.output, args.source, workers) else 1)


if __name__ == '__main__':
    main()
