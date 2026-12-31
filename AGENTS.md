# AGENTS.md — DrugLab 项目协作与安全宪章（基线 v0.6.18）

本文件适用于在本仓库工作的 OpenAI Dots、Codex、Kettu 及所有自动化开发代理。任何改动、测试、打包与 PR 都必须遵守以下约束。

---

## 1. 项目定位与架构边界

- **唯一用户入口**：DrugLab 是普通用户提交任务、配置参数、查看进度、构象审核与导出结果的唯一 Web 入口，不要求用户切换到原分子对接工作台（V9）。
- **部署与硬件现实**：
  - 生产部署在局域网台式机 `E:\DrugLab_051`（Xeon W-1370P、32 GB RAM、RTX 4070，Windows 11 家庭中文版）。
  - 台式机不安装 Kettu，与笔记本同局域网，由笔记本通过浏览器访问；关闭浏览器后后台队列继续运行。
  - 核心数据文件位于台式机 `E:\DrugLab_051\database\catalog.sqlite3`。
  - 台式机存在两套在用后台计算环境：
    1. Windows 分子对接环境（原 V9 工作台，公共历史目录位于 `E:\docking\docking_web_windows\results\progestin_workflow\web_jobs`）；
    2. WSL2 / DockingMD 分子动力学环境（`md-mmgbsa`，含 GROMACS 2026.3、AmberTools 24.8、gmx_MMPBSA 1.7.1）。
- **运行时栈**：
  - DrugLab 应用内嵌 Python 3.13 运行时（`app/runtime/python.exe`），依赖保持隔离，不修改宿主机全局环境或模拟环境。
  - 前端为纯 HTML/JS/CSS（`app/center.html` + `app/desk.html`），可用 `node --check` 校验内联脚本语法，并用 Node `vm` 运行轻量 UI 回归。

---

## 2. 不可逾越的产品与数据红线

1. **三类研究入口**：保留**双向筛选**（合并靶点预测与化合物筛选，支持方向切换）、**成药性评价**、**结构优化**。
   - **禁止恢复已停用入口**：老药新用、新复方保持停用状态，但必须保护已有历史数据只读可见。
2. **双物种与身份合并**：
   - 覆盖**人类**与**小鼠**两套参考蛋白组，界面分别展示，保留蛋白亚型、结构（PDB）与链（Chain）选择。
   - 同一药物的中英文名合并到同一条目，保留原主名称与人工标注，中英文、CAS 号及外部数据库 ID 均可检索；存在歧义时保留来源与原因，禁止同名误配。
3. **可追溯与科学严谨性**：
   - 始终保留模型原始预测值与具体校验失败原因。
   - 明确区分**文献实测数据**与**模型预测结果**，网页、Excel 与报告须一致标注来源、版本、参数、适用范围与可信度提示。
   - **禁止**把分类打分或校验通过直接等同于高可信度。
4. **对接与动力学工作流约束**：
   - 对接前自动处理配体与受体并反馈处理结果；对接后提供推荐构象供人工审核。
   - 批量分子对接按受体独立管理结合位点与搜索盒（记录定位依据、中心、范围与审核历史）；受体结构版本变化时不得直接套用旧坐标。
   - 对接与动力学各自执行独立前处理检查，串联或复用已审核对接构象时仍须完成动力学前处理。
   - 对接/动力学参数与模拟时长提供可调整的推荐起始值，时长允许手填，提交确认时展示实际选用值。
   - MM/GBSA、MM/PBSA 与能量分解归入分子动力学后处理模块，支持对已有轨迹追加分析，避免重复模拟。
5. **构象质检作用域规则（v0.6.18 起）**：
   - 仅运行分子对接（无关联动力学记录）：仅运行并展示 **PoseBusters**，结论直接取自 PoseBusters，不得输出“部分通过”。
   - 仅运行分子动力学：仅展示对应 **PoseGate** 构象审核卡片，不展示 PoseBusters。
   - 对接与动力学均运行（或已关联同版本动力学记录）：升级为 **PoseGate + PoseBusters 统一构象质检**，自动合并关联动力学 `review65.poseGate`。

---

## 3. 绝对禁止的操作（安全护栏）

