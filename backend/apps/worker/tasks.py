from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from apps.ocr_service.service import ocr_service
from apps.worker.celery_app import celery_app
from libs.aliyun_ocr import AliyunOcrError, AliyunOcrRetryableError
from libs.audit_runtime import audit_runtime_for_run, audit_runtime_public_config
from libs.auto_review import (
    consume_auto_review_evidence_events as consume_auto_review_events,
)
from libs.auto_review import (
    dispatch_pending_auto_review_candidates,
    finalize_running_project_review_runs,
)
from libs.auto_review import (
    scan_due_auto_review_policies as scan_due_auto_review_projects,
)
from libs.business_pack import build_ai_review_prompt, load_business_pack, matching_rule_for_node
from libs.contracts.responses import server_time
from libs.db.repository import (
    STATE_COLLECTIONS,
    ensure_collections_loaded,
    flush_state,
    flush_state_records,
    load_ocr_task_state,
    load_state,
    repo,
    sync_state_records,
)
from libs.deepseek_runtime import DeepSeekAuditClient, deepseek_runtime_public_config
from libs.document_ai_shadow import (
    EVIDENCE_PRIOR_VERSION,
    build_evidence_prior,
    compare_shadow_to_baseline,
    document_ai_shadow_enabled,
    stable_payload_hash,
    validate_shadow_attribution,
)
from libs.document_audit_pipeline_comparison import (
    QwenVisionAuditClient,
    build_deepseek_messages,
    build_qwen_vision_messages,
    build_shared_industry_context,
    collect_source_candidate_ids,
    compare_pipeline_results,
    normalize_pipeline_result,
    parse_json_model_output,
    persist_pipeline_comparison_run,
    schedule_pipeline_comparison,
)
from libs.document_intelligence import (
    classification_text,
    process_document_classification_and_targeting,
)
from libs.integrations import task_dispatcher
from libs.integrations.document_ai_client import DocumentAiClient
from libs.integrations.embedding_client import EmbeddingClient
from libs.integrations.errors import IntegrationServiceError, safe_reason
from libs.integrations.litellm_client import LiteLLMClient
from libs.integrations.mineru_client import MinerUClient, MinerUError
from libs.integrations.ocr_client import OcrClient
from libs.integrations.storage import object_storage, parse_storage_url
from libs.jev_document_routing import ROUTING_REQUEST_BUDGET_SECONDS, classify_document_node_routing
from libs.knowledge_indexing import (
    EMBED_BATCH_SIZE,
    OFFLINE_EMBEDDING_MODEL,
    STANDARD_INDEX_VERSION,
    STRUCTURED_BLOCK_TYPES,
    active_embedding_target,
    embedding_text_for_chunk,
    local_path_from_storage_key,
    mask_id_card_numbers,
    noise_like_text,
    offline_hash_embeddings,
    structure_fields_for_unit,
    units_from_local_file,
)
from libs.llm_document_classification import classify_document_text
from libs.material_targeting import latest_parse_result
from libs.mineru_ocr import (
    MinerUArtifact,
    MinerUNormalizationError,
    MinerUNormalizedBundle,
    finalize_mineru_after_seals,
    normalize_mineru_zip,
    validated_zip_members,
)
from libs.model_capabilities import PRICE_VERSION_TABLE
from libs.model_usage import model_cost_cny, normalize_model_usage
from libs.ocr.page_progress import final_page_progress
from libs.ocr.profiles import profile_for
from libs.ocr_accuracy_pipeline import (
    SEAL_ENGINES,
    STRUCTURE_ENGINES,
    build_batch_prior,
    build_batch_priors,
    default_profile,
    fuse_stage_parse_results,
    infer_preliminary_profile_id,
    merge_batch_outputs,
    merge_grounded_fields,
    normalize_qwen_structured_output,
    page_batches,
    page_numbers,
    parse_qwen_json,
    pipeline_enabled,
    pipeline_mode,
    pipeline_run_key,
    pipeline_version,
    profile_from_ocr_result,
    qwen_messages,
    render_candidate_rois,
    render_pages,
    required_field_blockers,
    stage_engine_summary,
    temporary_pipeline_directory,
    validate_batch_output,
    validated_ocr_fields,
)
from libs.ocr_failover import (
    MinerUPendingTimeout,
    MinerUStalled,
    failover_reason,
    failure_reason,
    observe_provider,
    provider_stalled,
    select_qwen,
)
from libs.ocr_runtime import (
    ocr_runtime_config,
    official_ocr_enabled,
    official_ocr_primary_enabled,
)
from libs.official_ocr_control import OfficialOcrControlUnavailable
from libs.official_ocr_pipeline import official_ocr_extract, profile_result_complete
from libs.pipeline_lock import (
    PipelineLockUnavailable,
    assert_pipeline_lock_owned,
    pipeline_task_lock,
)
from libs.project_analysis import (
    ProjectAnalysisOutputError,
    advance_project_analysis_phase,
    append_project_analysis_event,
    execute_project_analysis_model,
    persist_project_analysis_node_results,
    validate_project_analysis_output,
)
from libs.project_analysis.domain import TERMINAL_PHASES as PROJECT_ANALYSIS_TERMINAL_PHASES
from libs.project_analysis.execution import (
    project_analysis_batch_scoped_request,
    project_analysis_current_batch_node_ids,
    project_analysis_failure_phase,
)
from libs.project_analysis.prompt import build_project_analysis_request
from libs.qwen_runtime import (
    QwenRuntimeClient,
    build_qwen_runtime_client,
    qwen_runtime_public_config,
)
from libs.raw_vault import raw_context_from_record
from libs.review_grounding import (
    apply_grounding_guardrails,
    build_grounded_review_input,
    grounding_prompt_block,
    unsupported_claims,
)
from libs.review_orchestrator.jev_client import jev_stage_enabled
from libs.seal_local_reader import (
    merge_scanned_seals,
    read_seal_texts_locally,
    scan_document_seals_via_service,
)
from libs.seal_vision import read_seal_texts
from libs.security.tenant import (
    configured_tenant_id as deployment_tenant_id,
)
from libs.security.tenant import (
    current_tenant_id,
    reset_request_tenant_id,
    set_request_tenant_id,
)
from libs.workspace_paths import resolve_workspace_root

# 不能用 parents[3] 倒推：容器里代码在 /app/apps/worker/，往上三层是 /，
# 而文件在 /app/output/——13 份实际存在的资料因此被判成「源文件已丢失」
# （2026-08-29 审计）。routes.py 早就修过同款 bug，这里漏了。判据只留一份实现。
WORKSPACE_ROOT = resolve_workspace_root(Path(__file__))


def ocr_result_state_records(document_id: str, version_id: str) -> dict[str, list[dict[str, Any]]]:
    knowledge_file_ids = {
        str(item.get("id"))
        for item in repo.state.get("knowledge_files", [])
        if str(item.get("documentId") or "") == document_id
        or str(item.get("documentVersionId") or "") == version_id
    }
    return {
        "documents": [item for item in repo.state.get("documents", []) if str(item.get("id") or "") == document_id],
        "versions": [item for item in repo.state.get("versions", []) if str(item.get("id") or "") == version_id],
        "knowledge_files": [
            item for item in repo.state.get("knowledge_files", []) if str(item.get("id") or "") in knowledge_file_ids
        ],
        "knowledge_tasks": [
            item
            for item in repo.state.get("knowledge_tasks", [])
            if str(item.get("documentId") or "") == document_id
            or str(item.get("documentVersionId") or "") == version_id
            or str(item.get("targetId") or "") in knowledge_file_ids
        ],
        "ocr_jobs": [
            item
            for item in repo.state.get("ocr_jobs", [])
            if str(item.get("documentId") or "") == document_id
            and str(item.get("documentVersionId") or "") == version_id
        ],
        "ocr_parse_results": [
            item for item in repo.state.get("ocr_parse_results", []) if str(item.get("documentVersionId") or "") == version_id
        ],
        "ocr_pipeline_runs": [
            item for item in repo.state.get("ocr_pipeline_runs", []) if str(item.get("documentVersionId") or "") == version_id
        ],
        "ocr_stage_runs": [
            item
            for item in repo.state.get("ocr_stage_runs", [])
            if any(
                run.get("id") == item.get("pipelineRunId")
                for run in repo.state.get("ocr_pipeline_runs", [])
                if str(run.get("documentVersionId") or "") == version_id
            )
        ],
        "extracted_fields": [
            item for item in repo.state.get("extracted_fields", []) if str(item.get("documentVersionId") or "") == version_id
        ],
        "evidence_links": [
            item
            for item in repo.state.get("evidence_links", [])
            if str(item.get("documentId") or "") == document_id
            or str(item.get("documentVersionId") or "") == version_id
        ],
        "node_evidence_links": [
            item
            for item in repo.state.get("node_evidence_links", [])
            if str(item.get("documentId") or "") == document_id
            or str(item.get("documentVersionId") or "") == version_id
        ],
        "bindings": [
            item
            for item in repo.state.get("bindings", [])
            if str(item.get("documentId") or "") == document_id
            or str(item.get("documentVersionId") or "") == version_id
        ],
        "material_targeting_runs": [
            item
            for item in repo.state.get("material_targeting_runs", [])
            if str(item.get("documentId") or "") == document_id
            and str(item.get("documentVersionId") or "") == version_id
        ],
        "auto_review_outbox": [
            item
            for item in repo.state.get("auto_review_outbox", [])
            if str(item.get("documentVersionId") or "") == version_id
        ],
    }


def state_record_ids(records: dict[str, list[dict[str, Any]]]) -> dict[str, set[str]]:
    output: dict[str, set[str]] = {}
    for state_key, items in records.items():
        collection_name = STATE_COLLECTIONS.get(state_key)
        if not collection_name:
            continue
        output[state_key] = {
            repo.persistence_object_id(collection_name, item, index)
            for index, item in enumerate(items)
        }
    return output


def stable_hash_payload(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def persist_document_ai_shadow_run(run: dict[str, Any]) -> None:
    sync_state_records({"document_ai_shadow_runs": [run]}, {})


def document_ai_shadow_run_id(parse_result_id: str, profile_id: str) -> str:
    seed = hashlib.sha256(f"{parse_result_id}|{profile_id}|{EVIDENCE_PRIOR_VERSION}".encode()).hexdigest()
    return f"DOCSH-{seed[:18].upper()}"


def schedule_document_ai_shadow(
    *,
    document_id: str,
    version_id: str,
    storage_key: str,
    file_name: str | None,
    profile_id: str | None,
    parse_result: dict[str, Any],
    operation_id: str | None,
) -> dict[str, Any] | None:
    if not document_ai_shadow_enabled(profile_id):
        return None
    parse_result_id = str(parse_result.get("parseResultId") or parse_result.get("id") or "")
    if not parse_result_id:
        return {"status": "not_dispatched", "statusReason": "missing_parse_result_id"}
    run_id = document_ai_shadow_run_id(parse_result_id, str(profile_id))
    existing = repo.find_one("document_ai_shadow_runs", run_id)
    if existing and str(existing.get("status") or "") in {"queued", "running", "success"}:
        return {
            "runId": run_id,
            "status": existing.get("status"),
            "taskId": existing.get("taskId"),
            "alreadyScheduled": True,
        }
    version = repo.find_one("versions", version_id) or {}
    structured = profile_for(str(profile_id)).get("structuredExtraction") or {}
    now = server_time()
    run = existing or {
        "id": run_id,
        "runId": run_id,
        "schemaVersion": "DocumentAiShadowRun@1",
        "advisoryOnly": True,
        "businessImpact": "none",
        "documentId": document_id,
        "documentVersionId": version_id,
        "parseResultId": parse_result_id,
        "profileId": profile_id,
        "templateVersion": structured.get("templateVersion"),
        "evidencePriorVersion": EVIDENCE_PRIOR_VERSION,
        "storageKey": storage_key,
        "storageBucket": version.get("storageBucket"),
        "fileName": file_name,
        "baselineHash": stable_payload_hash(parse_result),
        "operationId": operation_id,
        "createdAt": now,
    }
    run.update(
        {
            "status": "queued",
            "failureReason": None,
            "updatedAt": now,
            "queuedAt": now,
        }
    )
    if run not in repo.state.setdefault("document_ai_shadow_runs", []):
        repo.state["document_ai_shadow_runs"].insert(0, run)
    persist_document_ai_shadow_run(run)
    try:
        dispatch = task_dispatcher.dispatch_document_ai_shadow(run_id)
    except Exception as exc:  # pragma: no cover - Celery broker boundary  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        dispatch = {
            "mode": task_dispatcher.dispatch_mode(),
            "taskId": None,
            "statusReason": f"dispatch_{exc.__class__.__name__.lower()}",
        }
    run["dispatch"] = dispatch
    run["taskId"] = dispatch.get("taskId")
    if not dispatch.get("taskId"):
        run["status"] = "dispatch_failed"
        run["failureReason"] = str(dispatch.get("statusReason") or "shadow_dispatch_failed")
    run["updatedAt"] = server_time()
    persist_document_ai_shadow_run(run)
    return {
        "runId": run_id,
        "status": run.get("status"),
        "taskId": run.get("taskId"),
        "statusReason": (run.get("dispatch") or {}).get("statusReason"),
    }


def qwen_runtime_client() -> QwenRuntimeClient:
    return build_qwen_runtime_client(LiteLLMClient)


def _classification_attempt(
    *,
    document_id: str,
    document_version_id: str,
) -> dict[str, Any]:
    now = server_time()
    attempt = {
        "id": f"MCALL-{uuid4().hex[:12].upper()}",
        "tenantId": current_tenant_id(),
        "documentId": document_id,
        "documentVersionId": document_version_id,
        "stage": "document_classification",
        "callKind": "document_material_classification",
        "provider": "qwen_runtime",
        "model": "document-classifier",
        "status": "running",
        "createdAt": now,
        "startedAt": now,
        "updatedAt": now,
    }
    repo.state.setdefault("model_call_attempts", []).insert(0, attempt)
    return attempt


