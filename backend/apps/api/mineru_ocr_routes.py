from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import json
import mimetypes
import re
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Request

from libs.contracts import errors
from libs.contracts.errors import BusinessErrorCode
from libs.contracts.responses import fail, ok
from libs.db.repository import flush_state_records, load_state, repo
from libs.integrations import task_dispatcher
from libs.integrations.storage import object_storage
from libs.ocr_failover import FALLBACK_MESSAGES

router = APIRouter(tags=["MinerU OCR"])

MAX_UPLOAD_BYTES = 200 * 1024 * 1024
_SUPPORTED_EXTENSIONS = {
    ".pdf",
    ".doc",
    ".docx",
    ".ppt",
    ".pptx",
    ".png",
    ".jpg",
    ".jpeg",
}
_OPTION_NAMES = ("language", "pageRanges", "noCache", "cacheTolerance")


class MinerUApiError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        error: BusinessErrorCode = errors.VALIDATION_ERROR,
    ) -> None:
        super().__init__(message)
        self.error = error


@router.post("/internal/ocr/mineru/tasks")
def create_mineru_task(
    request: Request,
    payload: dict[str, Any],
):
    try:
        source = validate_mineru_task_payload(payload)
        if scope_error := mineru_document_scope_error(request, source):
            return scope_error
    except MinerUApiError as exc:
        return fail(exc.error, request, message=str(exc))
    from apps.api.routes import idempotent

    return idempotent(
        request,
        request.headers.get("Idempotency-Key"),
        lambda: queue_mineru_job(request, source),
        fingerprint_source=source,
    )


@router.post("/internal/ocr/mineru/tasks/upload")
async def upload_mineru_task(request: Request):
    try:
        metadata = decode_upload_metadata(
            request.headers.get("X-AICheck-Ocr-Metadata-B64")
        )
        source = validate_mineru_task_payload(
            {
                **metadata,
                "storageKey": (
                    "minio://ocr-artifacts/pipelines/mineru/uploads/"
                    f"pending/{metadata.get('fileName') or ''}"
                ),
            },
            allow_managed_upload=True,
        )
        if scope_error := mineru_document_scope_error(request, source):
            return scope_error
        body = await limited_request_body(request, limit=MAX_UPLOAD_BYTES)
    except MinerUApiError as exc:
        return fail(exc.error, request, message=str(exc))
    from apps.api.routes import idempotent

    def producer():
        try:
            storage_key = store_mineru_upload(body, metadata)
        except MinerUApiError as exc:
            return fail(exc.error, request, message=str(exc))
        managed_source = {**source, "storageKey": storage_key}
        return queue_mineru_job(request, managed_source)

    return idempotent(
        request,
        request.headers.get("Idempotency-Key"),
        producer,
        fingerprint_source={
            "metadata": source,
            "bodySha256": hashlib.sha256(body).hexdigest(),
        },
    )


def queue_mineru_job(
    request: Request,
    source: dict[str, Any],
):
    job = create_mineru_job_record(source)
    stamp_mineru_job_actor(job, request)
    flush_state_records({"ocr_jobs": [job]})
    dispatch = task_dispatcher.dispatch_mineru_ocr(str(job["id"]))
    if not dispatch.get("taskId") and dispatch.get("mode") not in {"inline", "postgres"}:
        repo.update_ocr_job_record(
            job,
            status="failed",
            stage="dispatch",
            progress=100,
            diagnostics=[
                {
                    "code": "MINERU_DISPATCH_UNAVAILABLE",
                    "level": "error",
                    "retryable": True,
                }
            ],
        )
    else:
        job["dispatchTaskId"] = dispatch.get("taskId")
        job["dispatchMode"] = dispatch.get("mode")
    flush_state_records({"ocr_jobs": [job]})
    return ok(public_mineru_job(job, dispatch=dispatch), request)


@router.get("/internal/ocr/mineru/tasks/{job_id}")
def get_mineru_task(request: Request, job_id: str):
    load_state({"ocr_jobs", "ocr_parse_results"})
    job = repo.find_one("ocr_jobs", job_id)
    if not job or job.get("provider") != "mineru":
        return fail(
            errors.NOT_FOUND,
            request,
            message="MinerU OCR Job 不存在。",
        )
    if access_error := mineru_job_access_error(request, job):
        return access_error
    return ok(public_mineru_job(job), request)


