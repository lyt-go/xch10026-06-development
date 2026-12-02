"""土样采集领域服务：跨模块约束 — 取样前需钻孔已开孔，送检前需确认样品完整性。

送检联动（geotech-survey v3）：
  「送检登记」为每件土样分配（或沿用）送检号，并生成一条送检层位回执，把样品的
  取样深度与本孔已核准层界核对成层位依据。单件土样一次送检只能有一个合格本孔层位；
  邻孔同深度的层位不能顶用。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.layer_receipt import LayerReceiptService, parse_depth, version_label
from app.store import store


class SoilSampleService(BaseModuleService):
    MODULE = "soil_sample"
    ENTITY = "土样档案"
    OPERATION_TERM = "登记样品"
    ACTION_HOLD = None
    LIST_FIELDS = ["样品编号", "取样钻孔", "取样深度", "样品类型", "取样方法", "取样人", "取样日期", "备注说明"]
    REQUIRED_FIELDS = ["样品编号", "取样钻孔", "取样深度"]
    STATUS_ORDER = ["待取样", "已取样", "已送检", "检测完成"]
    ACTION_RULES = {"登记样品": "已取样", "送检登记": "已送检", "确认结果": "检测完成"}
    NEGATIVE_ACTIONS = []

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        """送检前必须确保对应钻孔已钻进（不再是待开孔状态）；
           确认结果前必须有对应的实验室试验记录。"""
        if action == "送检登记":
            bh_id = entry.get("取样钻孔", "")
            bh_rows = store.rows("borehole_record")
            bh = next((r for r in bh_rows if r.get("钻孔编号") == bh_id), None)
            if not bh:
                return f"cross_constraint_soil_sample_{bh_id}_borehole_not_found"
            if bh.get("status") == "待开孔":
                return f"cross_constraint_soil_sample_{bh_id}_borehole_not_started"
        if action == "确认结果":
            sample_id = entry.get("样品编号", "")
            lab_rows = store.rows("lab_test")
            lab = next((r for r in lab_rows if r.get("样品编号") == sample_id), None)
            if not lab:
                return f"cross_constraint_soil_sample_{sample_id}_no_lab_test"
        return None

    # ------------------------------------------------------------------
    # 动作
    # ------------------------------------------------------------------

    def _run_action(self, entry_id: int, action: str, values: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str]:
        found = store.find(self.MODULE, entry_id)
        if found is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        constraint_err = self._check_cross_constraint(found, action, target)
        if constraint_err:
            return None, constraint_err

        if action == "送检登记":
            message = self._register_consignment(found)
            return found, message

        found["status"] = target
        found["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        found["abnormal"] = action in self.NEGATIVE_ACTIONS
        self._propagate_status_change(found, action, target)
        return found, f"{self.ENTITY}已{action}"

    def _register_consignment(self, entry: dict[str, Any]) -> str:
        """送检登记：分配送检号并生成送检层位回执（待核对）。"""
        sample_id = str(entry.get("样品编号", ""))
        borehole_id = str(entry.get("取样钻孔", ""))

        # 同一委托（送检号）保持稳定：重复送检登记沿用原号，样品员仍从同一个送检号确认
        consignment_no = str(entry.get("送检号", "")).strip()
        if not consignment_no:
            existing = [
                r for r in store.rows("layer_receipt") if r.get("样品编号") == sample_id
            ]
            consignment_no = (
                existing[-1].get("送检号", "")
                if existing else f"SD-{sample_id}"
            )
            entry["送检号"] = consignment_no

        entry["status"] = "已送检"
        entry["pending"] = False
        entry["abnormal"] = False

        receipt_service = LayerReceiptService()
        depth = parse_depth(entry.get("取样深度"))
        layer, version = (
            receipt_service.layer_at_depth(borehole_id, depth)
            if depth is not None else (None, None)
        )

        # 回执与试验模块挂入当前事务，联动写入随送检登记一起提交
        with store.edit("layer_receipt", "lab_test"):
            # 已经有同送检号有效回执时不重复生成（单件一次送检只有一个合格本孔层位）
            if receipt_service.active_receipts(consignment_no):
                self._propagate_lab_status(sample_id)
                return f"送检登记完成，送检号 {consignment_no}，沿用既有层位回执"

            if layer is None or version is None:
                # 层界待复核、暂无法定位本孔层位：先登记送检，回执留待第一层确认后补登
                self._propagate_lab_status(sample_id)
                return (
                    f"送检登记完成，送检号 {consignment_no}；当前层界待复核，"
                    f"样品 {sample_id} 层位回执待核准确认后补登"
                )

            receipt_rows = store.rows("layer_receipt")
            receipt = {
                "id": max((int(r.get("id", 0)) for r in receipt_rows), default=0) + 1,
                "送检号": consignment_no,
                "样品编号": sample_id,
                "取样钻孔": borehole_id,
                "取样深度": entry.get("取样深度"),
                "层序编号": layer.get("层序编号"),
                "层位名称": layer.get("岩土名称", ""),
                "分层范围": version.get("分层范围", ""),
                "层界版本": version_label(version),
                "核准层界": version.get("层底深度", ""),
                "核对人": entry.get("取样人", ""),
                "核对日期": "",
                "冲突区间": "",
                "备注说明": "送检登记自动生成，待样品员核对确认",
                "深度核对一致": True,
                "关联试验编号": [
                    t.get("试验编号")
                    for t in store.rows("lab_test") if t.get("样品编号") == sample_id
                ],
                "status": "待核对",
                "pending": True,
                "abnormal": False,
            }
            receipt_rows.append(receipt)
            self._propagate_lab_status(sample_id)
        return (
            f"送检登记完成，送检号 {consignment_no}，层位回执 #{receipt['id']} 待核对"
            f"（按当前核准层界初判{layer.get('层序编号')}）"
        )

    def _propagate_lab_status(self, sample_id: str) -> None:
        lab_rows = store.rows("lab_test")
        for lab in lab_rows:
            if lab.get("样品编号") == sample_id and lab.get("status") not in ("已报告", "试验中"):
                lab["status"] = "待试验"
                lab["pending"] = True
                lab["abnormal"] = False

    def _propagate_status_change(
        self, entry: dict[str, Any], action: str, target: str
    ) -> None:
        """送检登记时，将关联的实验室试验推进为"待试验"。"""
        if action == "送检登记":
            self._propagate_lab_status(str(entry.get("样品编号", "")))

    def get_samples_by_borehole(self, borehole_id: str) -> list[dict[str, Any]]:
        """按钻孔获取土样清单（供试验选择引用）。"""
        rows = store.rows(self.MODULE)
        return [
            r for r in rows
            if r.get("取样钻孔") == borehole_id and r.get("status") != "待取样"
        ]
