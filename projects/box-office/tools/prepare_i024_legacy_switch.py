"""Create a review copy of the legacy worker with an entry-only switch."""
import argparse
import hashlib
from pathlib import Path

BASE_SHA = '02791e7781152e66e25e197b0a2202c6963af694dec985394d04f4db321b4466'

PUBLIC_BASE_SHA = 'f5cc8e93dcbd1ef4a6981127bc0e10dc9ebda7370d0301a61d43ae669487cb3d'


def prepare(source, target):
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() not in (BASE_SHA, PUBLIC_BASE_SHA):
        raise ValueError('legacy_source_changed')
    code = raw.decode('utf8')
    anchor = '                if candidates:\n'
    cli = '    Watch(ap.parse_args()).run()'
    if code.count(anchor) != 1 or code.count(cli) != 1:
        raise ValueError('legacy_switch_anchor_changed')
    code = code.replace('def run(self):', 'def run(self, *, entries_enabled=True):')
    code = code.replace(anchor, '                if entries_enabled and candidates:\n')
    code = code.replace(cli, '    ap.add_argument("--disable-entries", action="store_true")\n'
                        '    args = ap.parse_args()\n'
                        '    Watch(args).run(entries_enabled=not args.disable_entries)')
    compile(code, str(target), 'exec')
    with target.open('xb') as output:
        output.write(code.encode('utf8'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('target', type=Path)
    args = parser.parse_args()
    prepare(args.source, args.target)
