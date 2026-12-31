# DrugLab（源码仓库，基线 v0.6.18）

本仓库为 DrugLab 平台的唯一源码真相源，供人工开发与 OpenAI Dots / Codex 持续迭代使用。

## 重要约束
- 协作规则、产品红线、审批门与 QA 模板见 [AGENTS.md](AGENTS.md)。
- 严禁向仓库提交数据库（`*.sqlite3`）、大参考库（`baseline.gz`、`UP*.tsv`）、嵌入运行时（`app/runtime/`）、历史 zip 或私有凭证。
- 台式机生产目录 `E:\DrugLab_051`、原 V9 工作台与 WSL2 DockingMD 环境保持隔离，只通过经审阅的升级包交付。

## 目录说明
- `app/`：完整应用后端（Python 3.13）与统一前端（`center.html`、`desk.html`、`templates/`）
- `v9_patch/`：台式机原 V9 构象质检补丁与工具
- `updater/`：增量升级模板（`update_template.py`）、基线哈希清单（`baselines/`）、回退与台式机启动脚本
- `scripts/`：仓库自检（`check_repo.py`）、脱离历史 zip 的增量打包（`build_update.py`）、隔离升级/回退验证（`stage_verify.py`）
- `tests/`：自动化回归测试（`test618.py`）
- `docs/`：设计说明、连接文档、交接说明与 QA 范本
- `.github/workflows/ci.yml`：GitHub Actions 自动 CI 与打标签/手动触发打包产物上传

## 本地快速校验与打包
```powershell
# 1. 全量语法、JS、单测与安全卫生自检
python -B scripts/check_repo.py

# 2. 脱离历史 zip 的隔离升级 / 幂等 / 防篡改 / 回退 / 重装全流程演练
python -B scripts/stage_verify.py

# 3. 发版打包（例如从 0.6.18 升级到 0.6.19，并记录新基线）
python -B scripts/build_update.py --version 0.6.19 --from-version 0.6.18 --record-baseline
```
