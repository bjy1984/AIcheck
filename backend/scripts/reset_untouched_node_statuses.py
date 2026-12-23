"""把从没办理过、却显示「需补正」「待审查」「待人工确认」的节点改回「待提交」。

## 为什么必须有

业务包模板里给演示项目摆的初始状态（节点 16、24、40）被真项目照抄，项目一建好建设方就看到
「监检已退回」。2026-12-23 审计第 3 批：线上 124 个项目里 120 个这样。新建项目已改为全部从
「待提交」开始，这里改存量。

## 只改没人动过的节点

同时满足才改：状态正好是模板里那个演示状态；修订号还是 1（状态每变一次修订号就加一）；
这个节点没有挂载资料、审查意见、补正单、AI 审查记录、提交记录。

## 用法

    docker exec aicheck-api python3 /app/scripts/reset_untouched_node_statuses.py [--apply] [--project P-xxx]

不加 --apply 是 dry-run，只报告不动库。
"""

from __future__ import annotations

import sys
from collections import Counter
from typing import Any

sys.path.insert(0, "/app")

from libs.business_pack.loader import NEW_NODE_STATUS, load_business_pack
from libs.contracts.responses import server_time

DEFAULT_PACK_ID = "engineering_inspection_v1"
ACTIVITY_COLLECTIONS = ("bindings", "review_opinions", "rectifications", "ai_runs", "review_runs", "node_evidence_links")


def _node_ids(row: dict[str, Any]) -> set[int]:
    values = [row.get("nodeId"), *(row.get("nodeIds") or [])]
    return {int(value) for value in values if str(value or "").isdigit()}


def untouched_demo_status_nodes(state: dict[str, Any], project_id: str | None = None) -> list[dict[str, Any]]:
    touched: set[tuple[str, int]] = set()
    for collection in (*ACTIVITY_COLLECTIONS, "submissions"):
        for row in state.get(collection) or []:
            if isinstance(row, dict):
                touched.update((str(row.get("projectId") or ""), node_id) for node_id in _node_ids(row))
    demo_status: dict[str, dict[int, str]] = {}
    rows = []
    for node in state.get("tree_nodes") or []:
        pid = str(node.get("projectId") or "")
        if project_id and pid != project_id:
            continue
        pack_id = str(node.get("businessPackId") or DEFAULT_PACK_ID)
        if pack_id not in demo_status:
            try:
                templates = load_business_pack(pack_id)["nodeTemplates"]
            except (KeyError, FileNotFoundError, ValueError):
                templates = []
            demo_status[pack_id] = {
                int(item["nodeId"]): item["defaultStatus"]
                for item in templates
                if item.get("defaultStatus") != NEW_NODE_STATUS
            }
        node_id = int(node.get("nodeId") or 0)
        if (
            node.get("status") == demo_status[pack_id].get(node_id)
            and int(node.get("revision") or 1) == 1
            and (pid, node_id) not in touched
        ):
            rows.append(node)
    return rows


def main() -> int:
    from libs.db.repository import flush_state_records, load_state, repo

    project_id = sys.argv[sys.argv.index("--project") + 1] if "--project" in sys.argv else None
    load_state()
    rows = untouched_demo_status_nodes(repo.state, project_id)
    projects = {str(row.get("projectId")) for row in rows}
    counts = Counter((int(row["nodeId"]), row["status"]) for row in rows)
    print(f"[{server_time()}] 没人办理过却带演示状态的节点 {len(rows)} 个，分布在 {len(projects)} 个项目")
    for (node_id, status), count in sorted(counts.items()):
        print(f"  节点 {node_id}「{status}」 {count} 个")
    if "--apply" not in sys.argv:
        print("（dry-run。加 --apply 才落库）")
        return 0
    for row in rows:
        row["status"] = NEW_NODE_STATUS
        row["fileCount"] = 0
        row["revision"] = int(row.get("revision") or 1) + 1
    if rows:
        flush_state_records({"tree_nodes": rows})  # 只写改动的节点，不整表覆盖别人刚存的
    print(f"已改回「{NEW_NODE_STATUS}」 {len(rows)} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
