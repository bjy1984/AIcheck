"""一份报告现在能下载哪个正式文件。

签发之后、归档之前，建设方的页面原来只有「查看」，拿不到文件（2026-12-23 审计第 3 批）。
只给与当前报告版本一致的那次导出：复核完成时导出、之后又签发的，文件里写的还是旧状态。
"""

from __future__ import annotations

from typing import Any

REPORT_FINAL_STATUSES = frozenset({"已签发", "已归档"})


def downloadable_report_export_id(state: dict[str, Any], report: dict[str, Any]) -> str | None:
    if report.get("status") not in REPORT_FINAL_STATUSES:
        return None
    report_id = str(report.get("id") or "")
    if report.get("status") == "已归档":
        # 归档时用的是哪个文件，下载的就是哪个
        archived = next(
            (item for item in state.get("archive_items", []) if str(item.get("reportId") or "") == report_id), None
        )
        return str((archived or {}).get("exportId") or "") or None
    revision = int(report.get("revision") or 1)
    current = [
        item
        for item in state.get("export_tasks", [])
        if str(item.get("reportId") or "") == report_id
        and int(item.get("reportRevision") or 0) == revision
        and item.get("status") == "可下载"
        and item.get("downloadUrl")
    ]
    latest = max(current, key=lambda item: str(item.get("finishedAt") or item.get("createdAt") or ""), default=None)
    return str(latest["id"]) if latest else None
