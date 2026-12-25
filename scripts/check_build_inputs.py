"""Check explicit Docker inputs from the Git index. No Docker daemon required."""
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
WEB = {'package.json', 'package-lock.json', 'index.html', 'nginx.conf', 'vite.config.ts',
       'tsconfig.json', 'tsconfig.node.json', 'tsconfig.app.json', 'eslint.config.js'}
FILES = {
    'backend': {'requirements.txt', 'audit_log.py', 'capture_reliability.py', 'device_config.py', 'fhir_generator.py',
                'firebase_service.py', 'ingestion.py', 'main.py', 'reference_validation.py',
                'replay.py', 'response_headers.py', 'rhythm.py', 'rhythm_params.json',
                'signal_processing.py', 'upload_parse.py', 'replay_data/cinc2017-replay-pack.json'},
    'frontend': WEB,
    'frontend_runtime': WEB,
}
WEB_TYPES = {'src': {'.ts', '.tsx', '.css', '.png', '.svg'}, 'public': {'.svg'}}
TYPES = {'backend': {}, 'frontend': WEB_TYPES, 'frontend_runtime': WEB_TYPES}


def rules(service, entries):
    names = set()
    for mode, name in entries:
        if name.endswith('.dockerignore') and name != '.dockerignore':
            raise ValueError('Review Dockerfile-specific override')
        top = name.split('/')[0]
        if name not in FILES[service] and top not in TYPES[service]:
            continue
        if (mode not in ('100644', '100755')
                or not re.fullmatch(r'[A-Za-z0-9_@~.-]+(?:/[A-Za-z0-9_@~.-]+)*', name)
                or any(part.startswith('.') for part in name.split('/'))
                or (top in TYPES[service] and Path(name).suffix not in TYPES[service][top])):
            raise ValueError('Review unexpected input type or path in ' + service)
        names.add(name)
    if FILES[service] - names:
        raise ValueError('Missing build inputs in ' + service)
    return '# Explicit build inputs. Review changes with scripts/check_build_inputs.py\n**\n.env\n.env.*\n*.key\n*.pem\n' + ''.join(
        '!' + name + '\n' for name in sorted(names))


def main():
    bad = []
    for service in FILES:
        data = subprocess.check_output(['git', 'ls-files', '--stage', '-z', '--', service], cwd=ROOT)
        entries = []
        for row in data.decode().split('\0'):
            if not row:
                continue
            meta, path = row.split('\t', 1)
            mode, _, stage = meta.split()
            if stage != '0':
                raise ValueError('Resolve the index first')
            entries.append((mode, path.split('/', 1)[1]))
        expected = rules(service, entries)
        context = ROOT / service
        for line in expected.splitlines():
            if line.startswith('!'):
                item = context / line[1:]
                if not item.is_file() or item.resolve() != item.absolute():
                    raise ValueError('Missing or redirected input in ' + service)
        policy = context / '.dockerignore'
        if (context / 'Dockerfile.dockerignore').exists() or policy.is_symlink():
            raise ValueError('Unexpected build policy override')
        if policy.read_text(encoding='utf8') != expected:
            bad.append(service)
            print(service, 'expected .dockerignore contents')
            print(expected)
    return int(bool(bad))


if __name__ == '__main__':
    sys.exit(main())
