"""Bounded synthetic transport check. This does not emulate real-time sampling."""
import argparse
import http.client
import os
import sys
from urllib.parse import urlsplit


def check(url, count, key):
    endpoint = urlsplit(url)
    if not (endpoint.hostname in ('127.0.0.1', '::1') and endpoint.port
            and endpoint.scheme == 'http' and endpoint.path == '/api/ingest'
            and not any((endpoint.username, endpoint.password, endpoint.query, endpoint.fragment))
            and 1 <= count <= 64 and key):
        raise ValueError
    client = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=3)
    try:
        for i in range(count):
            client.request('POST', '/api/ingest?value=' + str(i % 2), headers={'X-API-Key': key})
            response = client.getresponse()
            response.read()
            if response.status != 200:
                raise ValueError
    finally:
        client.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True, help='Explicit local /api/ingest endpoint and port')
    parser.add_argument('--count', type=int, default=1)
    args = parser.parse_args()
    try:
        check(args.url, args.count, os.getenv('PULSEAI_API_KEY'))
    except (ValueError, OSError, http.client.HTTPException):
        print('Check the local URL, server mode, key and count.', file=sys.stderr)
        sys.exit(2)
    print('Synthetic transport accepted. No timing claim.')
