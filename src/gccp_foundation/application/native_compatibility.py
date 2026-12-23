"""Report installed component compatibility without opening GCCP or an engineering file."""
import ctypes
from functools import lru_cache
import json
from importlib.resources import files
import os
from pathlib import Path, PureWindowsPath
import struct

from gccp_foundation.execution.profiles import file_sha256

_DEFAULT = PureWindowsPath(r"C:\Program Files\Glodon\GCCP\7.0-X64")
_PROFILES = (
    ("estimate", "gccp7-bj2025-local-session.json"),
    ("estimate", "gccp7-bj2025-local-session-build548.json"),
    ("budget", "gccp7-bj2021-budget.json"),
)
_DIRECTORY = files("gccp_foundation").joinpath("resources", "profiles")


def file_version(path):
    if os.name != "nt":
        return None
    from ctypes import wintypes as w

    api = ctypes.WinDLL("version", use_last_error=True)
    size = api.GetFileVersionInfoSizeW
    size.argtypes = (w.LPCWSTR, ctypes.POINTER(w.DWORD))
    size.restype = w.DWORD
    read = api.GetFileVersionInfoW
    read.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p)
    read.restype = w.BOOL
    query = api.VerQueryValueW
    query.argtypes = (ctypes.c_void_p, w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.UINT))
    query.restype = w.BOOL
    count = size(str(path), None)
    if not count or count > 4 * 1024 * 1024:
        return None
    data = ctypes.create_string_buffer(count)
    value, length = ctypes.c_void_p(), w.UINT()
    if not read(str(path), 0, count, data) or not query(data, "\\", ctypes.byref(value), ctypes.byref(length)):
        return None
    if length.value < 16:
        return None
    signature, _, high, low = struct.unpack("<4I", ctypes.string_at(value, 16))
    if signature != 0xFEEF04BD:
        return None
    return ".".join(map(str, (high >> 16, high & 65535, low >> 16, low & 65535)))


def compatibility_report(install_root=None, *, cli_version, profile_dir=_DIRECTORY):
    root = Path(install_root or os.environ.get("GCCP7_INSTALL_ROOT") or str(_DEFAULT))

    @lru_cache(maxsize=None)
    def observe(relative):
        file = root.joinpath(*relative.parts)
        try:
            return file_sha256(file), file_version(file) if file.suffix.lower() == ".exe" else None, None
        except FileNotFoundError:
            return None, None, "missing"
        except OSError:
            return None, None, "unreadable"

    profiles = []
    for kind, name in _PROFILES:
        definition = json.loads((profile_dir / name).read_text(encoding="utf-8-sig"))
        components = []
        for absolute, expected in definition["fingerprints"].items():
            relative = PureWindowsPath(absolute).relative_to(_DEFAULT)
            actual, version, error = observe(relative)
            components.append(dict(
                component=relative.as_posix(),
                status=error or ("match" if actual == expected.lower() else "mismatch"),
                **({"file_version": version} if version else {}),
            ))
        profiles.append(dict(
            workflow=kind, build=name.removesuffix(".json"),
            components_match=bool(components) and all(c["status"] == "match" for c in components),
            components=components,
        ))
    workflows = {}
    for kind in ("estimate", "budget"):
        candidates = [p for p in profiles if p["workflow"] == kind]
        workflows[kind] = (
            "component_match_only" if any(p["components_match"] for p in candidates) else
            ("components_missing" if all(c["status"] == "missing" for p in candidates for c in p["components"])
             else "unsupported_or_incomplete")
        )
    return dict(
        cli_version=cli_version, platform=os.name, python_bits=struct.calcsize("P") * 8,
        workflows=workflows, profiles=profiles,
        offline_commands=["catalog search", "price-catalog", "estimate-report", "template-plan"],
        project_opened=False, native_gate_changed=False,
        note="Component match is not authorization, licensing, project identity or write readiness. Offline commands still require their own inputs.",
    )