- **禁止**直接读取、写入或修改台式机生产目录 `E:\DrugLab_051`、原 V9 工作台目录或 WSL2 DockingMD 环境。
- **禁止**在自动化测试中启动真实的对接引擎（Vina / DiffDock 等）或真实 GROMACS/MD 模拟；必须使用合成目录、隔离副本与 inert 队列。
- **禁止**提交真实数据库（`*.sqlite3`）、大参考库（`baseline.gz`、`UP*.tsv`）、嵌入运行时压缩包（`embed*.zip`）、历史发布 zip、证书私钥、真实账号密码或未脱敏私有日志。
- **禁止**未经人工确认直接合并到 `main` 分支，或单次 PR 做跨模块无界重构。

---

## 4. 审批门划分（Dot 自主 vs 人工确认）

### Dot 可在独立分支自主执行
- 对新 Issue 进行分类、去重、补充最小复现步骤与回归测试。
- 修复已明确范围的 Bug、前端交互/样式优化、文案与文档同步。
- 运行隔离副本的安装/升级/回退/重装测试、后端单测与 Node JS 语法/UI VM 检查。
- 生成变更摘要、QA 验收报告并提交 Pull Request。

### 必须暂停并等待人工明确批准
- 合并 PR 到 `main` 或发布正式升级包。
- 修改 SQLite 表结构（`catalog.sqlite3`）或涉及存量数据迁移的脚本。
- 修改 `v9api.py`、`v9link.py` 或 `v9_patch/` 中真实对接/动力学提交通道、队列调度或权限控制（`accounts.py`、TLS/LAN 监听）。
- 修改任何面向台式机 `E:\DrugLab_051` 的安装/回退命令（`update.py`、`Update_*.cmd`、`Rollback.cmd`）。

---

## 5. 代码修改、测试与打包规范

### 核心模块速查（基于 v0.6.18）
- 服务与路由：`app/server.py`、`app/accounts.py`、`app/projects.py`、`app/hub60.py`
- 前端界面：`app/center.html`（壳与公共页）、`app/desk.html`（研究主界面）
- 数据与检索：`app/catalog.py`、`app/compound63.py`、`app/fill64.py`、`app/connectors.py`、`app/updates62.py`、`app/opentargets612.py`、`app/steroid_refs616.py`
- 队列与计算桥接：`app/queue55.py`、`app/v9link.py`、`app/v9api.py`、`app/pose_qc614.py`、`app/chem_worker67.py`、`app/chemcore67.py`、`app/admet_ref.py`、`app/predict_cpu.py`
- 证据与报告：`app/evidence55.py`、`app/report55.py`、`app/audit55.py`、`app/resources55.py`
- 原 V9 构象质检补丁工具：`v9_patch/`（含 `apply_v9_poseqc_patch.py`、`pose_qc_runner.py`、`diffdock_adapter.py`、`V9_Integration_Guide.md` 等）

### 提交 PR 前必须通过的检查（与 `.github/workflows/ci.yml` 一致）
1. **一键仓库自检**：运行 `python -B scripts/check_repo.py`（自动覆盖全部 `.py` 语法编译、`center.html` + `desk.html` 合并脚本 `node --check`、`tests/test618.py` 回归及大文件/敏感文件扫描）。
2. **隔离升级/回退演练**：运行 `python -B scripts/stage_verify.py`（不依赖任何历史 zip，在临时沙盒验证打包、升级、重复安装幂等、本地篡改拦截、回退、重装与数据库哈希不变）。
3. **正式发版打包**：运行 `python -B scripts/build_update.py --version <新版本> --from-version <旧版本> --record-baseline`，产出 `dist/DrugLab_<tag>_Update.zip` 与 `.sha256`（`dist/` 不入库；新基线 `updater/baselines/<新版本>.json` 随发版提交入库）。

---

## 6. PR 与 QA 报告模板（强制）

每个 PR 描述必须包含以下 4 个部分，明确区分模拟验证与真机边界：

1. **变更目标与关联 Issue**：一句话说明解决什么问题，列出修改的文件清单。
2. **已通过（隔离/模拟环境）**：列出实际执行并 PASS 的命令与测试项（含 `node --check`、单测、隔离升级/回退结果）。
3. **真机待验收边界**：明确标注本次未在台式机实测的部分（例如真实 V9 队列提交、WSL2 DockingMD 预检与 GROMACS 执行、RTX 4070 负载表现、局域网多端并发）。
4. **回退与风险说明**：说明是否涉及数据库/配置变更，以及台式机升级失败时的回退方式。
