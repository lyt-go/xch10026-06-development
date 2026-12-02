"""地层划分领域服务：跨模块约束 — 分层必须以钻孔为前提，分层完成后才能编绘剖面、统计参数。

层界版本（geotech-survey v3）：
  每条地层记录在「层界版本」中保存核准层界的完整版本历史。层界更正先产生一条
  「复核中」版本，待复核核准后才成为当前核准层界；复核中的新层位不得被送检层位
  回执或室内试验当作已确认依据。历史送检凭据通过版本号仍可打开当时的划分。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.layer_receipt import LayerReceiptService, parse_depth
from app.store import store


class StratumLayerService(BaseModuleService):
    MODULE = "stratum_layer"
    ENTITY = "地层记录"
    OPERATION_TERM = "确认分层"
    ACTION_HOLD = None
    LIST_FIELDS = ["所属钻孔", "层序编号", "层底深度", "岩土名称", "颜色描述", "包含物", "记录人", "备注说明"]
    REQUIRED_FIELDS = ["所属钻孔", "层序编号", "层底深度"]
    STATUS_ORDER = ["待划分", "已划分", "已复核", "有争议"]
    ACTION_RULES = {
        "确认分层": "已划分",
        "提交复核": "已复核",
        "标记争议": "有争议",
        "层界更正": "已划分",
        "核准层界": "已复核",
    }
    NEGATIVE_ACTIONS = []
    ACTION_MERGE_FIELDS = {
        "层界更正": ["拟更正层底深度", "更正原因"],
    }

    # ------------------------------------------------------------------
    # 登记：新分层自动建立 v1 核准版本
    # ------------------------------------------------------------------

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if missing:
            return None, missing
        depth_text = str(entry.get("层底深度", "")).strip()
        entry["层界版本"] = [
            {
                "版本号": 1,
                "层序编号": entry.get("层序编号"),
                "层底深度": depth_text,
                "分层范围": self._range_text(entry, None, depth_text),
                "核准状态": "已复核",
                "更正原因": "初始划分",
            }
        ]
        entry["当前核准版本号"] = 1
        return entry, []

    @staticmethod
    def _range_text(layer: dict[str, Any], top: Any, bottom: Any) -> str:
        top_text = f"{top}米以浅" if top not in (None, "") else "孔口起"
        return f"{top_text}至{bottom}米"

    def _upper_layer_bottom(self, borehole_id: Any, layer_seq: Any) -> Any:
        """取同孔上一层（层底更浅）当前核准层底，作为分层范围上界。"""
        own = next(
            (r for r in self.find_borehole_layers(str(borehole_id))
             if r.get("层序编号") == layer_seq),
            None,
        )
        own_bottom = parse_depth(own.get("层底深度")) if own else None
        candidates: list[float] = []
        for other in self.find_borehole_layers(str(borehole_id)):
            if other.get("层序编号") == layer_seq:
                continue
            bottom = parse_depth(other.get("层底深度"))
            if bottom is None:
                continue
            if own_bottom is None or bottom < own_bottom:
                candidates.append(bottom)
        return max(candidates) if candidates else None

    # ------------------------------------------------------------------
    # 约束
    # ------------------------------------------------------------------

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        """提交复核/核准层界前，需要当前钻孔的钻探日志已审阅。"""
        if action in ("提交复核", "核准层界"):
            borehole_id = entry.get("所属钻孔", "")
            log_rows = store.rows("drilling_log")
            bh_logs = [r for r in log_rows if r.get("钻孔编号") == borehole_id]
            if not any(r.get("status") == "已审阅" for r in bh_logs):
                return f"cross_constraint_stratum_{borehole_id}_drilling_log_not_reviewed"
        if action == "层界更正":
            if any(v.get("核准状态") == "复核中" for v in entry.get("层界版本", [])):
                return f"cross_constraint_stratum_{entry.get('层序编号', '')}_review_in_progress"
        if action == "核准层界":
            if not any(v.get("核准状态") == "复核中" for v in entry.get("层界版本", [])):
                return f"cross_constraint_stratum_{entry.get('层序编号', '')}_no_pending_review"
        return None

    # ------------------------------------------------------------------
    # 动作
    # ------------------------------------------------------------------

    def _run_action(self, entry_id: int, action: str, values: dict[str, Any] | None = None):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        # 合并动作携带的业务参数（白名单字段）
        for field in self.ACTION_MERGE_FIELDS.get(action, []):
            if values and values.get(field) not in (None, ""):
                entry[field] = values[field]

        constraint_err = self._check_cross_constraint(entry, action, target)
        if constraint_err:
            return None, constraint_err

        if action == "层界更正":
            return self._apply_boundary_correction(entry)
        if action == "核准层界":
            return self._approve_boundary(entry)

        # 通用状态流转（确认分层 / 提交复核 / 标记争议）
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        self._propagate_status_change(entry, action, target)
        return entry, f"{self.ENTITY}已{action}"

    def _apply_boundary_correction(
        self, entry: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        """登记层界更正：生成复核中版本，暂不改变当前核准层界。"""
        new_bottom = str(entry.get("拟更正层底深度", "")).strip()
        reason = str(entry.get("更正原因", "")).strip() or "现场复核层界"
        depth = parse_depth(new_bottom)
        if depth is None:
            return None, "cross_constraint_stratum_boundary_depth_invalid"
        versions = entry.setdefault("层界版本", [])
        next_no = max((int(v.get("版本号", 0)) for v in versions), default=0) + 1
        previous = next(
            (v for v in reversed(versions) if v.get("核准状态") == "已复核"), None
        )
        upper_depth = self._upper_layer_bottom(entry.get("所属钻孔"), entry.get("层序编号"))
        versions.append(
            {
                "版本号": next_no,
                "层序编号": entry.get("层序编号"),
                "层底深度": new_bottom,
                "分层范围": self._range_text(entry, upper_depth, new_bottom),
                "核准状态": "复核中",
                "更正原因": reason,
                "原核准版本号": previous.get("版本号") if previous else None,
                "原层底深度": previous.get("层底深度") if previous else None,
            }
        )
        entry["status"] = "已划分"
        entry["pending"] = True
        entry["abnormal"] = False
        return entry, (
            f"层界更正已登记（v{next_no}，{new_bottom}米），待复核核准；"
            "复核期间原核准层界仍为正式依据"
        )

    def _approve_boundary(
        self, entry: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        """核准复核中的层界版本，更新当前层底深度，并联动受影响的送检回执。"""
        versions = entry.get("层界版本", [])
        pending = next((v for v in versions if v.get("核准状态") == "复核中"), None)
        if pending is None:
            return None, "cross_constraint_stratum_no_pending_review"
        previous = next(
            (
                v
                for v in reversed(versions)
                if v.get("核准状态") == "已复核" and v is not pending
            ),
            None,
        )
        old_bottom = parse_depth(previous.get("层底深度")) if previous else None
        new_bottom = parse_depth(pending.get("层底深度"))
        pending["核准状态"] = "已复核"
        entry["当前核准版本号"] = pending["版本号"]
        entry["层底深度"] = pending["层底深度"]
        entry["status"] = "已复核"
        entry["pending"] = False
        entry["abnormal"] = False

        conflict_note = ""
        if old_bottom is not None and new_bottom is not None and old_bottom != new_bottom:
            # 把回执与试验模块挂入当前事务，联动变更随本事务一起提交
            with store.edit("layer_receipt", "lab_test"):
                receipt_service = LayerReceiptService()
                conflicts = receipt_service.mark_conflicts_for_boundary_change(
                    str(entry.get("所属钻孔", "")),
                    str(entry.get("层序编号", "")),
                    old_bottom,
                    new_bottom,
                )
            if conflicts:
                ids = "、".join(str(c.get("id")) for c in conflicts)
                lo, hi = sorted((old_bottom, new_bottom))
                conflict_note = (
                    f"；{len(conflicts)}条送检回执（{ids}）落入须核对区间"
                    f"{lo}–{hi}米，已置为层位冲突"
                )
        return entry, f"层界 v{pending['版本号']} 已复核核准，当前层底深度更新为{pending.get('层底深度')}{conflict_note}"

    def _propagate_status_change(
        self, entry: dict[str, Any], action: str, target: str
    ) -> None:
        """当标记争议时，联动将所属钻孔标记为异常。"""
        if action == "标记争议":
            borehole_id = entry.get("所属钻孔", "")
            with store.edit("borehole_record"):
                bh_rows = store.rows("borehole_record")
                for bh in bh_rows:
                    if bh.get("钻孔编号") == borehole_id:
                        bh["abnormal"] = True
                        break

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def get_stratum_by_depth_range(
        self, borehole_id: str, top_depth: float, bottom_depth: float
    ) -> list[dict[str, Any]]:
        """按深度范围查询地层（供剖面图编绘和承载力分析使用）。"""
        rows = store.rows(self.MODULE)
        result = []
        for row in rows:
            if row.get("所属钻孔") != borehole_id:
                continue
            depth = parse_depth(row.get("层底深度", "0"))
            if depth is None:
                continue
            if top_depth <= depth <= bottom_depth:
                result.append(row)
        return sorted(result, key=lambda r: parse_depth(r.get("层底深度", "0")) or 0)

    def get_stratum_soil_types(self, borehole_id: str) -> list[str]:
        """获取指定钻孔的岩土名称列表（去重、排序）。"""
        rows = store.rows(self.MODULE)
        types = sorted(
            {r.get("岩土名称", "") for r in rows if r.get("所属钻孔") == borehole_id}
        )
        return [t for t in types if t]

    def approved_versions(self, borehole_id: str) -> list[dict[str, Any]]:
        """钻孔全部核准层界版本（含历史版本），供历史送检凭据打开当时划分。"""
        result: list[dict[str, Any]] = []
        for row in self.find_borehole_layers(borehole_id):
            result.extend(
                v for v in row.get("层界版本", []) if v.get("核准状态") == "已复核"
            )
        return sorted(result, key=lambda v: int(v.get("版本号", 0)))

    def find_borehole_layers(self, borehole_id: str) -> list[dict[str, Any]]:
        return [
            r for r in store.rows(self.MODULE) if r.get("所属钻孔") == borehole_id
        ]
