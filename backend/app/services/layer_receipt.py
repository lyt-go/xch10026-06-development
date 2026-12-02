"""送检层位回执领域服务。

土样采集只记录取样深度，没有向室内试验交付可核对的层位。送检层位回执让样品员
送检登记时核对样品的实际分层范围，生成层位依据：

  待核对 ──核对确认──▶ 已确认（合格的本孔层位依据，单件一次送检仅一个）
                ├── 层界经复核更正且影响本件 ──▶ 层位冲突（须核对新旧界深度区间）
  已确认/层位冲突 ──作废重签──▶ 已失效（同一送检号另开新回执）

约束：
  - 样品、钻孔、层位均须真实存在，且层位必须属于样品所在钻孔（邻孔同深度不能顶用）；
  - 同一送检号下同一时间只能有一条非失效回执（单件土样一次送检只有一个合格本孔层位）；
  - 复核中的层界版本属于尚未核准的层位，不能核对为正式依据；
  - 层界更正经复核核准后，落在新旧界之间的已确认回执标记为层位冲突，记录须核对区间。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


def parse_depth(value: Any) -> float | None:
    """把 '6.0'、'6.0m'、6.0 等深度写法解析成米；无法解析返回 None。"""
    if value is None:
        return None
    try:
        return float(str(value).replace("米", "").replace("m", "").replace("M", "").strip())
    except (ValueError, TypeError):
        return None


def version_label(version: dict[str, Any] | None) -> str:
    """核准层界版本的统一展示标签，如 v1、v2。"""
    if not version:
        return ""
    return f"v{version.get('版本号', 1)}"


class LayerReceiptService(BaseModuleService):
    MODULE = "layer_receipt"
    ENTITY = "送检层位回执"
    OPERATION_TERM = "登记回执"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "送检号", "样品编号", "取样钻孔", "取样深度", "层序编号", "层位名称",
        "分层范围", "层界版本", "核准层界", "核对人", "核对日期", "冲突区间", "备注说明",
    ]
    REQUIRED_FIELDS = ["送检号", "样品编号", "取样钻孔", "层序编号"]
    STATUS_ORDER = ["待核对", "已确认", "层位冲突", "已失效"]
    ACTION_RULES = {"核对确认": "已确认", "标记冲突": "层位冲突", "作废重签": "已失效"}
    NEGATIVE_ACTIONS = ["标记冲突"]

    # ------------------------------------------------------------------
    # 领域查询
    # ------------------------------------------------------------------

    def find_sample(self, sample_id: str) -> dict[str, Any] | None:
        return next(
            (r for r in store.rows("soil_sample") if r.get("样品编号") == sample_id), None
        )

    def find_borehole_layers(self, borehole_id: str) -> list[dict[str, Any]]:
        return [
            r for r in store.rows("stratum_layer")
            if r.get("所属钻孔") == borehole_id
        ]

    def find_layer(self, borehole_id: str, layer_seq: str) -> dict[str, Any] | None:
        return next(
            (
                r for r in store.rows("stratum_layer")
                if r.get("所属钻孔") == borehole_id and r.get("层序编号") == layer_seq
            ),
            None,
        )

    def active_receipts(self, consignment_no: str | None = None) -> list[dict[str, Any]]:
        """非失效回执；可按送检号过滤。"""
        rows = [r for r in store.rows(self.MODULE) if r.get("status") != "已失效"]
        if consignment_no is not None:
            rows = [r for r in rows if r.get("送检号") == consignment_no]
        return rows

    def latest_receipt(self, sample_id: str) -> dict[str, Any] | None:
        """取样品最新一条回执（含已失效），用于试验详情和历史追溯。"""
        matched = [r for r in store.rows(self.MODULE) if r.get("样品编号") == sample_id]
        return matched[-1] if matched else None

    def approved_boundary_versions(self, borehole_id: str) -> list[dict[str, Any]]:
        """钻孔全部已核准层界版本，按层序、版本号排序。"""
        versions: list[dict[str, Any]] = []
        for layer in self.find_borehole_layers(borehole_id):
            for version in layer.get("层界版本", []):
                if version.get("核准状态") == "已复核":
                    versions.append(version)
        return sorted(versions, key=lambda v: (str(v.get("层序编号", "")), int(v.get("版本号", 1))))

    def layer_at_depth(
        self, borehole_id: str, depth: float
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """按当前已核准层界判断深度落在哪一层，返回 (层位记录, 命中的核准版本)。

        只采用 核准状态=已复核 的层界版本；复核中的新层位不参与定位。
        """
        layers = sorted(
            self.find_borehole_layers(borehole_id),
            key=lambda r: parse_depth(r.get("层底深度")) or 0.0,
        )
        for layer in layers:
            approved = [
                v for v in layer.get("层界版本", []) if v.get("核准状态") == "已复核"
            ]
            if not approved:
                continue
            current = approved[-1]
            bottom = parse_depth(current.get("层底深度"))
            if bottom is not None and depth <= bottom:
                return layer, current
        return None, None

    # ------------------------------------------------------------------
    # 登记
    # ------------------------------------------------------------------

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, ["register_missing_" + field for field in missing]

        sample_id = str(values.get("样品编号", "")).strip()
        borehole_id = str(values.get("取样钻孔", "")).strip()
        layer_seq = str(values.get("层序编号", "")).strip()
        consignment_no = str(values.get("送检号", "")).strip()

        sample = self.find_sample(sample_id)
        if not sample:
            return None, [f"layer_receipt_sample_not_found_{sample_id}"]
        # 回执钻孔必须与样品实物归属一致，防止邻孔同深度顶用
        if str(sample.get("取样钻孔", "")) != borehole_id:
            return None, [
                f"layer_receipt_borehole_mismatch_{sample_id}_{borehole_id}"
            ]
        if str(sample.get("status", "")) not in ("已送检", "检测完成"):
            return None, [f"layer_receipt_sample_not_sent_{sample_id}"]

        layer = self.find_layer(borehole_id, layer_seq)
        if not layer:
            return None, [
                f"layer_receipt_layer_not_found_{borehole_id}_{layer_seq}"
            ]

        # 单件土样一次送检只能有一个合格本孔层位：同送检号不允许并列有效回执
        if self.active_receipts(consignment_no):
            return None, [f"layer_receipt_consignment_duplicate_{consignment_no}"]

        # 复核中的层界不能作为正式依据：目标层位只要存在复核中版本即停办
        if any(v.get("核准状态") == "复核中" for v in layer.get("层界版本", [])):
            return None, [
                f"layer_receipt_boundary_under_review_{borehole_id}_{layer_seq}"
            ]
        approved = [
            v for v in layer.get("层界版本", []) if v.get("核准状态") == "已复核"
        ]
        if not approved:
            return None, [
                f"layer_receipt_boundary_under_review_{borehole_id}_{layer_seq}"
            ]
        current_version = approved[-1]

        sample_depth = parse_depth(sample.get("取样深度"))
        hit_layer, hit_version = (
            self.layer_at_depth(borehole_id, sample_depth)
            if sample_depth is not None else (None, None)
        )
        depth_consistent = bool(
            hit_layer is not None and hit_layer.get("层序编号") == layer_seq
        )

        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
        }
        for field in self.LIST_FIELDS:
            entry[field] = values.get(field)
        entry["取样深度"] = sample.get("取样深度")
        entry["层位名称"] = layer.get("岩土名称", "")
        entry["分层范围"] = current_version.get("分层范围", "")
        entry["层界版本"] = version_label(current_version)
        entry["核准层界"] = current_version.get("层底深度", "")
        entry["冲突区间"] = ""
        entry["深度核对一致"] = depth_consistent
        entry["关联试验编号"] = [
            t.get("试验编号")
            for t in store.rows("lab_test") if t.get("样品编号") == sample_id
        ]
        entry["status"] = "待核对"
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    # ------------------------------------------------------------------
    # 动作
    # ------------------------------------------------------------------

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        if action == "核对确认":
            if entry.get("status") == "已失效":
                return "layer_receipt_receipt_obsoleted"
            layer = self.find_layer(
                str(entry.get("取样钻孔", "")), str(entry.get("层序编号", ""))
            )
            if not layer:
                return "layer_receipt_layer_missing"
            # 复核中的新分层不能核对成正式依据
            if any(v.get("核准状态") == "复核中" for v in layer.get("层界版本", [])):
                return "layer_receipt_boundary_under_review"
            approved = [
                v for v in layer.get("层界版本", []) if v.get("核准状态") == "已复核"
            ]
            if not approved:
                return "layer_receipt_boundary_under_review"
            # 同一送检号只能保留一个合格回执
            for other in self.active_receipts(str(entry.get("送检号", ""))):
                if other.get("id") != entry.get("id") and other.get("status") == "已确认":
                    return (
                        "layer_receipt_consignment_already_confirmed_"
                        f"{entry.get('送检号', '')}"
                    )
        if action == "作废重签" and entry.get("status") == "已失效":
            return "layer_receipt_receipt_already_obsoleted"
        return None

    def _run_action(self, entry_id: int, action: str, values: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        constraint_err = self._check_cross_constraint(entry, action, target)
        if constraint_err:
            return None, constraint_err

        if action == "核对确认":
            # 以最新核准层界重新核对深度归属，防止复核期间层位已变化
            sample = self.find_sample(str(entry.get("样品编号", "")))
            depth = parse_depth(sample.get("取样深度")) if sample else None
            hit_layer, hit_version = (
                self.layer_at_depth(str(entry.get("取样钻孔", "")), depth)
                if depth is not None else (None, None)
            )
            if hit_layer is None or hit_layer.get("层序编号") != entry.get("层序编号"):
                return None, "layer_receipt_depth_layer_mismatch"
            entry["分层范围"] = hit_version.get("分层范围", entry.get("分层范围", ""))
            entry["层界版本"] = version_label(hit_version)
            entry["核准层界"] = hit_version.get("层底深度", "")
            entry["深度核对一致"] = True
            entry["status"] = "已确认"
            entry["pending"] = False
            entry["abnormal"] = False
            self._relink_confirmed_tests(entry)
            return entry, "送检层位回执已核对确认，成为本孔合格层位依据"

        if action == "作废重签":
            entry["status"] = "已失效"
            entry["pending"] = False
            entry["abnormal"] = True
            return entry, "回执已作废，请在同一送检号下重新登记并核对层位"

        if action == "标记冲突":
            entry["status"] = "层位冲突"
            entry["pending"] = True
            entry["abnormal"] = True
            return entry, "回执已标记层位冲突，须按冲突区间核对后重签"

        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

    def _relink_confirmed_tests(self, entry: dict[str, Any]) -> None:
        """回执确认后，把同样品待定层位的试验归集到确认层位（已测的只办理第一层归集）。"""
        sample_id = entry.get("样品编号", "")
        layer_seq = entry.get("层序编号", "")
        with store.edit("lab_test"):
            for lab in store.rows("lab_test"):
                if lab.get("样品编号") != sample_id:
                    continue
                # 仅归集同委托（送检号）的试验，不同委托不得沿用本回执
                if lab.get("送检号") and entry.get("送检号") \
                        and lab.get("送检号") != entry.get("送检号"):
                    continue
                if lab.get("层位状态") == "层位待确认":
                    lab["关联层序编号"] = layer_seq
                    lab["关联层界版本"] = entry.get("层界版本")
                    lab["层位状态"] = "层位已确认"
                    lab["层位依据回执"] = entry.get("id")
                    lab["待核原因"] = ""
                    lab["pending"] = lab.get("status") not in ("已报告",)

    # ------------------------------------------------------------------
    # 层界更正联动
    # ------------------------------------------------------------------

    def mark_conflicts_for_boundary_change(
        self,
        borehole_id: str,
        layer_seq: str,
        old_bottom: float,
        new_bottom: float,
    ) -> list[dict[str, Any]]:
        """层界复核核准后，把落在新旧界之间的已确认回执置为层位冲突。

        仅影响本孔、且旧版层界下归属被改变的样品；深度不在区间内的回执（如 7.0m
        仍在第二层的对照样）不动。
        """
        lo, hi = sorted((old_bottom, new_bottom))
        changed: list[dict[str, Any]] = []
        for receipt in store.rows(self.MODULE):
            if receipt.get("取样钻孔") != borehole_id:
                continue
            if receipt.get("status") != "已确认":
                continue
            depth = parse_depth(receipt.get("取样深度"))
            if depth is None or not (lo < depth <= hi):
                continue
            receipt["status"] = "层位冲突"
            receipt["pending"] = True
            receipt["abnormal"] = True
            receipt["冲突区间"] = f"{lo}–{hi}米（原界{old_bottom}米，复核界{new_bottom}米）"
            changed.append(receipt)
            # 受冲突影响、尚未形成正式结果的试验回到层位待确认
            for lab in store.rows("lab_test"):
                if lab.get("样品编号") != receipt.get("样品编号"):
                    continue
                if lab.get("status") != "已报告":
                    lab["层位状态"] = "层位待确认"
                    lab["pending"] = True
        return changed

    # ------------------------------------------------------------------
    # 详情聚合
    # ------------------------------------------------------------------

    def submission_detail(self, consignment_no: str) -> dict[str, Any]:
        """送检详情：同一送检号的回执沿革、样品实物与关联试验。"""
        receipts = [
            r for r in store.rows(self.MODULE) if r.get("送检号") == consignment_no
        ]
        if not receipts:
            return {"error": f"送检号 {consignment_no} 无层位回执"}
        sample_ids = sorted({r.get("样品编号", "") for r in receipts})
        samples = [
            s for s in store.rows("soil_sample") if s.get("样品编号") in sample_ids
        ]
        tests = [
            t for t in store.rows("lab_test") if t.get("样品编号") in sample_ids
        ]
        return {
            "送检号": consignment_no,
            "receipts": receipts,
            "samples": samples,
            "lab_tests": tests,
        }

    def receipt_history(self, receipt_id: int) -> dict[str, Any]:
        """历史送检凭据：打开回执当时的划分版本、取样深度和送检沿革。"""
        receipt = store.find(self.MODULE, receipt_id)
        if not receipt:
            return {"error": f"回执 {receipt_id} 不存在"}
        borehole_id = str(receipt.get("取样钻孔", ""))
        layer = self.find_layer(
            borehole_id, str(receipt.get("层序编号", ""))
        )
        borehole_versions: list[dict[str, Any]] = []
        for borehole_layer in self.find_borehole_layers(borehole_id):
            for version in borehole_layer.get("层界版本", []):
                borehole_versions.append(
                    {
                        "层序编号": borehole_layer.get("层序编号"),
                        **version,
                    }
                )
        return {
            "receipt": receipt,
            "sample": self.find_sample(str(receipt.get("样品编号", ""))),
            "layer": layer,
            "layer_versions": layer.get("层界版本", []) if layer else [],
            "borehole_versions": borehole_versions,
            "consignment": self.submission_detail(str(receipt.get("送检号", ""))),
        }