def _classification_records(
    document_id: str,
    document_version_id: str,
    attempt: dict[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    records = ocr_result_state_records(document_id, document_version_id)
    if attempt is not None:
        records["model_call_attempts"] = [attempt]
    return records


def _queue_jev_routing_after_classification(
    result: dict[str, Any], project_id: str, document_id: str,
    version_id: str, parse_result: dict[str, Any],
) -> None:
    if result.get("status") != "completed":
        return
    try:
        parse_id = str(parse_result.get("id") or parse_result.get("parseResultId") or stable_payload_hash(parse_result))
        result["jevRoutingDispatch"] = task_dispatcher.dispatch_document_routing_shadow(
            project_id, document_id, version_id, parse_id,
        )
    except Exception as exc:  # noqa: BLE001 -- routing dispatch cannot roll back classification success
        result["jevRoutingDispatch"] = {"taskId": None, "statusReason": type(exc).__name__}


def _set_classification_operation_state(
    document_id: str,
    document_version_id: str,
    status: str,
) -> None:
    now = server_time()
    document = repo.find_one("documents", document_id)
    knowledge_file = repo.knowledge_file_for_version(document_version_id)
    for record in (document, knowledge_file):
        if record is None:
            continue
        record["classificationOperationVersionId"] = document_version_id
        record["classificationOperationStatus"] = status
        record["updatedAt"] = now


def _completed_classification_result(
    document: dict[str, Any],
    document_version_id: str,
) -> dict[str, Any]:
    targeting = next(
        (
            item
            for item in repo.state.get("material_targeting_runs", [])
            if str(item.get("documentId") or "") == str(document.get("id") or "")
            and str(item.get("documentVersionId") or "") == str(document_version_id)
        ),
        {"status": "completed", "createdLinkCount": 0, "createdBindingCount": 0},
    )
    return {
        "status": "completed",
        "documentId": document.get("id"),
        "documentVersionId": document_version_id,
        "classification": repo.clone(document.get("autoClassification") or {}),
        "targeting": repo.clone(targeting),
        "alreadyCompleted": True,
    }


def _retry_persistence_or_raise(self: Any, exc: Exception) -> None:
    retry_index = int(getattr(self.request, "retries", 0) or 0)
    called_directly = bool(getattr(self.request, "called_directly", False))
    if not called_directly and retry_index < 4:
        countdowns = (10, 30, 60, 120)
        raise self.retry(
            exc=exc,
            countdown=countdowns[retry_index],
            max_retries=4,
        )
    raise exc


def _execute_document_material_classification(
    self,
    project_id: str,
    document_id: str,
    document_version_id: str,
) -> dict[str, Any]:
    refresh_ocr_worker_state(document_id, document_version_id)
    document = repo.find_one("documents", document_id)
    if not document or str(document.get("projectId") or "") != str(project_id):
        return {"status": "missing_document", "documentId": document_id}
    if str(document.get("currentVersionId") or "") != str(document_version_id):
        return {
            "status": "stale_version",
            "documentId": document_id,
            "documentVersionId": document_version_id,
        }
    if (
        str(document.get("classificationOperationVersionId") or "") == str(document_version_id)
        and str(document.get("classificationOperationStatus") or "") == "completed"
    ):
        result = _completed_classification_result(document, document_version_id)
        try:
            flush_state_records(_classification_records(document_id, document_version_id))
        except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
            _retry_persistence_or_raise(self, exc)
        return result
    parse_result = latest_parse_result(repo, document_version_id)
    if not parse_result:
        return {
            "status": "awaiting_ocr",
            "documentId": document_id,
            "documentVersionId": document_version_id,
        }

    attempt = _classification_attempt(
        document_id=document_id,
        document_version_id=document_version_id,
    )
    started = time.monotonic()
    try:
        classification, audit = classify_document_text(
            qwen_runtime_client(),
            classification_text(parse_result),
        )
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        attempt.update(
            {
                "status": "failed",
                "failureReason": getattr(exc, "code", None) or exc.__class__.__name__,
                "elapsedMs": round((time.monotonic() - started) * 1000),
                "finishedAt": server_time(),
                "updatedAt": server_time(),
            }
        )
        try:
            flush_state_records(
                _classification_records(document_id, document_version_id, attempt)
            )
        except Exception as persistence_exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
            retry_index = int(getattr(self.request, "retries", 0) or 0)
            if not bool(getattr(self.request, "called_directly", False)) and retry_index < 2:
                raise self.retry(exc=persistence_exc, countdown=(10, 30)[retry_index])
        retry_index = int(getattr(self.request, "retries", 0) or 0)
        called_directly = bool(getattr(self.request, "called_directly", False))
        if not called_directly and retry_index < 2:
            raise self.retry(exc=exc, countdown=(10, 30)[retry_index])
        refresh_ocr_worker_state(document_id, document_version_id)
        fallback = process_document_classification_and_targeting(
            repo,
            project_id,
            document_id,
            document_version_id,
            triggered_by="llm_classifier_fallback",
        )
        fallback["classificationFallback"] = {
            "used": True,
            "reason": attempt["failureReason"],
        }
        if fallback.get("status") == "completed":
            _set_classification_operation_state(document_id, document_version_id, "completed")
        try:
            flush_state_records(
                _classification_records(document_id, document_version_id, attempt)
            )
        except Exception as persistence_exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
            _retry_persistence_or_raise(self, persistence_exc)
        _queue_jev_routing_after_classification(
            fallback, project_id, document_id, document_version_id, parse_result,
        )
        return fallback

    # The model call is remote and may take long enough for a replacement
    # version to become current. Refresh before applying the late result;
    # process_document_classification_and_targeting performs the final guard.
    refresh_ocr_worker_state(document_id, document_version_id)
    result = process_document_classification_and_targeting(
        repo,
        project_id,
        document_id,
        document_version_id,
        triggered_by="llm_classifier",
        classification_override=classification,
    )
    attempt.update(
        {
            "status": "success",
            "provider": audit.get("provider") or attempt["provider"],
            "model": audit.get("model") or attempt["model"],
            "providerRequestId": audit.get("providerRequestId"),
            "usage": deepcopy(audit.get("usage") or {}),
            "rawResponse": deepcopy(audit.get("rawResponse") or {}),
            "elapsedMs": round((time.monotonic() - started) * 1000),
            "finishedAt": server_time(),
            "updatedAt": server_time(),
        }
    )
    if result.get("status") == "completed":
        _set_classification_operation_state(document_id, document_version_id, "completed")
    try:
        flush_state_records(
            _classification_records(document_id, document_version_id, attempt)
        )
    except Exception as persistence_exc:  # noqa: BLE001 - retry commit without rerunning targeting in this worker.
        _retry_persistence_or_raise(self, persistence_exc)
    _queue_jev_routing_after_classification(
        result, project_id, document_id, document_version_id, parse_result,
    )
    return result


@celery_app.task(bind=True, max_retries=4)
@pipeline_task_lock(
    "document-classification",
    lambda _self, _project_id, _document_id, document_version_id, tenant_id=None: (
        f"{tenant_id or current_tenant_id()}:{document_version_id}"
    ),
)
def classify_document_material(
    self,
    project_id: str,
    document_id: str,
    document_version_id: str,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    tenant_token = set_request_tenant_id(tenant_id or current_tenant_id())
    try:
        return _execute_document_material_classification(
            self,
            project_id,
            document_id,
            document_version_id,
        )
    finally:
        reset_request_tenant_id(tenant_token)


@celery_app.task(bind=True, max_retries=2)
@pipeline_task_lock(
    "jev-document-routing",
    lambda _self, _project_id, _document_id, version_id, tenant_id=None: (
        f"{tenant_id or current_tenant_id()}:{version_id}"
    ),
    # 锁连接在外呼期间一直空闲：空闲超时要盖过最坏的串行请求耗时（10 批×(3×15s+7s)=520s），
    # 再留余量给前后的 OCR 刷新与落库；超时过短会在任务仍在跑时放掉锁，重复投递就会重复外呼。
    idle_timeout_seconds=int(ROUTING_REQUEST_BUDGET_SECONDS) + 60,
)
def classify_document_node_jev_shadow(
    self, project_id: str, document_id: str, version_id: str,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    tenant_token = set_request_tenant_id(tenant_id or current_tenant_id())
    try:
        if not jev_stage_enabled("DOCUMENT_ROUTING"):
            return {"status": "disabled", "documentVersionId": version_id}
        refresh_ocr_worker_state(document_id, version_id)
        shadow = classify_document_node_routing(repo, project_id, document_id, version_id)
        if shadow.get("status") in {"disabled", "invalid_scope", "stale_version"}:
            return shadow
        # A newer upload may become current while the outbound request is running.
        refresh_ocr_worker_state(document_id, version_id)
        document = repo.find_one("documents", document_id)
        if (not document or str(document.get("projectId") or "") != project_id
                or str(document.get("currentVersionId") or "") != version_id):
            return {"status": "stale_version", "documentVersionId": version_id}
        # The Lab picker consumes this version-bound recommendation directly;
        # accepting a node remains a human action through the existing binder.
        document["jevRoutingDecision"] = repo.clone(shadow)
        try:
            flush_state_records({"documents": [document]})
        except Exception as exc:
            if not bool(getattr(self.request, "called_directly", False)) and int(self.request.retries or 0) < 2:
                raise self.retry(exc=exc, countdown=10)
            raise
        return shadow
    finally:
        reset_request_tenant_id(tenant_token)


def queue_document_classification_after_ocr(
    project_id: str,
    document_id: str,
    document_version_id: str,
) -> dict[str, Any]:
    document = repo.find_one("documents", document_id)
    if document and (
        str(document.get("classificationOperationVersionId") or "") == str(document_version_id)
        and str(document.get("classificationOperationStatus") or "") == "completed"
    ):
        return _completed_classification_result(document, document_version_id)
    knowledge_file = repo.knowledge_file_for_version(document_version_id)
    now = server_time()
    for record in (document, knowledge_file):
        if record is None:
            continue
        record["classificationStatus"] = "queued"
        record["classificationSource"] = "llm_classifier_pending"
        record["updatedAt"] = now
    _set_classification_operation_state(document_id, document_version_id, "queued")
    try:
        flush_state_records(
            _classification_records(document_id, document_version_id)
        )
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        return {
            "status": "classification_deferred",
            "documentId": document_id,
            "documentVersionId": document_version_id,
            "reason": f"classification_state_persistence_{exc.__class__.__name__.lower()}",
            "targeting": {
                "status": "awaiting_classification_retry",
                "createdLinkCount": 0,
                "createdBindingCount": 0,
            },
        }
    try:
        dispatch = task_dispatcher.dispatch_document_classification(
            project_id,
            document_id,
            document_version_id,
        )
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        dispatch = {
            "mode": task_dispatcher.dispatch_mode(),
            "taskId": None,
            "statusReason": f"document_classification_dispatch_{exc.__class__.__name__.lower()}",
        }
    if dispatch.get("taskId"):
        return {
            "status": "classification_queued",
            "documentId": document_id,
            "documentVersionId": document_version_id,
            "classificationDispatch": dispatch,
            "targeting": {
                "status": "awaiting_llm_classification",
                "createdLinkCount": 0,
                "createdBindingCount": 0,
            },
        }
    if dispatch.get("mode") == "inline" and isinstance(dispatch.get("result"), dict):
        return dispatch["result"]
    fallback = process_document_classification_and_targeting(
        repo,
        project_id,
        document_id,
        document_version_id,
        triggered_by="llm_dispatch_fallback",
    )
    fallback["classificationDispatch"] = dispatch
    if fallback.get("status") == "completed":
        _set_classification_operation_state(document_id, document_version_id, "completed")
    try:
        flush_state_records(
            _classification_records(document_id, document_version_id)
        )
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        fallback["status"] = "classification_deferred"
        fallback["classificationPersistence"] = {
            "status": "failed",
            "reason": exc.__class__.__name__,
        }
    return fallback


def safe_queue_document_classification_after_ocr(
    project_id: str,
    document_id: str,
    document_version_id: str,
) -> dict[str, Any]:
    try:
        return queue_document_classification_after_ocr(
            project_id,
            document_id,
            document_version_id,
        )
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        return {
            "status": "classification_deferred",
            "documentId": document_id,
            "documentVersionId": document_version_id,
            "reason": f"classification_boundary_{exc.__class__.__name__.lower()}",
            "targeting": {
                "status": "awaiting_classification_retry",
                "createdLinkCount": 0,
                "createdBindingCount": 0,
            },
        }


def compare_document_version_ids(run: dict[str, Any]) -> set[str]:
    version_ids = {str(item) for item in run.get("documentVersionIds") or [] if item}
    evidence_ids = {str(item) for item in run.get("evidenceLinkIds") or [] if item}
    if evidence_ids:
        version_ids.update(
            str(item.get("documentVersionId"))
            for item in repo.state.get("evidence_links", [])
            if str(item.get("id") or "") in evidence_ids and item.get("documentVersionId")
        )
    if version_ids:
        return version_ids
    project_id = run.get("projectId")
    node_id = run.get("nodeId")
    for ai_run in repo.state.get("ai_runs", []):
        if project_id and ai_run.get("projectId") != project_id:
            continue
        if node_id is not None and int(ai_run.get("nodeId") or -1) != int(node_id):
            continue
        version_ids.update(str(item) for item in ai_run.get("inputDocumentVersionIds") or [] if item)
    return version_ids


def production_prompt_template_for_run(run: dict[str, Any]) -> dict[str, Any] | None:
    business_pack_id = run.get("businessPackId")
    prompt_version = str(run.get("promptVersion") or "")
    templates = [
        item
        for item in repo.state.get("prompt_templates", [])
        if item.get("businessPackId") in {None, "", business_pack_id}
        and item.get("status") in {"production", "published", "active", "启用", "已发布"}
    ]
    exact = next(
        (
            item
            for item in templates
            if prompt_version
            and (
                item.get("id") == prompt_version
                or item.get("promptVersionId") == prompt_version
                or item.get("version") == prompt_version
            )
        ),
        None,
    )
    return repo.clone(exact or (templates[0] if templates else None))


def service_failure_message(service: str) -> str:
    return f"{service} 调用失败，请检查服务健康、模型配置、凭据和网络连通性。"


def worker_ocr_http_enabled() -> bool:
    if os.getenv("AICHECK_OCR_BASE_URL"):
        return True
    return os.getenv("AICHECK_WORKER_OCR_ENABLE_LOCAL_FALLBACK", "false").lower() in {"1", "true", "yes", "on"}


def worker_ocr_in_process_allowed() -> bool:
    return os.getenv("AICHECK_WORKER_OCR_ALLOW_IN_PROCESS", "false").lower() in {"1", "true", "yes", "on"}


def worker_state_persistence_enabled() -> bool:
    return (
        repo.sync_postgres is not None
        or repo.postgres_dsn
        or os.getenv("AICHECK_DATABASE_URL")
        or os.getenv("DATABASE_URL")
        or repo.sqlite_enabled
    )


def env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def refresh_worker_state(selected_state_keys: set[str] | None = None) -> None:
    """把进程外的写入拉回内存。**只拉变化的行**，不要整份重来。

    原先无论如何都调 load_state()：整份状态重新加载，线上实测 39 秒
    （其中 knowledge_vectors 一张表就 61 MB）。而一个切片任务真正的活只有几秒，
    向量化一批 8 个分块的 Qwen 调用只要 0.5 秒——开销比正事大一个数量级，
    一份 500 分块的资料要走 60 多个断点，全耗在这里。

    首次仍然整表加载：增量只拉「变化的行」，对**从没加载过**的集合来说
    等于什么都没拉，而调用方会把空内存当成「库里就是没有」——
    那是比慢得多的故障。
    """
    if not worker_state_persistence_enabled():
        return
    pending = {
        state_key
        for state_key in (selected_state_keys or STATE_COLLECTIONS)
        if not repo.collection_is_loaded(state_key)
    }
    if pending:
        load_state(selected_state_keys if selected_state_keys else None)
        return
    if selected_state_keys:
        # 调用方点名要哪些集合，就**确定地**刷那些。
        #
        # 原先这里一律走 refresh_stale_state_from_postgres——它靠两级探针
        # 自己猜「哪些集合变了」，点名的范围被丢掉。探针有秒级时间窗，
        # 派发方刚 flush 的行可能正好落在窗外：ocr-remote worker 因此
        # 读不到 business worker 刚建的 ocr_job，直接报 MINERU_JOB_NOT_FOUND
        # ——而那条记录在库里好好地躺着（2026-08-29 实测 2 份资料如此）。
        repo.refresh_collections_incrementally(set(selected_state_keys))
        return
    # force 跳过那 1 秒节流：worker 刚被派发，要的是此刻最新的数据
    repo.refresh_stale_state_from_postgres(force=True)


def refresh_ocr_worker_state(document_id: str, version_id: str) -> None:
    if worker_state_persistence_enabled():
        load_ocr_task_state(document_id, version_id)


def split_text_fragments(
    text: str,
    *,
    page_no: int = 1,
    max_chars: int = 1600,
    metadata: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    normalized = mask_id_card_numbers(" ".join(str(text or "").split()))
    if not normalized:
        return []
    chunks = []
    for offset in range(0, len(normalized), max_chars):
        chunk_text = normalized[offset : offset + max_chars].strip()
        if chunk_text:
            chunks.append({"pageNo": page_no, "text": chunk_text, **(metadata or {})})
    return chunks


def latest_successful_ocr_parse_result(version_id: str | None) -> dict[str, Any] | None:
    if not version_id:
        return None
    results = [
        item
        for item in repo.state.get("ocr_parse_results", [])
        if item.get("documentVersionId") == version_id and item.get("status") == "success"
    ]
    results.sort(key=lambda item: str(item.get("finishedAt") or item.get("createdAt") or ""), reverse=True)
    return results[0] if results else None


def parse_result_visible(file_id: str, parse_result_id: str) -> bool:
    """派发方刚写下的那条解析结果，本进程看得见了吗？

    切片在 OCR 任务内部派发，两者只差毫秒级；切片读库时那次提交可能还没可见。
    此时读到 0 片段就当「没有文字」，会写出一个 0 分块的「成功」结果，
    报审从此永久卡住——而且任务日志里写的是 succeeded。

    比对**具体 id** 而不是推断状态：文档状态与解析结果同属一次提交，
    拿状态当判据等于用一个同样看不见的东西去判断另一个看不见的东西。
    """
    file = repo.find_one("knowledge_files", file_id) or {}
    version_id = str(file.get("documentVersionId") or "")
    return any(
        str(item.get("parseResultId") or "") == str(parse_result_id)
        and str(item.get("documentVersionId") or "") == version_id
        for item in repo.state.get("ocr_parse_results", [])
    )


def knowledge_slice_fragments_from_ocr(file: dict[str, Any]) -> list[dict[str, Any]]:
    result = latest_successful_ocr_parse_result(file.get("documentVersionId"))
    # 片段的正文、表格 HTML 都会抄进分块和 OCR 框，进库前先脱敏（返回新对象，
    # 解析结果本身不动——核证件还要用原文）。
    raw_fragments = [
        mask_id_card_numbers(item) for item in (result or {}).get("fragments") or [] if isinstance(item, dict)
    ]
    if not raw_fragments:
        return []
    engine_runs = [item for item in (result or {}).get("engineRuns") or [] if isinstance(item, dict)]
    engine_name = next(
        (
            str(item.get("engine") or item.get("name") or "")
            for item in engine_runs
            if item.get("engine") or item.get("name")
        ),
        "",
    )
    diagnostic_codes = {
        str(item.get("code") or "")
        for item in (result or {}).get("diagnostics") or []
        if isinstance(item, dict)
    }
    source_method = "pymupdf_text_layer" if "PDF_TEXT_LAYER_FAST_PATH" in diagnostic_codes else "remote_ocr"
    if len(raw_fragments) == 1:
        fragment = raw_fragments[0]
        metadata = {
            "bbox": fragment.get("bbox"),
            "sourceMethod": fragment.get("sourceMethod") or source_method,
            "ocrEngine": fragment.get("ocrEngine") or fragment.get("sourceEngine") or engine_name or "ocr_service",
            "ocrConfidence": fragment.get("ocrConfidence") or fragment.get("confidence"),
        }
        return split_text_fragments(str(fragment.get("text") or ""), page_no=int(fragment.get("pageNo") or 1), metadata=metadata)
    pages: dict[int, list[dict[str, Any]]] = {}
    for fragment in raw_fragments:
        text = str(fragment.get("text") or "").strip()
        if not text or noise_like_text(text):
            continue
        page_no = int(fragment.get("pageNo") or 1)
        pages.setdefault(page_no, []).append(fragment)
    fragments: list[dict[str, Any]] = []
    for page_no in sorted(pages):
        page_fragments = pages[page_no]
        for fragment_index, fragment in enumerate(page_fragments, start=1):
            text = str(fragment.get("text") or "").strip()
            if not text or noise_like_text(text):
                continue
            confidence = fragment.get("ocrConfidence") or fragment.get("confidence")
            try:
                confidence_value = float(confidence) if str(confidence or "").strip() else None
            except (TypeError, ValueError):
                confidence_value = None
            metadata = {
                "bbox": fragment.get("bbox"),
                "roi": {
                    "schemaVersion": "FdeRoi@1.0.0",
                    "pageNo": page_no,
                    "sourceMethod": fragment.get("sourceMethod") or source_method,
                    "boxes": [
                        {
                            "id": str(fragment.get("id") or fragment.get("fragmentId") or f"p{page_no}-f{fragment_index}"),
                            "pageNo": page_no,
                            "bbox": fragment.get("bbox"),
                            "polygon": fragment.get("polygon") or fragment.get("bbox"),
                            "text": text,
                            "confidence": confidence,
                            "sourceFragmentId": fragment.get("id") or fragment.get("fragmentId"),
                            "sourceMethod": fragment.get("sourceMethod") or source_method,
                        }
                    ],
                    "qualityWarnings": [],
                },
                "sourceMethod": fragment.get("sourceMethod") or source_method,
                "ocrEngine": fragment.get("ocrEngine") or fragment.get("sourceEngine") or engine_name or "ocr_service",
                "ocrConfidence": confidence_value,
                "sourceFragmentId": fragment.get("id") or fragment.get("fragmentId") or f"p{page_no}-f{fragment_index}",
                **structure_fields_for_unit(fragment),
            }
            block_type = str(fragment.get("blockType") or "").strip().lower()
            if block_type in STRUCTURED_BLOCK_TYPES:
                # 公式/表格按字符数硬切会把 LaTeX 或表格行断碎，整条留着。
                fragments.append({"pageNo": page_no, "text": text, **metadata})
                continue
            fragments.extend(split_text_fragments(text, page_no=page_no, metadata=metadata))
    return fragments


def embedding_batches_for_chunks(chunks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str, str, int, str | None]:
    texts = [embedding_text_for_chunk(chunk) for chunk in chunks]
    force_offline = env_bool("AICHECK_EMBEDDING_FORCE_OFFLINE_HASH", False)
    client = EmbeddingClient()
    if client.enabled and not force_offline:
        vectors: list[dict[str, Any]] = []
        try:
            for offset in range(0, len(texts), EMBED_BATCH_SIZE):
                for item in client.embed_sync(texts[offset : offset + EMBED_BATCH_SIZE]):
                    if not isinstance(item, dict):
                        continue
                    vectors.append({**item, "index": offset + int(item.get("index") or 0)})
            return vectors, client.model_id, client.index_version, client.dimensions, None
        except Exception as exc:
            if not env_bool("AICHECK_EMBEDDING_ALLOW_HASH_FALLBACK", False):
                raise RuntimeError("remote_embedding_unavailable") from exc
            target = active_embedding_target()
            fallback_reason = "remote_embedding_unavailable_hash_fallback"
            vectors = []
            for offset in range(0, len(texts), EMBED_BATCH_SIZE):
                for item in offline_hash_embeddings(texts[offset : offset + EMBED_BATCH_SIZE]):
                    vectors.append({**item, "index": offset + int(item.get("index") or 0)})
            return vectors, OFFLINE_EMBEDDING_MODEL, STANDARD_INDEX_VERSION, int(target["dimensions"]), fallback_reason
    # D-2：EmbeddingClient 未启用时，这里原先直接落哈希伪向量且 fallback_reason 为
    # None——与真语义向量同表同维存储，无任何标记。embedding 服务配置错了系统照常
    # 运行，检索结果近似随机，使用方无从察觉。
    # 现在把它当配置错误：要用哈希向量必须显式声明（离线自测/评测场景），
    # 否则拒绝入库，让问题在写入时就暴露。
    if not force_offline and not env_bool("AICHECK_EMBEDDING_ALLOW_HASH_FALLBACK", False):
        raise RuntimeError(
            "embedding_client_not_configured: 未配置可用的 embedding 服务。"
            "哈希伪向量没有语义、会让检索结果近似随机，不能静默入库。"
            "如确实要在离线环境自测，请显式设 AICHECK_EMBEDDING_FORCE_OFFLINE_HASH=true "
            "或 AICHECK_EMBEDDING_ALLOW_HASH_FALLBACK=true。"
        )
    vectors = []
    for offset in range(0, len(texts), EMBED_BATCH_SIZE):
        for item in offline_hash_embeddings(texts[offset : offset + EMBED_BATCH_SIZE]):
            vectors.append({**item, "index": offset + int(item.get("index") or 0)})
    # 即便是显式声明的离线模式，也要留下降级标记——否则索引里的哈希向量依旧不可辨认。
    fallback_reason = (
        "forced_offline_hash_embedding" if force_offline else "embedding_client_disabled_hash_fallback"
    )
    return (
        vectors,
        OFFLINE_EMBEDDING_MODEL,
        STANDARD_INDEX_VERSION,
        int(active_embedding_target()["dimensions"]),
        fallback_reason,
    )


ACCURACY_BASELINE_TEXT_ENGINES = [
    "pymupdf_text_layer",
    "paddle_ocr_subprocess",
    "tesseract_cli",
]


def accuracy_pipeline_baseline_options(options: dict[str, Any] | None = None) -> dict[str, Any]:
    baseline = deepcopy(options or {})
    baseline.update(
        {
            "engineAllowlist": list(ACCURACY_BASELINE_TEXT_ENGINES),
            "enableTables": False,
            "enableSeals": False,
            "forceHeavyEngines": False,
        }
    )
    return baseline


def parse_with_ocr_service(
    storage_key: str,
    file_name: str | None = None,
    *,
    document_id: str | None = None,
    version_id: str | None = None,
    profile_id: str | None = None,
    document_type: str | None = None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if worker_ocr_http_enabled():
        client = OcrClient()
    else:
        client = None
    if client is not None and client.enabled:
        local_source_path = local_path_from_storage_key(storage_key, WORKSPACE_ROOT)
        upload_local_file = env_bool("AICHECK_OCR_UPLOAD_LOCAL_FILES", True)
        if local_source_path and upload_local_file and hasattr(client, "parse_upload_sync"):
            return client.parse_upload_sync(
                local_source_path,
                {
                    "documentId": document_id,
                    "documentVersionId": version_id,
                    "documentType": document_type,
                    "profileId": profile_id,
                    "storageKey": storage_key,
                    "fileName": file_name,
                    "options": {"enableTables": True, "enableSeals": True, "enableFallback": True, **(options or {})},
                },
            )
        parsed_storage = parse_storage_url(storage_key)
        upload_object = env_bool("AICHECK_OCR_UPLOAD_OBJECTS", False)
        if parsed_storage and upload_object and hasattr(client, "parse_upload_sync"):
            bucket, object_name = parsed_storage
            downloaded = object_storage.download_to_temp(
                bucket,
                object_name,
                suffix=Path(file_name or object_name).suffix,
            )
            if downloaded is None:
                raise RuntimeError("OCR source object could not be downloaded for parse-upload")
            try:
                return client.parse_upload_sync(
                    downloaded,
                    {
                        "documentId": document_id,
                        "documentVersionId": version_id,
                        "documentType": document_type,
                        "profileId": profile_id,
                        "storageKey": storage_key,
                        "fileName": file_name,
                        "options": {"enableTables": True, "enableSeals": True, "enableFallback": True, **(options or {})},
                    },
                )
            finally:
                shutil.rmtree(downloaded.parent, ignore_errors=True)
        use_job_api = os.getenv("AICHECK_OCR_USE_JOB_API", "true").lower() != "false"
        if use_job_api and hasattr(client, "parse_via_job_sync"):
            return client.parse_via_job_sync(
                {
                    "documentId": document_id,
                    "documentVersionId": version_id,
                    "documentType": document_type,
                    "profileId": profile_id,
                    "storageKey": storage_key,
                    "fileName": file_name,
                    "options": {"enableTables": True, "enableSeals": True, "enableFallback": True, **(options or {})},
                }
            )
        return client.parse_sync(
            storage_key,
            file_name=file_name,
            profile_id=profile_id,
            document_type=document_type,
            document_version_id=version_id,
            options={"enableTables": True, "enableSeals": True, "enableFallback": True, **(options or {})},
        )
    if not worker_ocr_in_process_allowed():
        raise RuntimeError(
            "OCR service is not configured. Set AICHECK_OCR_BASE_URL for remote OCR "
            "or explicitly set AICHECK_WORKER_OCR_ALLOW_IN_PROCESS=true in development."
        )
    return ocr_service.parse_document(
        storage_key,
        file_name=file_name,
        profile_id=profile_id,
        document_type=document_type,
        document_version_id=version_id,
        options=options,
    )


def store_ocr_pipeline_artifact(run: dict[str, Any], stage: str, payload: Any) -> tuple[str | None, str]:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    artifact_hash = "sha256:" + hashlib.sha256(body).hexdigest()
    object_name = f"pipelines/{run['id']}/{stage}/{artifact_hash.split(':', 1)[1]}.json"
    url = object_storage.put_bytes("ocr-artifacts", object_name, body, content_type="application/json")
    run.setdefault("artifactUrls", {})[stage] = url
    return url, artifact_hash


def pipeline_engine_status(result: dict[str, Any]) -> dict[str, Any]:
    runs = [item for item in result.get("engineRuns") or [] if isinstance(item, dict)]
    return {
        str(item.get("engine") or item.get("engineId") or f"engine-{index}"): {
            "status": item.get("status"),
            "durationMs": item.get("durationMs"),
            "errorCode": item.get("errorCode"),
        }
        for index, item in enumerate(runs, start=1)
    }


def persist_ocr_pipeline_progress(
    run: dict[str, Any],
    *,
    task: dict[str, Any] | None = None,
    ocr_job: dict[str, Any] | None = None,
) -> None:
    records: dict[str, list[dict[str, Any]]] = {
        "ocr_pipeline_runs": [run],
        "ocr_stage_runs": repo.ocr_pipeline_stages(str(run.get("id") or "")),
    }
    if task:
        records["knowledge_tasks"] = [task]
    if ocr_job:
        records["ocr_jobs"] = [ocr_job]
    flush_state_records(records)


def pipeline_apply_result(
    document_id: str,
    version_id: str,
    result: dict[str, Any],
    previous_record_ids: dict[str, set[str]],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    applied = repo.apply_ocr_result(document_id, version_id, result)
    current_records = ocr_result_state_records(document_id, version_id)
    current_record_ids = state_record_ids(current_records)
    deleted_record_ids = {
        state_key: sorted(object_ids - current_record_ids.get(state_key, set()))
        for state_key, object_ids in previous_record_ids.items()
        if object_ids - current_record_ids.get(state_key, set())
    }
    sync_state_records(current_records, deleted_record_ids)
    document_intelligence = None
    if applied.get("status") == "success":
        document = repo.find_one("documents", document_id)
        if document and document.get("projectId"):
            document_intelligence = safe_queue_document_classification_after_ocr(
                str(document["projectId"]),
                document_id,
                version_id,
            )
    return applied, document_intelligence


def mark_local_pipeline_stages(
    run: dict[str, Any],
    result: dict[str, Any],
    profile: dict[str, Any],
    *,
    artifact_url: str | None,
    artifact_hash: str,
) -> None:
    engine_status = pipeline_engine_status(result)
    has_text = bool(result.get("fragments") or result.get("fields"))
    repo.mark_ocr_pipeline_stage(
        run,
        "text_scan",
        "success" if has_text else "partial",
        engine_status=engine_status,
        blocking_reasons=[] if has_text else [{"code": "OCR_TEXT_EMPTY"}],
        artifact_url=artifact_url,
        artifact_hash=artifact_hash,
    )
    required_tables = profile.get("requiredTables") or []
    repo.mark_ocr_pipeline_stage(
        run,
        "structure_scan",
        "queued" if required_tables else "skipped",
        engine_status={} if required_tables else {"skipReasons": ["profile_has_no_required_tables"]},
    )
    seal_required = bool((profile.get("sealRules") or {}).get("required"))
    repo.mark_ocr_pipeline_stage(
        run,
        "seal_signature_scan",
        "queued" if seal_required else "skipped",
        engine_status={} if seal_required else {"skipReasons": ["profile_does_not_require_seal"]},
    )
    repo.mark_ocr_pipeline_stage(
        run,
        "evidence_fusion",
        "queued",
        engine_status={},
    )


def _persist_mineru_job(job: dict[str, Any]) -> None:
    assert_pipeline_lock_owned()
    flush_state_records({"ocr_jobs": [job]})


def _finalize_mineru_pipeline(
    job: dict[str, Any],
    result: dict[str, Any],
    result_record: dict[str, Any] | None,
) -> None:
    run_id = str(job.get("pipelineRunId") or "")
    if not run_id:
        return
    run = repo.find_one("ocr_pipeline_runs", run_id)
    if not run:
        return
    profile = profile_for(
        str(result.get("profileId") or job.get("profileId") or "") or None,
        str(
            result.get("documentType")
            or job.get("documentType")
            or ""
        )
        or None,
    )
    quality = (
        result.get("quality")
        if isinstance(result.get("quality"), dict)
        else {}
    )
    outcome_status = str(result.get("outcomeStatus") or "partial")
    raw_blocking_reasons = quality.get("blockingReasons")
    blocking_reasons = [
        deepcopy(reason)
        if isinstance(reason, dict)
        else {"code": str(reason)}
        for reason in (
            raw_blocking_reasons or []
        )
    ]
    failed = str(result.get("status") or "") != "success"
    if failed:
        repo.mark_ocr_pipeline_stage(
            run,
            "text_scan",
            "failed",
            engine_status=pipeline_engine_status(result),
            blocking_reasons=blocking_reasons,
            failure_reason="mineru_ocr_failed",
        )
        repo.finish_ocr_pipeline_run(
            run,
            status="failed",
            blocking_reasons=blocking_reasons,
            recommended_action="检查 MinerU 远程任务后重试。",
        )
        return

    repo.mark_ocr_pipeline_stage(run, "prepare", "success")
    has_text = bool(result.get("fragments") or result.get("fields"))
    normalized_reference = (
        job.get("artifactReferences", {}).get("normalized_json", {})
        if isinstance(job.get("artifactReferences"), dict)
        else {}
    )
    repo.mark_ocr_pipeline_stage(
        run,
        "text_scan",
        "success" if has_text else "partial",
        engine_status=pipeline_engine_status(result),
        blocking_reasons=[] if has_text else [{"code": "OCR_TEXT_EMPTY"}],
        artifact_url=normalized_reference.get("storageUrl"),
        artifact_hash=normalized_reference.get("sha256"),
    )
    required_tables = bool(profile.get("requiredTables"))
    repo.mark_ocr_pipeline_stage(
        run,
        "structure_scan",
        (
            "success"
            if required_tables and result.get("tables")
            else "partial"
            if required_tables
            else "skipped"
        ),
        engine_status=pipeline_engine_status(result),
        blocking_reasons=(
            []
            if not required_tables or result.get("tables")
            else [{"code": "REQUIRED_TABLE_MISSING"}]
        ),
    )
    seal_required = bool((profile.get("sealRules") or {}).get("required"))
    formal_seal = any(
        bool(item.get("canSatisfyRequiredSeal"))
        for item in result.get("seals") or []
        if isinstance(item, dict)
    )
    repo.mark_ocr_pipeline_stage(
        run,
        "seal_signature_scan",
        (
            "success"
            if seal_required and formal_seal
            else "partial"
            if seal_required
            else "skipped"
        ),
        engine_status=pipeline_engine_status(result),
        blocking_reasons=(
            []
            if not seal_required or formal_seal
            else [{"code": "SEAL_TEXT_LOW_CONFIDENCE"}]
        ),
    )
    for separate_review_stage in ("qwen_extract", "grounding_validate", "finalize"):
        repo.mark_ocr_pipeline_stage(
            run,
            separate_review_stage,
            "skipped",
            engine_status={"skipReasons": ["review_pipeline_separate"]},
        )
    repo.mark_ocr_pipeline_stage(
        run,
        "evidence_fusion",
        "success" if outcome_status == "completed" else "partial",
        blocking_reasons=blocking_reasons,
    )
    run.update(
        {
            "providerMode": "explicit_remote",
            "provider": (result.get("metadata") or {}).get("provider", "mineru"),
            "model": (result.get("metadata") or {}).get("model", "vlm"),
            "cloudGrounded": bool((result.get("metadata") or {}).get("cloudGrounded")),
            "parseResultId": (
                (result_record or {}).get("parseResultId")
                or result.get("parseResultId")
            ),
            "artifactUrls": {
                **(run.get("artifactUrls") or {}),
                str(job.get("activeProvider") or "mineru"): deepcopy(job.get("artifactReferences") or {}),
            },
        }
    )
    repo.finish_ocr_pipeline_run(
        run,
        status=(
            "completed" if outcome_status == "completed" else "partial"
        ),
        blocking_reasons=blocking_reasons,
        recommended_action=(
            None
            if outcome_status == "completed"
            else "复核 OCR 未满足的必填证据。"
        ),
        formal_evidence_ready=bool(result.get("formalEvidenceReady", outcome_status == "completed")),
    )


def _read_seal_texts_from_zip(
    job: dict[str, Any],
    bundle: Any,
    zip_bytes: bytes,
) -> None:
    """就地补齐 bundle.result 里的印章文字，失败只记诊断、不抛。"""
    seals = (bundle.result or {}).get("seals") or []
    try:
        images = {
            name: payload
            for name, payload in validated_zip_members(zip_bytes).items()
            if name.lower().endswith((".png", ".jpg", ".jpeg"))
        }
        # 本地优先：印章图带着单位名，属于最不该随便出内网的内容，
        # 本地模型跑在 ocr-service 容器里，图片不出这台机器。
        # 云端只兜底本地读不出的那些——两条都失败就空着，绝不猜。
        summary = read_seal_texts_locally(seals, images)
        # 逐枚兜底，不是整份兜底。原先写的是「一枚都没读出才兜底」——
        # 线上实测一份 4 枚章的射线检测报告里读出 1 枚，另外 3 枚就再没机会，
        # 而它们恰恰是压字、倾斜那些真正需要另一双眼睛的。
        # read_seal_texts 自己会跳过已有文字的章，所以直接整份交给它即可。
        if summary.get("illegible", 0) or summary.get("failed", 0):
            fallback = read_seal_texts(seals, images, client=qwen_runtime_client())
            summary = {"local": summary, "visionFallback": fallback}
    except Exception:
        logging.getLogger(__name__).exception(
            "印章读字整体失败 jobId=%s", job.get("id")
        )
        (bundle.result.setdefault("diagnostics", [])).append(
            {
                "code": "seal_vision_reading_failed",
                "level": "warning",
                "stage": "normalize",
                "retryable": True,
            }
        )
        _scan_missed_seal_pages(job, bundle, seals)
        return
    (bundle.result.setdefault("diagnostics", [])).append(
        {
            "code": "seal_vision_reading",
            "level": "info",
            "stage": "normalize",
            "detail": summary,
        }
    )
    _scan_missed_seal_pages(job, bundle, seals)


def _scan_missed_seal_pages(job: dict[str, Any], bundle: Any, seals: list) -> None:
    """MinerU 没标出印章的页，用本地管线自己再找一遍。

    线上实测：射线检测报告封面那枚红章压在「二零二一年四月」上，
    MinerU 的 content_list 里那一页一个图片条目都没有——**没有裁图，
    后面读字的一切都无从谈起**，界面上那枚章就等于不存在。

    只在「一枚都没检出」或「检出的全都没读出文字」时才扫：这条要逐页跑
    版面检测，每页几秒 CPU，不该每份资料都付。
    """
    # 判据是「有没有**可信**的识别」，不是「有没有文字」。
    # 云端兜底也会写 sealName，但它 recognized=False（读数未经核对）——
    # 按文字判会让这份文档正好不触发扫描，而它恰恰是封面漏检的那一份。
    trusted = [item for item in seals if item.get("recognized") is True]
    if seals and trusted:
        return
    if not seal_scan_enabled():
        return
    temp_root = None
    started = time.time()
    try:
        source_path, temp_root = mineru_source_path(job)
        if not source_path or not source_path.is_file():
            return
        scanned = scan_document_seals_via_service(source_path.read_bytes())
        merged = merge_scanned_seals(seals, scanned)
        bundle.result["seals"] = seals
    except Exception:
        logging.getLogger(__name__).exception("逐页印章扫描失败 jobId=%s", job.get("id"))
        (bundle.result.setdefault("diagnostics", [])).append(
            {"code": "seal_page_scan_failed", "level": "warning", "stage": "normalize"}
        )
        return
    finally:
        if temp_root is not None:
            shutil.rmtree(temp_root, ignore_errors=True)
    (bundle.result.setdefault("diagnostics", [])).append(
        {
            "code": "seal_page_scan",
            "level": "info",
            "stage": "normalize",
            "detail": {**merged, "durationMs": int((time.time() - started) * 1000)},
        }
    )


def seal_scan_enabled() -> bool:
    return str(os.getenv("AICHECK_ENABLE_SEAL_PAGE_SCAN", "true")).strip().lower() not in {
        "false",
        "0",
        "no",
    }


def mineru_source_path(
    job: dict[str, Any],
) -> tuple[Path | None, Path | None]:
    storage_key = str(job.get("storageKey") or "")
    parsed = parse_storage_url(storage_key)
    suffix = Path(str(job.get("fileName") or "")).suffix
    # local:// 是本地文件系统协议，绝不能进 MinIO 回退分支：
    # 那会把整串 "local://output/..." 当成对象名去请求 S3，报 BadRequest，
    # 最终归因成 MINERU_SUBMIT_FAILED——线上 6 份资料因此永远识别不了，
    # 而诊断里只有一个阶段码，看不出任何原因（2026-08-29 审计实测）。
    if storage_key.startswith("local://"):
        local_path = local_path_from_storage_key(storage_key, WORKSPACE_ROOT)
        if local_path and local_path.is_file():
            return local_path, None
        return None, None
    if not parsed:
        # 桶相对键的回退。parse_storage_url 只认 minio://bucket/key，而上传会话
        # 落库的是 `documents/项目/版本` 这种桶相对键，桶名另存一处。
        # 少了这一步，MinerU 分支会一路走到「本地文件系统里找找看」，
        # 找不到就报 MINERU_SOURCE_MISSING——线上实测就是这么失败的：
        # 文件明明在 MinIO 里躺着，任务却说源文件不存在。
        # 同一个文件里 3538 行那条路径早就做了这个回退，两处口径不一致。
        bucket = str(job.get("storageBucket") or "documents")
        if bucket and storage_key and not Path(storage_key).is_file():
            downloaded = object_storage.download_to_temp(
                bucket,
                storage_key,
                suffix=suffix,
            )
            if downloaded is not None:
                return downloaded, downloaded.parent
    if parsed:
        downloaded = object_storage.download_to_temp(
            parsed[0],
            parsed[1],
            suffix=suffix,
        )
        return downloaded, downloaded.parent if downloaded else None
    local_path = local_path_from_storage_key(storage_key, WORKSPACE_ROOT)
    if local_path and local_path.is_file():
        return local_path, None
    direct_path = Path(storage_key)
    if direct_path.is_file():
        return direct_path, None
    return None, None


def _mineru_progress_value(status: dict[str, Any]) -> int:
    state = str(status.get("state") or "")
    if state == "pending":
        return 20
    if state == "converting":
        return 65
    if state == "done":
        return 70
    progress = status.get("extract_progress")
    if state == "running" and isinstance(progress, dict):
        completed = int(progress.get("extracted_pages") or 0)
        total = int(progress.get("total_pages") or 0)
        if total > 0:
            return min(60, 25 + int(35 * completed / total))
    return 35


def _mineru_provider_progress(
    status: dict[str, Any],
) -> dict[str, int] | None:
    progress = status.get("extract_progress")
    if not isinstance(progress, dict):
        return None
    try:
        extracted_pages = int(progress.get("extracted_pages") or 0)
        total_pages = int(progress.get("total_pages") or 0)
    except (TypeError, ValueError):
        return None
    if extracted_pages < 0 or total_pages < 0:
        return None
    return {
        "extractedPages": extracted_pages,
        "totalPages": total_pages,
    }


def _store_mineru_artifacts(
    job: dict[str, Any],
    bundle: MinerUNormalizedBundle,
) -> dict[str, dict[str, Any]]:
    references: dict[str, dict[str, Any]] = {}
    for artifact_key, artifact in bundle.artifacts.items():
        safe_name = Path(artifact.name).name
        object_name = (
            f"pipelines/{job.get('activeProvider') or 'mineru'}/{job['id']}/{safe_name}"
        )
        storage_url = object_storage.put_bytes(
            "ocr-artifacts",
            object_name,
            artifact.data,
            content_type=artifact.content_type,
        )
        if not storage_url:
            # Local/dev without object storage: keep the parse result usable
            # and skip artifact archiving. When storage is configured or
            # required, failing to persist must fail the job.
            if not object_storage.enabled and not object_storage.required:
                continue
            raise MinerUNormalizationError(
                "MINERU_PERSIST_FAILED",
                "MinerU artifact storage is unavailable.",
            )
        references[artifact_key] = {
            "objectName": object_name,
            "storageUrl": storage_url,
            "contentType": artifact.content_type,
            "byteLength": len(artifact.data),
            "sha256": artifact.sha256,
        }
    job["artifactReferences"] = references
    return references


def run_qwen_fallback_job(job: dict[str, Any]) -> dict[str, Any]:
    """Execute the existing official OCR pipeline for bound and standalone jobs."""
    from apps.ocr_service.service import enrich_parse_result

    runtime = ocr_runtime_config(env={**os.environ, "AICHECK_OCR_PROVIDER_MODE": "official"}, validate=True)
    profile = default_profile(job.get("profileId"), job.get("documentType"))
    if job.get("sourceType") == "url":
        from libs.ocr_source import download_public_ocr_source
        source_temp = Path(tempfile.mkdtemp(prefix="aicheck-qwen-source-"))
        try:
            source_path = download_public_ocr_source(str(job.get("sourceUrl") or ""), source_temp / Path(str(job.get("fileName") or "document.pdf")).name)
        except Exception:
            shutil.rmtree(source_temp, ignore_errors=True)
            raise
    else:
        source_path, source_temp = mineru_source_path(job)
    if not source_path or not source_path.is_file():
        raise MinerUNormalizationError("QWEN_SOURCE_MISSING", "Original OCR source is unavailable")
    work = temporary_pipeline_directory(str(job["id"]) + "-qwen")
    checkpoint_run = {**job, "id": str(job["id"]), "officialPageCheckpoints": job.get("officialPageCheckpoints") or {}}
    job.update(activeProvider="qwen", activeModel=runtime["official"]["primaryModel"], qwenAttemptCount=int(job.get("qwenAttemptCount") or 0) + 1)
    repo.update_ocr_job_record(job, status="running", stage="qwen_ocr", progress=25)
    _persist_mineru_job(job)

    def completed(page_no: int, count: int, total: int, calls: list[dict[str, Any]]) -> None:
        url, digest = store_ocr_pipeline_artifact(checkpoint_run, f"official_page_{page_no}", {"pageNo": page_no, "calls": calls})
        job.setdefault("officialPageCheckpoints", {})[str(page_no)] = {"artifactUrl": url, "artifactHash": digest}
        job["pageProgress"] = {"completed": count, "total": total, "currentPage": page_no}
        repo.update_ocr_job_record(job, status="running", stage="qwen_ocr", progress=min(85, 25 + int(60 * count / max(total, 1))))
        _persist_mineru_job(job)

    try:
        if source_path.suffix.lower().lstrip(".") in {"doc", "docx", "xls", "xlsx", "ppt", "pptx"}:
            from libs.office_preview import convert_office_to_pdf
            converted = work / "source.pdf"
            converted.write_bytes(convert_office_to_pdf(source_path.read_bytes(), source_path.name))
            source_path = converted
        if source_path.suffix.lower() not in {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}:
            raise MinerUNormalizationError("QWEN_SOURCE_FORMAT_UNSUPPORTED", "Qwen fallback requires PDF or image input")
        ranges = (job.get("options") or {}).get("pageRanges")
        if ranges:
            selected: set[int] = set()
            for token in str(ranges).split(","):
                values = token.strip().split("-")
                start, end = int(values[0]), int(values[-1])
                if start < 1 or end < start or end - start >= 200:
                    raise ValueError("PAGE_RANGE_INVALID")
                selected.update(range(start, end + 1))
            if len(selected) > 200 or (source_path.suffix.lower() != ".pdf" and selected != {1}):
                raise ValueError("PAGE_RANGE_INVALID")
            runtime["render"]["requestedPageNos"] = sorted(selected)
        result = official_ocr_extract(
            source_path, profile=profile, runtime=runtime, work_directory=work,
            page_call_cache=_load_official_page_checkpoints(checkpoint_run), page_completed=completed,
            attempt_recorder=lambda raw: _persist_official_ocr_attempt(checkpoint_run, raw),
            budget_key=str(job["id"]),
        )
        if result.get("status") != "success":
            raise MinerUNormalizationError("QWEN_RESULT_FAILED", "Qwen returned no usable result")
        job["providerRequestIds"] = (result.get("metadata") or {}).get("providerRequestIds") or []
        original = deepcopy(result)
        result = enrich_parse_result(result, profile=profile, document_version_id=None, business_pack_id=None,
                                    model_manifest={"provider": "aliyun_model_studio", "model": runtime["official"]["primaryModel"]})
        # Keep cloud table geometry and all provider quality blockers after shared enrichment.
        result["tables"] = original.get("tables") or []
        result["engineRuns"] = original.get("engineRuns") or []
        result["parserVersion"] = original.get("parserVersion")
        result["engineVersion"] = "aliyun-qwen-ocr"
        result.setdefault("metadata", {}).update(original.get("metadata") or {})
        result["metadata"].update(fallback=deepcopy(job.get("fallback")), postProcessing={
            "normalization": "applied", "profileExtraction": "applied", "fusionAndQuality": "applied", "sourceTablesPreserved": True,
        })
        quality = result.setdefault("quality", {})
        for key in ("reasons", "blockingReasons"):
            target = quality.setdefault(key, [])
            for value in (original.get("quality") or {}).get(key) or []:
                if value not in target:
                    target.append(value)
        result.update(storageKey=job.get("storageKey"), fileName=job.get("fileName"), parseResultId=f"PARSE-QWEN-{job['id']}")
        result["groundingValidation"] = original.get("groundingValidation") or {}
        if quality.get("blockingReasons") or original.get("outcomeStatus") != "completed":
            quality["status"] = "needs_human_review"
            result["outcomeStatus"] = "partial"
            result["formalEvidenceReady"] = False
        elif not (original.get("metadata") or {}).get("formalReadinessProfileAllowed"):
            result["formalEvidenceReady"] = False
        raw = json.dumps(original, ensure_ascii=False, sort_keys=True).encode()
        normalized = json.dumps(result, ensure_ascii=False, sort_keys=True).encode()
        markdown = "\n\n".join(str(x.get("text") or "") for x in result.get("fragments") or []).encode()
        artifacts = {key: MinerUArtifact(name, data, mime, hashlib.sha256(data).hexdigest()) for key, name, data, mime in (
            ("raw_qwen_json", "qwen-result.json", raw, "application/json"),
            ("normalized_json", "normalized-result.json", normalized, "application/json"),
            ("markdown", "full.md", markdown, "text/markdown"),
        )}
        references = _store_mineru_artifacts(job, MinerUNormalizedBundle(result, artifacts))
        result["metadata"]["artifactReferences"] = deepcopy(references)
        _persist_mineru_job(job)
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if source_temp:
            shutil.rmtree(source_temp, ignore_errors=True)


def run_mineru_job(job: dict[str, Any]) -> dict[str, Any]:
    if job.get("activeProvider") == "qwen":
        return run_qwen_fallback_job(job)
    client = MinerUClient()
    source_temp_root: Path | None = None
    try:
        options = job.get("options")
        options = options if isinstance(options, dict) else {}
        provider_task_id = str(job.get("providerTaskId") or "")
        provider_task_type = str(job.get("providerTaskType") or "")
        submission: dict[str, Any] | None = None
        if provider_task_id:
            if provider_task_type not in {"task", "batch"}:
                raise MinerUNormalizationError(
                    "MINERU_PROVIDER_TASK_INVALID",
                    "MinerU provider task metadata is invalid.",
                )
            checkpoint = {
                "kind": provider_task_type,
                "providerTaskId": provider_task_id,
            }
            if (
                provider_task_type == "batch"
                and job.get("providerUploadState") != "uploaded"
            ):
                provider_state = client.submission_state(checkpoint)
                if provider_state != "waiting-file":
                    repo.update_ocr_job_record(
                        job,
                        provider_upload_state="uploaded",
                    )
                    _persist_mineru_job(job)
                    submission = checkpoint
            else:
                submission = checkpoint
        if submission is None and job.get("sourceType") == "url":
            source_url = str(job.get("sourceUrl") or "")
            if not source_url:
                raise MinerUNormalizationError(
                    "MINERU_SOURCE_MISSING",
                    "MinerU URL source is missing.",
                )
            repo.update_ocr_job_record(
                job,
                status="running",
                stage="submit",
                progress=5,
            )
            _persist_mineru_job(job)
            submission = client.submit_url(
                source_url,
                data_id=str(job["id"]),
                options=options,
            )
        elif submission is None:
            repo.update_ocr_job_record(
                job,
                status="running",
                stage="upload",
                progress=5,
            )
            _persist_mineru_job(job)
            source_path, source_temp_root = mineru_source_path(job)
            if not source_path or not source_path.is_file():
                raise MinerUNormalizationError(
                    "MINERU_SOURCE_MISSING",
                    "MinerU source file is unavailable.",
                )

            def submission_callback(
                checkpoint: dict[str, str],
            ) -> None:
                repo.update_ocr_job_record(
                    job,
                    status="running",
                    stage="upload",
                    progress=10,
                    provider_task_id=str(
                        checkpoint["providerTaskId"]
                    ),
                    provider_task_type=str(checkpoint["kind"]),
                    provider_upload_state=(
                        str(checkpoint["uploadState"])
                        if checkpoint.get("uploadState")
                        else None
                    ),
                )
                _persist_mineru_job(job)

            submission = client.submit_file(
                source_path,
                data_id=str(job["id"]),
                options=options,
                submission_callback=submission_callback,
            )
            repo.update_ocr_job_record(
                job,
                provider_upload_state="uploaded",
            )
            _persist_mineru_job(job)
        repo.update_ocr_job_record(
            job,
            status="running",
            stage="poll",
            progress=20,
            provider_task_id=str(submission["providerTaskId"]),
            provider_task_type=str(submission["kind"]),
        )
        _persist_mineru_job(job)

        def progress_callback(status: dict[str, Any]) -> None:
            provider_progress = _mineru_provider_progress(status)
            job["providerProgress"] = {
                **(provider_progress or {}),
                "state": str(status.get("state") or "unknown"),
            }
            repo.update_ocr_job_record(
                job,
                status="running",
                stage="poll",
                progress=_mineru_progress_value(status),
            )
            state = str(status.get("state") or "unknown")
            should_switch = observe_provider(job, state)
            stalled = provider_stalled(job, state, status.get("extract_progress"))
            _persist_mineru_job(job)
            if should_switch:
                raise MinerUPendingTimeout("MinerU pending budget exhausted")
            if stalled:
                raise MinerUStalled("MinerU stopped making progress")

        provider_result = client.wait_for_result(
            submission,
            progress_callback=progress_callback,
        )
        result_url = str(provider_result.get("full_zip_url") or "")
        if not result_url:
            raise MinerUNormalizationError(
                "MINERU_RESULT_URL_MISSING",
                "MinerU result URL is missing.",
            )
        repo.update_ocr_job_record(
            job,
            status="running",
            stage="download",
            progress=70,
        )
        _persist_mineru_job(job)
        zip_bytes = client.download_result(result_url)
        repo.update_ocr_job_record(
            job,
            status="running",
            stage="normalize",
            progress=80,
        )
        _persist_mineru_job(job)
        bundle = normalize_mineru_zip(
            zip_bytes,
            storage_key=str(job.get("storageKey") or ""),
            file_name=str(job.get("fileName") or "document.pdf"),
            profile_id=(
                str(job.get("profileId")) if job.get("profileId") else None
            ),
            document_type=(
                str(job.get("documentType"))
                if job.get("documentType")
                else None
            ),
            provider_task_id=str(job.get("providerTaskId") or ""),
        )
        # 印章读字。MinerU 只把印章框出来，不读上面的字——而监检确认「盖章了没有」
        # 靠的正是章上的单位名。裁图就在这份 zip 里，直接送视觉模型读，
        # 不重新渲染 PDF，也就不引入坐标换算这层新的出错机会。
        _read_seal_texts_from_zip(job, bundle, zip_bytes)
        finalize_mineru_after_seals(bundle)
        repo.update_ocr_job_record(
            job,
            status="running",
            stage="persist",
            progress=90,
        )
        _persist_mineru_job(job)
        artifact_references = _store_mineru_artifacts(job, bundle)
        result = deepcopy(bundle.result)
        metadata = result.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
            result["metadata"] = metadata
        metadata["artifactReferences"] = deepcopy(artifact_references)
        return result
    except MinerUPendingTimeout as exc:
        select_qwen(job, reason=exc.code)
        _persist_mineru_job(job)
        return run_qwen_fallback_job(job)
    finally:
        if source_temp_root is not None:
            shutil.rmtree(source_temp_root, ignore_errors=True)


def run_ocr_job_with_failover(job: dict[str, Any], *, retry_index: int = 0, can_retry: bool = True) -> dict[str, Any]:
    """MinerU 办不成就改走千问，原因记在 job.fallback。

    以前只有令牌失效和排队超时会切换；每日额度用完、解析失败、服务一直连不上都直接判识别失败
    （2026-12-23 审计：生产 76 笔 MinerU 失败，千问只接手 15 笔）。令牌失效由 health_watch 另外告警。
    """
    try:
        return run_mineru_job(job)
    except (MinerUError, MinerUNormalizationError) as exc:
        # 供应商还在跑、只是这一轮等不到，要接着等原批次；其他可重试的故障先重试 3 次
        waiting = exc.code == "MINERU_JOB_TIMEOUT" and bool(job.get("providerTaskId"))
        retries_left = can_retry and retry_index < _mineru_retry_limit(provider_wait=waiting)
        reason = failover_reason(job, exc, retries_left=retries_left)
        if not reason:
            raise
        select_qwen(job, reason=reason)
        _persist_mineru_job(job)
        return run_qwen_fallback_job(job)


def dispatch_slice_for_knowledge_file(
    knowledge_file: dict[str, Any],
    expect_parse_result_id: str | None = None,
) -> dict[str, Any]:
    """OCR 成功后的切片派发，带项目资料拦截。

    dispatcher 层已有 project_file_indexing_blocker，但 worker 的三处派发点
    直接引用 dispatch_slice——测试替身可以整个换掉它（连拦截一起换）。
    在调用方先判断一次，让「项目资料不索引」在两层都成立。
    """
    source = repo.find_one("knowledge_sources", knowledge_file.get("sourceId"))
    if str((source or {}).get("sourceType") or "") in {"project-file", "project_file"} and not env_bool(
        "AICHECK_PROJECT_FILE_INDEXING", False
    ):
        return {"status": "not_dispatched", "statusReason": "project_file_indexing_disabled"}
    return task_dispatcher.dispatch_slice(
        str(knowledge_file["id"]), expect_parse_result_id=expect_parse_result_id
    )


def _mineru_retry_limit(*, provider_wait: bool = False) -> int:
    if not provider_wait:
        return 3
    try:
        return min(48, max(3, int(os.getenv("AICHECK_MINERU_WAIT_RETRIES", "24"))))
    except ValueError:
        return 24


def _mineru_failure_code(job: dict[str, Any], exc: Exception) -> str:
    if isinstance(exc, (MinerUError, MinerUNormalizationError)):
        return str(exc.code)
    return {
        "submit": "MINERU_SUBMIT_FAILED",
        "upload": "MINERU_SUBMIT_FAILED",
        "poll": "MINERU_JOB_FAILED",
        "download": "MINERU_RESULT_DOWNLOAD_FAILED",
        "normalize": "MINERU_RESULT_INVALID",
        "persist": "MINERU_PERSIST_FAILED",
    }.get(str(job.get("stage") or ""), "MINERU_JOB_FAILED")


@pipeline_task_lock("ocr-provider-execution", lambda _self, job_record_id, **_kw: f"{current_tenant_id()}:{job_record_id}", keepalive=True)
def _execute_mineru_ocr_extract(
    self,
    job_record_id: str,
    *,
    retry_handler: Callable[[int, list[dict[str, Any]]], None] | None = None,
) -> dict[str, Any]:
    # auto_review_policies/outbox 必须在刷新范围内：OCR 成功后的分类→打靶→
    # enqueue 链条要读策略，读不到就静默跳过（实测「每上传自动分析」从未生效）。
    refresh_worker_state(
        {
            "ocr_jobs",
            "ocr_parse_results",
            "ocr_pipeline_runs",
            "ocr_stage_runs",
            "documents",
            "versions",
            "auto_review_policies",
            "auto_review_outbox",
        }
    )
    job = repo.find_one("ocr_jobs", job_record_id)
    if not job:
        return {
            "jobId": job_record_id,
            "status": "failed",
            "diagnostics": [
                {
                    "code": "MINERU_JOB_NOT_FOUND",
                    "level": "error",
                    "retryable": False,
                }
            ],
        }
    if job.get("provider") != "mineru":
        diagnostics = [
            {
                "code": "MINERU_PROVIDER_INVALID",
                "level": "error",
                "retryable": False,
            }
        ]
        repo.update_ocr_job_record(
            job,
            status="failed",
            stage="failed",
            progress=100,
            diagnostics=diagnostics,
        )
        _persist_mineru_job(job)
        return {
            "jobId": job_record_id,
            "status": "failed",
            "diagnostics": diagnostics,
        }
    if job.get("status") in {"success", "failed", "canceled"}:
        response = {
            "jobId": job_record_id,
            "status": str(job.get("status")),
            "alreadyCompleted": True,
        }
        if job.get("parseResultId"):
            response["parseResultId"] = job.get("parseResultId")
        return response
    document_id = str(job.get("documentId") or "")
    version_id = str(job.get("documentVersionId") or "")
    if document_id and version_id:
        refresh_ocr_worker_state(document_id, version_id)
        job = repo.find_one("ocr_jobs", job_record_id) or job
    repo.update_ocr_job_record(
        job,
        status="running",
        stage="submit",
        progress=1,
    )
    _persist_mineru_job(job)
    task_request = getattr(self, "request", None)
    retry_index = int(getattr(task_request, "retries", 0) or 0)
    called_directly = bool(getattr(task_request, "called_directly", False))
    try:
        result = run_ocr_job_with_failover(job, retry_index=retry_index, can_retry=not called_directly)
        assert_pipeline_lock_owned()
        result_record = repo.finish_ocr_job_record(job, result)
        _finalize_mineru_pipeline(job, result, result_record)
        run = repo.find_one("ocr_pipeline_runs", str(job.get("pipelineRunId") or ""))
        if run:
            flush_state_records({"ocr_pipeline_runs": [run], "ocr_stage_runs": repo.ocr_pipeline_stages(str(run["id"]))})
        bound_document = (
            repo.find_one("documents", document_id) if document_id else None
        )
        bound_version = (
            repo.find_one("versions", version_id) if version_id else None
        )
        applied = None
        document_intelligence = None
        if (
            bound_document is not None
            and bound_version is not None
            and str(bound_version.get("documentId") or "") == document_id
        ):
            applied = repo.apply_ocr_result(document_id, version_id, result)
            flush_state_records(
                ocr_result_state_records(document_id, version_id)
            )
            if applied.get("status") == "success" and bound_document.get("projectId"):
                document_intelligence = safe_queue_document_classification_after_ocr(
                    str(bound_document["projectId"]),
                    document_id,
                    version_id,
                )
        else:
            flush_state_records(
                {
                    "ocr_jobs": [job],
                    "ocr_parse_results": [result_record]
                    if result_record
                    else [],
                }
            )
        # OCR 之后必须接上切片，否则资料**永远停在「待切片」**。
        #
        # parse_document 里有一处 dispatch_slice，但只在它自己算完 OCR 的
        # 内联分支上；走 MinerU（生产默认提供方）时它 dispatch 完就
        # `return queued`，根本到不了那一行。于是链条断在这里：
        # OCR 成功 → 没有切片 → 没有向量化 → document_upload_pipeline_complete
        # 永远为假 → 施工方报审被永久拦下，报错还写着「文件上传处理尚未成功」。
        # 线上实测：114 份项目态知识文件里 21 份待切片、36 份待向量化。
        #
        # 派发失败不能影响 OCR 本身的成功结论——OCR 确实成功了。
        next_dispatch: dict[str, Any] | None = None
        if applied and applied.get("status") == "success":
            knowledge_file = repo.knowledge_file_for_version(version_id)
            if knowledge_file:
                try:
                    next_dispatch = dispatch_slice_for_knowledge_file(
                        knowledge_file,
                        expect_parse_result_id=str(
                            (result_record or {}).get("parseResultId")
                            or result.get("parseResultId")
                            or ""
                        )
                        or None,
                    )
                except Exception as exc:  # noqa: BLE001 - 切片派发不该翻掉 OCR 结果
                    next_dispatch = {
                        "status": "not_dispatched",
                        "statusReason": f"slice_dispatch_{exc.__class__.__name__.lower()}",
                    }
        return {
            "jobId": job_record_id,
            "status": "success",
            "parseResultId": (
                (result_record or {}).get("parseResultId")
                or result.get("parseResultId")
            ),
            "applied": applied,
            "documentIntelligence": document_intelligence,
            "nextDispatch": next_dispatch,
            "artifactReferences": deepcopy(
                job.get("artifactReferences") or {}
            ),
        }
    except Exception as exc:  # task boundary persists terminal or retry state; shadow failures stay isolated
        if isinstance(exc, PipelineLockUnavailable):
            raise
        code = ("QWEN_OCR_FAILED" if job.get("activeProvider") == "qwen" else _mineru_failure_code(job, exc))
        retryable = isinstance(exc, (AliyunOcrRetryableError, OfficialOcrControlUnavailable)) or bool(getattr(exc, "retryable", False))
        failed_stage = str(job.get("stage") or "unknown")
        # 失败原因必须可归因：只记阶段码的话，线上看到 MINERU_SUBMIT_FAILED
        # 完全不知道为什么（2026-08-29 实测：6 份资料失败，诊断里除了阶段码
        # 一无所有，靠重跑复现才发现是 local:// 键被当成 MinIO 对象名）。
        #
        # 但**异常消息不能直接入库**：它可能带 URL、路径、密钥
        # （test_nonretryable_mineru_failure_is_persisted_without_secret 钉的就是这条）。
        # 只记异常类型（类名是代码常量，不含运行时数据）与已消毒的错误码。
        diagnostics = [
            {
                "code": code,
                "level": "error",
                "retryable": retryable,
                "stage": failed_stage,
                "exceptionType": exc.__class__.__name__,
                "reason": safe_reason(failure_reason(exc)),
                # 千问也没成功时，MinerU 当初为什么失败同样要留着
                **({"fallbackReason": job["fallback"].get("reason")} if isinstance(job.get("fallback"), dict) else {}),
            }
        ]
        # Provider queue latency is not a parsing failure. Resume its checkpoint
        # with a separate, bounded budget instead of uploading another batch.
        provider_wait = code == "MINERU_JOB_TIMEOUT" and bool(job.get("providerTaskId"))
        retry_limit = _mineru_retry_limit(provider_wait=provider_wait)
        if job.get("activeProvider") == "qwen":
            # MinerU may already have used many retries before the rollout.
            retry_limit = retry_index + max(0, 3 - int(job.get("qwenAttemptCount") or 1))
        if retryable and not called_directly and retry_index < retry_limit:
            if provider_wait:
                diagnostics[0]["level"] = "warning"
            repo.update_ocr_job_record(
                job,
                status="queued",
                stage="waiting_provider" if provider_wait else "retrying",
                progress=min(int(job.get("progress") or 0), 99),
                diagnostics=diagnostics,
            )
            _persist_mineru_job(job)
            countdown = 300 if provider_wait else (10, 30, 90)[min(retry_index, 2)]
            if retry_handler is not None:
                retry_handler(countdown, deepcopy(diagnostics))
            raise self.retry(exc=exc, countdown=countdown, max_retries=retry_limit)
        failure_result = {
            "storageKey": job.get("storageKey"),
            "fileName": job.get("fileName"),
            "status": "failed",
            "outcomeStatus": "failed",
            "diagnostics": diagnostics,
            "fragments": [],
            "layoutBlocks": [],
            "tables": [],
            "seals": [],
            "signatures": [],
            "fields": [],
            "engineRuns": [
                {
                    "engine": "mineru_vlm",
                    "status": "failed",
                    "errorCode": code,
                }
            ],
            "metadata": {"provider": "mineru", "model": "vlm"},
        }
        result_record = repo.finish_ocr_job_record(job, failure_result)
        _finalize_mineru_pipeline(job, failure_result, result_record)
        bound_document = (
            repo.find_one("documents", document_id) if document_id else None
        )
        bound_version = (
            repo.find_one("versions", version_id) if version_id else None
        )
        if (
            bound_document is not None
            and bound_version is not None
            and str(bound_version.get("documentId") or "") == document_id
        ):
            repo.apply_ocr_result(document_id, version_id, failure_result)
        if document_id and version_id:
            failure_records = ocr_result_state_records(
                document_id,
                version_id,
            )
        else:
            failure_records = {
                "ocr_jobs": [job],
                "ocr_parse_results": [result_record]
                if result_record
                else [],
            }
        flush_state_records(failure_records)
        return {
            "jobId": job_record_id,
            "status": "failed",
            "diagnostics": diagnostics,
        }


class MinerUPostgresRetry(RuntimeError):
    def __init__(
        self,
        *,
        countdown: int,
        diagnostics: list[dict[str, Any]],
    ) -> None:
        super().__init__("MinerU PostgreSQL job should be retried.")
        self.countdown = int(countdown)
        self.diagnostics = deepcopy(diagnostics)


def execute_mineru_postgres_job(
    job_record_id: str,
    *,
    tenant_id: str,
    retry_index: int,
) -> dict[str, Any]:
    """Run the validated MinerU task body with PostgreSQL-owned retries."""

    class Request:
        retries = max(0, int(retry_index))
        called_directly = False

    class TaskContext:
        request = Request()

        @staticmethod
        def retry(*_args, **_kwargs):
            raise AssertionError("PostgreSQL retry handler was not invoked")

    def request_retry(
        countdown: int,
        diagnostics: list[dict[str, Any]],
    ) -> None:
        raise MinerUPostgresRetry(
            countdown=countdown,
            diagnostics=diagnostics,
        )

    tenant_context = set_request_tenant_id(tenant_id)
    try:
        return _execute_mineru_ocr_extract(
            TaskContext(),
            job_record_id,
            retry_handler=request_retry,
        )
    finally:
        reset_request_tenant_id(tenant_context)


@celery_app.task(bind=True, max_retries=3)
@pipeline_task_lock(
    "mineru-ocr",
    lambda _self, job_record_id, tenant_id=None: (
        f"{tenant_id or current_tenant_id()}:{job_record_id}"
    ),
)
def mineru_ocr_extract(
    self,
    job_record_id: str,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    tenant_context = set_request_tenant_id(
        str(tenant_id or current_tenant_id())
    )
    try:
        return _execute_mineru_ocr_extract(self, job_record_id)
    finally:
        reset_request_tenant_id(tenant_context)


def default_ocr_provider(
    env: Mapping[str, str] | None = None,
) -> str:
    source = env if env is not None else os.environ
    configured = str(
        source.get("AICHECK_OCR_DEFAULT_PROVIDER") or ""
    ).strip()
    return (configured or "mineru").lower()


def resolve_ocr_provider(
    options: Mapping[str, Any],
    env: Mapping[str, str] | None = None,
) -> str:
    explicit = str(options.get("provider") or "").strip().lower()
    return explicit or default_ocr_provider(env)


@celery_app.task(bind=True, max_retries=3)
@pipeline_task_lock("ocr-document", lambda _self, _document_id, version_id, *_args, **_kwargs: str(version_id))
def parse_document(self, document_id: str, version_id: str, storage_key: str, file_name: str | None = None) -> dict[str, Any]:
    refresh_ocr_worker_state(document_id, version_id)
    task = repo.ocr_task_for(document_id, version_id, file_name)
    version = repo.find_one("versions", version_id)
    if task is None and version is None:
        refresh_ocr_worker_state(document_id, version_id)
        task = repo.ocr_task_for(document_id, version_id, file_name)
        version = repo.find_one("versions", version_id)
    if task and task.get("status") == "已取消":
        return {"documentId": document_id, "versionId": version_id, "status": "canceled"}
    if task and task.get("status") == "成功" and (version or {}).get("ocrStatus") == "已识别":
        return {"documentId": document_id, "versionId": version_id, "status": "success", "alreadyCompleted": True}
    repo.mark_task_running(task, "OCR worker 开始处理。")
    document = repo.find_one("documents", document_id)
    profile_id = (version or {}).get("ocrProfileId") or (document or {}).get("ocrProfileId")
    document_type = (version or {}).get("documentType") or (document or {}).get("documentType")
    preliminary_profile_id = infer_preliminary_profile_id(file_name, profile_id, document_type)
    knowledge_file = repo.knowledge_file_for_version(version_id)
    has_business_ocr_profile = preliminary_profile_id != "generic_document_v1" or bool(document_type)
    ocr_options: dict[str, Any] = {}
    if isinstance((version or {}).get("ocrOptions"), dict):
        ocr_options.update(deepcopy(version["ocrOptions"]))
    requested_provider = resolve_ocr_provider(ocr_options)
    if not has_business_ocr_profile:
        ocr_options.update(
            {
                "quickMode": True,
                "enableTables": False,
                "enableSeals": False,
                "enableFallback": False,
                "disableRemediation": True,
            }
        )
    if (knowledge_file or {}).get("sourceType") == "standard":
        ocr_options.update(
            {
                "standardIndexingStrategy": "auto_text_layer_then_remote_ocr",
                "preferTextLayer": True,
                "enableFallback": True,
            }
        )
    resolved_profile = default_profile(preliminary_profile_id, document_type)
    resolved_profile_id = str(resolved_profile.get("profileId") or profile_id or "generic_document_v1")
    accuracy_pipeline_requested = pipeline_enabled(
        resolved_profile_id,
        source_type=(knowledge_file or {}).get("sourceType"),
    )
    if accuracy_pipeline_requested:
        ocr_options = accuracy_pipeline_baseline_options(ocr_options)
    run_key = pipeline_run_key(document_id, version_id, storage_key, resolved_profile_id)
    pipeline_run = repo.create_or_resume_ocr_pipeline_run(
        run_key=run_key,
        document_id=document_id,
        version_id=version_id,
        storage_key=storage_key,
        storage_bucket=str((version or {}).get("storageBucket") or "documents"),
        file_name=file_name,
        profile_id=resolved_profile_id,
        document_type=document_type,
        mode=pipeline_mode(),
        pipeline_version=pipeline_version(),
        project_id=str((document or {}).get("projectId") or "") or None,
        operation_id=(task or {}).get("operationId"),
        task_id=str(getattr(self.request, "id", "") or "") or None,
    )
    if pipeline_run.get("status") == "completed":
        return {
            "documentId": document_id,
            "versionId": version_id,
            "status": "success",
            "alreadyCompleted": True,
            "pipelineRunId": pipeline_run.get("id"),
        }
    repo.mark_ocr_pipeline_stage(pipeline_run, "prepare", "running")
    repo.mark_ocr_pipeline_stage(pipeline_run, "prepare", "success")
    repo.mark_ocr_pipeline_stage(pipeline_run, "text_scan", "queued")
    ocr_job_record = repo.create_ocr_job_record(
        document_id=document_id,
        version_id=version_id,
        storage_key=storage_key,
        storage_bucket=str((version or {}).get("storageBucket") or "documents"),
        file_name=file_name,
        profile_id=resolved_profile_id,
        document_type=document_type,
        provider="mineru" if requested_provider == "mineru" else None,
        options=(
            {**ocr_options, "provider": "mineru"}
            if requested_provider == "mineru"
            else None
        ),
    )
    pipeline_run["ocrJobRecordId"] = ocr_job_record.get("id")
    if requested_provider not in {"", "local", "mineru"}:
        failure_result = {
            "storageKey": storage_key,
            "fileName": file_name,
            "status": "failed",
            "outcomeStatus": "failed",
            "diagnostics": [
                {
                    "code": "OCR_PROVIDER_UNSUPPORTED",
                    "level": "error",
                }
            ],
            "fragments": [],
            "layoutBlocks": [],
            "tables": [],
            "seals": [],
            "signatures": [],
            "fields": [],
            "engineRuns": [],
        }
        repo.finish_ocr_job_record(ocr_job_record, failure_result)
        repo.mark_ocr_pipeline_stage(
            pipeline_run,
            "text_scan",
            "failed",
            blocking_reasons=[
                {"code": "OCR_PROVIDER_UNSUPPORTED"}
            ],
        )
        repo.finish_ocr_pipeline_run(
            pipeline_run,
            status="failed",
            blocking_reasons=[
                {"code": "OCR_PROVIDER_UNSUPPORTED"}
            ],
            recommended_action="Use provider local or mineru.",
        )
        if document and version:
            repo.apply_ocr_result(document_id, version_id, failure_result)
            flush_state_records(ocr_result_state_records(document_id, version_id))
        persist_ocr_pipeline_progress(
            pipeline_run,
            task=task,
            ocr_job=ocr_job_record,
        )
        return {
            **failure_result,
            "documentId": document_id,
            "versionId": version_id,
            "pipelineRunId": pipeline_run.get("id"),
            "ocrJobRecordId": ocr_job_record.get("id"),
        }
    if requested_provider == "mineru":
        pipeline_run.update(
            {
                "providerMode": "explicit_remote",
                "provider": "mineru",
                "model": "vlm",
                "cloudGrounded": True,
            }
        )
        ocr_job_record["pipelineRunId"] = pipeline_run.get("id")
        persist_ocr_pipeline_progress(
            pipeline_run,
            task=task,
            ocr_job=ocr_job_record,
        )
        dispatch = task_dispatcher.dispatch_mineru_ocr(
            str(ocr_job_record["id"])
        )
        pipeline_run["mineruDispatch"] = dispatch
        if not dispatch.get("taskId") and dispatch.get("mode") not in {"inline", "postgres"}:
            diagnostics = [
                {
                    "code": "MINERU_DISPATCH_UNAVAILABLE",
                    "level": "error",
                    "retryable": True,
                }
            ]
            repo.update_ocr_job_record(
                ocr_job_record,
                status="failed",
                stage="dispatch",
                progress=100,
                diagnostics=diagnostics,
            )
            repo.mark_ocr_pipeline_stage(
                pipeline_run,
                "text_scan",
                "failed",
                blocking_reasons=diagnostics,
            )
            repo.finish_ocr_pipeline_run(
                pipeline_run,
                status="failed",
                blocking_reasons=diagnostics,
                recommended_action=(
                    "Check the ocr.remote worker and retry."
                ),
            )
            if document and version:
                repo.apply_ocr_result(
                    document_id,
                    version_id,
                    {
                        "storageKey": storage_key,
                        "fileName": file_name,
                        "status": "failed",
                        "outcomeStatus": "failed",
                        "diagnostics": diagnostics,
                    },
                )
                flush_state_records(
                    ocr_result_state_records(document_id, version_id)
                )
            persist_ocr_pipeline_progress(
                pipeline_run,
                task=task,
                ocr_job=ocr_job_record,
            )
            return {
                "documentId": document_id,
                "versionId": version_id,
                "status": "failed",
                "provider": "mineru",
                "pipelineRunId": pipeline_run.get("id"),
                "ocrJobRecordId": ocr_job_record.get("id"),
                "dispatch": dispatch,
                "diagnostics": diagnostics,
            }
        if task:
            task["progress"] = max(int(task.get("progress") or 0), 15)
            task["updatedAt"] = server_time()
            repo.append_task_log(task, "info", "MinerU OCR queued.")
        persist_ocr_pipeline_progress(
            pipeline_run,
            task=task,
            ocr_job=ocr_job_record,
        )
        inline_result = (
            dispatch.get("result")
            if dispatch.get("mode") == "inline"
            and isinstance(dispatch.get("result"), dict)
            else None
        )
        return {
            "documentId": document_id,
            "versionId": version_id,
            "status": (
                str(inline_result.get("status") or "failed")
                if inline_result
                else "queued"
            ),
            "provider": "mineru",
            "model": "vlm",
            "pipelineRunId": pipeline_run.get("id"),
            "ocrJobRecordId": ocr_job_record.get("id"),
            "dispatch": dispatch,
        }
    runtime = ocr_runtime_config()
    current_pipeline_mode = str(pipeline_run.get("mode") or pipeline_mode())
    official_shadow = official_ocr_enabled(runtime) and current_pipeline_mode == "shadow"
    if accuracy_pipeline_requested and official_ocr_primary_enabled(current_pipeline_mode, runtime):
        pipeline_run["officialOcrJobRecordId"] = ocr_job_record.get("id")
        pipeline_run.update(
            {
                "providerMode": runtime["mode"],
                "provider": runtime["official"]["provider"],
                "model": runtime["official"]["primaryModel"],
                "cloudGrounded": False,
                "costCny": 0.0,
            }
        )
        required_tables = bool(resolved_profile.get("requiredTables"))
        seal_required = bool((resolved_profile.get("sealRules") or {}).get("required"))
        repo.mark_ocr_pipeline_stage(
            pipeline_run,
            "structure_scan",
            "queued" if required_tables else "skipped",
            engine_status={} if required_tables else {"skipReasons": ["profile_has_no_required_tables"]},
        )
        repo.mark_ocr_pipeline_stage(
            pipeline_run,
            "seal_signature_scan",
            "queued" if seal_required else "skipped",
            engine_status={} if seal_required else {"skipReasons": ["profile_does_not_require_seal"]},
        )
        repo.mark_ocr_pipeline_stage(pipeline_run, "evidence_fusion", "queued")
        dispatch = _dispatch_pipeline_stage_once(
            pipeline_run,
            "officialOcrDispatch",
            task_dispatcher.dispatch_ocr_pipeline_official,
        )
        if not dispatch.get("taskId"):
            reason = str(dispatch.get("statusReason") or "official_ocr_dispatch_failed")
            repo.mark_ocr_pipeline_stage(pipeline_run, "text_scan", "failed", failure_reason=reason)
            repo.finish_ocr_pipeline_run(
                pipeline_run,
                status="failed",
                blocking_reasons=[{"code": "OFFICIAL_OCR_DISPATCH_FAILED"}],
                recommended_action="Check the ocr.remote worker and retry.",
                formal_evidence_ready=False,
            )
            repo.mark_task_failed(task, "Official OCR could not be queued.")
            persist_ocr_pipeline_progress(pipeline_run, task=task, ocr_job=ocr_job_record)
            return {
                "documentId": document_id,
                "versionId": version_id,
                "status": "failed",
                "pipelineRunId": pipeline_run.get("id"),
                "ocrJobRecordId": ocr_job_record.get("id"),
                "dispatch": dispatch,
            }
        if task:
            task["progress"] = max(int(task.get("progress") or 0), 15)
            task["updatedAt"] = server_time()
            repo.append_task_log(task, "info", "Official OCR queued.")
        persist_ocr_pipeline_progress(pipeline_run, task=task, ocr_job=ocr_job_record)
        return {
            "documentId": document_id,
            "versionId": version_id,
            "status": "queued",
            "pipelineRunId": pipeline_run.get("id"),
            "ocrJobRecordId": ocr_job_record.get("id"),
            "dispatch": dispatch,
            "providerMode": runtime["mode"],
        }

    repo.mark_ocr_pipeline_stage(pipeline_run, "text_scan", "running")
    repo.mark_ocr_job_running(ocr_job_record, pipeline_run_id=str(pipeline_run.get("id") or ""))
    persist_ocr_pipeline_progress(pipeline_run, task=task, ocr_job=ocr_job_record)
    previous_record_ids = state_record_ids(ocr_result_state_records(document_id, version_id))
    try:
        result = parse_with_ocr_service(
            storage_key,
            file_name=file_name,
            document_id=document_id,
            version_id=version_id,
            profile_id=resolved_profile_id,
            document_type=document_type,
            options=ocr_options,
        )
        if str(result.get("status") or "").lower() != "success":
            raise RuntimeError("ocr_service_returned_failed_result")
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        failure_result = {
            "storageKey": storage_key,
            "fileName": file_name,
            "status": "failed",
            "fragments": [],
            "fields": [],
            "seals": [],
            "diagnostics": [service_failure_message("OCR 服务"), {"code": exc.__class__.__name__.upper()}],
        }
        repo.finish_ocr_job_record(ocr_job_record, failure_result)
        retry_index = int(getattr(self.request, "retries", 0) or 0)
        should_retry = not bool(getattr(self.request, "called_directly", False)) and task_dispatcher.dispatch_mode() == "celery"
        if retry_index < 3 and should_retry:
            countdown = (10, 30, 90)[retry_index]
            repo.mark_ocr_pipeline_stage(
                pipeline_run,
                "text_scan",
                "retrying",
                failure_reason=exc.__class__.__name__,
            )
            pipeline_run["recommendedAction"] = f"系统将在 {countdown} 秒后重试本地扫描。"
            if task:
                task["status"] = "排队中"
                task["progress"] = 5
                task["updatedAt"] = server_time()
                repo.append_task_log(task, "warning", pipeline_run["recommendedAction"])
            try:
                persist_ocr_pipeline_progress(pipeline_run, task=task, ocr_job=ocr_job_record)
            except Exception:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
                pass
            raise self.retry(exc=exc, countdown=countdown)
        repo.mark_ocr_pipeline_stage(
            pipeline_run,
            "text_scan",
            "failed",
            blocking_reasons=[{"code": "OCR_SERVICE_FAILED"}],
            failure_reason=exc.__class__.__name__,
        )
        repo.finish_ocr_pipeline_run(
            pipeline_run,
            status="failed",
            blocking_reasons=[{"code": "OCR_SERVICE_FAILED"}],
            recommended_action="检查 OCR 服务后从任务中心重试。",
        )
        failed_applied, _ = pipeline_apply_result(
            document_id,
            version_id,
            failure_result,
            previous_record_ids,
        )
        persist_ocr_pipeline_progress(pipeline_run, task=task, ocr_job=ocr_job_record)
        return {
            **failure_result,
            "applied": failed_applied,
            "pipelineRunId": pipeline_run.get("id"),
            "ocrJobRecordId": ocr_job_record.get("id"),
        }
    parse_result_record = repo.finish_ocr_job_record(ocr_job_record, result)
    routed_profile = profile_from_ocr_result(parse_result_record or result, resolved_profile)
    routed_profile_id = str(routed_profile.get("profileId") or resolved_profile_id)
    route_metadata = (parse_result_record or result).get("metadata")
    route_metadata = route_metadata if isinstance(route_metadata, dict) else {}
    pipeline_run["requestedProfileId"] = resolved_profile_id
    pipeline_run["profileId"] = routed_profile_id
    pipeline_run["documentType"] = routed_profile.get("documentType") or document_type
    pipeline_run["detectedProfileId"] = route_metadata.get("detectedProfileId") or routed_profile_id
    pipeline_run["profileRouteReason"] = route_metadata.get("profileRouteReason") or (
        "filename_signal" if preliminary_profile_id != str(profile_id or "generic_document_v1") else "requested_profile"
    )
    pipeline_run["baselineParseResultId"] = (parse_result_record or {}).get("parseResultId")
    pipeline_run["parseResultId"] = (parse_result_record or {}).get("parseResultId")
    pipeline_run["pipelineOptions"] = {
        key: ocr_options[key]
        for key in ["disableResultCache", "disableEngineResultCache", "disableVariantCache", "runAllVariants"]
        if key in ocr_options
    }
    local_artifact_url, local_artifact_hash = store_ocr_pipeline_artifact(
        pipeline_run,
        "local_scan",
        parse_result_record or result,
    )
    mark_local_pipeline_stages(
        pipeline_run,
        parse_result_record or result,
        routed_profile,
        artifact_url=local_artifact_url,
        artifact_hash=local_artifact_hash,
    )
    accuracy_pipeline_enabled = pipeline_enabled(
        routed_profile_id,
        source_type=(knowledge_file or {}).get("sourceType"),
    )
    applied: dict[str, Any] = {"status": "queued"}
    targeting = None
    document_intelligence = None
    if current_pipeline_mode != "active" or not accuracy_pipeline_enabled:
        applied, document_intelligence = pipeline_apply_result(document_id, version_id, result, previous_record_ids)
        targeting = (document_intelligence or {}).get("targeting")
    next_dispatch = None
    document_ai_shadow_dispatch = None
    qwen_pipeline_dispatch = None
    pipeline_stage_dispatch = None
    if accuracy_pipeline_enabled:
        # Persist the baseline parse result before a worker on another queue can consume it.
        flush_state_records(ocr_result_state_records(document_id, version_id))
        required_tables = bool(routed_profile.get("requiredTables"))
        seal_required = bool((routed_profile.get("sealRules") or {}).get("required"))
        if official_shadow:
            official_job = repo.create_ocr_job_record(
                document_id=document_id,
                version_id=version_id,
                storage_key=storage_key,
                storage_bucket=str((version or {}).get("storageBucket") or "documents"),
                file_name=file_name,
                profile_id=routed_profile_id,
                document_type=routed_profile.get("documentType") or document_type,
                record_id=f"{ocr_job_record['id']}-OFFICIAL",
            )
            pipeline_run["officialOcrJobRecordId"] = official_job.get("id")
            pipeline_run.update(
                {
                    "providerMode": runtime["mode"],
                    "provider": runtime["official"]["provider"],
                    "model": runtime["official"]["primaryModel"],
                    "cloudGrounded": False,
                    "costCny": 0.0,
                }
            )
            pipeline_stage_dispatch = _dispatch_pipeline_stage_once(
                pipeline_run,
                "officialOcrDispatch",
                task_dispatcher.dispatch_ocr_pipeline_official,
            )
        elif required_tables:
            pipeline_stage_dispatch = _dispatch_pipeline_stage_once(
                pipeline_run,
                "structureDispatch",
                task_dispatcher.dispatch_ocr_pipeline_structure,
            )
        elif seal_required:
            pipeline_stage_dispatch = _dispatch_pipeline_stage_once(
                pipeline_run,
                "sealDispatch",
                task_dispatcher.dispatch_ocr_pipeline_seal,
            )
        else:
            pipeline_stage_dispatch = _dispatch_pipeline_stage_once(
                pipeline_run,
                "fusionDispatch",
                task_dispatcher.dispatch_ocr_pipeline_fusion,
            )
        if not pipeline_stage_dispatch.get("taskId"):
            repo.mark_ocr_pipeline_stage(
                pipeline_run,
                (
                    "text_scan"
                    if official_shadow
                    else "structure_scan"
                    if required_tables
                    else "seal_signature_scan"
                    if seal_required
                    else "evidence_fusion"
                ),
                "failed",
                failure_reason=str(
                    pipeline_stage_dispatch.get("statusReason")
                    or "pipeline_stage_dispatch_failed"
                ),
            )
            repo.finish_ocr_pipeline_run(
                pipeline_run,
                status="failed" if current_pipeline_mode == "active" else "partial",
                blocking_reasons=[{"code": "PIPELINE_STAGE_DISPATCH_FAILED"}],
                recommended_action="检查 cpu.heavy/business.light worker 后重试。",
            )
    else:
        repo.mark_ocr_pipeline_stage(pipeline_run, "evidence_fusion", "success")
        repo.mark_ocr_pipeline_stage(pipeline_run, "qwen_extract", "skipped")
        repo.mark_ocr_pipeline_stage(pipeline_run, "grounding_validate", "skipped")
        repo.mark_ocr_pipeline_stage(pipeline_run, "finalize", "running")
        repo.mark_ocr_pipeline_stage(pipeline_run, "finalize", "success")
        repo.finish_ocr_pipeline_run(
            pipeline_run,
            status="completed" if applied.get("status") == "success" else "partial",
            blocking_reasons=[],
            formal_evidence_ready=False,
        )
    if applied.get("status") == "success" and not accuracy_pipeline_enabled:
        try:
            document_ai_shadow_dispatch = schedule_document_ai_shadow(
                document_id=document_id,
                version_id=version_id,
                storage_key=storage_key,
                file_name=file_name,
                profile_id=resolved_profile_id,
                parse_result=parse_result_record or result,
                operation_id=str(getattr(self.request, "id", "") or "") or None,
            )
        except Exception as exc:  # Shadow must never change baseline OCR completion.  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
            document_ai_shadow_dispatch = {
                "status": "not_dispatched",
                "statusReason": f"shadow_setup_{exc.__class__.__name__.lower()}",
            }
        if knowledge_file:
            next_dispatch = dispatch_slice_for_knowledge_file(knowledge_file)
    persist_ocr_pipeline_progress(pipeline_run, task=task, ocr_job=ocr_job_record)
    return {
        **result,
        "applied": applied,
        "nextDispatch": next_dispatch,
        "targeting": targeting,
        "documentIntelligence": document_intelligence,
        "ocrJobRecordId": ocr_job_record.get("id"),
        "ocrParseResultId": (parse_result_record or {}).get("parseResultId"),
        "documentAiShadowDispatch": document_ai_shadow_dispatch,
        "pipelineRunId": pipeline_run.get("id"),
        "pipelineStageDispatch": pipeline_stage_dispatch,
        "qwenPipelineDispatch": qwen_pipeline_dispatch,
    }


def _pipeline_stage_context(run_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]]:
    refresh_worker_state(
        {
            "documents",
            "versions",
            "ocr_jobs",
            "ocr_parse_results",
            "ocr_pipeline_runs",
            "ocr_stage_runs",
            "model_call_attempts",
        }
    )
    run = repo.find_one("ocr_pipeline_runs", run_id)
    if not run:
        return None, None, {}
    baseline = repo.find_one(
        "ocr_parse_results",
        str(run.get("baselineParseResultId") or ""),
        id_field="parseResultId",
    )
    profile = default_profile(run.get("profileId"), run.get("documentType"))
    return run, baseline, profile


def _stage_record(run: dict[str, Any], stage: str) -> dict[str, Any] | None:
    return next(
        (item for item in repo.ocr_pipeline_stages(str(run.get("id") or "")) if item.get("stage") == stage),
        None,
    )


def _dispatch_pipeline_stage_once(
    run: dict[str, Any],
    key: str,
    dispatcher: Any,
) -> dict[str, Any]:
    existing = run.get(key)
    if isinstance(existing, dict) and existing.get("taskId"):
        return existing
    dispatched = dispatcher(str(run.get("id") or ""))
    run[key] = dispatched
    persist_ocr_pipeline_progress(run)
    return dispatched


def _next_after_structure(run: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    if bool((profile.get("sealRules") or {}).get("required")):
        return _dispatch_pipeline_stage_once(
            run,
            "sealDispatch",
            task_dispatcher.dispatch_ocr_pipeline_seal,
        )
    return _dispatch_pipeline_stage_once(
        run,
        "fusionDispatch",
        task_dispatcher.dispatch_ocr_pipeline_fusion,
    )


def _next_after_seal(run: dict[str, Any]) -> dict[str, Any]:
    return _dispatch_pipeline_stage_once(
        run,
        "fusionDispatch",
        task_dispatcher.dispatch_ocr_pipeline_fusion,
    )


def _persist_pipeline_stage_result(
    run: dict[str, Any],
    stage: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    identity = hashlib.sha256(
        f"{run.get('id')}:{stage}:{run.get('pipelineVersion')}".encode()
    ).hexdigest()[:16].upper()
    job_id = f"OCRJOB-STAGE-{identity}"
    parse_result_id = f"PARSE-STAGE-{identity}"
    stage_result = deepcopy(result)
    stage_result["parseResultId"] = parse_result_id
    job = repo.create_ocr_job_record(
        document_id=str(run.get("documentId") or ""),
        version_id=str(run.get("documentVersionId") or ""),
        storage_key=str(run.get("storageKey") or ""),
        storage_bucket=str(run.get("storageBucket") or "documents"),
        file_name=run.get("fileName"),
        profile_id=run.get("profileId"),
        document_type=run.get("documentType"),
        record_id=job_id,
    )
    job["pipelineStage"] = stage
    repo.mark_ocr_job_running(job, pipeline_run_id=str(run.get("id") or ""))
    record = repo.finish_ocr_job_record(job, stage_result) or stage_result
    record["pipelineStage"] = stage
    record["pipelineRunId"] = run.get("id")
    result_key = {
        "structure_scan": "structureParseResultId",
        "seal_signature_scan": "sealParseResultId",
        "evidence_fusion": "fusedParseResultId",
    }.get(stage, f"{stage}ParseResultId")
    run[result_key] = record.get("parseResultId") or record.get("id")
    flush_state_records(
        {
            "ocr_jobs": [job],
            "ocr_parse_results": [record],
            "ocr_pipeline_runs": [run],
        }
    )
    return record


def _pipeline_stage_parse_options(
    stage: str,
    baseline_parse_result_id: str,
    pipeline_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    common = {
        "baselineParseResultId": baseline_parse_result_id,
        "disableFastFirst": True,
        "forceHeavyEngines": True,
        "quickMode": False,
        "enableFallback": False,
        "tesseractPolicy": "disabled",
        **{
            key: value
            for key, value in (pipeline_options or {}).items()
            if key in {"disableResultCache", "disableEngineResultCache", "disableVariantCache", "runAllVariants"}
        },
    }
    if stage == "structure_scan":
        return {
            **common,
            "engineAllowlist": sorted(STRUCTURE_ENGINES),
            "enableTables": True,
            "enableSeals": False,
            "disableRemediation": True,
        }
    return {
        **common,
        "engineAllowlist": sorted(SEAL_ENGINES),
        "enableTables": False,
        "enableSeals": True,
        "disableRemediation": False,
        "enableSealCropEvidence": True,
    }


def _run_pipeline_heavy_stage(
    run: dict[str, Any],
    baseline: dict[str, Any],
    profile: dict[str, Any],
    *,
    stage: str,
    expected_engines: set[str],
) -> tuple[dict[str, Any], dict[str, Any], str, list[dict[str, Any]]]:
    result = parse_with_ocr_service(
        str(run.get("storageKey") or ""),
        file_name=run.get("fileName"),
        document_id=str(run.get("documentId") or ""),
        version_id=str(run.get("documentVersionId") or ""),
        profile_id=str(profile.get("profileId") or run.get("profileId") or ""),
        document_type=str(profile.get("documentType") or run.get("documentType") or ""),
        options=_pipeline_stage_parse_options(
            stage,
            str(baseline.get("parseResultId") or baseline.get("id") or ""),
            run.get("pipelineOptions") if isinstance(run.get("pipelineOptions"), dict) else {},
        ),
    )
    summary = stage_engine_summary(result, expected_engines)
    status, blockers = _heavy_stage_outcome(stage, result, summary)
    return result, summary, status, blockers


def _heavy_stage_outcome(
    stage: str,
    result: dict[str, Any],
    summary: dict[str, Any],
) -> tuple[str, list[dict[str, Any]]]:
    executed = set(summary.get("engineExecuted") or [])
    succeeded = set(summary.get("engineSucceeded") or [])
    if not executed:
        raise RuntimeError(f"{stage}_engine_not_executed")
    if stage == "structure_scan":
        usable = "pp_structure_v3" in succeeded and bool(result.get("tables"))
        blockers = [] if usable else [{"code": "PP_STRUCTURE_RESULT_NOT_USABLE"}]
    else:
        usable = "paddlex_seal_recognition" in succeeded and bool(result.get("seals"))
        blockers = [] if usable else [{"code": "SEAL_MODEL_RESULT_NOT_USABLE"}]
    return "success" if usable else "partial", blockers


def _append_local_stage_blockers(run: dict[str, Any], blockers: list[dict[str, Any]]) -> None:
    existing = [item for item in run.get("localStageBlockingReasons") or [] if isinstance(item, dict)]
    known = {stable_payload_hash(item) for item in existing}
    for blocker in blockers:
        digest = stable_payload_hash(blocker)
        if digest not in known:
            existing.append(deepcopy(blocker))
            known.add(digest)
    run["localStageBlockingReasons"] = existing


def _complete_saved_heavy_stage(
    run: dict[str, Any],
    *,
    stage: str,
    parse_result: dict[str, Any],
    expected_engines: set[str],
) -> str:
    summary = stage_engine_summary(parse_result, expected_engines)
    status, blockers = _heavy_stage_outcome(stage, parse_result, summary)
    artifact_url, artifact_hash = store_ocr_pipeline_artifact(run, stage, parse_result)
    repo.mark_ocr_pipeline_stage(
        run,
        stage,
        status,
        engine_status=summary,
        blocking_reasons=blockers,
        artifact_url=artifact_url,
        artifact_hash=artifact_hash,
    )
    _append_local_stage_blockers(run, blockers)
    persist_ocr_pipeline_progress(run)
    return status


def _persist_retry_state(run: dict[str, Any]) -> None:
    try:
        persist_ocr_pipeline_progress(run)
    except Exception:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        # The Celery retry still needs to be scheduled when PostgreSQL is briefly unavailable.
        pass


@celery_app.task(bind=True, max_retries=3)
@pipeline_task_lock("ocr-structure", lambda _self, run_id: str(run_id))
def ocr_pipeline_structure_scan(self, run_id: str) -> dict[str, Any]:
    run, baseline, profile = _pipeline_stage_context(run_id)
    if not run:
        return {"pipelineRunId": run_id, "status": "missing"}
    existing = _stage_record(run, "structure_scan")
    if run.get("structureParseResultId") and (existing or {}).get("status") in {"success", "partial"}:
        return {"pipelineRunId": run_id, "status": (existing or {}).get("status"), "nextDispatch": _next_after_structure(run, profile)}
    if not baseline:
        return {"pipelineRunId": run_id, "status": "failed", "failureReason": "baseline_parse_result_missing"}
    repo.mark_ocr_pipeline_stage(run, "structure_scan", "running")
    persist_ocr_pipeline_progress(run)
    try:
        saved_result = repo.find_one(
            "ocr_parse_results",
            str(run.get("structureParseResultId") or ""),
            id_field="parseResultId",
        )
        if saved_result:
            status = _complete_saved_heavy_stage(
                run,
                stage="structure_scan",
                parse_result=saved_result,
                expected_engines=STRUCTURE_ENGINES,
            )
            next_dispatch = _next_after_structure(run, profile)
            persist_ocr_pipeline_progress(run)
            return {"pipelineRunId": run_id, "status": status, "resumedFromSavedResult": True, "nextDispatch": next_dispatch}
        result, _summary, _status, _blockers = _run_pipeline_heavy_stage(
            run,
            baseline,
            profile,
            stage="structure_scan",
            expected_engines=STRUCTURE_ENGINES,
        )
        record = _persist_pipeline_stage_result(run, "structure_scan", result)
        status = _complete_saved_heavy_stage(
            run,
            stage="structure_scan",
            parse_result=record,
            expected_engines=STRUCTURE_ENGINES,
        )
        next_dispatch = _next_after_structure(run, profile)
        persist_ocr_pipeline_progress(run)
        return {"pipelineRunId": run_id, "status": status, "nextDispatch": next_dispatch}
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        retry_index = int(getattr(self.request, "retries", 0) or 0)
        if retry_index < 3:
            countdown = (10, 30, 90)[retry_index]
            repo.mark_ocr_pipeline_stage(run, "structure_scan", "retrying", failure_reason=exc.__class__.__name__)
            _persist_retry_state(run)
            raise self.retry(exc=exc, countdown=countdown)
        blockers = [{"code": "PP_STRUCTURE_EXECUTION_FAILED"}]
        repo.mark_ocr_pipeline_stage(run, "structure_scan", "partial", blocking_reasons=blockers, failure_reason=exc.__class__.__name__)
        _append_local_stage_blockers(run, blockers)
        persist_ocr_pipeline_progress(run)
        next_dispatch = _next_after_structure(run, profile) if run.get("mode") != "active" else None
        persist_ocr_pipeline_progress(run)
        return {"pipelineRunId": run_id, "status": "partial", "nextDispatch": next_dispatch}


@celery_app.task(bind=True, max_retries=3)
@pipeline_task_lock("ocr-seal", lambda _self, run_id: str(run_id))
def ocr_pipeline_seal_scan(self, run_id: str) -> dict[str, Any]:
    run, baseline, profile = _pipeline_stage_context(run_id)
    if not run:
        return {"pipelineRunId": run_id, "status": "missing"}
    existing = _stage_record(run, "seal_signature_scan")
    if run.get("sealParseResultId") and (existing or {}).get("status") in {"success", "partial"}:
        return {"pipelineRunId": run_id, "status": (existing or {}).get("status"), "nextDispatch": _next_after_seal(run)}
    if not baseline:
        return {"pipelineRunId": run_id, "status": "failed", "failureReason": "baseline_parse_result_missing"}
    repo.mark_ocr_pipeline_stage(run, "seal_signature_scan", "running")
    persist_ocr_pipeline_progress(run)
    try:
        saved_result = repo.find_one(
            "ocr_parse_results",
            str(run.get("sealParseResultId") or ""),
            id_field="parseResultId",
        )
        if saved_result:
            status = _complete_saved_heavy_stage(
                run,
                stage="seal_signature_scan",
                parse_result=saved_result,
                expected_engines=SEAL_ENGINES,
            )
            next_dispatch = _next_after_seal(run)
            persist_ocr_pipeline_progress(run)
            return {"pipelineRunId": run_id, "status": status, "resumedFromSavedResult": True, "nextDispatch": next_dispatch}
        result, _summary, _status, _blockers = _run_pipeline_heavy_stage(
            run,
            baseline,
            profile,
            stage="seal_signature_scan",
            expected_engines=SEAL_ENGINES,
        )
        record = _persist_pipeline_stage_result(run, "seal_signature_scan", result)
        status = _complete_saved_heavy_stage(
            run,
            stage="seal_signature_scan",
            parse_result=record,
            expected_engines=SEAL_ENGINES,
        )
        next_dispatch = _next_after_seal(run)
        persist_ocr_pipeline_progress(run)
        return {"pipelineRunId": run_id, "status": status, "nextDispatch": next_dispatch}
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        retry_index = int(getattr(self.request, "retries", 0) or 0)
        if retry_index < 3:
            countdown = (10, 30, 90)[retry_index]
            repo.mark_ocr_pipeline_stage(run, "seal_signature_scan", "retrying", failure_reason=exc.__class__.__name__)
            _persist_retry_state(run)
            raise self.retry(exc=exc, countdown=countdown)
        blockers = [{"code": "SEAL_ENGINE_EXECUTION_FAILED"}]
        repo.mark_ocr_pipeline_stage(run, "seal_signature_scan", "partial", blocking_reasons=blockers, failure_reason=exc.__class__.__name__)
        _append_local_stage_blockers(run, blockers)
        persist_ocr_pipeline_progress(run)
        next_dispatch = _next_after_seal(run) if run.get("mode") != "active" else None
        persist_ocr_pipeline_progress(run)
        return {"pipelineRunId": run_id, "status": "partial", "nextDispatch": next_dispatch}


@celery_app.task(bind=True, max_retries=2)
@pipeline_task_lock("ocr-fusion", lambda _self, run_id: str(run_id))
def ocr_pipeline_evidence_fusion(self, run_id: str) -> dict[str, Any]:
    run, baseline, _profile = _pipeline_stage_context(run_id)
    if not run:
        return {"pipelineRunId": run_id, "status": "missing"}
    existing = _stage_record(run, "evidence_fusion")
    if run.get("fusedParseResultId") and (existing or {}).get("status") == "success":
        dispatch = _dispatch_pipeline_stage_once(run, "qwenDispatch", task_dispatcher.dispatch_ocr_pipeline_qwen)
        return {"pipelineRunId": run_id, "status": "success", "nextDispatch": dispatch}
    if not baseline:
        return {"pipelineRunId": run_id, "status": "failed", "failureReason": "baseline_parse_result_missing"}
    repo.mark_ocr_pipeline_stage(run, "evidence_fusion", "running")
    persist_ocr_pipeline_progress(run)
    try:
        structure_result = repo.find_one(
            "ocr_parse_results",
            str(run.get("structureParseResultId") or ""),
            id_field="parseResultId",
        )
        seal_result = repo.find_one(
            "ocr_parse_results",
            str(run.get("sealParseResultId") or ""),
            id_field="parseResultId",
        )
        fused = fuse_stage_parse_results(baseline, structure_result, seal_result)
        record = _persist_pipeline_stage_result(run, "evidence_fusion", fused)
        run["fusedParseResultId"] = record.get("parseResultId") or record.get("id")
        artifact_url, artifact_hash = store_ocr_pipeline_artifact(run, "evidence_fusion", record)
        repo.mark_ocr_pipeline_stage(
            run,
            "evidence_fusion",
            "success",
            engine_status=pipeline_engine_status(fused),
            artifact_url=artifact_url,
            artifact_hash=artifact_hash,
        )
        repo.mark_ocr_pipeline_stage(run, "qwen_extract", "queued")
        persist_ocr_pipeline_progress(run)
        dispatch = _dispatch_pipeline_stage_once(run, "qwenDispatch", task_dispatcher.dispatch_ocr_pipeline_qwen)
        if not dispatch.get("taskId"):
            raise RuntimeError("qwen_dispatch_failed")
        persist_ocr_pipeline_progress(run)
        return {"pipelineRunId": run_id, "status": "success", "nextDispatch": dispatch}
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        retry_index = int(getattr(self.request, "retries", 0) or 0)
        if retry_index < 2:
            countdown = (5, 15)[retry_index]
            repo.mark_ocr_pipeline_stage(run, "evidence_fusion", "retrying", failure_reason=exc.__class__.__name__)
            _persist_retry_state(run)
            raise self.retry(exc=exc, countdown=countdown)
        repo.mark_ocr_pipeline_stage(
            run,
            "evidence_fusion",
            "failed",
            blocking_reasons=[{"code": "EVIDENCE_FUSION_FAILED"}],
            failure_reason=exc.__class__.__name__,
        )
        repo.finish_ocr_pipeline_run(
            run,
            status="failed" if run.get("mode") == "active" else "partial",
            blocking_reasons=[{"code": "EVIDENCE_FUSION_FAILED"}],
            recommended_action="从最后成功的 OCR 阶段恢复融合。",
        )
        persist_ocr_pipeline_progress(run)
        return {"pipelineRunId": run_id, "status": run.get("status"), "failureReason": exc.__class__.__name__}


def _load_official_page_checkpoints(run: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
    output: dict[int, list[dict[str, Any]]] = {}
    for raw_page_no, checkpoint in (run.get("officialPageCheckpoints") or {}).items():
        if not isinstance(checkpoint, dict):
            continue
        parsed = parse_storage_url(str(checkpoint.get("artifactUrl") or ""))
        if not parsed:
            continue
        downloaded = None
        try:
            downloaded = object_storage.download_to_temp(parsed[0], parsed[1], suffix=".json")
            if not downloaded:
                continue
            payload = json.loads(downloaded.read_text(encoding="utf-8"))
            calls = payload.get("calls") if isinstance(payload, dict) else None
            if isinstance(calls, list):
                output[int(raw_page_no)] = [item for item in calls if isinstance(item, dict)]
        except (OSError, ValueError, TypeError):
            continue
        finally:
            if downloaded:
                shutil.rmtree(downloaded.parent, ignore_errors=True)
    return output


_MODEL_CALL_LEDGER_LOCK = threading.Lock()


def _persist_official_ocr_attempt(run: dict[str, Any], raw: dict[str, Any]) -> str:
    with _MODEL_CALL_LEDGER_LOCK:
        existing_ledger_id = str(raw.get("modelCallLedgerId") or "")
        if existing_ledger_id:
            return existing_ledger_id
        now = server_time()
        attempt_number = 1 + len(
            [
                item
                for item in repo.state.get("model_call_attempts", [])
                if item.get("pipelineRunId") == run.get("id")
                and item.get("callKind") == raw.get("task")
                and item.get("pageNo") == raw.get("pageNo")
            ]
        )
        attempt = {
            "id": f"MCALL-{uuid4().hex[:12].upper()}",
            "pipelineRunId": run.get("id"),
            "documentId": run.get("documentId"),
            "documentVersionId": run.get("documentVersionId"),
            "stage": "official_ocr",
            "callKind": raw.get("task"),
            "provider": raw.get("provider"),
            "model": raw.get("model"),
            "providerRequestId": raw.get("requestId") or raw.get("providerRequestId"),
            "status": raw.get("status") or "success",
            "attempt": attempt_number,
            "pageNo": raw.get("pageNo"),
            "elapsedMs": int(raw.get("durationMs") or 0),
            "usage": deepcopy(raw.get("usage") or {}),
            "usageNormalized": normalize_model_usage(raw.get("usage") or {}),
            "costNormalized": {
                "currency": "CNY",
                "input": 0.0,
                "output": 0.0,
                "cacheWrite": 0.0,
                "cacheRead": 0.0,
                "ocrApi": float(raw.get("costCny") or 0.0),
                "total": float(raw.get("costCny") or 0.0),
                "priceVersion": "dashscope-qwen-ocr-2026-07",
            },
            "estimatedCostCny": float(raw.get("costCny") or 0.0),
            "input": deepcopy(raw.get("input") or {}),
            "failureReason": raw.get("failureReason"),
            "finishReason": raw.get("finishReason"),
            "outputTruncated": bool(raw.get("outputTruncated")),
            "maxOutputTokens": raw.get("maxOutputTokens"),
            "callId": raw.get("callId"),
            "createdAt": now,
            "startedAt": now,
            "finishedAt": now,
            "updatedAt": now,
            "priceVersion": "dashscope-qwen-ocr-2026-07",
        }
        repo.state.setdefault("model_call_attempts", []).insert(0, attempt)
        run.setdefault("modelCallAttemptIds", []).append(attempt["id"])
    _persist_model_call_attempt(attempt)
    return attempt["id"]


def _persist_official_ocr_attempts(run: dict[str, Any], result: dict[str, Any]) -> None:
    for raw in result.get("modelCallAttempts") or []:
        if not isinstance(raw, dict) or raw.get("modelCallLedgerId"):
            continue
        _persist_official_ocr_attempt(run, raw)


def _dispatch_after_official_ocr(
    run: dict[str, Any],
    result: dict[str, Any],
    profile: dict[str, Any],
) -> dict[str, Any]:
    run["groundedFields"] = deepcopy(result.get("fields") or [])
    run["groundingValidation"] = deepcopy(result.get("groundingValidation") or {})
    complete = profile_result_complete(result, profile)
    if complete:
        repo.mark_ocr_pipeline_stage(
            run,
            "qwen_extract",
            "skipped",
            engine_status={"skipReasons": ["official_ocr_complete_and_grounded"]},
        )
        repo.mark_ocr_pipeline_stage(run, "grounding_validate", "queued")
        dispatch = _dispatch_pipeline_stage_once(
            run,
            "finalizeDispatch",
            task_dispatcher.dispatch_ocr_pipeline_finalize,
        )
    else:
        run["qwenRescueOnly"] = True
        repo.mark_ocr_pipeline_stage(run, "qwen_extract", "queued")
        dispatch = _dispatch_pipeline_stage_once(
            run,
            "qwenDispatch",
            task_dispatcher.dispatch_ocr_pipeline_qwen,
        )
    if not dispatch.get("taskId"):
        raise RuntimeError(str(dispatch.get("statusReason") or "official_ocr_next_dispatch_failed"))
    return dispatch


@celery_app.task(bind=True, max_retries=3)
@pipeline_task_lock("ocr-official", lambda _self, run_id: str(run_id))
def ocr_pipeline_official_extract(self, run_id: str) -> dict[str, Any]:
    refresh_worker_state(
        {
            "projects",
            "documents",
            "versions",
            "knowledge_files",
            "knowledge_tasks",
            "ocr_jobs",
            "ocr_parse_results",
            "ocr_pipeline_runs",
            "ocr_stage_runs",
            "model_call_attempts",
            "extracted_fields",
            "evidence_links",
            "node_evidence_links",
        }
    )
    run = repo.find_one("ocr_pipeline_runs", run_id)
    if not run:
        return {"pipelineRunId": run_id, "status": "missing"}
    profile = default_profile(run.get("profileId"), run.get("documentType"))
    existing = repo.find_one(
        "ocr_parse_results",
        str(run.get("officialParseResultId") or ""),
        id_field="parseResultId",
    )
    text_stage = _stage_record(run, "text_scan")
    if existing and (text_stage or {}).get("status") in {"success", "partial"}:
        dispatch = _dispatch_after_official_ocr(run, existing, profile)
        persist_ocr_pipeline_progress(run)
        return {
            "pipelineRunId": run_id,
            "status": (text_stage or {}).get("status"),
            "resumedFromSavedResult": True,
            "nextDispatch": dispatch,
        }

    runtime = ocr_runtime_config(validate=True)
    repo.mark_ocr_pipeline_stage(run, "text_scan", "running")
    run.update(
        {
            "taskId": str(getattr(self.request, "id", "") or run.get("taskId") or "") or None,
            "providerMode": runtime["mode"],
            "provider": runtime["official"]["provider"],
            "model": runtime["official"]["primaryModel"],
            "updatedAt": server_time(),
            "lastHeartbeatAt": server_time(),
            "providerWaitReason": None,
            "deadLetteredAt": None,
        }
    )
    job = repo.find_one(
        "ocr_jobs",
        str(run.get("officialOcrJobRecordId") or run.get("ocrJobRecordId") or ""),
    )
    repo.mark_ocr_job_running(job, pipeline_run_id=run_id)
    task = (
        repo.ocr_task_for(
            str(run.get("documentId") or ""),
            str(run.get("documentVersionId") or ""),
            run.get("fileName"),
        )
        if run.get("mode") == "active"
        else None
    )
    if task:
        task["progress"] = max(int(task.get("progress") or 0), 25)
        task["updatedAt"] = server_time()
        repo.append_task_log(task, "info", "Official OCR started.")
    persist_ocr_pipeline_progress(run, task=task, ocr_job=job)
    source_temp: Path | None = None
    work_directory = temporary_pipeline_directory(f"{run_id}-official")
    try:
        source_path, source_temp = document_ai_source_path(run)
        if not source_path or not source_path.is_file():
            raise RuntimeError("official_ocr_source_missing")
        cached_pages = _load_official_page_checkpoints(run)

        def page_completed(
            page_no: int,
            completed: int,
            total: int,
            calls: list[dict[str, Any]],
        ) -> None:
            artifact_url, artifact_hash = store_ocr_pipeline_artifact(
                run,
                f"official_page_{page_no}",
                {
                    "schemaVersion": "OfficialOcrPageCheckpoint@1",
                    "pipelineRunId": run_id,
                    "pageNo": page_no,
                    "calls": calls,
                },
            )
            run.setdefault("officialPageCheckpoints", {})[str(page_no)] = {
                "artifactUrl": artifact_url,
                "artifactHash": artifact_hash,
            }
            run["pageProgress"] = {
                "completed": completed,
                "total": total,
                "currentPage": page_no,
                "status": "running",
            }
            run["lastHeartbeatAt"] = server_time()
            if task:
                task["progress"] = max(
                    int(task.get("progress") or 0),
                    min(60, 25 + int(35 * completed / max(total, 1))),
                )
                task["updatedAt"] = server_time()
            persist_ocr_pipeline_progress(run, task=task, ocr_job=job)

        result = official_ocr_extract(
            source_path,
            profile=profile,
            runtime=runtime,
            work_directory=work_directory,
            page_call_cache=cached_pages,
            page_completed=page_completed,
            attempt_recorder=lambda raw: _persist_official_ocr_attempt(run, raw),
            budget_key=run_id,
        )
        run["pageProgress"] = final_page_progress(result)
        if str(result.get("status") or "").lower() != "success":
            raise RuntimeError("official_ocr_returned_failed_result")
        result["storageKey"] = run.get("storageKey")
        result["fileName"] = run.get("fileName")
        _persist_official_ocr_attempts(run, result)
        record = repo.finish_ocr_job_record(job, result) or result
        parse_result_id = record.get("parseResultId") or record.get("id")
        run["officialParseResultId"] = parse_result_id
        if not run.get("baselineParseResultId"):
            run["baselineParseResultId"] = parse_result_id
        run["fusedParseResultId"] = parse_result_id
        run["parseResultId"] = parse_result_id
        metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
        run.update(
            {
                "providerMode": metadata.get("providerMode") or runtime["mode"],
                "provider": metadata.get("provider") or runtime["official"]["provider"],
                "model": metadata.get("model") or runtime["official"]["primaryModel"],
                "cloudGrounded": bool(metadata.get("cloudGrounded")),
                "providerRequestIds": deepcopy(metadata.get("providerRequestIds") or []),
                "costCny": float(metadata.get("costCny") or result.get("costCny") or 0.0),
                "modelCallCount": int(metadata.get("modelCallCount") or 0),
                "formalReadinessProfileAllowed": bool(metadata.get("formalReadinessProfileAllowed")),
                "lastHeartbeatAt": server_time(),
            }
        )
        artifact_url, artifact_hash = store_ocr_pipeline_artifact(run, "official_ocr", record)
        text_status = "success" if result.get("fragments") or result.get("fields") else "partial"
        repo.mark_ocr_pipeline_stage(
            run,
            "text_scan",
            text_status,
            engine_status=pipeline_engine_status(result),
            blocking_reasons=[] if text_status == "success" else [{"code": "OCR_TEXT_EMPTY"}],
            artifact_url=artifact_url,
            artifact_hash=artifact_hash,
        )
        required_tables = bool(profile.get("requiredTables"))
        table_executed = any(
            "table_parsing" in (item.get("tasks") or [])
            for item in result.get("engineRuns") or []
            if isinstance(item, dict)
        )
        if required_tables:
            repo.mark_ocr_pipeline_stage(
                run,
                "structure_scan",
                "success" if table_executed and result.get("tables") else "partial",
                engine_status=pipeline_engine_status(result),
                blocking_reasons=(
                    []
                    if table_executed and result.get("tables")
                    else [{"code": "TABLE_EVIDENCE_MISSING"}]
                ),
            )
        seal_required = bool((profile.get("sealRules") or {}).get("required"))
        if seal_required:
            repo.mark_ocr_pipeline_stage(
                run,
                "seal_signature_scan",
                "success" if result.get("seals") else "partial",
                engine_status=pipeline_engine_status(result),
                blocking_reasons=[] if result.get("seals") else [{"code": "SEAL_EVIDENCE_MISSING"}],
            )
        repo.mark_ocr_pipeline_stage(
            run,
            "evidence_fusion",
            "success",
            engine_status=pipeline_engine_status(result),
            artifact_url=artifact_url,
            artifact_hash=artifact_hash,
        )
        dispatch = _dispatch_after_official_ocr(run, result, profile)
        if task:
            task["progress"] = max(int(task.get("progress") or 0), 65)
            task["updatedAt"] = server_time()
            repo.append_task_log(task, "info", "Official OCR completed; grounding validation queued.")
        persist_ocr_pipeline_progress(run, task=task, ocr_job=job)
        return {
            "pipelineRunId": run_id,
            "status": text_status,
            "provider": run.get("provider"),
            "model": run.get("model"),
            "costCny": run.get("costCny"),
            "nextDispatch": dispatch,
        }
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        retry_index = int(getattr(self.request, "retries", 0) or 0)
        max_attempts = max(1, int(runtime["official"].get("maxAttempts") or 3))
        retryable = isinstance(exc, AliyunOcrRetryableError) or not isinstance(exc, AliyunOcrError)
        if retryable and retry_index + 1 < max_attempts:
            retry_delays = (10, 30, 90)
            default_countdown = retry_delays[min(retry_index, len(retry_delays) - 1)]
            countdown = max(1, int(getattr(exc, "retry_after", 0) or default_countdown))
            repo.mark_ocr_pipeline_stage(run, "text_scan", "retrying", failure_reason=exc.__class__.__name__)
            run["providerWaitReason"] = str(getattr(exc, "reason", None) or exc.__class__.__name__)
            run["retryFromPage"] = (run.get("pageProgress") or {}).get("currentPage")
            run["recommendedAction"] = f"Official OCR will retry in {countdown} seconds."
            _persist_retry_state(run)
            raise self.retry(exc=exc, countdown=countdown)
        blockers = [{"code": "OFFICIAL_OCR_FAILED"}]
        run["deadLetteredAt"] = server_time()
        run["deadLetterReason"] = str(getattr(exc, "reason", None) or exc.__class__.__name__)
        repo.mark_ocr_pipeline_stage(
            run,
            "text_scan",
            "failed",
            blocking_reasons=blockers,
            failure_reason=exc.__class__.__name__,
        )
        repo.finish_ocr_pipeline_run(
            run,
            status="failed",
            blocking_reasons=blockers,
            recommended_action="Check official OCR quota, network, or circuit status and retry.",
            formal_evidence_ready=False,
        )
        if job and not run.get("baselineParseResultId"):
            failure_result = {
                "storageKey": run.get("storageKey"),
                "fileName": run.get("fileName"),
                "status": "failed",
                "fragments": [],
                "fields": [],
                "tables": [],
                "seals": [],
                "quality": {
                    "status": "failed",
                    "reasons": ["OFFICIAL_OCR_FAILED"],
                    "blockingReasons": blockers,
                },
                "diagnostics": [{"code": exc.__class__.__name__.upper()}],
            }
            repo.finish_ocr_job_record(job, failure_result)
        if task:
            repo.mark_task_failed(task, "Official OCR failed.")
        persist_ocr_pipeline_progress(run, task=task, ocr_job=job)
        return {
            "pipelineRunId": run_id,
            "status": "failed",
            "failureReason": exc.__class__.__name__,
            "blockingReasons": blockers,
        }
    finally:
        shutil.rmtree(work_directory, ignore_errors=True)
        if source_temp:
            shutil.rmtree(source_temp, ignore_errors=True)


def _qwen_cost_estimate_cny(usage: dict[str, Any]) -> float:
    return float(model_cost_cny(usage)["total"])


def _persist_model_call_attempt(attempt: dict[str, Any]) -> None:
    flush_state_records({"model_call_attempts": [attempt]})


def qwen_structured_pipeline_call(
    run: dict[str, Any],
    messages: list[dict[str, Any]],
    profile: dict[str, Any],
    *,
    call_kind: str,
    context: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    now = server_time()
    attempt = {
        "id": f"MCALL-{uuid4().hex[:12].upper()}",
        "pipelineRunId": run.get("id"),
        "documentId": run.get("documentId"),
        "documentVersionId": run.get("documentVersionId"),
        "stage": "qwen_extract",
        "callKind": call_kind,
        "provider": "Model Studio / DashScope",
        "modelAlias": "qwen-vision-review",
        "status": "running",
        "attempt": 1 + len(
            [
                item
                for item in repo.state.get("model_call_attempts", [])
                if item.get("pipelineRunId") == run.get("id") and item.get("callKind") == call_kind
            ]
        ),
        "context": deepcopy(context),
        "createdAt": now,
        "startedAt": now,
        "updatedAt": now,
        "usage": {},
        "estimatedCostCny": 0.0,
        "priceVersion": PRICE_VERSION_TABLE,
    }
    repo.state.setdefault("model_call_attempts", []).insert(0, attempt)
    run.setdefault("modelCallAttemptIds", []).append(attempt["id"])
    _persist_model_call_attempt(attempt)
    started = time.monotonic()
    try:
        response = QwenRuntimeClient().chat_sync(
            messages,
            model="qwen-vision-review",
            stream=False,
            response_format={"type": "json_object"},
            enable_thinking=False,
            temperature=0.0,
            max_tokens=int(os.getenv("AICHECK_OCR_QWEN_MAX_TOKENS", "8192")),
            timeout=float(os.getenv("AICHECK_OCR_QWEN_TIMEOUT_SECONDS", "180")),
            _raw_capture_context=raw_context_from_record(
                {**run, "pipelineRunId": run.get("id")},
                model_call_attempt_id=str(attempt["id"]),
                stage=str(attempt["stage"]),
                turn=1,
            ),
        )
        usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
        normalized_usage = normalize_model_usage(usage)
        normalized_cost = model_cost_cny(usage, model=str(response.get("model") or ""))
        attempt.update(
            {
                "status": "response_received",
                "provider": response.get("provider") or attempt["provider"],
                "model": response.get("model"),
                "providerRequestId": response.get("id"),
                "usage": deepcopy(usage),
                "usageNormalized": normalized_usage,
                "costNormalized": normalized_cost,
                "estimatedCostCny": normalized_cost["total"],
                "elapsedMs": round((time.monotonic() - started) * 1000),
                "updatedAt": server_time(),
            }
        )
        _persist_model_call_attempt(attempt)
        try:
            parsed = normalize_qwen_structured_output(parse_qwen_json(response), profile)
        except Exception as exc:
            attempt.update(
                {
                    "status": "invalid_output",
                    "failureReason": exc.__class__.__name__,
                    "finishedAt": server_time(),
                    "updatedAt": server_time(),
                }
            )
            _persist_model_call_attempt(attempt)
            raise
        attempt.update(
            {
                "status": "success",
                "finishedAt": server_time(),
                "updatedAt": server_time(),
            }
        )
        _persist_model_call_attempt(attempt)
        return response, parsed
    except Exception as exc:
        if attempt.get("status") not in {"invalid_output", "success"}:
            attempt.update(
                {
                    "status": "failed",
                    "failureReason": exc.__class__.__name__,
                    "elapsedMs": round((time.monotonic() - started) * 1000),
                    "finishedAt": server_time(),
                    "updatedAt": server_time(),
                }
            )
            _persist_model_call_attempt(attempt)
        raise


@celery_app.task(bind=True, max_retries=3)
@pipeline_task_lock("ocr-qwen", lambda _self, run_id: str(run_id))
def ocr_pipeline_qwen_extract(self, run_id: str) -> dict[str, Any]:
    refresh_worker_state(
        {
            "documents",
            "versions",
            "knowledge_files",
            "knowledge_tasks",
            "ocr_jobs",
            "ocr_parse_results",
            "ocr_pipeline_runs",
            "ocr_stage_runs",
            "model_call_attempts",
        }
    )
    run = repo.find_one("ocr_pipeline_runs", run_id)
    if not run:
        return {"pipelineRunId": run_id, "status": "missing"}
    if run.get("status") in {"completed", "partial"} and run.get("qwenStructuredOutput"):
        return {"pipelineRunId": run_id, "status": run.get("status"), "alreadyCompleted": True}
    qwen_stage = _stage_record(run, "qwen_extract")
    if run.get("qwenStructuredOutput") and (qwen_stage or {}).get("status") == "success":
        dispatch = task_dispatcher.dispatch_ocr_pipeline_finalize(run_id)
        run["finalizeDispatch"] = dispatch
        persist_ocr_pipeline_progress(run)
        return {
            "pipelineRunId": run_id,
            "status": "success",
            "alreadyExtracted": True,
            "finalizeDispatch": dispatch,
        }
    parse_result = repo.find_one(
        "ocr_parse_results",
        str(run.get("fusedParseResultId") or run.get("baselineParseResultId") or ""),
        id_field="parseResultId",
    )
    if not parse_result:
        repo.mark_ocr_pipeline_stage(
            run,
            "qwen_extract",
            "failed",
            failure_reason="baseline_parse_result_missing",
        )
        repo.finish_ocr_pipeline_run(
            run,
            status="failed",
            blocking_reasons=[{"code": "BASELINE_PARSE_RESULT_MISSING"}],
            recommended_action="重新执行本地 OCR 扫描。",
        )
        persist_ocr_pipeline_progress(run)
        return {"pipelineRunId": run_id, "status": "failed", "failureReason": "baseline_parse_result_missing"}
    profile = default_profile(run.get("profileId"), run.get("documentType"))
    repo.mark_ocr_pipeline_stage(run, "qwen_extract", "running")
    run["taskId"] = str(getattr(self.request, "id", "") or run.get("taskId") or "") or None
    persist_ocr_pipeline_progress(run)
    source_temp: Path | None = None
    work_directory = temporary_pipeline_directory(run_id)
    try:
        source_path, source_temp = document_ai_source_path(run)
        if not source_path or not source_path.is_file():
            raise RuntimeError("ocr_pipeline_source_missing")
        batch_outputs: list[dict[str, Any]] = []
        batch_validations: list[dict[str, Any]] = []
        all_candidates: dict[str, dict[str, Any]] = {}
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        finish_reasons: list[str] = []
        qwen_model = None
        qwen_provider = None
        selected_batches = page_batches(parse_result)
        if run.get("qwenRescueOnly"):
            evidence_pages = sorted(
                {
                    int(item.get("pageNo") or 1)
                    for collection in ("fields", "tables", "seals")
                    for item in parse_result.get(collection) or []
                    if isinstance(item, dict)
                }
            )
            selected_batches = [(evidence_pages or page_numbers(parse_result))[:4]]
        for batch_index, selected_pages in enumerate(selected_batches, start=1):
            batch_directory = work_directory / f"batch-{batch_index:03d}"
            rendered = render_pages(source_path, selected_pages, batch_directory / "pages")
            if not rendered:
                continue
            priors = build_batch_priors(parse_result, profile, selected_pages)
            for window_index, prior in enumerate(priors, start=1):
                compact_prior = prior["compact"]
                for candidate in compact_prior.get("candidates") or []:
                    if isinstance(candidate, dict) and candidate.get("candidateId"):
                        all_candidates[str(candidate["candidateId"])] = candidate
                rois = render_candidate_rois(
                    rendered,
                    parse_result,
                    compact_prior,
                    batch_directory / f"rois-{window_index:02d}",
                    limit=6 if run.get("qwenRescueOnly") else 12,
                )
                response, parsed_output = qwen_structured_pipeline_call(
                    run,
                    qwen_messages(rendered, rois, profile, compact_prior),
                    profile,
                    call_kind="primary",
                    context={
                        "batch": batch_index,
                        "window": window_index,
                        "selectedPageNos": selected_pages,
                        "priorHash": prior["compactPriorHash"],
                    },
                )
                qwen_model = response.get("model") or qwen_model
                qwen_provider = response.get("provider") or qwen_provider
                choices = response.get("choices") if isinstance(response.get("choices"), list) else []
                finish_reason = str((choices[0] or {}).get("finish_reason") or "unknown") if choices else "unknown"
                finish_reasons.append(finish_reason)
                if finish_reason == "length":
                    raise RuntimeError("qwen_output_truncated")
                response_usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
                for key in usage:
                    usage[key] += int(response_usage.get(key) or 0)
                attribution = validate_batch_output(parsed_output, compact_prior)
                batch_outputs.append(attribution["structuredOutput"])
                batch_validations.append(
                    {
                        "batch": batch_index,
                        "window": window_index,
                        "selectedPageNos": selected_pages,
                        "tableWindow": compact_prior.get("tableWindow"),
                        "priorHash": prior["compactPriorHash"],
                        "validation": attribution["validation"],
                    }
                )
        if not batch_outputs:
            raise RuntimeError("qwen_pipeline_no_batches")
        structured_output = merge_batch_outputs(batch_outputs)
        required_fields = {
            str(value)
            for value in profile.get("requiredFields") or []
            if str(value) and str(value) != "seal"
        }
        extracted_fields = {
            str(key)
            for key, item in (structured_output.get("fields") or {}).items()
            if isinstance(item, dict) and item.get("value") is not None and item.get("value") != ""
        }
        unresolved_fields = sorted(required_fields - extracted_fields)
        conflicts = structured_output.get("conflicts") if isinstance(structured_output.get("conflicts"), list) else []
        if (unresolved_fields or conflicts) and not run.get("qwenRescueOnly"):
            issue_fields = set(unresolved_fields) | {
                str(item.get("fieldCode")) for item in conflicts if isinstance(item, dict) and item.get("fieldCode")
            }
            rescue_pages = sorted(
                {
                    int(candidate.get("pageNo") or 1)
                    for candidate in all_candidates.values()
                    if str(candidate.get("semanticKey") or "") in issue_fields
                }
            )[:4]
            if not rescue_pages:
                rescue_pages = page_numbers(parse_result)[:4]
            rescue_directory = work_directory / "rescue"
            rescue_rendered = render_pages(source_path, rescue_pages, rescue_directory / "pages")
            rescue_prior = build_batch_prior(parse_result, profile, rescue_pages)
            rescue_compact = rescue_prior["compact"]
            for candidate in rescue_compact.get("candidates") or []:
                if isinstance(candidate, dict) and candidate.get("candidateId"):
                    all_candidates[str(candidate["candidateId"])] = candidate
            rescue_rois = render_candidate_rois(
                rescue_rendered,
                parse_result,
                rescue_compact,
                rescue_directory / "rois",
                limit=16,
            )
            rescue_messages = qwen_messages(rescue_rendered, rescue_rois, profile, rescue_compact)
            rescue_messages[-1]["content"].append(
                {
                    "type": "text",
                    "text": (
                        "这是仅针对缺失字段或冲突值的第二轮裁决。优先处理字段："
                        + ", ".join(sorted(issue_fields))
                        + "。只能从候选 ID 中选择；仍无法确认时保持 null。"
                    ),
                }
            )
            rescue_response, rescue_output = qwen_structured_pipeline_call(
                run,
                rescue_messages,
                profile,
                call_kind="rescue",
                context={
                    "selectedPageNos": rescue_pages,
                    "priorHash": rescue_prior["compactPriorHash"],
                    "issueFields": sorted(issue_fields),
                },
            )
            rescue_usage = rescue_response.get("usage") if isinstance(rescue_response.get("usage"), dict) else {}
            rescue_choices = rescue_response.get("choices") if isinstance(rescue_response.get("choices"), list) else []
            rescue_finish_reason = (
                str((rescue_choices[0] or {}).get("finish_reason") or "unknown") if rescue_choices else "unknown"
            )
            finish_reasons.append(rescue_finish_reason)
            if rescue_finish_reason == "length":
                raise RuntimeError("qwen_rescue_output_truncated")
            for key in usage:
                usage[key] += int(rescue_usage.get(key) or 0)
            rescue_attribution = validate_batch_output(
                rescue_output,
                rescue_compact,
            )
            batch_outputs.insert(0, rescue_attribution["structuredOutput"])
            batch_validations.append(
                {
                    "batch": "rescue",
                    "selectedPageNos": rescue_pages,
                    "priorHash": rescue_prior["compactPriorHash"],
                    "validation": rescue_attribution["validation"],
                    "issueFields": sorted(issue_fields),
                }
            )
            structured_output = merge_batch_outputs(batch_outputs)
        grounded_fields = validated_ocr_fields(
            structured_output, profile, all_candidates, source_engine=str(qwen_model or "qwen-vision-review")
        )
        validation_summary = {
            "batchCount": len(batch_validations),
            "batches": batch_validations,
            "validatedFieldCount": len(grounded_fields),
            "invalidCandidateIdCount": sum(
                int((item.get("validation") or {}).get("invalidCandidateIdCount") or 0)
                for item in batch_validations
            ),
            "unsupportedAttributionCount": sum(
                int(((item.get("validation") or {}).get("statusCounts") or {}).get("unsupported") or 0)
                for item in batch_validations
            ),
            "droppedUnsupportedAttributionCount": sum(
                int((item.get("validation") or {}).get("droppedUnsupportedAttributionCount") or 0)
                for item in batch_validations
            ),
            "candidateRepairCount": sum(
                int((item.get("validation") or {}).get("candidateRepairCount") or 0)
                for item in batch_validations
            ),
        }
        artifact_payload = {
            "schemaVersion": "OcrQwenGroundedOutput@1",
            "pipelineRunId": run_id,
            "model": qwen_model,
            "provider": qwen_provider,
            "structuredOutput": structured_output,
            "groundedFields": grounded_fields,
            "groundingValidation": validation_summary,
            "finishReasons": finish_reasons,
        }
        artifact_url, artifact_hash = store_ocr_pipeline_artifact(run, "qwen_extract", artifact_payload)
        run.update(
            {
                "qwenModel": qwen_model,
                "qwenProvider": qwen_provider,
                "qwenUsage": usage,
                "qwenBatchCount": len(batch_validations),
                "qwenStructuredOutput": structured_output,
                "groundedFields": grounded_fields,
                "groundingValidation": validation_summary,
                "qwenFinishReasons": finish_reasons,
                "updatedAt": server_time(),
            }
        )
        repo.mark_ocr_pipeline_stage(
            run,
            "qwen_extract",
            "success",
            engine_status={str(qwen_model or "qwen-vision-review"): {"status": "success", "batchCount": len(batch_validations)}},
            artifact_url=artifact_url,
            artifact_hash=artifact_hash,
        )
        persist_ocr_pipeline_progress(run)
        dispatch = task_dispatcher.dispatch_ocr_pipeline_finalize(run_id)
        run["finalizeDispatch"] = dispatch
        if not dispatch.get("taskId"):
            raise RuntimeError("ocr_pipeline_finalize_dispatch_failed")
        persist_ocr_pipeline_progress(run)
        return {
            "pipelineRunId": run_id,
            "status": "success",
            "batchCount": len(batch_validations),
            "validatedFieldCount": len(grounded_fields),
            "finalizeDispatch": dispatch,
        }
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        retry_index = int(getattr(self.request, "retries", 0) or 0)
        if retry_index < 3:
            countdown = (10, 30, 90)[retry_index]
            repo.mark_ocr_pipeline_stage(run, "qwen_extract", "retrying", failure_reason=exc.__class__.__name__)
            run["recommendedAction"] = f"Qwen 复核将在 {countdown} 秒后重试。"
            _persist_retry_state(run)
            raise self.retry(exc=exc, countdown=countdown)
        repo.mark_ocr_pipeline_stage(
            run,
            "qwen_extract",
            "failed",
            blocking_reasons=[{"code": "QWEN_EXTRACTION_FAILED"}],
            failure_reason=exc.__class__.__name__,
        )
        repo.finish_ocr_pipeline_run(
            run,
            status="failed" if run.get("mode") == "active" else "partial",
            blocking_reasons=[{"code": "QWEN_EXTRACTION_FAILED"}],
            recommended_action="检查 Qwen 官方 API 配置或额度后重试。",
        )
        if run.get("mode") == "active":
            failed = deepcopy(parse_result)
            failed["status"] = "success"
            failed["outcomeStatus"] = "partial"
            failed.setdefault("quality", {})["status"] = "needs_human_review"
            failed["quality"].setdefault("blockingReasons", []).append({"code": "QWEN_EXTRACTION_FAILED"})
            failed["quality"].setdefault("reasons", []).append("FIELD_EVIDENCE_MISSING")
            pipeline_apply_result(
                str(run.get("documentId") or ""),
                str(run.get("documentVersionId") or ""),
                failed,
                state_record_ids(
                    ocr_result_state_records(
                        str(run.get("documentId") or ""),
                        str(run.get("documentVersionId") or ""),
                    )
                ),
            )
        persist_ocr_pipeline_progress(run)
        return {"pipelineRunId": run_id, "status": run.get("status"), "failureReason": exc.__class__.__name__}
    finally:
        shutil.rmtree(work_directory, ignore_errors=True)
        if source_temp:
            shutil.rmtree(source_temp, ignore_errors=True)


def _ocr_pipeline_finalize_impl(run_id: str) -> dict[str, Any]:
    refresh_worker_state(
        {
            "projects",
            "documents",
            "versions",
            "bindings",
            "knowledge_files",
            "knowledge_tasks",
            "ocr_jobs",
            "ocr_parse_results",
            "ocr_pipeline_runs",
            "ocr_stage_runs",
            "extracted_fields",
            "evidence_links",
            "node_evidence_links",
            "material_targeting_runs",
        }
    )
    run = repo.find_one("ocr_pipeline_runs", run_id)
    if not run:
        return {"pipelineRunId": run_id, "status": "missing"}
    if run.get("status") in {"completed", "partial"} and run.get("finishedAt"):
        return {"pipelineRunId": run_id, "status": run.get("status"), "alreadyCompleted": True}
    baseline = repo.find_one(
        "ocr_parse_results",
        str(run.get("fusedParseResultId") or run.get("baselineParseResultId") or ""),
        id_field="parseResultId",
    )
    if not baseline:
        return {"pipelineRunId": run_id, "status": "failed", "failureReason": "baseline_parse_result_missing"}
    repo.mark_ocr_pipeline_stage(run, "grounding_validate", "running")
    persist_ocr_pipeline_progress(run)
    profile = default_profile(run.get("profileId"), run.get("documentType"))
    merged = merge_grounded_fields(baseline, run.get("groundedFields") or [])
    blockers = [
        *[item for item in run.get("localStageBlockingReasons") or [] if isinstance(item, dict)],
        *required_field_blockers(merged, profile),
    ]
    validation = run.get("groundingValidation") if isinstance(run.get("groundingValidation"), dict) else {}
    if int(validation.get("invalidCandidateIdCount") or 0) > 0:
        blockers.append({"code": "INVALID_CANDIDATE_ID"})
    if int(validation.get("unsupportedAttributionCount") or 0) > 0:
        blockers.append({"code": "UNSUPPORTED_ATTRIBUTION"})
    if bool(validation.get("outputTruncated")):
        blockers.append({"code": "OCR_OUTPUT_TRUNCATED"})
    runtime = ocr_runtime_config()
    formal_profile_allowed = str(profile.get("profileId") or "") in set(
        runtime.get("formalReadinessProfileAllowlist") or []
    )
    formal_readiness_blockers = (
        [{"code": "PROFILE_NOT_CERTIFIED_FOR_FORMAL_READINESS"}]
        if run.get("mode") == "active" and not formal_profile_allowed
        else []
    )
    run["formalReadinessBlockingReasons"] = formal_readiness_blockers
    if blockers:
        repo.mark_ocr_pipeline_stage(
            run,
            "grounding_validate",
            "partial",
            blocking_reasons=blockers,
        )
    else:
        repo.mark_ocr_pipeline_stage(run, "grounding_validate", "success")
    repo.mark_ocr_pipeline_stage(run, "finalize", "running")
    applied: dict[str, Any] | None = None
    targeting: dict[str, Any] | None = None
    document_intelligence: dict[str, Any] | None = None
    if run.get("mode") == "active":
        authoritative = deepcopy(merged)
        authoritative["parseResultId"] = f"{baseline.get('parseResultId')}-QWEN"
        authoritative["parserVersion"] = f"{baseline.get('parserVersion') or 'ocr'}+{pipeline_version()}"
        authoritative["outcomeStatus"] = "completed" if not blockers else "partial"
        authoritative["status"] = "success"
        authoritative.setdefault("quality", {})["status"] = "usable" if not blockers else "needs_human_review"
        authoritative["quality"]["blockingReasons"] = blockers
        authoritative["quality"]["reasons"] = sorted(
            {
                str(item.get("code") or "FIELD_EVIDENCE_MISSING")
                for item in blockers
                if isinstance(item, dict)
            }
            | ({"FIELD_EVIDENCE_MISSING"} if blockers else set())
        )
        job = repo.find_one("ocr_jobs", str(run.get("ocrJobRecordId") or ""))
        authoritative_record = repo.finish_ocr_job_record(job, authoritative) if job else authoritative
        run["parseResultId"] = (authoritative_record or {}).get("parseResultId")
        previous_ids = state_record_ids(
            ocr_result_state_records(str(run.get("documentId") or ""), str(run.get("documentVersionId") or ""))
        )
        applied, document_intelligence = pipeline_apply_result(
            str(run.get("documentId") or ""),
            str(run.get("documentVersionId") or ""),
            authoritative,
            previous_ids,
        )
        targeting = (document_intelligence or {}).get("targeting")
        knowledge_file = repo.knowledge_file_for_version(str(run.get("documentVersionId") or ""))
        if applied.get("status") == "success" and knowledge_file:
            run["nextDispatch"] = dispatch_slice_for_knowledge_file(knowledge_file)
    repo.mark_ocr_pipeline_stage(run, "finalize", "success")
    final_status = "completed" if not blockers else "partial"
    formal_ready = bool(run.get("mode") == "active" and formal_profile_allowed and not blockers)
    run["formalReadinessProfileAllowed"] = formal_profile_allowed
    repo.finish_ocr_pipeline_run(
        run,
        status=final_status,
        blocking_reasons=blockers,
        recommended_action="确认 OCR 候选证据。" if not blockers else "在 FDE 中复核缺失或冲突字段。",
        formal_evidence_ready=formal_ready,
    )
    artifact_url, artifact_hash = store_ocr_pipeline_artifact(
        run,
        "finalize",
        {
            "schemaVersion": "OcrAccuracyPipelineResult@1",
            "pipelineRunId": run_id,
            "mode": run.get("mode"),
            "status": final_status,
            "blockingReasons": blockers,
            "formalReadinessBlockingReasons": formal_readiness_blockers,
            "formalEvidenceReady": formal_ready,
            "applied": applied,
            "targeting": targeting,
            "documentIntelligence": document_intelligence,
        },
    )
    repo.mark_ocr_pipeline_stage(
        run,
        "finalize",
        "success",
        artifact_url=artifact_url,
        artifact_hash=artifact_hash,
    )
    persist_ocr_pipeline_progress(run)
    return {
        "pipelineRunId": run_id,
        "status": final_status,
        "mode": run.get("mode"),
        "formalEvidenceReady": formal_ready,
        "blockingReasons": blockers,
        "formalReadinessBlockingReasons": formal_readiness_blockers,
        "applied": applied,
        "documentIntelligence": document_intelligence,
    }


@celery_app.task(bind=True, max_retries=2)
@pipeline_task_lock("ocr-finalize", lambda _self, run_id: str(run_id))
def ocr_pipeline_finalize(self, run_id: str) -> dict[str, Any]:
    try:
        return _ocr_pipeline_finalize_impl(run_id)
    except Exception as exc:
        refresh_worker_state({"ocr_pipeline_runs", "ocr_stage_runs"})
        run = repo.find_one("ocr_pipeline_runs", run_id)
        if run is None:
            raise
        failed_stage = str(run.get("currentStage") or "finalize")
        retry_index = int(getattr(self.request, "retries", 0) or 0)
        if retry_index < 2:
            countdown = (5, 15)[retry_index]
            repo.mark_ocr_pipeline_stage(run, failed_stage, "retrying", failure_reason=exc.__class__.__name__)
            run["recommendedAction"] = f"结果收敛将在 {countdown} 秒后重试。"
            _persist_retry_state(run)
            raise self.retry(exc=exc, countdown=countdown)
        repo.mark_ocr_pipeline_stage(
            run,
            failed_stage,
            "failed",
            blocking_reasons=[{"code": "PIPELINE_FINALIZE_FAILED"}],
            failure_reason=exc.__class__.__name__,
        )
        repo.finish_ocr_pipeline_run(
            run,
            status="failed" if run.get("mode") == "active" else "partial",
            blocking_reasons=[{"code": "PIPELINE_FINALIZE_FAILED"}],
            recommended_action="在任务中心重试结果收敛，Shadow 基线结果保持不变。",
            formal_evidence_ready=False,
        )
        persist_ocr_pipeline_progress(run)
        return {
            "pipelineRunId": run_id,
            "status": run.get("status"),
            "failureReason": exc.__class__.__name__,
        }


def document_ai_source_path(run: dict[str, Any]) -> tuple[Path | None, Path | None]:
    storage_key = str(run.get("storageKey") or "")
    local_path = local_path_from_storage_key(storage_key, WORKSPACE_ROOT)
    if local_path:
        return local_path, None
    parsed = parse_storage_url(storage_key)
    if parsed:
        bucket, object_name = parsed
    else:
        bucket = str(run.get("storageBucket") or "")
        object_name = storage_key
    if not bucket or not object_name:
        return None, None
    suffix = Path(str(run.get("fileName") or object_name)).suffix
    downloaded = object_storage.download_to_temp(bucket, object_name, suffix=suffix)
    return downloaded, downloaded.parent if downloaded else None


def document_ai_structured_output(response: dict[str, Any]) -> Any:
    output = response.get("structuredOutput")
    if output is None:
        output = response.get("output")
    if output is None and isinstance(response.get("result"), dict):
        output = response["result"].get("structuredOutput") or response["result"].get("output")
    if isinstance(output, str):
        text = output.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else text
            text = text.rsplit("```", 1)[0].strip()
            if text.startswith("json"):
                text = text[4:].lstrip()
        try:
            output = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("document_ai_invalid_structured_json") from exc
    if not isinstance(output, (dict, list)):
        raise RuntimeError("document_ai_missing_structured_output")
    return output


@celery_app.task(bind=True)
def document_ai_shadow_extract(self, run_id: str) -> dict[str, Any]:
    refresh_worker_state({"documents", "versions", "ocr_parse_results", "document_ai_shadow_runs"})
    run = repo.find_one("document_ai_shadow_runs", run_id)
    if run is None:
        return {"runId": run_id, "status": "missing"}
    if run.get("status") == "success":
        return {"runId": run_id, "status": "success", "alreadyCompleted": True}
    run.update(
        {
            "status": "running",
            "taskId": str(getattr(self.request, "id", "") or run.get("taskId") or "") or None,
            "startedAt": server_time(),
            "updatedAt": server_time(),
            "advisoryOnly": True,
            "businessImpact": "none",
        }
    )
    persist_document_ai_shadow_run(run)
    temporary_directory: Path | None = None
    try:
        parse_result = repo.find_one("ocr_parse_results", str(run.get("parseResultId") or ""), id_field="parseResultId")
        if not parse_result:
            raise RuntimeError("baseline_parse_result_missing")
        if stable_payload_hash(parse_result) != str(run.get("baselineHash") or ""):
            raise RuntimeError("baseline_hash_mismatch")
        profile = profile_for(str(run.get("profileId") or ""))
        structured = profile.get("structuredExtraction")
        if not isinstance(structured, dict) or structured.get("mode") != "shadow":
            raise RuntimeError("structured_extraction_profile_missing")
        prior_bundle = build_evidence_prior(parse_result, profile)
        compact_prior = prior_bundle["compact"]
        run.update(
            {
                "fullPriorHash": prior_bundle["fullPriorHash"],
                "priorHash": prior_bundle["compactPriorHash"],
                "priorCandidateCount": compact_prior.get("candidateCount"),
                "priorOmittedCandidateCount": compact_prior.get("omittedCandidateCount"),
                "priorEstimatedTokenCount": compact_prior.get("estimatedTokenCount"),
                "selectedPageNos": compact_prior.get("selectedPageNos"),
                "priorDiagnostics": compact_prior.get("diagnostics") or [],
                "evidencePrior": compact_prior,
                "updatedAt": server_time(),
            }
        )
        persist_document_ai_shadow_run(run)
        source_path, temporary_directory = document_ai_source_path(run)
        if not source_path or not source_path.is_file():
            raise RuntimeError("document_ai_source_missing")
        client = DocumentAiClient()
        response = client.extract_upload_sync(
            source_path,
            {
                "schemaVersion": "DocumentAiHybridExtractRequest@1",
                "runId": run_id,
                "advisoryOnly": True,
                "profileId": profile.get("profileId"),
                "templateVersion": structured.get("templateVersion"),
                "fileName": run.get("fileName"),
                "structuredExtraction": structured,
                "selectedPageNos": compact_prior.get("selectedPageNos"),
                "evidencePrior": compact_prior,
                "baselineHash": run.get("baselineHash"),
                "constraints": {
                    "maxPages": 6,
                    "maxCandidates": 64,
                    "maxPriorTokens": 12000,
                    "maxOutputTokens": 2048,
                    "deadlineSeconds": 180,
                },
            },
        )
        structured_output = document_ai_structured_output(response)
        attribution = validate_shadow_attribution(structured_output, compact_prior)
        validated_output = attribution["structuredOutput"]
        run.update(
            {
                "status": "success",
                "remoteRunId": response.get("runId") or response.get("remoteRunId"),
                "modelRevision": response.get("modelRevision") or response.get("nuExtractRevision"),
                "paddleModelRevision": response.get("paddleModelRevision") or response.get("paddleRevision"),
                "structuredOutput": validated_output,
                "attributionValidation": attribution["validation"],
                "outputDiff": compare_shadow_to_baseline(parse_result, validated_output),
                "diagnostics": response.get("diagnostics") or [],
                "queueTimeMs": response.get("queueTimeMs"),
                "inferenceTimeMs": response.get("inferenceTimeMs"),
                "totalTimeMs": response.get("totalTimeMs"),
                "jsonRetryCount": response.get("jsonRetryCount"),
                "tableExtractionDeferred": bool(response.get("tableExtractionDeferred")),
                "formalEvidenceReady": False,
                "advisoryOnly": True,
                "businessImpact": "none",
                "finishedAt": server_time(),
                "updatedAt": server_time(),
                "failureReason": None,
            }
        )
        persist_document_ai_shadow_run(run)
        try:
            run["pipelineComparisonDispatch"] = schedule_pipeline_comparison(run)
        except Exception as exc:  # Pipeline A/B must never affect Document AI Shadow success.  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
            run["pipelineComparisonDispatch"] = {
                "status": "not_dispatched",
                "statusReason": f"pipeline_comparison_setup_{exc.__class__.__name__.lower()}",
            }
    except Exception as exc:  # Shadow failures are observable but never propagated into baseline OCR.  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        reason = (
            exc.reason
            if isinstance(exc, IntegrationServiceError) and exc.reason
            else safe_reason(str(exc).strip().upper())
            or exc.__class__.__name__.upper()
        )
        status_code = exc.status_code if isinstance(exc, IntegrationServiceError) else None
        run.update(
            {
                "status": "failed",
                "failureReason": reason,
                "failureStatusCode": status_code,
                "formalEvidenceReady": False,
                "advisoryOnly": True,
                "businessImpact": "none",
                "finishedAt": server_time(),
                "updatedAt": server_time(),
            }
        )
    finally:
        persist_document_ai_shadow_run(run)
        if temporary_directory:
            shutil.rmtree(temporary_directory, ignore_errors=True)
    return {
        "runId": run_id,
        "status": run.get("status"),
        "advisoryOnly": True,
        "businessImpact": "none",
        "failureReason": run.get("failureReason"),
        "pipelineComparisonDispatch": run.get("pipelineComparisonDispatch"),
    }


def render_pipeline_comparison_pages(
    source_path: Path,
    selected_page_nos: list[int],
    output_directory: Path,
) -> list[Path]:
    selected = sorted({int(value) for value in selected_page_nos if int(value) > 0})[:6]
    if not selected:
        selected = [1]
    output_directory.mkdir(parents=True, exist_ok=True)
    with source_path.open("rb") as handle:
        signature = handle.read(4)
    if signature == b"%PDF":
        import fitz

        document = fitz.open(source_path)
        rendered = []
        try:
            for page_no in selected:
                if page_no > document.page_count:
                    raise RuntimeError("pipeline_comparison_page_out_of_range")
                page = document.load_page(page_no - 1)
                long_side = max(float(page.rect.width), float(page.rect.height), 1.0)
                scale = max(1.0, min(3.0, 1800.0 / long_side))
                pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                target = output_directory / f"page-{page_no:04d}.png"
                pixmap.save(target)
                rendered.append(target)
        finally:
            document.close()
        return rendered
    if selected != [1]:
        raise RuntimeError("pipeline_comparison_image_has_only_page_one")
    from PIL import Image

    target = output_directory / "page-0001.png"
    with Image.open(source_path) as image:
        converted = image.convert("RGB")
        converted.thumbnail((1800, 1800))
        converted.save(target, "PNG", optimize=True)
    return [target]


def pipeline_candidate_ids(document_ai_run: dict[str, Any]) -> set[str]:
    structured = document_ai_run.get("structuredOutput") if isinstance(document_ai_run.get("structuredOutput"), dict) else {}
    return collect_source_candidate_ids(structured)


@celery_app.task(bind=True)
def document_audit_pipeline_comparison(self, run_id: str) -> dict[str, Any]:
    refresh_worker_state(
        {
            "documents",
            "versions",
            "bindings",
            "rule_versions",
            "retrieval_traces",
            "document_ai_shadow_runs",
            "document_audit_pipeline_comparison_runs",
        }
    )
    run = repo.find_one("document_audit_pipeline_comparison_runs", run_id)
    if run is None:
        return {"runId": run_id, "status": "missing"}
    if run.get("status") == "success":
        return {"runId": run_id, "status": "success", "alreadyCompleted": True}
    run.update(
        {
            "status": "running",
            "taskId": str(getattr(self.request, "id", "") or run.get("taskId") or "") or None,
            "startedAt": server_time(),
            "updatedAt": server_time(),
            "advisoryOnly": True,
            "formalEvidenceReady": False,
            "businessImpact": "none",
            "runtime": deepseek_runtime_public_config(),
        }
    )
    persist_pipeline_comparison_run(run)
    source_temp: Path | None = None
    page_temp = Path(tempfile.mkdtemp(prefix=f"aicheck-pipeline-{run_id}-"))
    try:
        document_ai_run = repo.find_one(
            "document_ai_shadow_runs",
            str(run.get("documentAiShadowRunId") or ""),
        )
        if not document_ai_run or document_ai_run.get("status") != "success":
            raise RuntimeError("document_ai_shadow_run_missing")
        source_path, source_temp = document_ai_source_path(document_ai_run)
        if not source_path or not source_path.is_file():
            raise RuntimeError("pipeline_comparison_source_missing")
        page_paths = render_pipeline_comparison_pages(
            source_path,
            [int(value) for value in document_ai_run.get("selectedPageNos") or [1]],
            page_temp,
        )
        industry_context = build_shared_industry_context(document_ai_run)
        context_hash = stable_hash_payload(industry_context)

        qwen_started = time.monotonic()
        qwen_response = QwenVisionAuditClient().chat_sync(
            build_qwen_vision_messages(page_paths, industry_context)
        )
        qwen_time_ms = round((time.monotonic() - qwen_started) * 1000)

        deepseek_started = time.monotonic()
        deepseek_client = DeepSeekAuditClient()
        deepseek_messages = build_deepseek_messages(document_ai_run, industry_context)
        deepseek_response = deepseek_client.chat_sync(deepseek_messages)
        deepseek_retry_count = 0
        deepseek_effective_thinking = "enabled"
        try:
            deepseek_payload = parse_json_model_output(deepseek_response)
        except (TypeError, ValueError):
            deepseek_retry_count = 1
            deepseek_effective_thinking = "disabled"
            deepseek_response = deepseek_client.chat_sync(deepseek_messages, thinking_type="disabled")
            deepseek_payload = parse_json_model_output(deepseek_response)
        deepseek_time_ms = round((time.monotonic() - deepseek_started) * 1000)

        qwen_payload = parse_json_model_output(qwen_response)
        baseline_result = normalize_pipeline_result(
            qwen_payload,
            pipeline_id=str(run.get("baselinePipelineId") or "qwen_vl_audit_v1"),
            industry_context=industry_context,
            allowed_candidate_ids=set(),
            direct_vision_only=True,
        )
        challenger_result = normalize_pipeline_result(
            deepseek_payload,
            pipeline_id=str(run.get("challengerPipelineId") or "paddle_nuextract_deepseek_v1"),
            industry_context=industry_context,
            allowed_candidate_ids=pipeline_candidate_ids(document_ai_run),
            fixed_document_fields=(document_ai_run.get("structuredOutput") or {}).get("fields") or {},
            fixed_tables=(document_ai_run.get("structuredOutput") or {}).get("tables") or {},
        )
        metrics = compare_pipeline_results(baseline_result, challenger_result)
        challenger_message = ((deepseek_response.get("choices") or [{}])[0].get("message") or {})
        upstream_time_ms = int(document_ai_run.get("totalTimeMs") or 0)
        run.update(
            {
                "status": "success",
                "sharedIndustryContext": industry_context,
                "sharedIndustryContextHash": context_hash,
                "baselineResult": baseline_result,
                "challengerResult": challenger_result,
                "comparisonMetrics": metrics,
                "baselineModelResolved": qwen_response.get("model") or run.get("baselineModel"),
                "challengerModelResolved": deepseek_response.get("model") or run.get("challengerModel"),
                "baselineResponseHash": stable_hash_payload(qwen_response),
                "challengerResponseHash": stable_hash_payload(deepseek_response),
                "baselineUsage": qwen_response.get("usage") or {},
                "challengerUsage": deepseek_response.get("usage") or {},
                "baselineFinishReason": ((qwen_response.get("choices") or [{}])[0] or {}).get("finish_reason"),
                "challengerFinishReason": ((deepseek_response.get("choices") or [{}])[0] or {}).get("finish_reason"),
                "challengerReasoningHash": stable_hash_payload(challenger_message.get("reasoning_content") or ""),
                "challengerReasoningLength": len(str(challenger_message.get("reasoning_content") or "")),
                "baselineTimeMs": qwen_time_ms,
                "challengerUpstreamDocumentAiTimeMs": upstream_time_ms,
                "challengerDeepSeekTimeMs": deepseek_time_ms,
                "challengerDeepSeekRetryCount": deepseek_retry_count,
                "challengerDeepSeekEffectiveThinking": deepseek_effective_thinking,
                "challengerEndToEndTimeMs": upstream_time_ms + deepseek_time_ms,
                "formalEvidenceReady": False,
                "advisoryOnly": True,
                "businessImpact": "none",
                "finishedAt": server_time(),
                "updatedAt": server_time(),
                "failureReason": None,
                "rawReasoningStored": False,
            }
        )
    except Exception as exc:  # Comparison failure must never affect either production or Shadow source results.  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        reason = (
            exc.reason
            if isinstance(exc, IntegrationServiceError) and exc.reason
            else safe_reason(str(exc).strip().upper())
            or exc.__class__.__name__.upper()
        )
        run.update(
            {
                "status": "failed",
                "failureReason": reason,
                "formalEvidenceReady": False,
                "advisoryOnly": True,
                "businessImpact": "none",
                "finishedAt": server_time(),
                "updatedAt": server_time(),
            }
        )
    finally:
        persist_pipeline_comparison_run(run)
        shutil.rmtree(page_temp, ignore_errors=True)
        if source_temp:
            shutil.rmtree(source_temp, ignore_errors=True)
    return {
        "runId": run_id,
        "status": run.get("status"),
        "advisoryOnly": True,
        "businessImpact": "none",
        "failureReason": run.get("failureReason"),
    }


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})
def recognize_seals(self, document_id: str, version_id: str) -> dict[str, Any]:
    refresh_worker_state()
    load_state()
    version = repo.find_one("versions", version_id)
    storage_key = version.get("storageKey") if version else version_id
    result = parse_with_ocr_service(
        storage_key,
        file_name=(repo.find_one("documents", document_id) or {}).get("fileName"),
        document_id=document_id,
        version_id=version_id,
    )
    flush_state()
    return {"documentId": document_id, "versionId": version_id, "seals": result.get("seals") or []}


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})
def slice_knowledge(
    self,
    file_id: str,
    dispatch_next: bool = True,
    expect_parse_result_id: str | None = None,
) -> dict[str, Any]:
    refresh_worker_state()
    # 切片会写 knowledge_page_index_nodes（PIN-ROOT-* 等）。它是延迟加载集合，
    # 全量加载会跳过它——内存为空时新写的 id 撞上库里已有行，flush 直接
    # ConcurrentPersistenceError，整个切片链断在这里（2026-08-29 实测：
    # 延迟加载上线后所有切片任务卡死）。写之前必须先把它加载进来，
    # 落库的基线才对得上。
    ensure_collections_loaded("knowledge_page_index_nodes", "knowledge_chunks")
    if expect_parse_result_id and not parse_result_visible(file_id, expect_parse_result_id):
        # 派发方明确告诉了我们它刚写下哪条解析结果，而这里还看不见——
        # 那就是**还没可见**，不是「没有文字」。等一下再来。
        #
        # 之前试过用「文档状态是已识别」来推断，失败了：文档状态和解析结果是
        # 同一次提交写的，一个看不见另一个也看不见。所以必须比对具体 id。
        raise self.retry(
            exc=RuntimeError(f"parse_result_not_visible: {expect_parse_result_id}"),
            countdown=(3, 10, 30)[min(int(getattr(self.request, "retries", 0) or 0), 2)],
        )
    task = next((item for item in repo.state["knowledge_tasks"] if item.get("taskType") == "slice" and item.get("targetId") == file_id), None)
    file = repo.find_one("knowledge_files", file_id)
    if task is None and file is None:
        load_state()
        task = next((item for item in repo.state["knowledge_tasks"] if item.get("taskType") == "slice" and item.get("targetId") == file_id), None)
        file = repo.find_one("knowledge_files", file_id)
    if task and task.get("status") == "已取消":
        flush_state()
        return {"fileId": file_id, "status": "canceled", "chunkCount": 0}
    if task and task.get("status") == "成功" and (file or {}).get("sliceStatus") == "已切片":
        chunk_count = len([item for item in repo.state.get("knowledge_chunks", []) if item.get("fileId") == file_id])
        flush_state()
        return {"fileId": file_id, "status": "success", "chunkCount": chunk_count, "alreadyCompleted": True}
    repo.mark_task_running(task, "切片 worker 开始处理。")
    if not file:
        repo.mark_task_failed(task, "切片任务失败：找不到关联知识文件。")
        flush_state()
        return {"fileId": file_id, "status": "missing", "chunkCount": 0}
    fragments = knowledge_slice_fragments_from_ocr(file)
    if not fragments:
        version = repo.find_one("versions", file.get("documentVersionId"))
        source_path = local_path_from_storage_key((version or {}).get("storageKey"), WORKSPACE_ROOT)
        if source_path:
            fragments = units_from_local_file(source_path)
    if not fragments:
        fields = [
            item
            for item in repo.state["extracted_fields"]
            if item.get("documentVersionId") == file.get("documentVersionId")
        ]
        fragments = [
            {"pageNo": item.get("pageNo") or 1, "text": f"{item.get('fieldName')}: {item.get('fieldValue')}"}
            for item in fields
        ]
    result = repo.apply_slice_result(file_id, fragments or None)
    flush_state()
    if result.get("status") == "success" and dispatch_next:
        result["nextDispatch"] = task_dispatcher.dispatch_embed(file_id)
    return result


@celery_app.task(bind=True, max_retries=3)
def embed_knowledge(
    self,
    file_id: str,
    offset: int = 0,
    allow_celery_continuation: bool = True,
) -> dict[str, Any]:
    # Deployment contract marker: embedding_batches_for_chunks keeps offline_hash_embeddings / offline_hash fallback.
    refresh_worker_state()
    # 分批续跑跨进程：最终汇总从内存读**全部**批次记录拼向量，而续跑任务
    # 可能落在从未加载过这张表的 worker 进程上——那时只能看到自己刚写的那批，
    # 汇总出 5/21 条就判「数量不匹配」而整份失败（2026-08-29 实测 17 份如此）。
    # refresh_worker_state 只刷新已加载的集合，这里必须显式确保加载。
    ensure_collections_loaded("knowledge_embedding_batches", "knowledge_chunks")
    chunks = sorted(
        [item for item in repo.state.get("knowledge_chunks", []) if item.get("fileId") == file_id],
        key=lambda item: int(item.get("chunkNo") or 0),
    )
    embedding_model = OFFLINE_EMBEDDING_MODEL
    index_version = STANDARD_INDEX_VERSION
    expected_dimensions = int(active_embedding_target()["dimensions"])
    task = next((item for item in repo.state["knowledge_tasks"] if item.get("taskType") == "vector" and item.get("targetId") == file_id), None)
    file = repo.find_one("knowledge_files", file_id)
    if task is None and file is None and not chunks:
        load_state()
        chunks = sorted(
            [item for item in repo.state.get("knowledge_chunks", []) if item.get("fileId") == file_id],
            key=lambda item: int(item.get("chunkNo") or 0),
        )
        task = next((item for item in repo.state["knowledge_tasks"] if item.get("taskType") == "vector" and item.get("targetId") == file_id), None)
        file = repo.find_one("knowledge_files", file_id)
    vector_count = len(chunks) or 1
    if task and task.get("status") == "已取消":
        flush_state()
        return {"fileId": file_id, "status": "canceled", "vectorCount": 0}
    # 幂等短路：已成功且已向量化就不重做——但**索引版本必须一致**。
    # 只看「数量对得上」的话，换了 embedding 模型后旧索引永远更新不了：
    # 线上 53 个文件带着 offline-hash-v1 的哈希伪向量（没有语义、检索近似随机），
    # 每次重跑都被这里挡回来报 alreadyCompleted（2026-08-29 审计实测）。
    # 哈希伪向量必须能被重做：它们没有语义、检索近似随机，而幂等短路
    # 只看「数量对得上」的话永远挡回重跑（2026-08-29 线上 53 个文件如此）。
    # 判据收窄到**明确的降级标记**，不比对 indexVersion 字符串——
    # 那会把正常流程也判成过期（离线/在线目标版本本就不同）。
    # 但当前若**就是**哈希模式（离线自测），哈希向量是预期结果，不该重做。
    hash_mode_now = env_bool("AICHECK_EMBEDDING_FORCE_OFFLINE_HASH", False) or env_bool(
        "AICHECK_EMBEDDING_ALLOW_HASH_FALLBACK", False
    )
    stale_index = (
        not hash_mode_now
        and str((file or {}).get("embeddingModel") or "") == OFFLINE_EMBEDDING_MODEL
    )
    if (
        task
        and task.get("status") == "成功"
        and (file or {}).get("vectorStatus") == "已向量化"
        and not stale_index
    ):
        task.pop("errorMessage", None)
        flush_state()
        return {"fileId": file_id, "status": "success", "vectorCount": int((file or {}).get("vectorCount") or vector_count), "alreadyCompleted": True}
    if int(offset or 0) == 0:
        # 新一轮从头开始（offset=0）会清掉该文件的既有批次。若此刻正有一条
        # 续跑链在跑（任务运行中且断点未到末尾），清空会让两条链交织：
        # 批次记录互相覆盖，最后汇总只剩最后一批，判「数量不匹配」而整份失败
        # （2026-08-29 实测：库里出现 offset=0,8,16,32 而 24 缺失的空洞）。
        # 让位给正在跑的那条链——它会自己跑到终点。
        checkpoint = (task or {}).get("embeddingCheckpoint") or {}
        in_flight = (
            task is not None
            and str(task.get("status") or "") == "运行中"
            and int(checkpoint.get("nextOffset") or 0) > 0
            and int(checkpoint.get("nextOffset") or 0) < int(checkpoint.get("totalChunks") or 0)
        )
        if in_flight:
            return {
                "fileId": file_id,
                "status": "skipped_in_flight",
                "nextOffset": int(checkpoint.get("nextOffset") or 0),
                "totalChunks": int(checkpoint.get("totalChunks") or 0),
            }
        repo.mark_task_running(task, "向量化 worker 开始处理。")
        repo.state["knowledge_embedding_batches"] = [
            item for item in repo.state.get("knowledge_embedding_batches", []) if item.get("fileId") != file_id
        ]
    if not file:
        repo.mark_task_failed(task, "向量化任务失败：找不到关联知识文件。")
        flush_state()
        return {"fileId": file_id, "status": "missing", "vectorCount": 0}
    try:
        vectors: list[dict[str, Any]] = []
        fallback_reason = None
        if chunks:
            checkpoint_size = (
                max(1, min(int(os.getenv("AICHECK_EMBEDDING_CHECKPOINT_BATCH_SIZE", "8")), EMBED_BATCH_SIZE))
                if allow_celery_continuation and task_dispatcher.dispatch_mode() == "celery"
                else len(chunks)
            )
            start = max(0, int(offset or 0))
            end = min(start + checkpoint_size, len(chunks))
            batch_vectors, embedding_model, index_version, expected_dimensions, fallback_reason = embedding_batches_for_chunks(
                chunks[start:end]
            )
            vectors = [{**item, "index": start + int(item.get("index") or 0)} for item in batch_vectors]
            batch_record = {
                "id": f"EMBBATCH-{file_id}-{start}",
                "fileId": file_id,
                "offset": start,
                "endOffset": end,
                "vectors": vectors,
                "embeddingModel": embedding_model,
                "indexVersion": index_version,
                "dimensions": expected_dimensions,
                "fallbackReason": fallback_reason,
                "updatedAt": server_time(),
            }
            repo.state["knowledge_embedding_batches"] = [
                item
                for item in repo.state.get("knowledge_embedding_batches", [])
                if not (item.get("fileId") == file_id and int(item.get("offset") or 0) == start)
            ]
            repo.state.setdefault("knowledge_embedding_batches", []).append(batch_record)
            if task:
                task["progress"] = max(10, int(end / max(len(chunks), 1) * 95))
                task["embeddingCheckpoint"] = {"nextOffset": end, "totalChunks": len(chunks)}
                task["updatedAt"] = server_time()
            if (
                end < len(chunks)
                and allow_celery_continuation
                and task_dispatcher.dispatch_mode() == "celery"
            ):
                continuation = embed_knowledge.apply_async(
                    args=[file_id, end],
                    queue="cpu.heavy",
                    priority=task_dispatcher.broker_priority(1),
                )
                if task:
                    task["lastDispatch"] = {
                        "mode": "celery",
                        "taskId": continuation.id,
                        "queue": "cpu.heavy",
                        "priority": 1,
                    }
                # 中间断点只动了批次记录和任务进度，flush 就限定在这两张表。
                #
                # 不限定的话每次断点都要把**整份内存状态**序列化一遍去比对基线，
                # 其中 knowledge_vectors 有 61 MB——线上实测：全量 flush 17.4 秒，
                # 限定到这两张表 2.1 秒，而这一批真正的活（Qwen 向量化 8 段）只要
                # 0.5 秒。一份 500 分块的资料要走 60 多个断点，差别是几十分钟。
                flush_state({"knowledge_embedding_batches", "knowledge_tasks"})
                return {
                    "fileId": file_id,
                    "status": "checkpointed",
                    "nextOffset": end,
                    "totalChunks": len(chunks),
                    "taskId": continuation.id,
                }
            # 汇总要看到**所有**批次：前面的批次由其他 worker 进程写入并 flush 到库，
            # 本进程内存里那份可能是旧快照（ensure_collections_loaded 只在
            # 「从未加载」时补拉，已加载但陈旧时什么都不做）。
            #
            # 顺序不能反：**先 flush 自己刚算的这批，再拉别人的**。
            # 反过来做的话，增量刷新会用库里的版本覆盖内存中尚未落库的最后一批,
            # 把刚算好的向量冲掉——实测同一文件两次运行 vectorCount 从 32 变 0，
            # 而那次真的花了 47 秒调用了 embedding API。
            flush_state({"knowledge_embedding_batches", "knowledge_tasks"})
            repo.refresh_collections_incrementally({"knowledge_embedding_batches"})
            all_batches = sorted(
                [item for item in repo.state.get("knowledge_embedding_batches", []) if item.get("fileId") == file_id],
                key=lambda item: int(item.get("offset") or 0),
            )
            vectors = [vector for batch in all_batches for vector in batch.get("vectors") or []]
            vector_count = len(vectors)
            if all_batches:
                embedding_model = str(all_batches[-1].get("embeddingModel") or embedding_model)
                index_version = str(all_batches[-1].get("indexVersion") or index_version)
                expected_dimensions = int(all_batches[-1].get("dimensions") or expected_dimensions)
                fallback_reason = next(
                    (str(item.get("fallbackReason")) for item in all_batches if item.get("fallbackReason")),
                    None,
                )
        result = repo.apply_embed_result(
            file_id,
            vector_count,
            vectors=vectors,
            embedding_model=embedding_model,
            index_version=index_version,
            expected_dimensions=expected_dimensions,
            vector_status_reason=fallback_reason,
        )
        repo.state["knowledge_embedding_batches"] = [
            item for item in repo.state.get("knowledge_embedding_batches", []) if item.get("fileId") != file_id
        ]
    except Exception as exc:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        retry_index = int(getattr(self.request, "retries", 0) or 0)
        if retry_index < 3:
            countdown = (10, 30, 90)[retry_index]
            if task:
                task["status"] = "排队中"
                task["updatedAt"] = server_time()
                repo.append_task_log(task, "warning", f"向量批次失败，将在 {countdown} 秒后重试。")
            # 重试路径同样只动任务状态，不必为此序列化 61 MB 向量
            flush_state({"knowledge_tasks"})
            raise self.retry(exc=exc, countdown=countdown)
        message = "EXTERNAL_TOOL_FAILED: embedding 向量化失败，请检查远程 Qwen3 服务、隧道和向量索引状态。"
        result = {"fileId": file_id, "status": "failed", "errorMessage": message}
        if task:
            repo.mark_task_failed(task, message)
    # 收尾这次确实动了向量本体，范围要含 knowledge_vectors；
    # 但仍然不必带上项目、文档、审查那一大片没碰过的表。
    flush_state(
        {
            "knowledge_vectors",
            "knowledge_files",
            "knowledge_tasks",
            "knowledge_embedding_batches",
        }
    )
    return result


def execute_postgres_knowledge_task(
    task_type: str,
    file_id: str,
    *,
    tenant_id: str,
) -> dict[str, Any]:
    """Execute one persisted post-processing task without Celery dispatch."""

    tenant_context = set_request_tenant_id(tenant_id)
    try:
        if task_type == "slice":
            return slice_knowledge.run(file_id, False)
        if task_type == "vector":
            return embed_knowledge.run(file_id, 0, False)
        raise ValueError(f"Unsupported PostgreSQL knowledge task type: {task_type}")
    finally:
        reset_request_tenant_id(tenant_context)


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 2})
def ai_recheck(self, project_id: str, node_id: int, run_id: str) -> dict[str, Any]:
    refresh_worker_state()
    run = repo.find_one("ai_runs", run_id)
    if not run:
        load_state()
        run = repo.find_one("ai_runs", run_id)
    if not run:
        return {"projectId": project_id, "nodeId": node_id, "runId": run_id, "status": "missing"}
    if run.get("status") in {"完成", "失败"} and run.get("finishedAt"):
        flush_state()
        return {"projectId": project_id, "nodeId": node_id, "runId": run_id, "status": run.get("status"), "alreadyCompleted": True}
    node = repo.node(project_id, node_id)
    project = repo.require_project(project_id)
    pack = (project or {}).get("businessPackSnapshot") or load_business_pack(
        run.get("businessPackId") or (project or {}).get("businessPackId") or "engineering_inspection_v1"
    )
    audit_runtime = audit_runtime_for_run(run)
    version_ids = set(run.get("inputDocumentVersionIds") or [])
    if audit_runtime["useOcrEvidence"]:
        grounding_input = build_grounded_review_input(repo.state, version_ids)
    else:
        grounding_input = {
            "schemaVersion": "PureLlmReviewInput@1.0.0",
            "documentVersionIds": sorted(version_ids),
            "auditInputMode": audit_runtime["mode"],
            "groundingPolicy": audit_runtime["groundingPolicy"],
            "groundingStatus": "insufficient_evidence",
            "blockingIssues": [{"code": "PURE_LLM_REVIEW_NO_OCR_EVIDENCE"}],
            "fields": [],
            "tables": [],
            "seals": [],
            "fragments": [],
            "evidenceLinks": [],
            "quality": [],
            "evidenceTextCorpus": [],
            "summary": {"groundingStatus": "insufficient_evidence", "auditInputMode": audit_runtime["mode"]},
            "reviewWarnings": [{"code": "PURE_LLM_REVIEW_ADVISORY_ONLY"}],
        }
    grounding_block = grounding_prompt_block(grounding_input)
    fields = grounding_input.get("fields") or []
    evidence_links = grounding_input.get("evidenceLinks") or []
    rule = matching_rule_for_node(pack, node_id)
    prompt_template = production_prompt_template_for_run(run)
    prompt = build_ai_review_prompt(pack, node=node, fields=fields, rule=rule, prompt_template=prompt_template)
    review_task_json = json.dumps(
        {
            "task": "Generate ReviewFindingDraftList JSON only.",
            "requirements": [
                "Every finding must require human confirmation.",
                "Do not infer names, dates, validity, project coverage, certificate authenticity, seal text, or table values that are not present in evidence.",
                *grounding_block["requirements"],
            ],
            "strictGroundingPolicy": grounding_block["strictGroundingPolicy"],
            "auditInputMode": audit_runtime["mode"],
            "auditRuntime": audit_runtime_public_config(mode=audit_runtime["mode"]),
            "projectId": project_id,
            "nodeId": node_id,
            "fixedClausePackage": run.get("clausePackageSnapshot") or {},
            "fieldCount": len(fields),
            "groundingStatus": grounding_input.get("groundingStatus"),
            "groundedOcrEvidence": grounding_block["groundedOcrEvidence"],
            "evidenceLinkIds": [item.get("id") for item in evidence_links],
        },
        ensure_ascii=False,
    )
    user_prompt = prompt["user"].replace("{{reviewTaskJson}}", review_task_json)
    if review_task_json not in user_prompt:
        user_prompt = f"{user_prompt}\n\n{review_task_json}"
    messages = [{"role": "system", "content": prompt["system"]}, {"role": "user", "content": user_prompt}]
    run["promptAudit"] = {
        "promptVersion": run.get("promptVersion"),
        "promptTemplateId": (prompt_template or {}).get("id"),
        "promptTemplateName": (prompt_template or {}).get("name"),
        "promptTemplateVersion": (prompt_template or {}).get("version"),
        "messagesHash": stable_hash_payload(messages),
        "systemPrompt": prompt["system"],
        "userPrompt": user_prompt,
        "plannerPrompt": (prompt.get("template") or {}).get("plannerPrompt") or "",
        "criticPrompt": (prompt.get("template") or {}).get("criticPrompt") or "",
        "messages": messages,
        "payloadPolicy": "full_prompt_stored_for_audit",
    }
    try:
        qwen_runtime = qwen_runtime_public_config()
        response = qwen_runtime_client().chat_sync(
            messages,
            model=run.get("model") or "review-chat",
            temperature=0.1,
            _raw_capture_context=raw_context_from_record(
                run,
                run_stream_id=str(run.get("reviewRunId") or run.get("id")),
                stage="worker_review_chat",
                turn=1,
            ),
        )
        answer = QwenRuntimeClient.first_message_text(response) or "AI 复核完成，建议人工确认关键证据链。"
        message = ((response.get("choices") or [{}])[0].get("message") or {}) if isinstance(response.get("choices"), list) else {}
        conversation_id = str(response.get("id") or response.get("conversation_id") or f"llm-{stable_hash_payload(response)[7:23]}")
        run["llmConversationId"] = conversation_id
        run["llmMetadata"] = {
            "llmExecution": "qwen_runtime",
            "llmCalled": True,
            "conversationId": conversation_id,
            "modelAlias": run.get("model") or "review-chat",
            "modelResolved": response.get("model") or run.get("model") or "review-chat",
            "qwenRuntime": qwen_runtime,
            "promptVersion": run.get("promptVersion"),
            "promptTemplateId": (prompt_template or {}).get("id"),
            "promptHash": run["promptAudit"]["messagesHash"],
            "responseHash": stable_hash_payload(response),
            "usage": response.get("usage") or {},
            "groundingStatus": grounding_input.get("groundingStatus"),
            "auditInputMode": audit_runtime["mode"],
            "groundingInputSummary": grounding_input.get("summary") or {},
            "reasoningProcess": str(
                message.get("reasoning_content")
                or message.get("reasoning")
                or message.get("reasoningSummary")
                or "模型返回审查建议；未返回单独的公开推理摘要。"
            )[:3000],
            "resultText": answer[:4000],
        }
        run["reasoningProcess"] = run["llmMetadata"]["reasoningProcess"]
        run["llmResultText"] = run["llmMetadata"]["resultText"]
        run["status"] = "完成"
        run["finishedAt"] = server_time()
        rule_ref = {
            "ruleCode": (rule or {}).get("ruleKey") or (rule or {}).get("id"),
            "ruleSetVersion": run.get("ruleVersion") or (rule or {}).get("version"),
        }
        legacy_draft = {
            "id": f"FND-DRAFT-{run_id}",
            "projectId": project_id,
            "nodeId": node_id,
            "businessPackId": run.get("businessPackId"),
            "businessPackVersion": run.get("businessPackVersion"),
            "businessPackSnapshotHash": run.get("businessPackSnapshotHash"),
            "agentId": run.get("agentId"),
            "agentVersion": run.get("agentVersion"),
            "findingType": "ai_review_suggestion",
            "severity": "medium",
            "title": "AI 资料复核建议",
            # 模型返回的是 JSON 时不能把花括号当正文给监检人员看（2026-09-06 生产实测 884 字 JSON）；
            # 原文进 modelDescription 供排查，正文改为可读说明。
            "description": (
                "模型返回了结构化结果但未通过发现校验，请查看原始输出或重新发起 AI 复核。"
                if answer.lstrip().startswith(("{", "["))
                else answer[:800]
            ),
            "modelDescription": answer[:4000],
            "evidenceLinkIds": [item.get("id") for item in evidence_links[:3] if isinstance(item, dict)],
            "evidenceRefs": [
                {
                    "evidenceLinkId": item.get("id"),
                    "documentVersionId": item.get("documentVersionId"),
                    "pageNo": item.get("pageNo"),
                    "bbox": item.get("bbox"),
                    "source": "evidence_link",
                }
                for item in evidence_links[:3]
                if isinstance(item, dict)
            ],
            "ruleRefs": [rule_ref] if rule_ref.get("ruleCode") else [],
            "kbRefs": [],
            "confidence": 0.82,
            "suggestedAction": "human_confirm",
            "requiresHumanConfirmation": True,
            "status": "pending_human_review",
        }
        guarded_drafts = apply_grounding_guardrails([legacy_draft], grounding_input)
        guarded_draft = guarded_drafts[0] if guarded_drafts else legacy_draft
        run["llmMetadata"]["groundingStatus"] = guarded_draft.get("groundingStatus")
        run["llmMetadata"]["unsupportedClaims"] = guarded_draft.get("unsupportedClaims") or []
        run["steps"] = [
            {
                "id": f"STEP-{run_id}",
                "title": "QwenRuntime 复核",
                "inputSummary": f"{len(fields)} 个 OCR 字段",
                "action": "chat.completions",
                "conclusion": "完成",
                "evidenceLinkIds": [item.get("id") for item in evidence_links[:3] if isinstance(item, dict)],
            }
        ]
        run["suggestion"].update(
            {
                "result": "需人工确认",
                "opinionDraft": str(guarded_draft.get("description") or answer)[:800],
                "confidence": guarded_draft.get("confidence", 0.5),
                "manualConfirmItems": ["证据链和原件一致性"],
            }
        )
        run["evidenceLinks"] = repo.clone(evidence_links[:5])
        repo.state.setdefault("ai_trace_steps", []).append(
            {
                "id": f"TRACE-{run_id}-LLM-{stable_hash_payload(response)[7:13].upper()}",
                "aiRunId": run_id,
                "traceId": f"TRACE-{run_id}",
                "sequence": len([item for item in repo.state.get("ai_trace_steps", []) if item.get("aiRunId") == run_id]) + 1,
                "stepType": "llm_review",
                "name": "QwenRuntime 对话与 Prompt 审计",
                "status": "completed",
                "conversationId": run.get("llmConversationId"),
                "promptHash": (run.get("llmMetadata") or {}).get("promptHash"),
                "responseHash": (run.get("llmMetadata") or {}).get("responseHash"),
                "reasoningProcess": run.get("reasoningProcess"),
                "resultText": run.get("llmResultText"),
                "createdAt": server_time(),
            }
        )
        run["findingDrafts"] = guarded_drafts
        status = "完成"
    except Exception:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        run["status"] = "失败"
        run["finishedAt"] = server_time()
        run["errorCode"] = "AI_RUN_FAILED"
        run["errorMessage"] = service_failure_message("QwenRuntime AI 复核")
        status = "失败"
    flush_state()
    return {"projectId": project_id, "nodeId": node_id, "runId": run_id, "status": status}


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 2})
def llm_compare(self, run_id: str) -> dict[str, Any]:
    refresh_worker_state()
    run = repo.find_one("llm_compare_runs", run_id, id_field="runId")
    if not run:
        load_state()
        run = repo.find_one("llm_compare_runs", run_id, id_field="runId")
    if not run:
        return {"runId": run_id, "status": "missing"}
    if run.get("status") in {"完成", "失败"} and run.get("finishedAt"):
        flush_state()
        return {"runId": run_id, "status": run.get("status"), "alreadyCompleted": True}
    results = []
    try:
        run["status"] = "运行中"
        version_ids = compare_document_version_ids(run)
        grounding_input = build_grounded_review_input(repo.state, version_ids)
        grounding_block = grounding_prompt_block(grounding_input)
        compare_payload = {
            "task": "Compare model answers for a human reviewer. Do not issue a final business approval, rejection, or compliance conclusion.",
            "compareOnly": True,
            "question": run.get("question") or "请对比审查意见。",
            "strictGroundingPolicy": grounding_block["strictGroundingPolicy"],
            "requirements": [
                "Answer only as a model comparison assistant.",
                "Do not state that documents are compliant, valid, authentic, covered, or pass unless the exact fact is present in groundedOcrEvidence.",
                "If OCR evidence is insufficient, say that the comparison requires human confirmation.",
                *grounding_block["requirements"],
            ],
            "groundedOcrEvidence": grounding_block["groundedOcrEvidence"],
            "evidenceLinkIds": run.get("evidenceLinkIds") or [],
            "requiredOutput": {
                "answer": "Short compare-only response in Chinese.",
                "mustInclude": ["groundingStatus", "requiresHumanConfirmation"],
            },
        }
        messages = [
            {
                "role": "system",
                "content": "You compare LLM answers for reviewers. You must stay evidence-only and compare-only.",
            },
            {"role": "user", "content": json.dumps(compare_payload, ensure_ascii=False)},
        ]
        run["groundingStatus"] = grounding_input.get("groundingStatus")
        run["groundingInputSummary"] = grounding_input.get("summary") or {}
        run["promptAudit"] = {
            "messagesHash": stable_hash_payload(messages),
            "payloadPolicy": "compare_only_grounded_ocr_evidence",
            "messages": messages,
        }
        for model in run.get("modelCodes") or ["default-chat", "compare-fast"]:
            qwen_runtime = qwen_runtime_public_config()
            response = qwen_runtime_client().chat_sync(
                messages,
                model=model,
                temperature=0.1,
                _raw_capture_context=raw_context_from_record(
                    run,
                    run_stream_id=str(run.get("reviewRunId") or run.get("id")),
                    stage="worker_model_comparison",
                    turn=len(results) + 1,
                ),
            )
            answer = QwenRuntimeClient.first_message_text(response)
            unsupported = unsupported_claims(answer or "", [str(item) for item in grounding_input.get("evidenceTextCorpus") or []])
            result_grounding_status = "grounded" if grounding_input.get("groundingStatus") == "grounded" and not unsupported else "insufficient_evidence"
            if result_grounding_status != "grounded":
                answer = f"证据不足，以下仅作为模型回答对比参考，不能作为业务通过结论：{str(answer or '')[:1200]}"
            results.append(
                {
                    "modelCode": model,
                    "modelResolved": response.get("model") or model,
                    "qwenRuntime": qwen_runtime,
                    "answer": answer,
                    "confidence": 0.8 if result_grounding_status == "grounded" else 0.5,
                    "evidenceLinkIds": run.get("evidenceLinkIds") or [],
                    "groundingStatus": result_grounding_status,
                    "unsupportedClaims": unsupported,
                    "requiresHumanConfirmation": True,
                    "compareOnly": True,
                    "latencyMs": 0,
                }
            )
        run["results"] = results
        run["status"] = "完成"
        run["finishedAt"] = server_time()
    except Exception:  # noqa: BLE001 -- task boundary persists terminal or retry state; shadow failures stay isolated
        run["status"] = "失败"
        run["errorCode"] = "EXTERNAL_TOOL_FAILED"
        run["errorMessage"] = service_failure_message("QwenRuntime 模型对比")
        run["finishedAt"] = server_time()
    flush_state()
    return {"runId": run_id, "status": run.get("status")}


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})
def export_package(self, export_id: str) -> dict[str, Any]:
    refresh_worker_state()
    task = repo.find_one("export_tasks", export_id)
    if not task:
        load_state()
        task = repo.find_one("export_tasks", export_id)
    if task:
        if task.get("status") == "已取消":
            flush_state()
            return {"exportId": export_id, "status": "canceled"}
        if task.get("status") == "可下载" and task.get("storageKey"):
            flush_state()
            return {"exportId": export_id, "status": "可下载", "alreadyCompleted": True}
        repo.mark_task_running(task, "导出 worker 开始处理。")
        task["progress"] = 80
        try:
            repo.attach_export_artifact(task)
        except Exception:
            repo.mark_task_failed(task, f"EXTERNAL_TOOL_FAILED: {service_failure_message('对象存储导出')}")
            flush_state()
            raise
        task["status"] = "可下载"
        task["progress"] = 100
        task["finishedAt"] = server_time()
        task["updatedAt"] = task["finishedAt"]
        repo.append_task_log(task, "info", "导出任务完成。")
    flush_state()
    return {"exportId": export_id, "status": task.get("status") if task else "missing"}


