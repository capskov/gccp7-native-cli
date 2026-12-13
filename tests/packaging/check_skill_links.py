"""Check repository or extracted Windows bundle links, and the installed Skill."""
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit


def check(root, layout):
    if layout == 'source':
        skill = root / '.agents/skills/gccp7-native-cli'
        refs = root
        extra = [root / 'AGENTS.md', root / 'README.md', root / 'llms.txt']
    elif layout == 'package':
        skill = root / 'skills/gccp7-native-cli'
        refs = skill / 'references'
        extra = [root / 'README.md', root / 'llms.txt', *sorted((root / 'docs').rglob('*.md'))]
    else:
        skill = root / 'gccp7-native-cli'
        refs = skill / 'references'
        extra = []
    assert [entry.parent.name for entry in sorted(skill.parent.glob('*/SKILL.md'))
            if entry.parent.name.startswith('gccp7-')] == ['gccp7-native-cli']
    entry = skill / 'SKILL.md'
    refs_in_skill = set(re.findall(r'`(docs/[^\s`]+\.md)`', entry.read_text(encoding='utf-8-sig')))
    minimum = {'docs/agent-commands.md', 'docs/quantity-input.md', 'docs/quota-reuse.md',
               'docs/template-plan.md', 'docs/estimate-check.md', 'docs/read-session.md',
               'docs/section-run.md', 'docs/quantity-workflow.md', 'docs/estimate-workflow.md',
               'docs/estimating/professional-decisions.md', 'docs/estimating/office-practices.md',
               'docs/estimating/efficiency.md', 'docs/estimating/cases.md',
               'docs/estimating/special-topics.md', 'docs/diagnostics.md'}
    assert minimum <= refs_in_skill, minimum - refs_in_skill
    cli = (refs / 'docs/command-reference.md').read_text(encoding='utf-8-sig')
    entry_text = entry.read_text(encoding='utf-8-sig')
    for command in ('template-plan', 'estimate-report', 'quota-reuse-plan', 'command-status'):
        assert command in entry_text and f'## gccp {command}\n' in cli, command
    for flag in ('--emit-plan', '--emit-section-items', '--after-command'):
        assert flag in cli and flag in (refs / 'docs/template-plan.md').read_text(encoding='utf-8-sig'), flag
    assert 'quota-reuse-plan --estimate' in (refs / 'docs/quota-reuse.md').read_text(encoding='utf-8-sig')
    failures = [name for name in sorted(refs_in_skill) if not (refs / name).is_file()]
    pages = [entry, refs / 'README.md', refs / 'llms.txt', *sorted((refs / 'docs').rglob('*.md')), *extra]
    for page in set(pages):
        for link in re.findall(r'\]\(([^\s)]+)\)', page.read_text(encoding='utf-8-sig')):
            parsed = urlsplit(link.strip('<>'))
            if parsed.scheme or parsed.netloc or not parsed.path:
                continue
            target = (page.parent / unquote(parsed.path)).resolve()
            if not target.exists():
                failures.append(f'{page.relative_to(root)} -> {link}')
    assert not failures, '\n'.join(failures)
    print(f'{layout}: {len(refs_in_skill)} Skill routes and local links in {len(set(pages))} pages OK')


if __name__ == '__main__':
    check(Path(sys.argv[1]).resolve(), sys.argv[2])