def request_actor(request: Request) -> tuple[str | None, str | None]:
    from libs.security.data_service_test_mode import ACTOR, allows
    if allows(request.method, request.url.path):
        return ACTOR, "internal_test"
    claims = getattr(request.state, "auth", None) or {}
    actor_id = str(
        claims.get("sub")
        or claims.get("userId")
        or request.headers.get("X-User-Id")
        or ""
    ).strip()
    role = str(
        claims.get("role")
        or request.headers.get("X-Role")
        or ""
    ).strip()
    return actor_id or None, role or None


def stamp_mineru_job_actor(
    job: dict[str, Any],
    request: Request,
) -> None:
    actor_id, role = request_actor(request)
    job["requestedBy"] = actor_id or "system"
    job["requestedByRole"] = role or "system"


def mineru_document_scope_error(
    request: Request,
    source: dict[str, Any],
):
    document_id = str(source.get("documentId") or "")
    if not document_id:
        return None
    document = repo.find_one("documents", document_id)
    if not document:
        return fail(errors.NOT_FOUND, request)
    from apps.api.routes import scope_error_for_record

    return scope_error_for_record(request, document)


def mineru_job_access_error(
    request: Request,
    job: dict[str, Any],
):
    from libs.security.data_service_test_mode import ACTOR, allows
    if allows(request.method, request.url.path) and (job.get("requestedBy") != ACTOR or job.get("documentId")):
        return fail(errors.FORBIDDEN, request, message="免登录测试仅可读取共享测试身份的独立任务。")
    document_id = str(job.get("documentId") or "")
    if document_id:
        return mineru_document_scope_error(request, job)
    requested_by = str(job.get("requestedBy") or "")
    if not requested_by or requested_by == "system":
        return None
    actor_id, role = request_actor(request)
    if role == "admin" or actor_id == requested_by:
        return None
    return fail(
        errors.FORBIDDEN,
        request,
        message="无权查看该 MinerU OCR Job。",
    )