@celery_app.task(bind=True, max_retries=0)
def review_run_execute(self, review_run_id: str) -> dict[str, Any]:
    """在 worker 里执行一条已建好的 ReviewRun（自动审查的异步编排入口）。

    ReviewRun 由 API/周期任务进程建好并落库后入队（见 dispatcher.
    prepare_review_run_for_async_dispatch）；这里只负责执行与落库。不做任务级
    重试：编排器内部有模型级重掷，任务级重复执行会产生重复运行。
    """
    load_state()
    from libs.review_orchestrator import execute_review_run_inline

    result = execute_review_run_inline(review_run_id) or {}
    return {"reviewRunId": review_run_id, "status": result.get("status")}


@celery_app.task(bind=True, max_retries=0)
def review_conversation_execute(
    self,
    session_id: str,
    assistant_message_id: str,
    user_text: str,
    context: dict[str, Any],
    execution_id: str,
) -> dict[str, Any]:
    """Version B 对话 Agent 的队列执行入口：在 worker 进程内运行 Agent Loop。

    上下文快照由 API 进程构建后原样传入（纯 JSON 数据）；worker 只负责执行与回填。
    不做 Celery 层自动重试：模型级有限重试已在 Loop 内部实现，任务级重复执行会
    产生重复回答。跨进程取消经 agent_executions.cancelRequested 生效。
    """
    load_state()
    # 延迟导入：避免 worker 启动即加载 API 层；对话 Agent 辅助函数目前仍在 routes.py，
    # 抽离到 libs/review_conversation/ 是后续正式工作流化的一部分。
    from apps.api import routes as api_routes

    entry: dict[str, Any] = {
        "executionId": execution_id,
        "sessionId": session_id,
        "cancelEvent": threading.Event(),
        "startedAtMonotonic": time.monotonic(),
        "startedAt": server_time(),
        "thread": None,
    }
    with api_routes.REVIEW_SESSION_EXECUTION_LOCK:
        api_routes.REVIEW_SESSION_ACTIVE_EXECUTIONS[session_id] = entry
    api_routes.run_review_conversation_execution(
        session_id=session_id,
        assistant_message_id=assistant_message_id,
        user_text=user_text,
        context=context,
        execution_entry=entry,
    )
    return {"executionId": execution_id, "sessionId": session_id}



