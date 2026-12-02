"""Unseal an existing Shamir-sealed OpenBao; never initialize or rewrite keys."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time


def unseal(kubectl, context, key_file, attempts=30, retry_delay=2):
    prefix = [str(kubectl), '--context', context, 'exec', '-i', '-n', 'openbao',
              'openbao-0', '--', 'env', 'BAO_ADDR=http://127.0.0.1:8200', 'bao']

    def status():
        for attempt in range(attempts):
            try:
                result = subprocess.run(prefix + ['status', '-format=json'],
                                        capture_output=True, text=True, timeout=10)
                value = json.loads(result.stdout)
                if (result.returncode in (0, 2) and isinstance(value, dict)
                        and isinstance(value.get('initialized'), bool)
                        and isinstance(value.get('sealed'), bool)):
                    return value
            except (subprocess.TimeoutExpired, ValueError):
                pass
            if attempt + 1 < attempts:
                time.sleep(retry_delay)
        raise RuntimeError('OpenBao status unavailable')

    state = status()
    if not state['initialized']:
        raise RuntimeError('OpenBao is uninitialized; refusing recovery')
    if state['sealed']:
        material = json.loads(Path(key_file).read_text())
        if not isinstance(material, dict):
            raise RuntimeError('Valid existing unseal material required')
        shares = material.get('unseal_keys_b64') or material.get('unseal_keys_hex')
        if not isinstance(shares, list) or not shares or not all(isinstance(s, str) and s for s in shares):
            raise RuntimeError('Valid existing unseal shares required')
        for share in shares:
            result = subprocess.run(prefix + ['write', '-format=json', 'sys/unseal', '-'],
                                    input=json.dumps({'key': share}), capture_output=True,
                                    text=True, timeout=10)
            if result.returncode:
                raise RuntimeError('OpenBao unseal failed')
            state = status()
            if not state['initialized']:
                raise RuntimeError('OpenBao is uninitialized; refusing recovery')
            if not state['sealed']:
                break
        if state['sealed']:
            raise RuntimeError('OpenBao remains sealed')
    return {'initialized': True, 'sealed': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kubectl', type=Path, default=Path.home() / '.local/bin/kubectl')
    parser.add_argument('--context', default='k3d-openchoreo')
    parser.add_argument('--key-file', type=Path,
                        default=Path(__file__).resolve().parents[2] / 'private/openbao-init.json')
    parser.add_argument('--attempts', type=int, default=30)
    parser.add_argument('--retry-delay', type=float, default=2)
    args = parser.parse_args()
    if not 1 <= args.attempts <= 60 or not 0 <= args.retry_delay <= 10:
        parser.error('attempts must be 1..60 and retry-delay 0..10')
    try:
        print(json.dumps(unseal(**vars(args))))
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.SubprocessError):
        print('OpenBao recovery failed; check existing material and availability', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
