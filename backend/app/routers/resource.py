"""统一资源接口：查询、导出、登记和动作按模块 key 分派到领域服务。

固定路径端点（层位、跨模块增强）必须注册在 ``/{module}/{entry_id}`` 这类动态
路由之前，否则 "audit" 等路径段会被当作 entry_id 解析。

跨模块增强端点：
  GET /api/cross/chain/{module}/{entry_id}  — 全链路追溯
  GET /api/cross/summary/{module}           — 模块数据汇总
  GET /api/borehole/{bh_id}/chain           — 钻孔完整数据链路
  GET /api/report/{report_id}/completeness  — 报告完备度
  GET /api/equipment/readiness              — 设备就绪状态
  GET /api/quality/audit                    — 质量审计
"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.schemas import ActionPayload, ActionResult, EntryPayload, PageResult
from app.services import service_for
from app.services.borehole_record import BoreholeRecordService
from app.services.layer_receipt import LayerReceiptService
from app.services.lab_test import LabTestService
from app.services.survey_report import SurveyReportService
from app.services.equipment_calib import EquipmentCalibService
from app.services.quality_check import QualityCheckService

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


# ---- 送检层位 / 试验层位专用端点（固定路径，先于动态路由注册） ----

@router.get("/layer/consignment/{consignment_no}")
def submission_detail(consignment_no: str) -> dict[str, Any]:
    """送检详情：按送检号打开回执沿革、样品实物、关联试验与历史分层。"""
    return LayerReceiptService().submission_detail(consignment_no)


@router.get("/layer/receipt/{receipt_id}/history")
def receipt_history(receipt_id: int) -> dict[str, Any]:
    """历史送检凭据：打开回执当时划分版本、核准层界和取样深度。"""
    return LayerReceiptService().receipt_history(receipt_id)


@router.get("/lab/test/{test_id}/detail")
def lab_test_detail(test_id: int) -> dict[str, Any]:
    """室内试验详情：实际关联层位、层位依据回执、原始读数与同委托试验。"""
    return LabTestService().test_detail(test_id)


@router.get("/layer/sample/{sample_id}/context")
def sample_layer_context(sample_id: str) -> dict[str, Any]:
    """试验受理前的层位上下文：当前回执、复核中区间与按已核准层界的定位。"""
    service = LabTestService()
    context = service._resolve_receipt_context(sample_id)
    return {
        key: value for key, value in context.items()
        if key not in ("sample",)
    } | {"sample": context["sample"]}


# ---- 跨模块增强端点（固定路径，先于动态路由注册） ----

@router.get("/cross/chain/{module}/{entry_id}")
def cross_chain(module: str, entry_id: int) -> dict[str, Any]:
    """全链路追溯：从指定记录追溯到顶级的完整体链路。"""
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在")
    return service.validate_full_chain(entry)


@router.get("/cross/summary/{module}")
def cross_summary(
    module: str,
    entry_id: int | None = Query(default=None),
) -> dict[str, Any]:
    """模块跨模块数据汇总。"""
    service = require_service(module)
    return service.cross_chain_summary(entry_id)


@router.get("/borehole/{borehole_id}/chain")
def borehole_chain(borehole_id: str) -> dict[str, Any]:
    """钻孔完整数据链路查询。"""
    service = BoreholeRecordService()
    return service.query_borehole_with_chain(borehole_id)


@router.get("/report/{report_id}/completeness")
def report_completeness(report_id: int) -> dict[str, Any]:
    """报告完备度评估。"""
    service = SurveyReportService()
    return service.generate_report_summary(report_id)


@router.get("/equipment/readiness")
def equipment_readiness() -> dict[str, Any]:
    """设备就绪状态。"""
    service = EquipmentCalibService()
    return service.check_equipment_readiness()


@router.get("/quality/audit")
def quality_audit() -> dict[str, Any]:
    """全模块质量审计。"""
    service = QualityCheckService()
    return service.audit_all_modules()


# ---- 基础CRUD（动态路由，须在全部固定路径之后注册） ----

@router.get("/{module}", response_model=PageResult[dict])
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("﻿")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([
            "'" + str(value) if str(value or "").startswith(("=", "+", "-", "@")) else value
            for value in values
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload) -> ActionResult:
    service = require_service(module)
    entry, missing = service.create_entry(payload.values)
    if missing:
        return ActionResult(ok=False, message=f"缺少必填字段：{'、'.join(missing)}")
    return ActionResult(ok=True, message=f"{service.ENTITY}已登记", entry=entry)


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(module: str, entry_id: int, payload: ActionPayload) -> ActionResult:
    service = require_service(module)
    entry, message = service.run_action(
        entry_id, payload.action.strip(), payload.values
    )
    return ActionResult(ok=entry is not None, message=message, entry=entry)