def _for_each_tenant(job: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """定时任务由 beat 在默认院发出，这里逐院各跑一遍（2026-11-02 多特检院）。

    返回值：默认院的结果原样放在最外层，其他院放在 otherTenants 里——只有一个院时
    与原来完全一样。某个院出错不拦其他院，全部跑完后再抛第一个错，交给任务的自动重试。
    """
    results: dict[str, dict[str, Any]] = {}
    errors: list[Exception] = []
    for tenant_id in repo.persisted_tenant_ids():
        token = set_request_tenant_id(tenant_id)
        try:
            results[tenant_id] = job()
        except Exception as exc:  # 收齐后统一抛出
            logging.getLogger(__name__).exception("periodic job failed for tenant %s", tenant_id)
            errors.append(exc)
        finally:
            reset_request_tenant_id(token)
    if errors:
        raise errors[0]
    main = results.pop(deployment_tenant_id(), {})
    return {**main, "otherTenants": results} if results else main


AUTO_REVIEW_STATE_KEYS = {
    "auto_review_policies",
    "auto_review_candidates",
    "auto_review_outbox",
    "project_review_runs",
    "project_review_summaries",
    "documents",
    "versions",
    "node_evidence_links",
    "ocr_parse_results",
    "review_runs",
    "ai_runs",
}


# 判断有没有活只需要这四个小集合。四个周期任务每分钟各跑一次，原来不论有没有活都先整库
# 载入（含 OCR 结果、审查运行等大集合），线上每次 9–28 秒、结果全是空的，常年占住一个核，
# 把单进程 API 挤慢（2026-09-25 实测节点页）。没活就直接返回，有活照旧。
AUTO_REVIEW_PROBE_KEYS = {"auto_review_policies", "auto_review_candidates", "auto_review_outbox", "project_review_runs"}


def _auto_review_idle(kind: str, now: datetime) -> bool:
    """只载入小集合，按各任务自己的筛选条件看有没有待办。"""
    from libs.auto_review import policy_due_for_daily_scan

    load_state(AUTO_REVIEW_PROBE_KEYS)

    def rows(key: str) -> list[dict[str, Any]]:
        return [row for row in repo.state.get(key) or [] if isinstance(row, dict)]

    if kind == "events":
        return not any(str(row.get("status") or "") in {"pending", "retry_pending"} for row in rows("auto_review_outbox"))
    if kind == "scan":
        return not any(policy_due_for_daily_scan(row, now) for row in rows("auto_review_policies"))
    if kind == "candidates":
        return not any(str(row.get("status") or "") == "pending" for row in rows("auto_review_candidates"))
    if kind == "finalize":
        return not any(
            str(row.get("status") or "") in {"running", "partial"} and not row.get("finishedAt")
            for row in rows("project_review_runs")
        )
    raise ValueError(kind)


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})
@pipeline_task_lock("auto-review-periodic", lambda _self: "auto_review_consume_evidence_events", keepalive=True)
def auto_review_consume_evidence_events(self) -> dict[str, Any]:
    return _for_each_tenant(_auto_review_consume_evidence_events_one_tenant)


