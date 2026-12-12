"""GitHub 自动更新模块。

针对 PyInstaller 打包的单文件 exe：检查版本 → 下载新版 → 生成 bat 脚本
替换旧文件并自动重启。

用法：
    from engines.updater import Updater
    updater = Updater()          # 用默认仓库
    updater = Updater("owner", "repo")  # 或指定仓库

    # 1. 检查是否有新版本（非阻塞，回调驱动）
    updater.check(
        current_version="3.1.0",
        on_latest=lambda: ...,           # 已是最新
        on_available=lambda info: ...,    # 有新版本，info={version, body, url}
        on_error=lambda msg: ...,
    )

    # 2. 下载并应用更新（非阻塞，回调驱动）
    updater.download(
        download_url,
        on_progress=lambda pct: ...,
        on_done=lambda bat_path: ...,     # 下载完成，返回 bat 脚本路径
        on_error=lambda msg: ...,
    )

注意：本模块只负责后台工作，UI 交互由调用方（主程序）完成。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

# ———————— GitHub 仓库信息（自动更新会从这里读取） ————————
GITHUB_OWNER = "NFwenyin"
GITHUB_REPO = "image-batch-bg"
# —————————————————————————————————————————————————————————

GITHUB_API = "https://api.github.com/repos/{owner}/{repo}/releases/latest"
UA = "ImageBatchUpdater/3.2.0"


def parse_version(tag):
    """把 GitHub tag 解析成可比较的元组，用于版本先后判断。

    支持 'v3.1.0'、'3.1' 等格式；对预发布版（alpha/beta/rc/dev 等）
    显式降权，确保 v3.1.5-beta.1 < v3.1.5 < v3.1.6。

    返回 (major, minor, patch, stage, serial)：
      stage = 1 表示正式版，0 表示预发布；serial 为预发布序号。
    """
    import re
    s = str(tag).strip().lstrip("vV").strip()
    # 分离预发布段：3.1.5-beta.1 / 3.1.5rc2 / 3.1.0-alpha
    stage, serial = 1, 0
    m = re.search(r"[-.]?(alpha|a|beta|b|rc|dev|pre)[-.]?(\d*)", s, re.I)
    if m:
        stage = 0
        serial = int(m.group(2)) if m.group(2).isdigit() else 0
        s = s[:m.start()]

    nums = []
    for p in s.strip(".-").split("."):
        num = ""
        for ch in p:
            if ch.isdigit():
                num += ch
            else:
                break
        nums.append(int(num) if num else 0)
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2], stage, serial)


def compare_versions(v1, v2):
    """返回 1 表示 v1 > v2，-1 表示 v1 < v2，0 表示相等。"""
    def _norm(v):
        if isinstance(v, str):
            return parse_version(v)
        t = list(v)
        while len(t) < 5:
            # 旧式 tuple 缺字段时，缺失的 stage 补 1（按正式版对待）
            t.append(1 if len(t) == 3 else 0)
        return tuple(t[:5])
    t1, t2 = _norm(v1), _norm(v2)
    if t1 > t2:
        return 1
    if t1 < t2:
        return -1
    return 0


class _Cancelled(Exception):
    """用户主动取消下载。"""


def dir_is_writable(path):
    """检测目录是否可写，提前发现 Program Files 等无权限场景。"""
    try:
        probe = os.path.join(path, f".update_write_test_{os.getpid()}")
        with open(probe, "wb") as f:
            f.write(b"x")
        os.remove(probe)
        return True
    except Exception:
        return False


def _http_get_json(url, timeout=15):
    """GET 请求，返回解析后的 JSON。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                "Accept": "application/vnd.github.v3+json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise RuntimeError("仓库或 Release 不存在")
        if e.code == 403:
            raise RuntimeError("GitHub API 限流，请稍后再试")
        raise RuntimeError(f"HTTP {e.code}: {e.reason}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络错误：{e.reason}")
    except Exception as e:
        raise RuntimeError(str(e))


