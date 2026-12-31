# V9 侧接入 DiffDock + PoseGate/PoseBusters 说明（DrugLab 0.6.14 配套）

> DrugLab 0.6.14 **已提前完成界面、接口契约与统一质检汇总**；未在台式机部署 DiffDock / PoseBusters 时，原有 **AutoDock Vina / AutoDock4 / GROMACS MD** 不受任何影响。

## 一、推荐的独立环境（绝不修改 WSL2 DockingMD）

1. **PoseBusters 质检环境（CPU 即可）**
   ```powershell
   conda create -p E:\docking\envs\poseqc python=3.11 -y
   E:\docking\envs\poseqc\python.exe -m pip install posebusters rdkit
   ```
   如需让 DrugLab 本地探测到 PoseBusters，也可以把依赖装在 `E:\DrugLab_051\models\poseqc\site`（或在 V9 `/api/status` 中返回 `tools.posebusters`）。

2. **DiffDock 独立 GPU 环境（与 RTX 4070 MD 互斥）**
   ```powershell
   conda create -p E:\docking\envs\diffdock python=3.10 -y
   # 按 DiffDock 官方仓库说明安装 PyTorch(CUDA) + 权重至 E:\docking\diffdock
   ```
   注意：运行 DiffDock 时必须确认 `DockingMD` 空闲（`diffdock_adapter.py` 内置检查），避免与 GROMACS 争抢显存。

## 二、V9 `/api/status` 与 `job.json` 契约

1. `/api/status` → `environment.tools` 中增加：
   ```json
   "diffdock": { "available": true, "version": "1.1.2" },
   "posebusters": { "available": true, "version": "0.3.1" }
   ```
2. 对接任务完成后，在作业目录 `web_jobs\dock_...\pose_qc.json` 输出（由 `pose_qc_runner.py` 生成）：
   ```json
   {
     "schema": "druglab.pose_qc.v1",
     "poses": [
       {
         "run": 0,
         "ligand": "progesterone",
         "receptor": "1A28",
         "engine": "diffdock",
         "seed": 42,
         "pose_qc": {
           "pose_gate": { "passed": true, "reasons": [] },
           "posebusters": {
             "passed": true,
             "version": "0.3.1",
             "checks": { "bond_lengths": true, "internal_steric_clash": true, "stereo_preserved": true }
           }
         }
       }
     ]
   }
   ```
3. **关键提醒（哈希校验）**：如果修改了 V9 的 `progestin_web.py` / `md_web.py` / `lan_accounts.py` / `task_center.py`，**必须确认无排队/运行中的直连任务**，再同步更新 `scripts/integrated_v9.json` 里对应脚本的 SHA-256，随后重启 DrugLab 即可自动重连并识别新引擎与质检状态。
