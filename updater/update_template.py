"""DrugLab digest-checked catalog update template (rendered by scripts/build_update.py)."""
import contextlib
import hashlib
import json
import os
import socket
import sqlite3
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(sys.executable).resolve().parents[2]
VERSION = "__VERSION__"
BACKUP_DIR = "__BACKUP_DIR__"
FROM_LABEL = "__FROM_LABEL__"
PREVIOUS = []  # __PREVIOUS__
FILES = ()  # __FILES__


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def hashes(files):
    return {k: hashlib.sha256(v).hexdigest() for k, v in files.items() if v is not None}


def readset(folder):
    out = {}
    for name in FILES:
        path = folder / name
        require(path.resolve() == path and not path.is_symlink(), "更新目标存在链接")
        out[name] = path.read_bytes() if path.is_file() else None
    return out


def replace(path, data):
    if data is None:
        # Only files added by this release and verified against its manifest.
        path.unlink(missing_ok=True)
        return
    tmp = path.with_name("dl-" + uuid.uuid4().hex + ".new")
    try:
        with tmp.open("xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def apply(root, revert=False):
    root = Path(root)
    app = root / "app"
    print("核对安装目录", root)
    require(
        any((root / f"DrugLab-{ver}.txt").is_file() for ver in ("0.5.1", "0.5.2"))
        and (root / "database/catalog.sqlite3").is_file()
        and (app / "demo.html").is_file(),
        "未找到完整安装，不能在解压目录中更新。",
    )
    backup = root / "updates" / BACKUP_DIR
    require(app.resolve() == app and backup.resolve() == backup, "路径异常")
    with socket.socket() as sock:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", 8921))
        except OSError:
            raise ValueError("请先在 DrugLab 服务窗口按 Ctrl+C，关闭本程序后再更新。原计算工作台无需退出。")
        wanted = json.loads((HERE / "checks.json").read_text("ascii"))
        before = readset(app)
        current = hashes(before)
        db = root / "database" / "research054.sqlite3"
        if db.exists():
            with contextlib.closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as c:
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='bridge65'").fetchone():
                    require(
                        not c.execute("SELECT 1 FROM bridge65 WHERE active=1").fetchone(),
                        "请先完成或核对当前 V9 请求，再进行版本变更。",
                    )
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='pending55'").fetchone():
                    require(
                        not c.execute("SELECT 1 FROM pending55 WHERE active=1").fetchone(),
                        "请等待排队和运行中的任务结束",
                    )
        history = root / "database/updates062.sqlite3"
        if history.is_file() and ((revert and current == wanted) or (not revert and current in PREVIOUS)):
            with contextlib.closing(sqlite3.connect(history.as_uri() + "?mode=ro", uri=True)) as c:
                raw = c.execute("select doc from jobs order by id desc limit 1").fetchone()
                last = json.loads(raw[0]) if raw else {}
                if revert:
                    require(
                        not last or last.get("state") in ("结束", "完成", "已入库"),
                        "回退前请完成或结束当前更新任务。",
                    )
                else:
                    require(
                        not last or last.get("state") in ("结束", "完成", "已入库", "待审核"),
                        "请等待下载结束或结束本批。待审核批次可以保留。",
                    )
        if revert:
            if current in PREVIOUS:
                print("已是旧版，无需还原。")
                return
            require(current == wanted, "发现非本次更新文件，已停止。")
            after = readset(backup)
            require(hashes(after) in PREVIOUS, "未找到有效备份，已停止。")
        else:
            if current == wanted:
                print(f"已安装 {VERSION}，无需重复更新。")
                return
            require(
                current in PREVIOUS,
                f"请核对是否为原版 {FROM_LABEL}，当前文件不匹配或存在本地修改，已停止。",
            )
            after = readset(HERE / "payload")
            require(set(wanted) == set(FILES) and hashes(after) == wanted, "更新包校验失败，请重新解压。")
            backup.mkdir(exist_ok=True, parents=True)
            for name, data in before.items():
                dest = backup / name
                if data is not None and not dest.exists():
                    with dest.open("xb") as f:
                        f.write(data)
            require(hashes(readset(backup)) == current, "旧版本备份不匹配，已停止。")
        for key, data in after.items():
            if key.endswith(".py") and data is not None:
                compile(data, key, "exec")
        done = []
        try:
            for key in (reversed(FILES) if revert else FILES):
                if before[key] == after[key]:
                    continue
                replace(app / key, after[key])
                done.append(key)
            require(readset(app) == after, "更新校验失败")
        except BaseException:
            for key in reversed(done):
                replace(app / key, before[key])
            raise
    print("已恢复更新前的版本。" if revert else f"已安装 DrugLab {VERSION}。")
    print("请双击", root / "Start_LAN.cmd")


if __name__ == "__main__":
    try:
        apply(ROOT, "--rollback" in sys.argv)
    except Exception as err:
        print("操作未完成。", err)
        sys.exit(1)
