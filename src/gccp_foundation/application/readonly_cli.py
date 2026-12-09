"""Candidate executable exposing observation only, separate from installed gccp."""
import sys
from .native_cli import main as native_main

VERSION='0.3.3.dev1'

def main(argv=None):
    args=list(sys.argv[1:] if argv is None else argv)
    if args == ['--version']:
        print('gccp-readonly-candidate '+VERSION)
        return 0
    if not args or args in (['-h'], ['--help']):
        print('gccp-readonly-candidate: read-open | doctor | --version\n'
              'No write/save/upgrade commands. Use read-open --help for exact file and navigation options.')
        return 0
    if args[0] not in ('read-open','doctor'):
        print('{"status":"blocked","error":{"code":"CANDIDATE_READONLY","message":"Write and unverified operations are disabled"}}')
        return 2
    return native_main(args)

if __name__=='__main__':
    raise SystemExit(main())
