"""Refresh CLI help blocks while retaining the editorial notes beside each command."""
import argparse
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
from gccp_foundation.application.native_cli import build_parser


def commands(parser):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child in action.choices.values():
                yield child.prog, child.format_help().rstrip()
                yield from commands(child)


def render(original):
    os.environ.update(COLUMNS='100', NO_COLOR='1')
    help_text = dict(commands(build_parser('gccp')))
    intro, *sections = re.split(r'^## (gccp [^\n]+)\n', original, flags=re.M)
    notes = {}
    for name, body in zip(sections[::2], sections[1::2], strict=True):
        if name in notes or name not in help_text:
            raise ValueError(f'Review duplicate or obsolete command notes for {name}')
        notes[name] = re.sub(r'~~~text\n.*?\n~~~', '', body, flags=re.S).strip()
    pages = [intro.strip()]
    # Retain existing ordering. Newly added help sections follow in CLI order.
    for name in dict.fromkeys([*notes, *help_text]):
        page = f'## {name}\n\n~~~text\n{help_text[name]}\n~~~'
        if notes.get(name):
            page += '\n\n' + notes[name]
        pages.append(page)
    return '\n\n'.join(pages) + '\n', len(help_text)


def comparable_help(document):
    """Ignore only wrapping/indentation inside generated argparse help fences.

    Python minor versions format usage differently with identical argument tokens.
    Preserve all headers, notes, fence boundaries and token order.
    """
    return re.sub(
        r'(?ms)^~~~text\n(.*?)\n~~~$',
        lambda match: '~~~text\n' + ' '.join(match.group(1).split()) + '\n~~~',
        document,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--update', action='store_true')
    path = ROOT / 'docs/command-reference.md'
    original = path.read_text(encoding='utf-8-sig')
    expected, count = render(original)
    if parser.parse_args().update:
        path.write_text(expected, encoding='utf-8', newline='\n')
    elif comparable_help(expected) != comparable_help(original):
        raise SystemExit('CLI help changed. Run python tests/packaging/command_reference.py --update')
    print(f'{count} command help sections checked')