class Updater:
    """GitHub Releases 自动更新器。"""

    def __init__(self, owner=None, repo=None):
        self.owner = owner or GITHUB_OWNER
        self.repo = repo or GITHUB_REPO
        self._cancel = False

    # ——————— 版本检查 ———————

    def check(self, current_version, on_latest=None, on_available=None,
              on_error=None, on_done=None):
        """后台线程检查更新，回调在主线程外触发（调用方需要自己调度到 UI）。"""

        def _work():
            try:
                api_url = GITHUB_API.format(owner=self.owner, repo=self.repo)
                data = _http_get_json(api_url)
                tag = data.get("tag_name", "")
                if not tag:
                    if on_latest:
                        on_latest()
                    return

                cmp = compare_versions(tag, current_version)
                if cmp <= 0:
                    if on_latest:
                        on_latest()
                    return

                # 找 .exe 资产
                download_url = None
                for asset in data.get("assets", []):
                    name = asset.get("name", "").lower()
                    if name.endswith(".exe"):
                        download_url = asset.get("browser_download_url")
                        break

                info = {
                    "version": tag,
                    "body": data.get("body", "").strip(),
                    "published_at": data.get("published_at", ""),
                    "download_url": download_url,
                    "html_url": data.get("html_url", ""),
                }

                if download_url is None:
                    if on_error:
                        on_error(f"新版 {tag} 没有 .exe 附件，请去 GitHub Release 页面手动下载")
                    return

                if on_available:
                    on_available(info)
            except Exception as e:
                if on_error:
                    on_error(str(e))
            finally:
                if on_done:
                    on_done()

        threading.Thread(target=_work, daemon=True).start()

    # ——————— 下载 ———————

    def download(self, download_url, on_progress=None, on_done=None,
                 on_error=None, on_cancel=None, retries=3):
        """后台线程下载 exe 并生成替换脚本。

        失败自动重试（默认 3 次）；下载前先检查目标目录写权限，
        无权限时直接给出可操作的提示，而不是等到 move 阶段才失败。
        """
        self._cancel = False

        def _fetch(tmp_path):
            req = urllib.request.Request(download_url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=300) as resp:
                total = resp.headers.get("Content-Length")
                total = int(total) if total else 0
                downloaded = 0
                chunk_size = 64 * 1024
                with open(tmp_path, "wb") as f:
                    while True:
                        if self._cancel:
                            raise _Cancelled()
                        chunk = resp.read(chunk_size)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        if on_progress:
                            on_progress(int(downloaded * 100 / total) if total > 0 else 0)
                if total and downloaded != total:
                    raise RuntimeError(f"下载不完整：{downloaded}/{total} 字节")

        def _work():
            exe_dir = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.getcwd()
            exe_name = os.path.basename(sys.executable) if getattr(sys, "frozen", False) else "app.exe"
            target_path = os.path.join(exe_dir, exe_name)

            if not dir_is_writable(exe_dir):
                if on_error:
                    on_error(
                        f"程序所在目录没有写入权限：\n{exe_dir}\n\n"
                        "请把程序移到用户目录（如 D:\\Tools）后重试，"
                        "或右键「以管理员身份运行」。")
                return

            last_err = None
            for attempt in range(1, retries + 1):
                tmp_fd, tmp_path = tempfile.mkstemp(suffix=".exe", prefix="update_")
                os.close(tmp_fd)
                try:
                    _fetch(tmp_path)
                    if on_progress:
                        on_progress(100)
                    bat_path = self._make_replacement_bat(tmp_path, target_path)
                    if on_done:
                        on_done(bat_path)
                    return
                except _Cancelled:
                    try:
                        os.remove(tmp_path)
                    except Exception:
                        pass
                    if on_cancel:
                        on_cancel()
                    return
                except Exception as e:
                    last_err = e
                    try:
                        os.remove(tmp_path)
                    except Exception:
                        pass
                    if attempt < retries:
                        if on_progress:
                            on_progress(0)
                        time.sleep(2)

            if on_error:
                on_error(f"下载失败（已重试 {retries} 次）：{last_err}\n\n"
                         "请检查网络后重试，或到 GitHub Release 页手动下载。")

        threading.Thread(target=_work, daemon=True).start()

    def cancel(self):
        self._cancel = True

    # ——————— Bat 脚本生成 ———————

    @staticmethod
    def _make_replacement_bat(tmp_exe, target_exe):
        """生成一个 .bat 脚本，等待当前 exe 退出后替换并重启。

        Windows 不能覆盖正在运行的 exe，所以经典套路是：
          bat 脚本 timeout 一下 → 新 exe 覆盖旧 exe → 启动新 exe → 自删
        """
        bat_fd, bat_path = tempfile.mkstemp(suffix=".bat", prefix="update_")
        os.close(bat_fd)

        target_dir = os.path.dirname(target_exe)
        target_name = os.path.basename(target_exe)
        tmp_name = os.path.basename(tmp_exe)

        # 使用短路径避免空格问题
        tmp_short = Updater._short_path(tmp_exe)
        target_short = Updater._short_path(target_exe)

        bat_content = f'''@echo off
chcp 936 >nul
title 图片批量换底色 - 自动更新
echo 正在更新 {target_name} ...
echo.

REM 不依赖进程名检测（长中文名会被 tasklist 截断），直接重试 move，
REM 最多 20 次、每次间隔 1 秒，等旧进程彻底释放文件。
set RETRY=0

:try_move
move /Y "{tmp_short}" "{target_short}" >nul 2>&1
if not errorlevel 1 goto :launch
timeout /t 1 /nobreak >nul
set /a RETRY+=1
if %RETRY% lss 20 goto :try_move

echo.
echo 更新失败：目标文件被占用
echo 请手动关闭程序后重试，正在启动原版本...
echo.
pause
start "" "{target_short}"
exit /b 1

:launch
echo 更新完成，正在启动新版本...
start "" "{target_short}"

REM bat 自删：先 goto 到文件末尾释放读锁，再删除自身
(goto) 2>nul & del /f /q "%~f0"
'''
        with open(bat_path, "w", encoding="gbk") as f:
            f.write(bat_content)

        return bat_path

    @staticmethod
    def _short_path(path):
        """尝试获取 Windows 8.3 短路径；失败则返回原路径。"""
        try:
            import ctypes
            from ctypes import wintypes
            get_short = ctypes.windll.kernel32.GetShortPathNameW
            get_short.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
            get_short.restype = wintypes.DWORD
            buf = ctypes.create_unicode_buffer(512)
            result = get_short(path, buf, 512)
            if result > 0:
                return buf.value
        except Exception:
            pass
        return path


def run_update_bat(bat_path):
    """以脱离当前进程的方式启动替换脚本。

    关键点：主进程退出后，若替换脚本没有真正脱离，可能来不及执行或被连带结束。
    这里用 DETACHED_PROCESS + `cmd /c start` 让脚本成为独立进程。

    返回 True 表示替换脚本已成功启动（调用方可以安全退出当前程序）；
    返回 False 表示三种方式都失败——此时【不会】终止程序，避免"没更新也没退出提示"。
    """
    try:
        if sys.platform == "win32":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            subprocess.Popen(["cmd.exe", "/c", "start", "", bat_path],
                             creationflags=flags, close_fds=True)
            return True
        subprocess.Popen(["cmd", "/c", bat_path], start_new_session=True)
        return True
    except Exception:
        pass
    try:
        os.startfile(bat_path)
        return True
    except Exception:
        pass
    try:
        subprocess.Popen([bat_path], shell=True)
        return True
    except Exception:
        return False
