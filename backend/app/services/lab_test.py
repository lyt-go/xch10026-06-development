"""室内试验领域服务：跨模块约束 — 试验必须以已送检样品为前提，设备状态须有效。

层位管控（geotech-survey v3）：
  室内试验按送检层位受理。层界更正复核期间，送检层位与新分层可能冲突，此时
  「开始试验」支持两种受理方式（由 payload.values 携带）：
    - 先开机（开机方式=先开机存读数）：允许对已核验封样开机，记录实际样品和
      独立的「层位待确认」状态，保存含水率原始读数；该读数不形成正式分层结果；
    - 暂不拆样（开机方式=保持封样等待）：保留同一委托和待核原因，动作被驳回、
      封样状态不变，等第一层回执确认后再开。
  层界已复核核准、样品员尚未更新送检时，试验员仍用原送检号从本接口提交：
  系统定位原送检及须核对区间，按当前回执状态决定能否实际拆样。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.layer_receipt import LayerReceiptService, parse_depth
from app.store import store


class LabTestService(BaseModuleService):
    MODULE = "lab_test"
    ENTITY = "试验记录"
    OPERATION_TERM = "开始试验"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "试验编号", "样品编号", "试验项目", "试验方法", "试验结果", "试验人",
        "试验日期", "送检号", "关联层序编号", "层位状态", "待核原因", "备注说明",
    ]
    REQUIRED_FIELDS = ["试验编号", "样品编号", "试验项目"]
    STATUS_ORDER = ["待试验", "试验中", "已报告", "需重做"]
    ACTION_RULES = {"开始试验": "试验中", "提交报告": "已报告", "申请重做": "需重做"}
    NEGATIVE_ACTIONS = []

    def __init__(self) -> None:
        self.receipts = LayerReceiptService()

    # ------------------------------------------------------------------
    # 层位受理判断
    # ------------------------------------------------------------------

    def _resolve_receipt_context(
        self, sample_id: str, consignment_no: str | None = None
    ) -> dict[str, Any]:
        """汇总样品当前的层位受理上下文。

        回执按试验所属送检号匹配：不同委托不能互相沿用层位依据；未指定送检号时
        取样品最新一条回执。
        """
        sample = self.receipts.find_sample(sample_id)
        context: dict[str, Any] = {
            "sample": sample,
            "receipt": None,
            "receipt_status": None,
            "under_review": False,
            "review_interval": None,
            "depth_in_review_interval": False,
            "current_layer": None,
            "current_version": None,
        }
        if not sample:
            return context
        borehole_id = str(sample.get("取样钻孔", ""))
        depth = parse_depth(sample.get("取样深度"))

        layers = self.receipts.find_borehole_layers(borehole_id)
        context["under_review"] = any(
            v.get("核准状态") == "复核中"
            for layer in layers for v in layer.get("层界版本", [])
        )
        for layer in layers:
            for version in layer.get("层界版本", []):
                if version.get("核准状态") == "复核中":
                    previous_bottom = version.get("原层底深度")
                    new_bottom = version.get("层底深度")
                    context["review_interval"] = {
                        "层序编号": layer.get("层序编号"),
                        "原层底深度": previous_bottom,
                        "拟更正层底深度": new_bottom,
                        "须核对区间": self._interval_text(previous_bottom, new_bottom),
                    }
                    if depth is not None:
                        lo = parse_depth(previous_bottom)
                        hi = parse_depth(new_bottom)
                        if lo is not None and hi is not None:
                            lo, hi = sorted((lo, hi))
                            context["depth_in_review_interval"] = lo < depth <= hi

        if depth is not None:
            hit_layer, hit_version = self.receipts.layer_at_depth(borehole_id, depth)
            context["current_layer"] = hit_layer
            context["current_version"] = hit_version

        sample_receipts = [
            r for r in store.rows("layer_receipt") if r.get("样品编号") == sample_id
        ]
        if consignment_no:
            matched = [r for r in sample_receipts if r.get("送检号") == consignment_no]
            receipt = matched[-1] if matched else None
        else:
            receipt = sample_receipts[-1] if sample_receipts else None
        context["receipt"] = receipt
        context["receipt_status"] = receipt.get("status") if receipt else None
        return context

    @staticmethod
    def _interval_text(old_bottom: Any, new_bottom: Any) -> str:
        try:
            lo, hi = sorted((float(old_bottom), float(new_bottom)))
            return f"{lo}–{hi}米"
        except (TypeError, ValueError):
            return f"{old_bottom}–{new_bottom}米"

    def _check_start_permission(
        self, entry: dict[str, Any], values: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """返回 (受理决定, 层位上下文)。受理决定：

        - ``CONFIRMED``       层位依据已确认，可实际拆样开机；
        - ``PENDING_LAYER``   层位待确认，但允许先开机保存原始读数；
        - ``HOLD_SEALED``     保持封样等待（附待核原因）；
        - 其它字符串          阻断性错误码。
        """
        sample_id = str(entry.get("样品编号", ""))
        context = self._resolve_receipt_context(
            sample_id, str(entry.get("送检号", "")).strip() or None
        )
        sample = context["sample"]
        if not sample:
            return f"cross_constraint_lab_test_{sample_id}_sample_not_found", context
        if sample.get("status") not in ("已送检", "检测完成"):
            return f"cross_constraint_lab_test_{sample_id}_sample_not_sent", context

        equip_rows = store.rows("equipment_calib")
        valid_equip = any(
            r.get("status") == "已标定" and not r.get("abnormal") for r in equip_rows
        )
        if not valid_equip and equip_rows:
            return "cross_constraint_lab_test_no_valid_equipment", context

        # 邻孔同深度不能顶用：若入口显式指定回执，必须属于该样品本孔
        receipt_id = values.get("层位回执编号")
        if receipt_id not in (None, ""):
            receipt = store.find("layer_receipt", int(receipt_id))
            if not receipt or receipt.get("样品编号") != sample_id:
                return (
                    f"cross_constraint_lab_test_{sample_id}_receipt_not_owned"
                    f"_{receipt_id}"
                ), context
            if receipt.get("取样钻孔") != sample.get("取样钻孔"):
                return (
                    f"cross_constraint_lab_test_{sample_id}_receipt_other_borehole"
                ), context

        receipt_status = context["receipt_status"]
        affected = (
            context["depth_in_review_interval"]
            or receipt_status in ("层位冲突", "待核对")
            or (receipt_status is None and context["under_review"])
        )

        # 层位依据成立且本件不受层界更正影响：正常拆样受理
        # （7.0m 对照样等不在须核对区间的样品走这里，不被误拦）
        if receipt_status == "已确认" and not affected:
            return "CONFIRMED", context

        # 本件受层界更正影响 / 回执待核对：层位待确认，按开机方式分流
        mode = str(values.get("开机方式", "")).strip()
        if mode == "保持封样等待":
            reason = str(values.get("待核原因", "")).strip() or (
                f"层界待样品员核对（须核对区间："
                f"{(context.get('review_interval') or {}).get('须核对区间', '待定位')}），"
                "保持封样等待第一层回执确认"
            )
            entry["待核原因"] = reason
            return "HOLD_SEALED", context

        if mode == "先开机存读数":
            return "PENDING_LAYER", context

        reason = (
            "送检层位与复核分层存在冲突或尚未核对，未声明开机方式；"
            "请选择「先开机存读数」或「保持封样等待」"
        )
        entry["待核原因"] = reason
        return "HOLD_SEALED", context

    @staticmethod
    def _hold_reason(context: dict[str, Any]) -> str:
        interval = context.get("review_interval") or {}
        return (
            f"层界待样品员核对（须核对区间：{interval.get('须核对区间', '待定位')}），"
            "保持封样等待第一层回执确认"
        )

    # ------------------------------------------------------------------
    # 动作
    # ------------------------------------------------------------------

    def run_action(
        self, entry_id: int, action: str, values: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        with store.edit(self.MODULE):
            return self._run_action(entry_id, action, values or {})

    def _run_action(
        self, entry_id: int, action: str, values: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        values = values or {}
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "开始试验":
            return self._start_test(entry, values)
        if action == "提交报告":
            # 允许动作直接携带试验结果（受理同一委托继续时录入）
            for key in ("试验结果", "试验日期", "试验人"):
                if values.get(key) not in (None, ""):
                    entry[key] = values[key]
            return self._submit_report(entry)

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    def _start_test(
        self, entry: dict[str, Any], values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        decision, context = self._check_start_permission(entry, values)

        if decision == "HOLD_SEALED":
            # 暂不开机：保留同一委托和待核原因，封样不动
            entry["层位状态"] = entry.get("层位状态") or "层位待确认"
            entry["pending"] = True
            return None, "封样保持：" + entry.get("待核原因", self._hold_reason(context))

        if decision not in ("CONFIRMED", "PENDING_LAYER"):
            return None, decision

        sample = context["sample"]
        sample_id = str(entry.get("样品编号", ""))

        if decision == "CONFIRMED":
            receipt = context["receipt"]
            entry["status"] = "试验中"
            entry["pending"] = True
            entry["abnormal"] = False
            entry["送检号"] = receipt.get("送检号", entry.get("送检号", ""))
            entry["关联层序编号"] = receipt.get("层序编号")
            entry["关联层界版本"] = receipt.get("层界版本")
            entry["层位依据回执"] = receipt.get("id")
            entry["层位状态"] = "层位已确认"
            entry["待核原因"] = ""
            self._save_raw_reading(entry, values, confirmed=True)
            return entry, (
                f"已按送检层位 {receipt.get('层序编号')}（{receipt.get('层界版本')}）"
                "实际拆样开机，试验进入试验中"
            )

        # PENDING_LAYER：先开机，记录实际样品和独立的待定层位
        entry["status"] = "试验中"
        entry["pending"] = True
        entry["abnormal"] = False
        entry["送检号"] = entry.get("送检号") or (
            context["receipt"].get("送检号", "") if context["receipt"] else sample.get("送检号", "")
        )
        entry["实际样品编号"] = sample_id
        entry["实际取样深度"] = sample.get("取样深度")
        entry["实际取样钻孔"] = sample.get("取样钻孔")
        entry["层位状态"] = "层位待确认"
        interval = context.get("review_interval")
        entry["待核原因"] = str(values.get("待核原因", "")).strip() or (
            f"层界更正复核中（须核对区间{interval.get('须核对区间', '待定位')}），"
            "先开机保存原始读数，层位待第一层回执确认"
            if interval else "层位回执待样品员核对，先开机保存原始读数"
        )
        entry.pop("层位依据回执", None)
        self._save_raw_reading(entry, values, confirmed=False)
        return entry, (
            "已对封样开机并保存含水率原始读数；层位独立标记为「层位待确认」，"
            "在第一层回执确认前不形成正式分层结果"
        )

    @staticmethod
    def _save_raw_reading(
        entry: dict[str, Any], values: dict[str, Any], *, confirmed: bool
    ) -> None:
        reading = values.get("原始读数")
        readings = entry.setdefault("原始读数记录", [])
        if reading not in (None, ""):
            readings.append(
                {
                    "读数": reading,
                    "试验项目": entry.get("试验项目", ""),
                    "层位状态": "层位已确认" if confirmed else "层位待确认",
                    "读数性质": "正式试验读数" if confirmed else "待定层位原始读数",
                }
            )

    def _submit_report(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if not str(entry.get("试验结果", "")).strip():
            return None, "cross_constraint_lab_test_no_result"
        # 更正后的第一层未经样品员确认（回执未确认）时，实测记录不能形成正式分层结果
        if entry.get("层位状态") != "层位已确认":
            return None, (
                "cross_constraint_lab_test_layer_unconfirmed::"
                "层位仍为待确认，原始读数不能形成正式分层结果，请先完成送检层位回执核对"
            )
        receipt_id = entry.get("层位依据回执")
        if receipt_id is not None:
            receipt = store.find("layer_receipt", int(receipt_id))
            if not receipt or receipt.get("status") != "已确认":
                return None, "cross_constraint_lab_test_receipt_not_confirmed"
        entry["status"] = "已报告"
        entry["pending"] = False
        entry["abnormal"] = False
        self._propagate_status_change(entry, "提交报告", "已报告")
        return entry, "试验报告已提交，层位依据与样品编号关联归档"

    def _propagate_status_change(
        self, entry: dict[str, Any], action: str, target: str
    ) -> None:
        """提交报告后联动更新土样状态为检测完成。"""
        if action == "提交报告":
            sample_id = entry.get("样品编号", "")
            with store.edit("soil_sample"):
                soil_rows = store.rows("soil_sample")
                for soil in soil_rows:
                    if soil.get("样品编号") == sample_id:
                        soil["status"] = "检测完成"
                        soil["pending"] = False
                        soil["abnormal"] = False
                        break

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def get_tests_by_sample(self, sample_id: str) -> list[dict[str, Any]]:
        """获取某样品的所有试验记录。"""
        rows = store.rows(self.MODULE)
        return [r for r in rows if r.get("样品编号") == sample_id]

    def test_detail(self, test_id: int) -> dict[str, Any]:
        """试验详情：实际关联层位、回执依据、原始读数沿革与同委托试验。"""
        test = store.find(self.MODULE, test_id)
        if not test:
            return {"error": f"试验 {test_id} 不存在"}
        sample_id = str(test.get("样品编号", ""))
        receipt = self.receipts.latest_receipt(sample_id)
        sample = self.receipts.find_sample(sample_id)
        return {
            "test": test,
            "sample": sample,
            "receipt": receipt,
            "layer_versions": (
                self.receipts.find_layer(
                    str(sample.get("取样钻孔", "")),
                    str(receipt.get("层序编号", "")),
                ).get("层界版本", [])
                if sample and receipt else []
            ),
            "consignment_tests": [
                t for t in store.rows(self.MODULE)
                if t.get("送检号") and t.get("送检号") == test.get("送检号")
            ],
        }

    def compute_test_summary(self, sample_id: str) -> dict[str, Any]:
        """对一个样品所有试验进行汇总统计。"""
        tests = self.get_tests_by_sample(sample_id)
        completed = sum(1 for t in tests if t.get("status") == "已报告")
        return {
            "sample_id": sample_id,
            "total_tests": len(tests),
            "completed": completed,
            "pending_tests": len(tests) - completed,
            "all_done": all(t.get("status") == "已报告" for t in tests),
        }
