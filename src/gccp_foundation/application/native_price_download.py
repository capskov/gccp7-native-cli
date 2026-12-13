"""Download one original Guangcai issue, distinctly from the association PDF."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from .information_prices import NATIVE_PRICE_SOURCES, read_native_price_source


class NativePriceDownloadError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def issue_paths(source, period, cache=None):
    if not re.fullmatch(r"20\d\d-(?:0[1-9]|1[0-2])", period):
        raise NativePriceDownloadError('PRICE_PERIOD_INVALID', 'Use YYYY-MM')
    if source not in NATIVE_PRICE_SOURCES:
        raise NativePriceDownloadError('PRICE_SOURCE_INVALID', 'Unknown native information-price source')
    if cache is None:
        if 'APPDATA' not in os.environ:
            raise NativePriceDownloadError('PRICE_CACHE_UNAVAILABLE', 'Provide the native Windows cache path')
        cache = Path(os.environ['APPDATA']) / 'GrandSoft' / 'CMJGB' / 'jgb-main'
    year, month = period.split('-')
    suffix = NATIVE_PRICE_SOURCES[source][0]
    return tuple(Path(cache) / f'北京_XXJ_{year}_{m}月{suffix}' for m in dict.fromkeys((month, str(int(month)))))


def read_native_issue(source, period, *, cache=None, allow_absent=False):
    paths = issue_paths(source, period, cache)
    available = [x for x in paths if x.exists()]
    if not available:
        if allow_absent:
            return None, None
        raise NativePriceDownloadError('PRICE_PACKAGE_NOT_LOCAL', 'The requested source and month are not downloaded')
    if len(available) != 1:
        raise NativePriceDownloadError('PRICE_PACKAGE_AMBIGUOUS', 'Multiple original package folders for one issue')
    path = available[0]
    if not path.is_dir() or path.is_symlink() or path.resolve().parent != path.parent.resolve():
        raise NativePriceDownloadError('PRICE_PACKAGE_INVALID', 'Expected original vendor cache directory')
    quotes = read_native_price_source(path, source)
    if not quotes or any(q['quote_month'] != period or q['source'] != NATIVE_PRICE_SOURCES[source][2] for q in quotes):
        raise NativePriceDownloadError('PRICE_PACKAGE_INVALID', 'Original package is empty or failed source/month readback')
    return path, quotes


def download_native_price(source, period, window_handle=None, *, text=None):
    path, quotes = read_native_issue(source, period, allow_absent=True)
    receipt = dict(result='already_local', steps=[])
    if path is None:
        if sys.platform != 'win32' or type(window_handle) is not int or window_handle <= 0:
            raise NativePriceDownloadError('PRICE_WINDOW_REQUIRED', 'Open GCCP7 on Windows and supply its exact MainWindowHandle')
        helper = Path(__file__).resolve().parent.parent / 'resources' / 'native' / 'gccp-price-native-download.exe'
        if not helper.is_file():
            raise NativePriceDownloadError('PRICE_HELPER_NOT_BUILT', 'Use the Windows build or compile the native price helper')
        try:
            result = subprocess.run([str(helper), period, str(window_handle), source],
                                    capture_output=True, encoding='utf-8', timeout=135, check=False)
            raw = json.loads(result.stdout)
        except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired) as exc:
            raise NativePriceDownloadError('PRICE_DOWNLOAD_UNVERIFIED',
                                           'Download result unknown; check native cache before retrying') from exc
        if result.returncode or raw.get('status') not in ('downloaded', 'already_local'):
            raise NativePriceDownloadError('PRICE_DOWNLOAD_BLOCKED',
                f"{raw.get('step', 'native helper')}: {raw.get('reason', 'unverified')}; check cache before retrying")
        path, quotes = read_native_issue(source, period)
        if raw.get('period') != period or Path(raw.get('package', '')).resolve() != path.resolve():
            raise NativePriceDownloadError('PRICE_RECEIPT_MISMATCH', 'Native receipt does not match readback')
        receipt = dict(result=raw['status'], steps=raw.get('steps', []))
    filtered = []
    if text:
        term = text.casefold()
        filtered = [q for q in quotes if term in f"{q['material']} {q['specification']}".casefold()]
    return dict(receipt, source=source, period=period, package=str(path), verified_rows=len(quotes),
                matched_rows=len(filtered), sample=filtered[:5], business_dispatches=0)
