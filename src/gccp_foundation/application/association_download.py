"""Download a published Beijing association price PDF without touching a project."""
import hashlib
import re
from urllib.request import HTTPRedirectHandler, build_opener


OFFICIAL_PDF = re.compile(
    r"https://(?:www\.)?bcebca\.org\.cn/HelpUpFile/\d{8}/[A-Za-z0-9_-]+\.pdf")
MAX_BYTES = 24 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download_association_pdf(url, output, *, open_url=None):
    if not OFFICIAL_PDF.fullmatch(url):
        raise ValueError("Use the official association PDF attachment HTTPS URL")
    if output.suffix.lower() != ".pdf":
        raise ValueError("Use a new .pdf output path")
    if output.exists():
        raise FileExistsError(output)
    reader = open_url or build_opener(NoRedirect()).open
    with reader(url, timeout=25) as response:
        payload = response.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES or not payload.startswith(b"%PDF-") or b"%%EOF" not in payload[-2048:]:
        raise ValueError("The response is not a complete PDF within the size limit")
    with output.open("xb") as stream:
        stream.write(payload)
    return {"url": url, "path": str(output.resolve()), "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(), "kind": "official_source_pdf",
            "native_package": False, "business_dispatches": 0}
