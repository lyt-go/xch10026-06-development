# 岩土工程勘察数据管理系统

岩土工程师、钻探技师和试验员共同管理勘察钻孔数据，记录岩土样品试验结果，核验地层分层后按勘察规范编制报告。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 项目登记 | `project_register` | 勘察项目 | 项目编号、项目名称、工程地点 |
| 钻孔记录 | `borehole_record` | 钻孔档案 | 钻孔编号、所属项目、钻孔深度 |
| 地层划分 | `stratum_layer` | 地层记录 | 所属钻孔、层序编号、层底深度、层界版本 |
| 土样采集 | `soil_sample` | 土样档案 | 样品编号、取样钻孔、取样深度、送检号 |
| 送检层位回执 | `layer_receipt` | 层位回执 | 送检号、样品编号、层序编号、核准层界、冲突区间 |
| 室内试验 | `lab_test` | 试验记录 | 试验编号、样品编号、试验项目、层位状态、原始读数记录 |
| 原位测试 | `in_situ_test` | 测试记录 | 测试编号、测试钻孔、测试类型 |
| 岩样鉴定 | `rock_sample` | 岩样档案 | 岩样编号、取样钻孔、岩石名称 |
| 水文观测 | `groundwater_obs` | 水文记录 | 钻孔编号、初见水位、稳定水位 |
| 钻探日志 | `drilling_log` | 钻探记录 | 钻孔编号、钻进回次、进尺深度 |
| 测绘布点 | `survey_point` | 测点档案 | 测点编号、所属项目、坐标X |
| 剖面图编绘 | `profile_section` | 剖面资料 | 剖面编号、所属项目、剖面起点 |
| 承载力分析 | `bearing_capacity` | 分析结果 | 分析对象、持力层深度、承载力特征值 |
| 物探测试 | `seismic_survey` | 物探数据 | 测线编号、测试方法、测线长度 |
| 参数统计 | `parameter_stat` | 统计成果 | 统计范围、参数名称、样本数量 |
| 勘察报告 | `survey_report` | 报告编制 | 报告编号、所属项目、报告章节 |
| 质量审查 | `quality_check` | 审查记录 | 审查对象、审查类型、审查标准 |
| 仪器标定 | `equipment_calib` | 标定记录 | 仪器名称、仪器编号、标定日期 |
| 数据归档 | `data_archive` | 归档档案 | 归档对象、归档类型、数据量 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
- 动作需要业务参数时，POST body 增加 `values`（如 `{"action":"层界更正","values":{"拟更正层底深度":"6.3"}}`）。
- 跨模块联动通过可重入的 `store.edit(...)` 在单事务内挂载多个模块，禁止在事务外直接改其它模块快照。

## 送检层位回执与层界更正

土样采集只有取样深度，送检层位回执（`layer_receipt`）在送检登记时把样品的实际
分层范围核对成可追溯的层位依据。关键规则：

- **层界版本化**：地层记录在 `层界版本` 保存全部核准层界；「层界更正」先生成
  `复核中` 版本（当前核准层界不变），「核准层界」后才生效。复核中的层位不能被
  回执核对或试验受理当作已确认依据。
- **单件单合格层位**：同一送检号同一时间只允许一条非失效回执；回执只认样品本孔
  层位，邻孔同深度回执不能顶用。
- **试验两种受理**：层界待复核时，「开始试验」可带 `开机方式`：
  - `先开机存读数`：记录实际样品与独立的`层位待确认`状态，保存含水率原始读数，
    但不能形成正式分层结果（提交报告会被驳回）；
  - `保持封样等待`：保留同一委托和待核原因，封样不动，等第一层回执确认。
- **更正联动**：核准时落在新旧界之间（如 5.8–6.3m）的已确认回执自动置为
  `层位冲突`，区间外样品（如 7.0m 对照样）不受影响。
- **同号确认与归集**：样品员从同一送检号作废旧回执、重签第一层；回执「核对确认」
  后同委托待定层位试验自动归集到新层位，已测的只办理层位归集、未开机的正常开始。
- **历史凭据**：`/api/layer/receipt/{id}/history` 可打开回执当时划分版本、
  原层界和取样深度；`/api/lab/test/{id}/detail` 核对试验实际关联层位。

内置场景：钻孔 P1 第一层原界 5.8m，S22（6.0m）原签第二层；分界复核改为 6.3m 后
S22 归第一层，S23（7.0m 对照样）仍在第二层，邻孔 P2 的 S30 用于对照拦截。

端到端场景测试（需要后端运行，使用 stdlib，无额外依赖）：

```bash
cd backend
WORKBENCH_DB=runtime/e2e.sqlite3 .venv/bin/uvicorn app.main:app --port 8000 &
.venv/bin/python -I ../tests/e2e_layer_receipt.py
```
