#!/usr/bin/env python3
"""送检层位回执 / 层界更正 / 室内试验层位管控 端到端场景测试。

默认自起一个使用临时数据库的后端（stdlib subprocess + uvicorn），跑完即停，
可重复运行且互不污染；设置环境变量 WORKBENCH_E2E_EXTERNAL=1 时改用
WORKBENCH_E2E_BASE 指定的已运行服务。

通过真实 HTTP 接口验证：
  1. 初始凭据：S22 原送检第二层、历史层界 5.8m 可打开；
  2. 层界 5.8→6.3 复核中：未确认层位不能作正式依据，试验可先开机存读数或保持封样；
  3. 核准后 S22 回执层位冲突、S23(7.0m) 对照样不被误拦、邻孔 P2 回执不能顶用；
  4. 样品员从同一送检号确认第一层后，同委托继续、待开机试验正常开始；
  5. 历史送检凭据仍能打开原 5.8m 界与第二层；单件一次送检仅一个合格本孔层位。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def start_server() -> tuple[str, subprocess.Popen | None, tempfile.TemporaryDirectory | None]:
    if os.environ.get("WORKBENCH_E2E_EXTERNAL") == "1":
        return os.environ.get("WORKBENCH_E2E_BASE", "http://127.0.0.1:8000/api"), None, None
    port = _free_port()
    tmp = tempfile.TemporaryDirectory(prefix="workbench-e2e-")
    db_path = str(Path(tmp.name) / "e2e.sqlite3")
    env = dict(os.environ, WORKBENCH_DB=db_path)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_DIR), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}/api"
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base + "/health", timeout=2) as resp:
                if resp.status == 200:
                    return base, proc, tmp
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.4)
    proc.kill()
    tmp.cleanup()
    raise RuntimeError("测试后端在 20 秒内未就绪")


def stop_server(proc: subprocess.Popen | None, tmp: tempfile.TemporaryDirectory | None) -> None:
    if proc is not None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    if tmp is not None:
        tmp.cleanup()


BASE = os.environ.get("WORKBENCH_E2E_BASE", "http://127.0.0.1:8000/api")

PASS = 0
FAIL = 0


def call(method: str, path: str, body: dict | None = None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}  {detail}")


def action(module: str, entry_id: int, act: str, values: dict | None = None):
    return call("POST", f"/{module}/{entry_id}/actions",
                {"action": act, "values": values or {}})


def find(module: str, **fields):
    status, payload = call("GET", f"/{module}?size=200")
    for row in payload["items"]:
        if all(str(row.get(k)) == str(v) for k, v in fields.items()):
            return row
    return None


def main() -> int:
    print("== 0. 健康检查 ==")
    status, health = call("GET", "/health")
    check("服务在线且含 layer_receipt 模块",
          status == 200 and health["modules"] == 19, str(health))

    s22 = find("soil_sample", 样品编号="S22")
    s23 = find("soil_sample", 样品编号="S23")
    s30 = find("soil_sample", 样品编号="S30")
    p11 = find("stratum_layer", 所属钻孔="P1", 层序编号="P1-1")
    t22 = find("lab_test", 试验编号="LAB-S22-W")
    t23 = find("lab_test", 试验编号="LAB-S23-W")
    check("种子数据齐备（S22/S23/S30/P1-1/两条试验）",
          all(x is not None for x in (s22, s23, s30, p11, t22, t23)))

    print("== 1. 初始凭据：原 5.8m 界、S22 签为第二层 ==")
    r1 = find("layer_receipt", 样品编号="S22")
    check("S22 原送检回执为第二层 P1-2 且已确认",
          r1["层序编号"] == "P1-2" and r1["status"] == "已确认" and r1["核准层界"] == "5.8",
          str(r1))
    status, history = call("GET", f"/layer/receipt/{r1['id']}/history")
    check("历史送检凭据可打开当时第二层与取样深度",
          status == 200 and history["receipt"]["层序编号"] == "P1-2"
          and history["sample"]["取样深度"] == "6.0"
          and any(v["版本号"] == 1 and v["层底深度"] == "12.0"
                  for v in history["layer_versions"]), str(history))
    p11_versions = find("stratum_layer", 所属钻孔="P1", 层序编号="P1-1")["层界版本"]
    check("第一层历史版本保留原 5.8m 核准界",
          any(v["版本号"] == 1 and v["层底深度"] == "5.8" for v in p11_versions))
    status, detail = call("GET", "/layer/consignment/SD-S22")
    check("送检详情按送检号 SD-S22 关联样品与试验",
          status == 200 and detail["samples"][0]["样品编号"] == "S22"
          and detail["lab_tests"][0]["试验编号"] == "LAB-S22-W")

    print("== 2. 层界更正 5.8→6.3 进入复核中（不改变当前核准层界） ==")
    status, payload = action("stratum_layer", p11["id"], "层界更正",
                             {"拟更正层底深度": "6.3", "更正原因": "现场复核分界下移"})
    check("层界更正被受理，生成复核中版本",
          payload["ok"] and any(v["核准状态"] == "复核中" and v["层底深度"] == "6.3"
                                for v in payload["entry"]["层界版本"]), str(payload))
    check("复核期间当前核准层界仍是 5.8m",
          payload.get("entry") is not None and payload["entry"]["层底深度"] == "5.8")
    # 重复更正应被拒绝
    status, payload = action("stratum_layer", p11["id"], "层界更正",
                             {"拟更正层底深度": "6.4"})
    check("复核中不允许再次层界更正", not payload["ok"]
          and "review_in_progress" in payload["message"], payload["message"])
    # 复核中版本不能作为回执正式依据
    status, payload = call("POST", "/layer_receipt", {"values": {
        "送检号": "SD-NEW", "样品编号": "S22", "取样钻孔": "P1", "层序编号": "P1-1"}})
    check("复核中的新层位不能核对成正式回执",
          not payload["ok"] and "boundary_under_review" in payload["message"],
          payload["message"])

    print("== 3. 复核期间试验受理：先开机存读数 / 保持封样等待 ==")
    status, ctx = call("GET", "/layer/sample/S22/context")
    check("层位上下文标出 5.8–6.3m 须核对区间",
          ctx["under_review"] is True
          and ctx["review_interval"]["须核对区间"] == "5.8–6.3米", str(ctx))

    # 3a. 未声明开机方式：默认保持封样
    status, payload = action("lab_test", t22["id"], "开始试验")
    check("未声明开机方式时保持封样、不拆样",
          not payload["ok"] and "封样保持" in payload["message"], payload["message"])
    t22 = find("lab_test", 试验编号="LAB-S22-W")
    check("封样等待保留同一委托 SD-S22 与待核原因",
          t22["status"] == "待试验" and t22["送检号"] == "SD-S22"
          and bool(t22.get("待核原因")), str(t22))

    # 3b. 明确保持封样等待
    status, payload = action("lab_test", t22["id"], "开始试验",
                             {"开机方式": "保持封样等待"})
    check("明确选择保持封样等待被驳回并记录待核原因",
          not payload["ok"] and "封样保持" in payload["message"])

    # 3c. 先开机存原始读数（层位独立标记为待确认）
    status, payload = action("lab_test", t22["id"], "开始试验",
                             {"开机方式": "先开机存读数", "原始读数": "含水率原始读数 22.4%"})
    check("先开机成功：试验进入试验中并保存原始读数",
          payload["ok"] and payload["entry"]["status"] == "试验中"
          and payload["entry"]["层位状态"] == "层位待确认"
          and payload["entry"]["原始读数记录"][0]["读数"] == "含水率原始读数 22.4%"
          and payload["entry"]["原始读数记录"][0]["读数性质"] == "待定层位原始读数",
          str(payload))
    check("先开机记录的是实际样品 S22 与本孔 P1",
          payload["entry"]["实际样品编号"] == "S22"
          and payload["entry"]["实际取样钻孔"] == "P1")

    # 3d. 待确认层位不能形成正式分层结果
    status, payload = action("lab_test", t22["id"], "提交报告",
                             {"试验结果": "含水率 22.4%"})
    check("层位待确认时拒绝形成正式报告",
          not payload["ok"] and "layer_unconfirmed" in payload["message"],
          payload["message"])

    print("== 4. 层界复核核准：S22 冲突、7.0m 对照样 S23 不被误拦 ==")
    status, payload = action("stratum_layer", p11["id"], "核准层界")
    check("核准后当前层底深度更新为 6.3m",
          payload["ok"] and payload["entry"]["层底深度"] == "6.3"
          and payload["entry"]["status"] == "已复核", str(payload))
    check("核准回执提示须核对 5.8–6.3m 区间",
          "5.8–6.3" in payload["message"], payload["message"])

    r1 = find("layer_receipt", 样品编号="S22")
    check("S22 原回执置为层位冲突并记录冲突区间",
          r1["status"] == "层位冲突" and "5.8–6.3" in r1["冲突区间"], str(r1))
    r2 = find("layer_receipt", 样品编号="S23")
    check("7.0m 对照样 S23 回执仍已确认、未被误拦",
          r2["status"] == "已确认" and not r2.get("冲突区间"), str(r2))
    t22 = find("lab_test", 试验编号="LAB-S22-W")
    check("S22 已开机试验回到层位待确认（读数保留）",
          t22["层位状态"] == "层位待确认"
          and len(t22.get("原始读数记录", [])) == 1, str(t22))

    # S23 正常受理（已确认回执 → 直接拆样）
    status, payload = action("lab_test", t23["id"], "开始试验",
                             {"原始读数": "S23 含水率 19.1%"})
    check("S23 对照样正常拆样开机，关联第二层",
          payload["ok"] and payload["entry"]["层位状态"] == "层位已确认"
          and payload["entry"]["关联层序编号"] == "P1-2", str(payload))
    status, payload = action("lab_test", t23["id"], "提交报告",
                             {"试验结果": "含水率 19.1%"})
    check("S23 正式报告可提交（层位已确认）",
          payload["ok"] and payload["entry"]["status"] == "已报告", str(payload))

    print("== 4b. 已核准未更新送检：试验员用原号提交开始试验 ==")
    # 样品员尚未重签，新建同委托（原送检号 SD-S22）待开机试验
    status, payload = call("POST", "/lab_test", {"values": {
        "试验编号": "LAB-S22-W2", "样品编号": "S22", "试验项目": "含水率试验(平行)",
        "试验方法": "烘干法", "送检号": "SD-S22"}})
    t22b_id = payload["entry"]["id"]
    check("同委托新试验挂原送检号 SD-S22",
          payload["ok"] and payload["entry"]["送检号"] == "SD-S22")
    # 不声明方式：保持封样
    status, payload = action("lab_test", t22b_id, "开始试验")
    check("核准后未更新送检，默认仍保持封样等待",
          not payload["ok"] and "封样保持" in payload["message"], payload["message"])
    # 先开机存读数：可拆样但层位独立待确认
    status, payload = action("lab_test", t22b_id, "开始试验",
                             {"开机方式": "先开机存读数", "原始读数": "平行样原始读数 22.1%"})
    check("用原号先开机成功，层位独立标记待确认且不写正式依据",
          payload["ok"] and payload["entry"]["层位状态"] == "层位待确认"
          and "层位依据回执" not in payload["entry"]
          and payload["entry"]["原始读数记录"][-1]["读数性质"] == "待定层位原始读数",
          str(payload))
    # 待确认层位仍不能出正式结果
    status, payload = action("lab_test", t22b_id, "提交报告",
                             {"试验结果": "含水率 22.1%"})
    check("未确认前平行样同样不能形成正式分层结果",
          not payload["ok"] and "layer_unconfirmed" in payload["message"],
          payload["message"])

    print("== 5. 邻孔同深度不能顶用 ==")
    # 拿邻孔 P2 的 S30 回执 id，尝试用于 S22
    r3 = find("layer_receipt", 样品编号="S30")
    status, payload = action("lab_test", t22["id"], "开始试验",
                             {"开机方式": "先开机存读数", "层位回执编号": r3["id"]})
    check("邻孔 P2 回执不能用于 P1 的 S22",
          not payload["ok"] and "receipt_not_owned" in payload["message"],
          payload["message"])
    # 直接登记指向邻孔层位的回执也应失败
    status, payload = call("POST", "/layer_receipt", {"values": {
        "送检号": "SD-BAD", "样品编号": "S22", "取样钻孔": "P1", "层序编号": "P2-2"}})
    check("回执只认本孔层位：P2-2 不能作为 S22 层位",
          not payload["ok"] and "layer_not_found" in payload["message"],
          payload["message"])

    print("== 6. 样品员更新原送检：同一送检号确认第一层 ==")
    # 先作废冲突的旧回执，再在同一送检号下登记第一层回执
    status, payload = action("layer_receipt", r1["id"], "作废重签")
    check("旧第二层回执作废", payload["ok"] and payload["entry"]["status"] == "已失效")
    status, payload = call("POST", "/layer_receipt", {"values": {
        "送检号": "SD-S22", "样品编号": "S22", "取样钻孔": "P1", "层序编号": "P1-1",
        "核对人": "陈样品员", "备注说明": "按6.3米复核界重签第一层"}})
    check("同一送检号 SD-S22 登记第一层新回执（待核对）",
          payload["ok"] and payload["entry"]["层序编号"] == "P1-1"
          and payload["entry"]["送检号"] == "SD-S22"
          and payload["entry"]["status"] == "待核对", str(payload))
    new_receipt_id = payload["entry"]["id"]
    # 同送检号再登记一个合格回执应被拒绝
    status, payload2 = call("POST", "/layer_receipt", {"values": {
        "送检号": "SD-S22", "样品编号": "S22", "取样钻孔": "P1", "层序编号": "P1-1"}})
    check("单件一次送检只能有一个合格本孔层位（重复登记拦截）",
          not payload2["ok"] and "consignment_duplicate" in payload2["message"],
          payload2["message"])

    status, payload = action("layer_receipt", new_receipt_id, "核对确认")
    check("样品员核对确认第一层，新回执成为正式依据",
          payload["ok"] and payload["entry"]["status"] == "已确认"
          and payload["entry"]["层界版本"] == "v2"
          and payload["entry"]["核准层界"] == "6.3", str(payload))

    t22 = find("lab_test", 试验编号="LAB-S22-W")
    check("已测的只办理第一层归集：试验自动关联 P1-1/v2",
          t22["关联层序编号"] == "P1-1" and t22["关联层界版本"] == "v2"
          and t22["层位状态"] == "层位已确认"
          and t22["层位依据回执"] == new_receipt_id
          and t22["status"] == "试验中", str(t22))
    t22b = find("lab_test", 试验编号="LAB-S22-W2")
    check("同委托平行试验一并归集到第一层（待确认读数保留）",
          t22b["关联层序编号"] == "P1-1" and t22b["层位状态"] == "层位已确认"
          and t22b["层位依据回执"] == new_receipt_id
          and len(t22b.get("原始读数记录", [])) == 1, str(t22b))

    print("== 7. 从同一试验委托继续：正式报告与历史凭据 ==")
    status, payload = action("lab_test", t22["id"], "提交报告",
                             {"试验结果": "含水率 22.4%"})
    check("层位确认后同委托试验可提交正式报告",
          payload["ok"] and payload["entry"]["status"] == "已报告", str(payload))
    status, detail = call("GET", f"/lab/test/{t22['id']}/detail")
    check("试验详情核对实际关联第一层与依据回执",
          detail["test"]["关联层序编号"] == "P1-1"
          and detail["receipt"]["id"] == new_receipt_id
          and detail["receipt"]["层序编号"] == "P1-1", str(detail))
    status, history = call("GET", f"/layer/receipt/{r1['id']}/history")
    old_p11 = next(
        v for v in history["borehole_versions"]
        if v["层序编号"] == "P1-1" and v["版本号"] == 1
    )
    check("历史送检凭据仍能打开原 5.8m 界与第二层旧回执",
          history["receipt"]["层序编号"] == "P1-2"
          and history["receipt"]["核准层界"] == "5.8"
          and old_p11["层底深度"] == "5.8", str(history))
    status, detail = call("GET", "/layer/consignment/SD-S22")
    check("同一送检号保留回执沿革（旧失效 + 新确认）",
          {r["status"] for r in detail["receipts"]} == {"已失效", "已确认"},
          str([r["status"] for r in detail["receipts"]]))

    print("== 8. 尚未开机的试验在新层位确认后正常开始 ==")
    # 新建一件同样品新委托试验（模拟待开机件），确认后正常受理
    status, payload = call("POST", "/lab_test", {"values": {
        "试验编号": "LAB-S22-D", "样品编号": "S22", "试验项目": "密度试验",
        "试验方法": "环刀法", "送检号": "SD-S22-D"}})
    new_test_id = payload["entry"]["id"]
    # 该件无回执，默认保持封样
    status, payload = action("lab_test", new_test_id, "开始试验")
    check("无层位依据的新试验默认保持封样",
          not payload["ok"] and "封样保持" in payload["message"], payload["message"])
    # 样品员为新委托登记并确认第一层回执
    status, payload = call("POST", "/layer_receipt", {"values": {
        "送检号": "SD-S22-D", "样品编号": "S22", "取样钻孔": "P1", "层序编号": "P1-1"}})
    rid = payload["entry"]["id"]
    action("layer_receipt", rid, "核对确认")
    status, payload = action("lab_test", new_test_id, "开始试验",
                             {"原始读数": "密度原始读数 1.92g/cm³"})
    check("回执确认后待开机试验正常开始并关联第一层",
          payload["ok"] and payload["entry"]["层位状态"] == "层位已确认"
          and payload["entry"]["关联层序编号"] == "P1-1", str(payload))

    print(f"\n结果：通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    BASE, server_proc, tmp_dir = start_server()
    try:
        sys.exit(main())
    finally:
        stop_server(server_proc, tmp_dir)
