"""Bundled source assets and configurable local x64 build tools."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from contextlib import contextmanager
from tempfile import TemporaryDirectory

from gccp_foundation.application.native_cli import Rejected


RESOURCES = Path(__file__).resolve().parents[1] / 'resources'
TEMPLATES = RESOURCES / 'native'
PROFILE_ID = 'gccp7-bj2025-local-session'
BUDGET_PROFILE = 'gccp7-bj2021-budget'


def profile_path(profile_id=PROFILE_ID, *, allow_budget=False):
    if profile_id == BUDGET_PROFILE and allow_budget:
        return RESOURCES / 'profiles' / (BUDGET_PROFILE + '.json')
    if profile_id != PROFILE_ID:
        raise Rejected('PROFILE_UNSUPPORTED', 'Profile not enabled for this operation')
    from gccp_foundation.domain.errors import FoundationError
    from gccp_foundation.execution.profiles import RuntimeProfile

    folder = RESOURCES / 'profiles'
    primary = folder / (profile_id + '.json')
    for candidate in (primary, folder / (profile_id + '-build548.json')):
        try:
            RuntimeProfile.load(candidate).verify()
        except FoundationError:
            continue
        return candidate
    # Preserve the standard path and component-specific diagnostic on an unsupported build.
    return primary


def toolchain():
    paths = {}
    for name in ('GCCP7_MSVC_ROOT', 'GCCP7_WINDOWS_SDK_ROOT', 'GCCP7_QT_ROOT'):
        p = Path(os.environ.get(name, ''))
        if not p.is_absolute() or not p.is_dir():
            raise Rejected('BUILD_ENVIRONMENT_MISSING', f'Set {name} to an absolute existing directory')
        paths[name] = p
    vc, sdk, qt = paths.values()
    version = os.environ.get('GCCP7_WINDOWS_SDK_VERSION', '')
    if not re.fullmatch(r'\d+\.\d+\.\d+\.\d+', version):
        raise Rejected('BUILD_ENVIRONMENT_MISSING', 'Set GCCP7_WINDOWS_SDK_VERSION')
    required = [vc/'bin/Hostx64/x64'/name for name in ('cl.exe', 'dumpbin.exe')]
    required += [sdk/'Include'/version/name for name in ('ucrt', 'shared', 'um')]
    required += [qt/'lib'/f'Qt5{lib}.lib' for lib in ('Core','Gui','Widgets')]
    if any(not p.exists() for p in required):
        raise Rejected('BUILD_ENVIRONMENT_MISSING', 'Configured MSVC, Windows SDK or Qt SDK is incomplete')
    if os.name != 'nt':
        raise Rejected('BUILD_ENVIRONMENT_MISSING', 'Native execution requires Windows')
    return vc, sdk, qt, version


def sdk_prefix():
    # Only the fixed Windows and Qt includes, before the first project header.
    text = (TEMPLATES/'bridge.cpp.in').read_text(encoding='utf-8')
    prefix, marker, _ = text.partition('#include "export_current_index.h"')
    if not marker or not prefix.endswith('#include <functional>\n') or '__' in prefix:
        raise Rejected('RUNTIME_CHANGED', 'Unexpected SDK header boundary')
    return prefix


def with_sdk_boundary(source):
    prefix = sdk_prefix()
    if not source.startswith(prefix) or '#pragma hdrstop' in source:
        raise Rejected('RUNTIME_CHANGED', 'Expected the fixed SDK includes before all command inputs')
    return prefix + '#pragma hdrstop\n' + source[len(prefix):]


@contextmanager
def batch_headers():
    """One in-memory owner, no reuse across CLI invocations or command DLLs."""
    with TemporaryDirectory(prefix='gccp-sdk-',ignore_cleanup_errors=True) as scratch:
        yield _BatchHeaders(Path(scratch).resolve())


class _BatchHeaders:
    def __init__(self, scratch):
        self.scratch = scratch
        self.pins = None

    def inputs(self):
        def sha(path):
            with path.open('rb') as stream:
                return hashlib.file_digest(stream,'sha256').hexdigest()
        return {f:sha(self.scratch/f) for f in ('sdk.cpp','sdk.pch','sdk.obj')}

    def verify(self):
        if self.pins != self.inputs():
            raise Rejected('RUNTIME_CHANGED', 'Batch SDK compiler inputs changed')

    def prepare(self,source,flags,env,stream,log):
        body = sdk_prefix() + '#pragma hdrstop\n'
        if not source.read_text(encoding='utf-8').startswith(body):
            raise Rejected('RUNTIME_CHANGED','Unexpected command content in SDK prefix')
        config = (tuple(flags),env['INCLUDE'],env['LIB'])
        pch = self.scratch/'sdk.pch'
        obj = self.scratch/'sdk.obj'
        if self.pins is None:
            sdk = self.scratch/'sdk.cpp'
            with sdk.open('x',encoding='utf-8',newline='\n') as file:
                file.write(body)
            built = subprocess.run([*flags,'/c','/Yc',f'/Fp{pch}',f'/Fo{obj}',str(sdk)],
                                   cwd=self.scratch,env=env,stdout=stream,stderr=subprocess.STDOUT,
                                   timeout=120,creationflags=0x08000000)
            if (built.returncode or sdk.read_bytes()!=body.encode() or not pch.is_file()
                    or not obj.is_file() or not pch.stat().st_size or not obj.stat().st_size):
                raise Rejected('RUNTIME_BUILD_FAILED','Batch header build failed. Inspect '+str(log))
            self.config = config
            self.pins = self.inputs()
        else:
            if self.config != config:
                raise Rejected('RUNTIME_CHANGED','Compiler configuration changed within batch')
            self.verify()
        return ['/Yu',f'/Fp{pch}',str(obj)]


def compile_bridge(directory, *, headers=None):
    """Compile once per fresh runtime. Never share command-specific binaries."""
    vc, sdk, qt, version = toolchain()
    tools = vc / 'bin/Hostx64/x64'
    directory = directory.resolve(strict=True)
    output = directory / 'build'
    output.mkdir(exist_ok=False)
    source = directory / 'bridge.cpp'
    binary = output / 'gccp_business.dll'
    env = os.environ.copy()
    for option in ('CL', '_CL_', 'LINK', '_LINK_'):
        env.pop(option, None)
    env['INCLUDE'] = ';'.join(map(str, [vc / 'include', *(
        sdk / 'Include' / version / name for name in ('ucrt', 'shared', 'um'))]))
    env['LIB'] = ';'.join(map(str, [vc / 'lib/x64', sdk / 'Lib' / version / 'um/x64',
                                    sdk / 'Lib' / version / 'ucrt/x64']))
    env['PATH'] = f"{tools};{qt / 'bin'};{env.get('PATH', '')}"
    flags = [str(tools / 'cl.exe'), '/nologo', '/LD', '/EHsc', '/MD', '/utf-8', '/std:c++14',
             '/DQT_NO_DEBUG', '/DNDEBUG',
             *(f"/I{qt / 'include' / name}" for name in ('', 'QtCore', 'QtGui', 'QtWidgets'))]

    def inputs():
        return {name: hashlib.sha256((directory / name).read_bytes()).hexdigest().upper()
                for name in ('bridge.cpp', 'operations.h', 'export_current_index.h', 'current_selection.h')}

    original = inputs()
    log = directory / 'build.log'
    with log.open('xb') as stream:
        extra = headers.prepare(source,flags,env,stream,log) if headers else []
        command = [*flags,*extra,f"/Fo{output / 'bridge.obj'}",f'/Fe{binary}',str(source),'/link',
                   f"/LIBPATH:{qt / 'lib'}",'Qt5Core.lib','Qt5Gui.lib','Qt5Widgets.lib']
        built = subprocess.run(command, cwd=directory, env=env, stdout=stream, stderr=subprocess.STDOUT,
                               timeout=120, creationflags=0x08000000)
    if built.returncode or not binary.is_file() or not binary.stat().st_size:
        raise Rejected('RUNTIME_BUILD_FAILED', 'No application action dispatched. Inspect ' + str(log))
    if original != inputs():
        raise Rejected('RUNTIME_CHANGED', 'Native sources changed during compilation')
    if headers:
        headers.verify()
    # Keep the provenance schema consumed by existing clients.
    header = dict(Algorithm='SHA256', Hash=original['operations.h'], Path=str(directory / 'operations.h'))
    provenance = dict(source=str(source), source_sha256=original['bridge.cpp'],
                      binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest().upper(),
                      dumpbin=str(tools / 'dumpbin.exe'), inputs=original)
    if headers:
        provenance['batch_sdk_sha256'] = headers.pins
    for name, data in [('operations', header), ('build', provenance)]:
        (output / f'{name}-provenance.json').write_text(json.dumps(data, indent=2), encoding='utf-8')