def validate_mineru_task_payload(
    payload: dict[str, Any],
    *,
    allow_managed_upload: bool = False,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise MinerUApiError("请求体必须是 JSON 对象。")
    url = str(payload.get("url") or "").strip()
    storage_key = str(payload.get("storageKey") or "").strip()
    if bool(url) == bool(storage_key):
        raise MinerUApiError("必须且只能提供 url 或 storageKey。")
    forbidden_model_keys = {
        "model",
        "modelVersion",
        "model_version",
    }
    nested_options = payload.get("options")
    if nested_options is not None and not isinstance(nested_options, dict):
        raise MinerUApiError("options 必须是对象。")
    nested_options = nested_options or {}
    if forbidden_model_keys.intersection(payload) or forbidden_model_keys.intersection(
        nested_options
    ):
        raise MinerUApiError("MinerU 模型固定为 vlm，不能覆盖。")
    file_name = str(payload.get("fileName") or "").strip()
    if not file_name:
        source_path = urlsplit(url or storage_key).path
        file_name = Path(source_path).name
    _validate_file_name(file_name)
    if url:
        validate_public_https_url(url)
        _validate_source_extension(url, file_name)
    else:
        parsed_storage = urlsplit(storage_key)
        if parsed_storage.scheme != "minio":
            raise MinerUApiError("storageKey 必须使用 minio://。")
        _validate_source_extension(storage_key, file_name)
    options: dict[str, Any] = {}
    for key in _OPTION_NAMES:
        value = (
            payload[key]
            if key in payload
            else nested_options.get(key)
        )
        if value is not None:
            options[key] = value
    _validate_options(options)
    document_id = str(payload.get("documentId") or "").strip()
    version_id = str(
        payload.get("documentVersionId")
        or payload.get("versionId")
        or ""
    ).strip()
    if bool(document_id) != bool(version_id):
        raise MinerUApiError(
            "documentId 与 documentVersionId 必须同时提供。"
        )
    if document_id and (url or allow_managed_upload):
        raise MinerUApiError(
            "公网 URL 或原始上传任务不能直接覆盖已绑定文档；"
            "请使用与文档版本完全一致的 storageKey。"
        )
    if document_id:
        document = repo.find_one("documents", document_id)
        version = repo.find_one("versions", version_id)
        if (
            not document
            or not version
            or str(version.get("documentId") or "") != document_id
        ):
            raise MinerUApiError("文档绑定不存在。")
        if (
            storage_key
            and not allow_managed_upload
            and str(version.get("storageKey") or "") != storage_key
        ):
            raise MinerUApiError(
                "storageKey 必须与绑定的文档版本完全一致。"
            )
    elif storage_key and not allow_managed_upload:
        raise MinerUApiError(
            "直接使用 storageKey 时必须绑定 documentId 与 documentVersionId。"
        )
    return {
        "url": url or None,
        "storageKey": storage_key or url,
        "fileName": file_name,
        "profileId": str(payload.get("profileId") or "").strip() or None,
        "documentType": (
            str(payload.get("documentType") or "").strip() or None
        ),
        "documentId": document_id,
        "documentVersionId": version_id,
        "options": options,
    }


def create_mineru_job_record(source: dict[str, Any]) -> dict[str, Any]:
    return repo.create_ocr_job_record(
        document_id=str(source.get("documentId") or ""),
        version_id=str(source.get("documentVersionId") or ""),
        storage_key=str(source.get("storageKey") or ""),
        storage_bucket=str(source.get("storageBucket") or "documents"),
        file_name=str(source.get("fileName") or ""),
        profile_id=source.get("profileId"),
        document_type=source.get("documentType"),
        provider="mineru",
        source_url=source.get("url"),
        options=source.get("options") or {},
    )


def public_mineru_job(
    job: dict[str, Any],
    *,
    dispatch: dict[str, Any] | None = None,
) -> dict[str, Any]:
    safe_dispatch = None
    if dispatch is not None:
        safe_dispatch = {
            key: dispatch.get(key)
            for key in (
                "mode",
                "taskId",
                "queue",
                "priority",
                "statusReason",
            )
            if dispatch.get(key) is not None
        }
    result = {
        "jobId": job.get("id"),
        "status": job.get("status"),
        "stage": job.get("stage"),
        "progress": int(job.get("progress") or 0),
        "provider": job.get("activeProvider") or "mineru",
        "requestedProvider": "mineru",
        "fallback": job.get("fallback"),
        "pageProgress": job.get("pageProgress") or {},
        "model": job.get("activeModel") or "vlm",
        "sourceType": job.get("sourceType"),
        "fileName": job.get("fileName"),
        "profileId": job.get("profileId"),
        "documentType": job.get("documentType"),
        "documentId": job.get("documentId") or None,
        "documentVersionId": job.get("documentVersionId") or None,
        "providerTaskId": job.get("providerTaskId") if job.get("activeProvider") != "qwen" else None,
        "providerRequestIds": job.get("providerRequestIds") or [],
        "providerTaskType": job.get("providerTaskType") if job.get("activeProvider") != "qwen" else None,
        "providerProgress": ({"state": job.get("stage"), **(job.get("pageProgress") or {})} if job.get("activeProvider") == "qwen" else job.get("providerProgress") or {}),
        "parseResultId": job.get("parseResultId"),
        "resultSummary": job.get("resultSummary") or {},
        "artifactReferences": job.get("artifactReferences") or {},
        "diagnostics": job.get("diagnostics") or [],
        "createdAt": job.get("createdAt"),
        "updatedAt": job.get("updatedAt"),
        "finishedAt": job.get("finishedAt"),
        "pollUrl": f"/internal/ocr/mineru/tasks/{job.get('id')}",
    }
    if safe_dispatch is not None:
        result["dispatch"] = safe_dispatch
    # Give remote AI clients a truthful next action instead of a stalled 20%.
    state = (job.get("providerProgress") or {}).get("state")
    active = job.get("status") in {"queued", "running"}
    if active and job.get("activeProvider") == "qwen":
        cause = FALLBACK_MESSAGES.get(str((job.get("fallback") or {}).get("reason") or ""), "MinerU 未能完成")
        result["statusMessage"] = f"{cause}，已切换千问识别。"
        result["recommendedPollSeconds"] = 10
        result["nextAction"] = "poll_existing_job"
    elif active and state == "pending":
        result["statusMessage"] = "MinerU 供应商排队中，服务器将继续查询原批次；请勿重复上传。"
        result["recommendedPollSeconds"] = 60
        result["nextAction"] = "poll_existing_job"
    elif active and job.get("stage") == "waiting_provider":
        result["statusMessage"] = "本轮等待超时，已安排接续原批次，尚未取得识别结果。"
        result["recommendedPollSeconds"] = 60
        result["nextAction"] = "poll_existing_job"
    elif active and state in {"running", "converting"}:
        result["statusMessage"] = "MinerU 正在处理文件。"
        result["recommendedPollSeconds"] = 15
        result["nextAction"] = "poll_existing_job"
    return result


def decode_upload_metadata(value: str | None) -> dict[str, Any]:
    if not value or len(value) > 24 * 1024:
        raise MinerUApiError("上传元数据缺失或过大。")
    try:
        encoded = value.encode("ascii")
        padding = b"=" * ((4 - len(encoded) % 4) % 4)
        raw = base64.b64decode(
            encoded + padding,
            altchars=b"-_",
            validate=True,
        )
        metadata = json.loads(raw.decode("utf-8"))
    except (
        UnicodeEncodeError,
        binascii.Error,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
    ) as exc:
        raise MinerUApiError("上传元数据格式无效。") from exc
    if not isinstance(metadata, dict):
        raise MinerUApiError("上传元数据必须是 JSON 对象。")
    if any(key in metadata for key in ("url", "storageKey")):
        raise MinerUApiError("上传元数据不能自行指定来源。")
    return metadata


async def limited_request_body(
    request: Request,
    *,
    limit: int,
) -> bytes:
    content_length = request.headers.get("Content-Length")
    if content_length:
        try:
            if int(content_length) > limit:
                raise MinerUApiError(
                    "上传文件超过 200MB 限制。",
                    error=errors.FILE_TOO_LARGE,
                )
        except ValueError as exc:
            raise MinerUApiError("Content-Length 无效。") from exc
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise MinerUApiError(
                "上传文件超过 200MB 限制。",
                error=errors.FILE_TOO_LARGE,
            )
        chunks.append(chunk)
    if total == 0:
        raise MinerUApiError("上传文件不能为空。")
    return b"".join(chunks)


def store_mineru_upload(
    body: bytes,
    metadata: dict[str, Any],
) -> str:
    file_name = str(metadata.get("fileName") or "").strip()
    _validate_file_name(file_name)
    content_type = (
        mimetypes.guess_type(file_name)[0]
        or "application/octet-stream"
    )
    object_name = (
        f"pipelines/mineru/uploads/{uuid4().hex}/{file_name}"
    )
    try:
        storage_key = object_storage.put_bytes(
            "ocr-artifacts",
            object_name,
            body,
            content_type=content_type,
        )
    except Exception as exc:
        raise MinerUApiError(
            "MinerU 上传暂不可用。",
            error=errors.OBJECT_STORAGE_REQUIRED,
        ) from exc
    if not storage_key:
        raise MinerUApiError(
            "MinerU 上传暂不可用。",
            error=errors.OBJECT_STORAGE_REQUIRED,
        )
    return storage_key


def validate_public_https_url(value: str) -> None:
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise MinerUApiError("url 格式无效。") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise MinerUApiError(
            "url 必须是无查询参数的公网 HTTPS 地址。"
        )
    try:
        addresses = socket.getaddrinfo(
            parsed.hostname,
            parsed.port or 443,
            type=socket.SOCK_STREAM,
        )
    except OSError as exc:
        raise MinerUApiError("url 域名无法解析。") from exc
    resolved = {
        str(address[4][0])
        for address in addresses
        if address and len(address) >= 5 and address[4]
    }
    if not resolved:
        raise MinerUApiError("url 域名无法解析。")
    for address in resolved:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise MinerUApiError("url 域名解析结果无效。") from exc
        if not ip.is_global:
            raise MinerUApiError("url 必须解析到公网地址。")


def _validate_file_name(file_name: str) -> None:
    if (
        not file_name
        or len(file_name) > 255
        or Path(file_name).name != file_name
        or "/" in file_name
        or "\\" in file_name
    ):
        raise MinerUApiError("fileName 格式无效。")
    if Path(file_name).suffix.lower() not in _SUPPORTED_EXTENSIONS:
        raise MinerUApiError(
            "MinerU 不支持该文件类型。",
            error=errors.UNSUPPORTED_FILE_TYPE,
        )


def _validate_source_extension(source: str, file_name: str) -> None:
    source_suffix = Path(urlsplit(source).path).suffix.lower()
    file_suffix = Path(file_name).suffix.lower()
    if source_suffix and (
        source_suffix not in _SUPPORTED_EXTENSIONS
        or source_suffix != file_suffix
    ):
        raise MinerUApiError(
            "来源文件类型与 fileName 不一致或不受支持。",
            error=errors.UNSUPPORTED_FILE_TYPE,
        )


def _validate_options(options: dict[str, Any]) -> None:
    language = options.get("language")
    if language is not None and (
        not isinstance(language, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", language)
    ):
        raise MinerUApiError("language 格式无效。")
    page_ranges = options.get("pageRanges")
    if page_ranges is not None:
        if not isinstance(page_ranges, str) or not page_ranges.strip():
            raise MinerUApiError("pageRanges 格式无效。")
        selected_pages: set[int] = set()
        for token in page_ranges.split(","):
            token = token.strip()
            match = re.fullmatch(r"([1-9]\d*)(?:-([1-9]\d*))?", token)
            if not match:
                raise MinerUApiError("pageRanges 格式无效。")
            start = int(match.group(1))
            end = int(match.group(2) or start)
            if end < start or end > 100_000:
                raise MinerUApiError("pageRanges 格式无效。")
            selected_pages.update(range(start, end + 1))
            if len(selected_pages) > 200:
                raise MinerUApiError("pageRanges 最多选择 200 页。")
    no_cache = options.get("noCache")
    if no_cache is not None and not isinstance(no_cache, bool):
        raise MinerUApiError("noCache 必须是布尔值。")
    tolerance = options.get("cacheTolerance")
    if tolerance is not None and (
        isinstance(tolerance, bool)
        or not isinstance(tolerance, (int, float))
        or float(tolerance) < 0
    ):
        raise MinerUApiError("cacheTolerance 必须是非负数。")


@router.get("/internal/ocr/mineru/tasks/{job_id}/result")
def get_mineru_task_result(request: Request, job_id: str, pageNo: int | None = None):
    """Owned, projectless normalized OCR data; no business conclusion or storage secrets."""
    load_state({"ocr_jobs", "ocr_parse_results"})
    job = repo.find_one("ocr_jobs", job_id)
    if not job or job.get("provider") != "mineru":
        return fail(errors.NOT_FOUND, request, message="MinerU OCR Job 不存在。")
    if access_error := mineru_job_access_error(request, job):
        return access_error
    if not request_actor(request)[0]:
        return fail(errors.AUTH_REQUIRED, request, http_status=401)
    parsed = next((row for row in repo.state.get("ocr_parse_results", [])
                   if job.get("parseResultId") and (row.get("id") or row.get("parseResultId")) == job["parseResultId"]), None)
    if not parsed:
        return ok({"jobId": job_id, "status": job.get("status"), "resultAvailable": False}, request)
    pages = parsed.get("pages") or []
    page_count = max([int(p.get("pageNo") or 0) for p in pages] or [0])
    if pageNo is not None and (pageNo < 1 or pageNo > page_count):
        return fail(errors.VALIDATION_ERROR, request, message="pageNo 超出可定位的原件页码范围。", http_status=400)
    from libs.data_service_ocr_result import project_ocr_result
    content = project_ocr_result(parsed, page_no=pageNo)
    return ok({"jobId": job_id, "status": job.get("status"), "resultAvailable": True,
               "pageCount": page_count, **content}, request)


# 施工方、无损检测、建设方不看识别过程数据（审查过程数据只给审查方）
OCR_RESULT_READER_ROLES = {"inspection", "admin", "test"}


@router.get("/projects/{project_id}/documents/{document_id}/versions/{version_id}/ocr-result")
def get_document_version_ocr_result(request: Request, project_id: str, document_id: str, version_id: str):
    """平台上这份资料这一版已有的识别结果——审查读的就是这一份。

    节点审计 skill 原来把服务器上已经识别过的原件再上传一遍、再跑一次 MinerU（服务器又多存一份原件、
    要等十几分钟、轮询整表加载），现在先来这里取；返回里的 reusable 说明能不能直接用（只认 MinerU、千问兜底）。
    只给监检和管理员：识别结果是审查过程数据。按项目取行，不整表加载 ocr_parse_results。"""
    from apps.api.routes import document_read_scope_error, effective_role_for_request
    from libs.data_service_ocr_result import (
        document_version_ocr_payload,
        latest_version_parse_result,
    )

    role, identity_error = effective_role_for_request(request)
    if identity_error:
        return identity_error
    if str(role or "") not in OCR_RESULT_READER_ROLES:
        return fail(errors.FORBIDDEN, request, message="只有监检人员和管理员能读取资料识别结果。")
    if scope_error := document_read_scope_error(request, project_id, document_id):
        return scope_error
    view = repo.project_document_read_view(project_id)
    if view is repo:  # 没接 PostgreSQL（本机 SQLite、内存演示）：按需补载这两张表
        load_state({"versions", "ocr_parse_results"})
    version = view.find_one("versions", version_id)
    if not version or str(version.get("documentId") or "") != document_id:
        return fail(errors.NOT_FOUND, request, message="资料版本不存在。")
    parsed = latest_version_parse_result(view.state.get("ocr_parse_results", []), version_id)
    return ok(document_version_ocr_payload(parsed, document_id=document_id, document_version_id=version_id), request)