def _auto_review_consume_evidence_events_one_tenant() -> dict[str, Any]:
    if _auto_review_idle("events", datetime.now(UTC)):
        return {"completedEventIds": [], "skippedEventIds": [], "createdCandidateIds": []}
    load_state(AUTO_REVIEW_STATE_KEYS)
    result = consume_auto_review_events(repo.state, now=datetime.now(UTC))
    # 单例必须显式排除：flush 默认带上全部单例，而 scoped load 没有加载
    # admin_config——每轮都会试图用空内容覆写它，被并发守卫拦下后四个
    # 周期任务互相撞成重试风暴（实测每轮 3-6 次 Concurrent singleton 重试）。
    flush_state(
        {
            "auto_review_policies",
            "auto_review_candidates",
            "auto_review_outbox",
        },
        selected_singleton_keys=set(),
    )
    return result


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})
@pipeline_task_lock("auto-review-periodic", lambda _self: "auto_review_scan_due_projects", keepalive=True)
def auto_review_scan_due_projects(self) -> dict[str, Any]:
    return _for_each_tenant(_auto_review_scan_due_projects_one_tenant)


def _auto_review_scan_due_projects_one_tenant() -> dict[str, Any]:
    if _auto_review_idle("scan", datetime.now(UTC)):
        return {"dueProjectIds": [], "createdCandidateIds": []}
    load_state(AUTO_REVIEW_STATE_KEYS)
    result = scan_due_auto_review_projects(repo.state, now=datetime.now(UTC))
    flush_state(
        {
            "auto_review_policies",
            "auto_review_candidates",
        },
        selected_singleton_keys=set(),  # scoped load 没载单例，flush 也不许碰
    )
    return result


