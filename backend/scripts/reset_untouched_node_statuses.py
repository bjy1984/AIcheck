"""把从没办理过、却显示「需补正」「待审查」「待人工确认」的节点改回「待提交」。

## 为什么必须有

业务包模板里给演示项目摆的初始状态（节点 16、24、40）被真项目照抄，项目一建好建设方就看到
「监检已退回」。2026-12-23 审计第 3 批：线上 124 个项目里 120 个这样。新建项目已改为全部从
「待提交」开始，这里改存量。

## 只改没人动过的节点

同时满足才改：状态正好是模板里那个演示状态；修订号还是 1（状态每变一次修订号就加一）；
这个节点没有挂载资料、审查意见、补正单、AI 审查记录、提交记录。

默认跳过三类，只在报告里数出来：夜间探针留下的「写操作审计」项目、已归档的项目、没有项目记录的残留节点。

## 内存

不整库 load_state（整库约 5.7 GB，会被内核杀掉）：节点和项目按院载入，
「有没有人办理过」只用 SQL 取项目号和节点号，不取 AI 记录的正文。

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
from libs.db.repository import STATE_COLLECTIONS

DEFAULT_PACK_ID = "engineering_inspection_v1"
PROBE_PROJECT_MARK = "写操作审计"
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


def skip_reason(project: dict[str, Any] | None) -> str | None:
    if project is None:
        return "没有项目记录"
    if PROBE_PROJECT_MARK in str(project.get("name") or ""):
        return "夜间探针的项目"
    if project.get("status") == "已归档":
        return "已归档"
    return None


def activity_from_database(tenant_id: str) -> dict[str, list[dict[str, Any]]]:
    """只取项目号和节点号。AI 记录的正文有上百 MB，不能为了数有没有而整份载入。"""
    import psycopg

    from libs.db.postgres import postgres_dsn

    keys = (*ACTIVITY_COLLECTIONS, "submissions")
    collections = {STATE_COLLECTIONS[key]: key for key in keys}
    found: dict[str, list[dict[str, Any]]] = {key: [] for key in keys}
    with psycopg.connect(postgres_dsn()) as connection:
        connection.read_only = True
        for collection, project, node_id, node_ids in connection.execute(
            "SELECT collection, payload->>'projectId', payload->>'nodeId', payload->'nodeIds' "
            "FROM aicheck_state WHERE tenant_id = %s AND collection = ANY(%s)",
            (tenant_id, list(collections)),
        ):
            found[collections[collection]].append({"projectId": project, "nodeId": node_id, "nodeIds": node_ids or []})
    return found


def main() -> int:
    from libs.db.repository import flush_state_records, load_state, repo
    from libs.security.tenant import reset_request_tenant_id, set_request_tenant_id

    project_id = sys.argv[sys.argv.index("--project") + 1] if "--project" in sys.argv else None
    apply = "--apply" in sys.argv
    total = 0
    skipped: Counter[str] = Counter()
    print(f"[{server_time()}] 没人办理过却带演示状态的节点")
    for tenant_id in repo.persisted_tenant_ids():
        token = set_request_tenant_id(tenant_id)
        try:
            load_state({"projects", "tree_nodes"}, tenant_id=tenant_id)
            projects = {str(item.get("id")): item for item in repo.state.get("projects") or []}
            state = {"tree_nodes": repo.state.get("tree_nodes") or [], **activity_from_database(tenant_id)}
            chosen: list[dict[str, Any]] = []
            for row in untouched_demo_status_nodes(state, project_id):
                reason = skip_reason(projects.get(str(row.get("projectId"))))
                if reason:
                    skipped[reason] += 1
                else:
                    chosen.append(row)
            for pid in sorted({str(row["projectId"]) for row in chosen}):
                nodes = "、".join(
                    f"{row['nodeId']}「{row['status']}」" for row in chosen if str(row["projectId"]) == pid
                )
                print(f"  {tenant_id} {pid} {projects[pid].get('name')}：{nodes}")
            total += len(chosen)
            if apply and chosen:
                for row in chosen:
                    row["status"] = NEW_NODE_STATUS
                    row["fileCount"] = 0
                    row["revision"] = int(row.get("revision") or 1) + 1
                    row.setdefault("tenantId", tenant_id)
                flush_state_records({"tree_nodes": chosen})  # 只写改动的节点，不整表覆盖别人刚存的
        finally:
            reset_request_tenant_id(token)
    for reason, count in skipped.most_common():
        print(f"  跳过 {count} 个：{reason}")
    print(f"已改回「{NEW_NODE_STATUS}」 {total} 个" if apply else f"共 {total} 个（dry-run。加 --apply 才落库）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
