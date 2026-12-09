"""Dependency-free pure Python PDF generator for Governance Evidence Packs."""

from __future__ import annotations

from typing import TYPE_CHECKING, List, Optional

from semabridge.governance.parity_and_truth import (
    build_parity_preview,
    list_evidence_approvals,
)
from semabridge.store import ControlPlaneStore

if TYPE_CHECKING:
    from semabridge.connectors import EndpointRegistry


def _pdf_escape(text: str) -> str:
    """Escape characters special to PDF literal strings and strip non-Latin-1."""
    cleaned = "".join(ch if 32 <= ord(ch) <= 126 else "?" for ch in str(text))
    return cleaned.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap_line(text: str, width: int = 92) -> List[str]:
    if len(text) <= width:
        return [text]
    out: List[str] = []
    remaining = text
    while len(remaining) > width:
        split_at = remaining.rfind(" ", 0, width)
        if split_at <= 0:
            split_at = width
        out.append(remaining[:split_at])
        remaining = remaining[split_at:].lstrip()
    if remaining:
        out.append(remaining)
    return out


def _render_pdf_pages(lines: List[str], lines_per_page: int = 48) -> bytes:
    """Assemble a valid multi-page %PDF-1.4 binary using Helvetica."""
    pages_lines: List[List[str]] = [
        lines[i : i + lines_per_page] for i in range(0, max(1, len(lines)), lines_per_page)
    ]

    # Object numbers:
    # 1 = Catalog, 2 = Pages, 3 = Font (Helvetica),
    # then for each page i: page_obj = 4 + 2*i, content_obj = 5 + 2*i
    objects: List[bytes] = []
    num_pages = len(pages_lines)
    page_refs = " ".join(f"{4 + 2 * i} 0 R" for i in range(num_pages))

    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{page_refs}] /Count {num_pages} >>".encode("ascii"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    for i, page in enumerate(pages_lines):
        page_num = 4 + 2 * i
        content_num = page_num + 1
        stream_cmds = ["BT", "/F1 9 Tf", "40 760 Td", "14 TL"]
        for idx, raw_line in enumerate(page):
            escaped = _pdf_escape(raw_line)
            if idx == 0:
                stream_cmds.append(f"({escaped}) Tj")
            else:
                stream_cmds.append(f"T* ({escaped}) Tj")
        stream_cmds.append("ET")
        stream_bytes = "\n".join(stream_cmds).encode("latin-1", errors="replace")

        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_num} 0 R >>".encode("ascii")
        )
        objects.append(
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: List[int] = [0]
    for obj_id, body in enumerate(objects, start=1):
        offsets.append(len(buf))
        buf.extend(f"{obj_id} 0 obj\n".encode("ascii"))
        buf.extend(body)
        buf.extend(b"\nendobj\n")

    xref_offset = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    buf.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)


def export_evidence_pdf_bytes(
    store: ControlPlaneStore,
    project_id: str,
    actor: str,
    tenant_id: str = "default",
    registry: Optional[EndpointRegistry] = None,
) -> bytes:
    """Build a valid PDF Governance Evidence Pack with zero external dependencies."""
    parity = build_parity_preview(
        store, project_id=project_id, actor=actor, tenant_id=tenant_id, registry=registry
    )
    approvals = list_evidence_approvals(store, project_id, actor, tenant_id)

    lines: List[str] = [
        "SemaBridge Governance Evidence Pack",
        "=" * 60,
        f"Project ID:      {parity.get('project_id', project_id)}",
        f"Snapshot Hash:   {parity.get('snapshot_hash', '')}",
        f"Deployed Object: {parity.get('deployed_view', '')}",
        f"Parity Checks:   {len(parity.get('checks', []))}",
        f"Approvals:       {len(approvals)}",
        "",
        "1. PARITY CHECKS",
        "-" * 60,
    ]
    for c in parity.get("checks", []):
        lines.extend(_wrap_line(f"* {c.get('metric_id')} ({c.get('source_name')}) [{c.get('target_kind')}]"))
        if c.get("target_query"):
            lines.extend(_wrap_line(f"  Target SQL: {c['target_query']}"))

    lines.extend(["", "2. EVIDENCE APPROVALS", "-" * 60])
    if not approvals:
        lines.append("No evidence approvals recorded yet.")
    else:
        for a in approvals:
            lines.extend(
                _wrap_line(
                    f"* {a.get('approval_id')} | {a.get('approved_by')} | {a.get('created_at')} | "
                    f"hash={a.get('snapshot_hash')}"
                )
            )
            if a.get("notes"):
                lines.extend(_wrap_line(f"  Notes: {a['notes']}"))

    return _render_pdf_pages(lines)