def _start_auto_review_node(project_id: str, node_id: int, metadata: dict[str, Any]) -> dict[str, Any]:
    from starlette.requests import Request

    from apps.api.routes import ai_recheck

    inspection_member = next(
        (
            row
            for row in repo.state.get("project_members") or []
            if str(row.get("projectId") or "") == str(project_id)
            and str(row.get("role") or "") == "inspection"
        ),
        {},
    )
    user_id = str(inspection_member.get("userId") or "AUTO-REVIEW-SYSTEM")
    headers = [
        (b"x-role", b"inspection"),
        (b"x-user-id", user_id.encode("utf-8")),
        (b"x-action-code", b"ai:recheck"),
    ]
    request = Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": f"/internal/projects/{project_id}/inspection/nodes/{node_id}/ai-recheck",
            "raw_path": b"",
            "query_string": b"",
            "headers": headers,
            "client": ("auto-review-worker", 0),
            "server": ("auto-review-worker", 80),
        }
    )
    request.state.operation_id = f"OP-AUTO-{uuid4().hex[:12].upper()}"
    response = ai_recheck(
        request,
        project_id,
        int(node_id),
        {
            "reviewMode": "gap_precheck",
            "projectReviewRunId": metadata["projectReviewRunId"],
            "triggerType": metadata["triggerType"],
            "autoReviewPolicyRevision": metadata["autoReviewPolicyRevision"],
        },
        None,
        "inspection",
    )
    payload = json.loads(response.body) if hasattr(response, "body") else response
    if not isinstance(payload, dict) or int(payload.get("code") or 0) != 0:
        raise RuntimeError(str((payload or {}).get("message") or "auto review node start failed"))
    data = payload.get("data") or {}
    latest = data.get("latestRun") or {}
    return {
        "aiRunId": latest.get("id") or data.get("runId"),
        "reviewRunId": latest.get("reviewRunId") or (data.get("dispatch") or {}).get("reviewRunId"),
        "evidenceSnapshotHash": latest.get("evidenceSnapshotHash"),
        "status": latest.get("status"),
    }


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})
@pipeline_task_lock("auto-review-periodic", lambda _self: "auto_review_start_pending_candidates", keepalive=True)
def auto_review_start_pending_candidates(self) -> dict[str, Any]:
    return _for_each_tenant(_auto_review_start_pending_candidates_one_tenant)


def _auto_review_start_pending_candidates_one_tenant() -> dict[str, Any]:
    if _auto_review_idle("candidates", datetime.now(UTC)):
        return {"projectReviewRunIds": [], "skippedCandidateIds": []}
    load_state()
    result = dispatch_pending_auto_review_candidates(
        repo.state,
        start_node_review=_start_auto_review_node,
    )
    flush_state()
    return result


@celery_app.task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
@pipeline_task_lock("auto-review-periodic", lambda _self: "auto_review_finalize_project_runs", keepalive=True)
def auto_review_finalize_project_runs(self) -> dict[str, Any]:
    return _for_each_tenant(_auto_review_finalize_project_runs_one_tenant)


def _auto_review_finalize_project_runs_one_tenant() -> dict[str, Any]:
    if _auto_review_idle("finalize", datetime.now(UTC)):
        return {"finalizedProjectReviewRunIds": [], "runningProjectReviewRunIds": []}
    load_state(AUTO_REVIEW_STATE_KEYS)
    result = finalize_running_project_review_runs(repo.state)
    flush_state(
        {
            "project_review_runs",
            "project_review_summaries",
        },
        selected_singleton_keys=set(),  # scoped load 没载单例，flush 也不许碰
    )
    return result


def _project_analysis_run(run_id: str) -> dict[str, Any]:
    run = next(
        (
            row
            for row in repo.state.get("project_analysis_runs") or []
            if row.get("projectAnalysisRunId") == run_id
        ),
        None,
    )
    if not run:
        raise KeyError("PROJECT_ANALYSIS_RUN_NOT_FOUND")
    return run


def _dispatch_project_analysis_task(
    task_name: str, run_id: str, *, task_id: str | None = None
) -> dict[str, Any]:
    mode = task_dispatcher.dispatch_mode()
    task = globals()[task_name]
    if mode == "inline":
        return {"mode": mode, "taskId": None, "result": task.run(run_id)}
    if mode == "celery":
        result = task.apply_async(args=[run_id], task_id=task_id)
        return {"mode": mode, "taskId": result.id}
    return {"mode": mode, "taskId": None}


def _flush_project_analysis_failure(run_id: str, exc: Exception) -> None:
    """重试耗尽后把失败终态落库。

    执行库只在内存里把 run 标成 failed，异常会越过任务末尾的 flush_state()，
    DB 里的 run 永远停在中间相位，前端无限转圈（实测：PROJECT_REVIEW 模型名
    配错，三次 HTTP 400 后 run 卡在 queued）。
    只允许在重试耗尽的最后一次调用：中途落库会让下一次重试从终态起步、被
    相位校验挡住；而中途重试的内存污染无须处理——每次重试开头的 load_state()
    是全量重载，会丢弃未落库的失败标记。
    """
    try:
        run = _project_analysis_run(run_id)
        if str(run.get("phase") or "") not in PROJECT_ANALYSIS_TERMINAL_PHASES:
            advance_project_analysis_phase(
                repo.state,
                run,
                project_analysis_failure_phase(run),
                failedFromPhase=str(run.get("phase") or ""),
                errorCode=getattr(exc, "reason", None) or exc.__class__.__name__,
                errorMessage=str(exc),
            )
        flush_state()
    except Exception:
        logging.getLogger(__name__).exception("落库一键分析失败终态时再次失败 run=%s", run_id)


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})
def project_analysis_prepare(self, run_id: str) -> dict[str, Any]:
    try:
        return _project_analysis_prepare_inner(run_id)
    except Exception as exc:
        if int(self.request.retries or 0) >= 3:  # 与装饰器 max_retries 一致
            _flush_project_analysis_failure(run_id, exc)
        raise


def _project_analysis_skip_persisted_nodes(run: dict[str, Any]) -> None:
    """重试运行只补失败批：同一快照下已有节点结果的节点从批次方案里剔除。

    同 snapshotHash = 同输入，历史 advisory 结果照样在工作台可见，重放模型
    只是烧钱。剔空的批次删除并重排 index；被复用的结果 id 并入 derived。
    """
    snapshot_id = str(run.get("projectAnalysisSnapshotId") or "")
    if not snapshot_id or not run.get("batchPlan"):
        return
    # 只复用同一运行身份（同幂等键：快照 + 提示词版本 + 路由版本 + 实际模型）
    # 下的节点结果。只看快照会把上一个模型的结果当成本次结果——2026-09-02 切
    # DeepSeek→通义后第一次点按钮，28 个节点全部 allNodesReused，一次模型都没打。
    own_key = str(run.get("idempotencyKey") or "")
    key_by_run_id = {
        str(row.get("projectAnalysisRunId") or row.get("id") or ""): str(row.get("idempotencyKey") or "")
        for row in repo.state.get("project_analysis_runs") or []
    }
    done: dict[int, str] = {}
    for row in repo.state.get("review_runs") or []:
        if str(row.get("projectAnalysisSnapshotId") or "") != snapshot_id:
            continue
        parent_key = key_by_run_id.get(str(row.get("projectAnalysisRunId") or ""), "")
        if own_key and parent_key != own_key:
            continue
        done[int(row.get("nodeId") or 0)] = str(
            row.get("reviewRunId") or row.get("id") or ""
        )
    if not done:
        return
    remaining: list[dict[str, Any]] = []
    for batch in run.get("batchPlan") or []:
        kept = [int(n) for n in batch.get("nodeIds") or [] if int(n) not in done]
        if kept:
            remaining.append({**batch, "index": len(remaining), "nodeIds": kept})
    reused_ids = [run_id for _, run_id in sorted(done.items()) if run_id]
    existing = [str(item) for item in run.get("derivedReviewRunIds") or []]
    run["derivedReviewRunIds"] = existing + [
        item for item in reused_ids if item not in existing
    ]
    run["persistedNodeCount"] = len(run["derivedReviewRunIds"])
    run["reusedNodeIds"] = sorted(done)
    run["batchPlan"] = remaining
    run["batchCount"] = max(1, len(remaining))
    run["currentBatchIndex"] = 0


def _project_analysis_prepare_inner(run_id: str) -> dict[str, Any]:
    load_state()
    run = _project_analysis_run(run_id)
    if run.get("phase") == "preparing_snapshot":
        _project_analysis_skip_persisted_nodes(run)
        if run.get("reusedNodeIds") and not any(
            batch.get("nodeIds") for batch in run.get("batchPlan") or []
        ):
            # 所有节点都已有同快照结果（罕见：上次失败发生在最后一批落地之后、
            # 终态之前）。直接终态，事件留痕；相位校验不允许跳跃，走直写。
            run.update(
                {
                    "phase": "waiting_human_review",
                    "status": "waiting_human_review",
                    "finishedAt": server_time(),
                    "updatedAt": server_time(),
                    "revision": int(run.get("revision") or 0) + 1,
                }
            )
            append_project_analysis_event(
                repo.state,
                run,
                phase="waiting_human_review",
                details={"allNodesReused": True},
            )
            flush_state()
            return run
        advance_project_analysis_phase(
            repo.state,
            run,
            "building_prompt",
            preparedNodeCount=int(run.get("includedNodeCount") or 0),
        )
    if run.get("phase") == "building_prompt":
        advance_project_analysis_phase(
            repo.state,
            run,
            "queued",
            loadedFileCount=int(run.get("uniqueFileCount") or 0),
        )
    # 下一阶段由另一个 Celery 进程读取。必须先提交 queued 状态，否则任务可能先到达，
    # 从数据库读到 preparing_snapshot，随后把正常运行误判成非法阶段跳转。
    # queueTaskId 用确定性 id 在派发前写进 run：原来是派发后回填再落库第二次，
    # execute 首跳读到中间版本，落库撞 ConcurrentPersistenceError（实测必败重试）。
    queue_task_id = None
    if task_dispatcher.dispatch_mode() == "celery":
        queue_task_id = task_dispatcher.deterministic_task_id(
            "project-analysis-execute", run_id
        )
    run["queueTaskId"] = queue_task_id
    flush_state()
    dispatch = _dispatch_project_analysis_task(
        "project_analysis_execute_model", run_id, task_id=queue_task_id
    )
    if run.get("queueTaskId") != dispatch.get("taskId"):
        # inline/disabled 模式的 taskId 只能在派发后知道；这两种模式没有跨进程
        # 竞态，事后回填安全。
        run["queueTaskId"] = dispatch.get("taskId")
        flush_state()
    return run


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 2})
def project_analysis_execute_model(self, run_id: str) -> dict[str, Any]:
    load_state()
    try:
        run = execute_project_analysis_model(
            repo.state,
            run_id,
            client=build_qwen_runtime_client(LiteLLMClient),
            on_model_running=flush_state,
            # 流式期间每分钟只落这一行：收敛器看的是 lastHeartbeatAt，整份 flush 太重
            on_heartbeat=lambda current: flush_state_records({"project_analysis_runs": [current]}),
        )
    except Exception as exc:
        if int(self.request.retries or 0) >= 2:  # 与装饰器 max_retries 一致
            _flush_project_analysis_failure(run_id, exc)
        raise
    flush_state()
    _dispatch_project_analysis_task("project_analysis_validate_output", run_id)
    return run


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 2})
def project_analysis_validate_output(self, run_id: str) -> dict[str, Any]:
    try:
        return _project_analysis_validate_output_inner(run_id)
    except Exception as exc:
        if int(self.request.retries or 0) >= 2:  # 与装饰器 max_retries 一致
            _flush_project_analysis_failure(run_id, exc)
        raise


def _project_analysis_validate_output_inner(run_id: str) -> dict[str, Any]:
    load_state()
    run = _project_analysis_run(run_id)
    snapshot = next(
        row
        for row in repo.state.get("project_analysis_snapshots") or []
        if row.get("projectAnalysisSnapshotId") == run.get("projectAnalysisSnapshotId")
    )
    request = deepcopy(snapshot.get("request")) or build_project_analysis_request(
        repo.state, snapshot
    )
    # 多批运行：请求与期望节点集都按当前批切；单批与旧行为逐字节一致
    batch_node_ids = project_analysis_current_batch_node_ids(run)
    request = project_analysis_batch_scoped_request(run, request)
    request_payload = json.loads(request["messages"][1]["content"])
    try:
        validated = validate_project_analysis_output(
            str(run.get("rawModelOutput") or ""),
            snapshot,
            request_payload,
            expected_node_ids=batch_node_ids,
        )
    except ProjectAnalysisOutputError as exc:
        error_code = str(exc) or "LLM_OUTPUT_INVALID"
        # 输出校验失败大多是采样非确定性（temperature 0.1 仍会偶发漏写
        # schemaVersion——实测同一项目 R3/R4/R5 全过、R7 失败）。终态化之前
        # 自动重掷一次：清掉上次输出、相位拨回 queued 重走模型调用。
        # 只重掷一次——坏 prompt 无限重掷等于无限烧钱。
        if int(run.get("modelRerollCount") or 0) < 1:
            reroll_task_id = None
            if task_dispatcher.dispatch_mode() == "celery":
                reroll_task_id = task_dispatcher.deterministic_task_id(
                    "project-analysis-execute-reroll", run_id
                )
            run.update(
                {
                    "modelRerollCount": int(run.get("modelRerollCount") or 0) + 1,
                    "modelAttemptId": None,
                    "rawModelOutput": None,
                    "phase": "queued",
                    "status": "queued",
                    "queueTaskId": reroll_task_id,
                    "updatedAt": server_time(),
                    "revision": int(run.get("revision") or 0) + 1,
                }
            )
            append_project_analysis_event(
                repo.state, run, phase="queued", details={"rerollFrom": error_code}
            )
            flush_state()
            _dispatch_project_analysis_task(
                "project_analysis_execute_model", run_id, task_id=reroll_task_id
            )
            return run
        error_messages = {
            "LLM_OUTPUT_INVALID_JSON": "模型输出不是合法 JSON，未生成可供人工审查的结果。",
            "LLM_OUTPUT_INVALID_ENVELOPE": "模型输出结构不完整，未生成可供人工审查的结果。",
            "LLM_OUTPUT_SCHEMA_VERSION_MISMATCH": (
                "模型输出版本不匹配，未生成可供人工审查的结果。"
            ),
            "PROJECT_ANALYSIS_NODE_SET_MISMATCH": (
                "模型未返回全部目标节点，未生成可供人工审查的结果。"
            ),
        }
        advance_project_analysis_phase(
            repo.state,
            run,
            project_analysis_failure_phase(run),
            failedFromPhase="validating_output",
            errorCode=error_code,
            errorMessage=error_messages.get(
                error_code,
                "模型输出未通过结构和证据校验，未生成可供人工审查的结果。",
            ),
        )
        flush_state()
        return run
    accumulated = run.get("validatedOutput") if isinstance(run.get("validatedOutput"), dict) else {}
    merged_reviews = list(accumulated.get("nodeReviews") or []) + list(
        validated.get("nodeReviews") or []
    )
    run["validatedOutput"] = {**validated, "nodeReviews": merged_reviews}
    run["currentBatchValidated"] = validated
    finding_count = sum(
        len(review.get("findings") or []) for review in merged_reviews
    )
    advance_project_analysis_phase(
        repo.state,
        run,
        "persisting_results",
        totalFindingCount=finding_count,
        validatedFindingCount=finding_count,
    )
    flush_state()
    _dispatch_project_analysis_task("project_analysis_persist_results", run_id)
    return run


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})
def project_analysis_persist_results(self, run_id: str) -> dict[str, Any]:
    try:
        return _project_analysis_persist_results_inner(run_id)
    except Exception as exc:
        if int(self.request.retries or 0) >= 3:  # 与装饰器 max_retries 一致
            _flush_project_analysis_failure(run_id, exc)
        raise


def _project_analysis_persist_results_inner(run_id: str) -> dict[str, Any]:
    load_state()
    run = _project_analysis_run(run_id)
    # 逐批落地当前批的校验结果（persist 内部按稳定 id 幂等 + 累积合并 derived）。
    # 每批落完就持久：中途失败留下的是 partial_failure + 已产出节点可见，
    # 重试运行只补剩下的批。
    current_validated = (
        run.get("currentBatchValidated")
        if isinstance(run.get("currentBatchValidated"), dict)
        else run.get("validatedOutput") or {}
    )
    persist_project_analysis_node_results(repo.state, run, current_validated)
    next_index = int(run.get("currentBatchIndex") or 0) + 1
    if next_index < int(run.get("batchCount") or 1) and (run.get("batchPlan") or []):
        # 还有批次：相位拨回 queued 走下一批（相位校验不允许回退，走直写 + 事件，
        # 与重掷同一先例）；重掷计数按批清零，taskId 带批次序号保持确定性。
        next_task_id = None
        if task_dispatcher.dispatch_mode() == "celery":
            next_task_id = task_dispatcher.deterministic_task_id(
                f"project-analysis-execute-b{next_index}", run_id
            )
        run.update(
            {
                "currentBatchIndex": next_index,
                "modelAttemptId": None,
                "rawModelOutput": None,
                "currentBatchValidated": None,
                "modelRerollCount": 0,
                "phase": "queued",
                "status": "queued",
                "queueTaskId": next_task_id,
                "updatedAt": server_time(),
                "revision": int(run.get("revision") or 0) + 1,
            }
        )
        append_project_analysis_event(
            repo.state,
            run,
            phase="queued",
            details={"batchIndex": next_index, "batchCount": run.get("batchCount")},
        )
        flush_state()
        _dispatch_project_analysis_task(
            "project_analysis_execute_model", run_id, task_id=next_task_id
        )
        return run
    advance_project_analysis_phase(
        repo.state,
        run,
        "waiting_human_review",
        persistedNodeCount=int(run.get("persistedNodeCount") or 0),
    )
    flush_state()
    return run


# ---------------------------------------------------------------------------
# P12 F4：每周盲审抽样（celery beat，周一 08:00 服务器时区）。只抽样落盘，不改业务状态。
# ---------------------------------------------------------------------------
BLIND_REVIEW_STATE_KEYS = {"ai_runs", "review_opinions", "blind_review_tasks", "audit_logs"}


def blind_review_weekly_sample_enabled() -> bool:
    return str(os.getenv("AICHECK_BLIND_REVIEW_AUTO_SAMPLE", "1")).strip().lower() not in {"0", "false", "no", "off"}


def blind_review_alert_threshold() -> float:
    try:
        return float(os.getenv("AICHECK_RUBBER_STAMP_ALERT_THRESHOLD", "0.05"))
    except ValueError:
        return 0.05


def run_blind_review_weekly_sample(state: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """纯函数部分：抽样 + 指数 + 阈值判断，便于测试。"""
    from libs.feedback.blind_review import (
        DEFAULT_SAMPLE_RATIO,
        rubber_stamp_index,
        sample_blind_review_tasks,
    )

    try:
        ratio = float(os.getenv("AICHECK_BLIND_REVIEW_SAMPLE_RATIO", str(DEFAULT_SAMPLE_RATIO)))
    except ValueError:
        ratio = DEFAULT_SAMPLE_RATIO
    tasks = sample_blind_review_tasks(state, ratio=ratio, window_days=7, now=now, created_by="celery-beat")
    index = rubber_stamp_index(state)
    threshold = blind_review_alert_threshold()
    alert = index.get("value") is not None and int(index.get("sampleSize") or 0) >= 5 and float(index["value"]) < threshold
    return {"sampled": len(tasks), "batchId": tasks[0]["batchId"] if tasks else None, "rubberStampIndex": index, "alert": alert, "threshold": threshold}


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 2})
@pipeline_task_lock("blind-review-periodic", lambda _self: "blind_review_weekly_sample")
def blind_review_weekly_sample(self) -> dict[str, Any]:
    return _for_each_tenant(_blind_review_weekly_sample_one_tenant)


def _blind_review_weekly_sample_one_tenant() -> dict[str, Any]:
    if not blind_review_weekly_sample_enabled():
        return {"skipped": "disabled"}
    load_state(BLIND_REVIEW_STATE_KEYS)
    result = run_blind_review_weekly_sample(repo.state, now=datetime.now(UTC))
    if result["sampled"]:
        repo.add_audit("每周盲审抽样", "BlindReviewBatch", str(result["batchId"]))
    if result["alert"]:
        # 橡皮图章指数低于阈值：常规审查基本照抄 AI。
        # 只写审计日志与页面红条是不够的——没人会主动去翻审计日志，指标掉下去也没人知道。
        # 这里同时发一条站内信，走的是既有的 messages 通道（项目待办面板会显示）。
        index = result["rubberStampIndex"]
        repo.add_audit("橡皮图章指数低于阈值", "BlindReviewIndex", f"{index.get('value')}<{result['threshold']}")
        logging.getLogger(__name__).warning(
            "rubber-stamp index %s below threshold %s (sample=%s)",
            index.get("value"), result["threshold"], index.get("sampleSize"),
        )
        result["notified"] = notify_rubber_stamp_alert(repo.state, index, result["threshold"])
    flush_state({"blind_review_tasks", "audit_logs", "messages"}, selected_singleton_keys=set())
    return result


def notify_rubber_stamp_alert(state: dict[str, Any], index: dict[str, Any], threshold: float) -> list[str]:
    """给有盲审样本的项目各发一条站内信；返回发出的消息 id。

    收件范围按"这些盲审任务落在哪些项目"来定，而不是给所有项目群发——
    指数是按样本算的，只有出样本的项目才需要看这条。
    """
    tasks = [item for item in state.get("blind_review_tasks") or [] if isinstance(item, dict) and item.get("status") == "done"]
    project_ids = sorted({str(item.get("projectId")) for item in tasks if item.get("projectId")})
    if not project_ids:
        return []
    value = index.get("value")
    content = (
        f"本周盲审的橡皮图章指数为 {value:+.3f}（阈值 {threshold}，样本 {index.get('sampleSize')} 个）。"
        f"盲审差异率 {index.get('blindDivergence')}、常规差异率 {index.get('regularDivergence')}——"
        "两者接近说明常规审查基本照抄了 AI 结论，建议安排培训并调整结论卡展示。"
    )
    sent: list[str] = []
    state.setdefault("messages", [])
    for project_id in project_ids:
        message = {
            "id": f"MSG-RSI-{uuid4().hex[:8].upper()}",
            "title": "橡皮图章指数低于阈值",
            "content": content,
            "projectId": project_id,
            "targetType": "blind_review",
            "targetId": "rubber-stamp-index",
            "read": False,
            "createdAt": server_time(),
        }
        state["messages"].insert(0, message)
        sent.append(message["id"])
    return sent
