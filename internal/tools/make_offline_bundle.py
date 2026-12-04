"""망 안 PC용 오프라인 설치 꾸러미를 만든다 (인터넷 되는 PC에서 실행).

    python internal/tools/make_offline_bundle.py --platform windows
    python internal/tools/make_offline_bundle.py --platform linux --out dist

꾸러미(zip) 안에는 망 안에서 인터넷 없이 설치하는 데 필요한 것이 모두 들어간다.

    uv/            uv 실행 파일 (대상 OS용)
    python/        파이썬 설치본 (python-build-standalone, uv가 쓰는 것과 같은 파일)
    wheelhouse/    factgate-internal과 모든 의존성 휠
    install.cmd | install.sh    설치 명령 하나
    FactGate.cmd | factgate.sh  화면 열기
    README.txt

필요한 것: uv (https://docs.astral.sh/uv/). 휠은 `uv tool run pip download`로 대상 OS용을 받는다.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

INTERNAL = Path(__file__).resolve().parents[1]

# 대상 OS → (uv 배포 이름, uv 압축 형식, uv python 키 접미사, pip 플랫폼 태그들, uv --python-platform)
PLATFORMS = {
    "windows": ("x86_64-pc-windows-msvc", "zip", "windows-x86_64-none", ["win_amd64"], "x86_64-pc-windows-msvc"),
    "linux": ("x86_64-unknown-linux-gnu", "tar.gz", "linux-x86_64-gnu",
              ["manylinux_2_28_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64", "manylinux1_x86_64"],
              "x86_64-manylinux_2_28"),
    "macos-arm64": ("aarch64-apple-darwin", "tar.gz", "macos-x86_64-none",
                    [f"macosx_{v}_0_arm64" for v in (14, 13, 12, 11)], "aarch64-apple-darwin"),
    "macos-x64": ("x86_64-apple-darwin", "tar.gz", "macos-x86_64-none",
                  [f"macosx_{v}_{m}_x86_64" for v, m in ((13, 0), (12, 0), (11, 0), (10, 15), (10, 13), (10, 9))],
                  "x86_64-apple-darwin"),
}


def run(cmd: list[str], **kw) -> str:
    print("$", " ".join(cmd))
    return subprocess.run(cmd, check=True, text=True, capture_output=True, **kw).stdout


def download(url: str, dest: Path) -> Path:
    print(f"↓ {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=600) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)
    return dest


def uv_version() -> str:
    return run(["uv", "--version"]).split()[1]


def package_version() -> str:
    text = (INTERNAL / "pyproject.toml").read_text(encoding="utf-8")
    return re.search(r'^version\s*=\s*"([^"]+)"', text, re.M).group(1)


def fetch_uv(triple: str, fmt: str, dest: Path) -> None:
    url = f"https://github.com/astral-sh/uv/releases/download/{uv_version()}/uv-{triple}.{fmt}"
    with tempfile.TemporaryDirectory() as tmp:
        arc = download(url, Path(tmp) / f"uv.{fmt}")
        dest.mkdir(parents=True, exist_ok=True)
        names = {"uv", "uv.exe", "uvx", "uvx.exe"}
        if fmt == "zip":
            with zipfile.ZipFile(arc) as z:
                for m in z.namelist():
                    if Path(m).name in names:
                        (dest / Path(m).name).write_bytes(z.read(m))
        else:
            with tarfile.open(arc) as t:
                for m in t.getmembers():
                    if m.isfile() and Path(m.name).name in names:
                        out = dest / Path(m.name).name
                        out.write_bytes(t.extractfile(m).read())
                        out.chmod(0o755)


def fetch_python(key_suffix: str, minor: str, dest: Path, arch_from: str = "", arch_to: str = "") -> str:
    """uv가 고르는 것과 같은 파이썬 설치본을 미러 구조({태그}/{파일명})로 둔다. 받은 버전을 돌려준다.

    `uv python list --all-platforms`는 지금 머신과 같은 아키텍처만 보여주므로, 다른 아키텍처(맥 arm64)는
    같은 릴리스의 파일 이름에서 아키텍처 부분만 바꿔 받는다(arch_from → arch_to)."""
    out = run(["uv", "python", "list", minor, "--all-platforms", "--show-urls"])
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].startswith("cpython-") and parts[0].endswith(key_suffix) \
                and "+freethreaded" not in parts[0] and parts[1].startswith("http"):
            url = parts[1].replace(arch_from, arch_to) if arch_from else parts[1]
            tag, filename = url.split("/")[-2], urllib.parse.unquote(url.split("/")[-1])
            # 같은 파일이 GitHub 릴리스에도 있다. 한쪽이 프록시에서 막혀 있으면 다른 쪽으로 받는다
            github = f"https://github.com/astral-sh/python-build-standalone/releases/download/{tag}/{url.split('/')[-1]}"
            for i, candidate in enumerate(dict.fromkeys([url, github])):
                try:
                    download(candidate, dest / tag / filename)
                    break
                except OSError as e:
                    print(f"  받기 실패: {e}")
                    if i == 1 or candidate == github:
                        raise
            return parts[0].split("-")[1]
    raise SystemExit(f"uv가 아는 {minor} {key_suffix} 파이썬 설치본이 없습니다")


def build_wheelhouse(py_platform: str, pip_tags: list[str], minor: str, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    run(["uv", "build", "--wheel", str(INTERNAL), "-o", str(dest)])
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "requirements.txt"
        run(["uv", "pip", "compile", str(INTERNAL / "pyproject.toml"), "--python-version", minor,
             "--python-platform", py_platform, "--no-header", "--no-annotate", "-o", str(req)])
        cmd = ["uv", "tool", "run", "--from", "pip", "pip", "download", "--no-deps", "--only-binary=:all:",
               "--python-version", minor, "--implementation", "cp", "-d", str(dest), "-r", str(req)]
        for tag in pip_tags:
            cmd += ["--platform", tag]
        run(cmd)


README = """FactGate Internal 오프라인 설치 꾸러미 ({platform}, v{version})
=====================================================

인터넷 없이 설치합니다. 관리자 권한이 필요 없고, 현재 사용자 폴더에만 설치됩니다.

1) 설치 (한 번)
   {install}

2) 실행
   {start}
   또는 새 터미널에서:  factgate-internal ui
   브라우저가 열리면 처음 한 번 보안 담당자 계정을 만듭니다.

데이터 위치: 사용자 폴더의 factgate-home (DB, 반출·반입 파일, 사용자 계정)
업데이트: 새 꾸러미를 받아 1)을 다시 실행하면 됩니다. 데이터는 그대로 남습니다.
삭제: uv\\uv tool uninstall factgate-internal  (데이터 폴더는 직접 지우세요)

들어 있는 것: uv {uv}, Python {python}, factgate-internal {version}과 의존성 휠 {n}개
"""

INSTALL_CMD = r"""@echo off
chcp 65001 >nul
rem FactGate Internal 오프라인 설치 (인터넷 불필요, 관리자 권한 불필요)
setlocal
set "HERE=%~dp0"
set "HERE_URL=%HERE:\=/%"
rem 1) 꾸러미 안의 파이썬 설치 (file:// 미러라 네트워크를 쓰지 않음)
"%HERE%uv\uv.exe" python install {minor} --mirror "file:///%HERE_URL%python"
if errorlevel 1 goto fail
rem 2) 꾸러미 안의 휠로만 설치
"%HERE%uv\uv.exe" tool install factgate-internal --python {minor} --offline --no-index --find-links "%HERE%wheelhouse" --force --reinstall
if errorlevel 1 goto fail
"%HERE%uv\uv.exe" tool update-shell >nul 2>&1
echo.
echo 설치 완료. FactGate.cmd 를 더블클릭하거나 새 터미널에서 factgate-internal ui 를 실행하세요.
pause
exit /b 0
:fail
echo 설치에 실패했습니다.
pause
exit /b 1
"""
START_CMD = r"""@echo off
chcp 65001 >nul
rem FactGate Internal 화면 열기
"%USERPROFILE%\.local\bin\factgate-internal.exe" ui
pause
"""

INSTALL_SH = """#!/bin/sh
# FactGate Internal 오프라인 설치 (인터넷 불필요, 관리자 권한 불필요)
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
# 1) 꾸러미 안의 파이썬 설치 (file:// 미러라 네트워크를 쓰지 않음)
"$HERE/uv/uv" python install {minor} --mirror "file://$HERE/python"
# 2) 꾸러미 안의 휠로만 설치
"$HERE/uv/uv" tool install factgate-internal --python {minor} --offline --no-index --find-links "$HERE/wheelhouse" --force --reinstall
"$HERE/uv/uv" tool update-shell >/dev/null 2>&1 || true
echo
echo "설치 완료. 새 터미널에서 factgate-internal ui 를 실행하세요 (또는 ./factgate.sh)."
"""

START_SH = """#!/bin/sh
exec "$HOME/.local/bin/factgate-internal" ui "$@"
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--platform", choices=sorted(PLATFORMS), required=True)
    ap.add_argument("--python", default="3.12", help="파이썬 부 버전 (기본 3.12)")
    ap.add_argument("--out", default="dist", help="zip을 둘 폴더")
    ap.add_argument("--keep-dir", action="store_true", help="zip과 함께 풀린 폴더도 남김")
    args = ap.parse_args(argv)

    triple, fmt, py_key, pip_tags, py_platform = PLATFORMS[args.platform]
    version = package_version()
    name = f"factgate-internal-{version}-{args.platform}-offline"
    out = Path(args.out).resolve()
    root = out / name
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)

    fetch_uv(triple, fmt, root / "uv")
    arch = ("x86_64-apple-darwin", "aarch64-apple-darwin") if args.platform == "macos-arm64" else ("", "")
    py_version = fetch_python(py_key, args.python, root / "python", *arch)
    build_wheelhouse(py_platform, pip_tags, args.python, root / "wheelhouse")
    n = len(list((root / "wheelhouse").glob("*.whl")))

    win = args.platform == "windows"
    if win:
        (root / "install.cmd").write_text(INSTALL_CMD.format(minor=args.python).replace("\n", "\r\n"), encoding="utf-8")
        (root / "FactGate.cmd").write_text(START_CMD.replace("\n", "\r\n"), encoding="utf-8")
    else:
        for fname, body in (("install.sh", INSTALL_SH.format(minor=args.python)), ("factgate.sh", START_SH)):
            (root / fname).write_text(body, encoding="utf-8")
            (root / fname).chmod(0o755)
    readme = README.format(platform=args.platform, version=version, uv=uv_version(), python=py_version, n=n,
                           install="install.cmd 를 더블클릭" if win else "./install.sh",
                           start="FactGate.cmd 를 더블클릭" if win else "./factgate.sh")
    (root / "README.txt").write_text(readme.replace("\n", "\r\n") if win else readme, encoding="utf-8")
    (root / "manifest.json").write_text(json.dumps({
        "package": "factgate-internal", "version": version, "platform": args.platform,
        "python": py_version, "uv": uv_version(), "wheels": sorted(p.name for p in (root / "wheelhouse").glob("*.whl")),
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    archive = out / f"{name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                info = zipfile.ZipInfo.from_file(p, f"{name}/{p.relative_to(root).as_posix()}")
                with open(p, "rb") as f:
                    z.writestr(info, f.read(), zipfile.ZIP_DEFLATED)
    if not args.keep_dir:
        shutil.rmtree(root)
    print(f"\n꾸러미: {archive} ({archive.stat().st_size / 1e6:.0f} MB, 휠 {n}개, Python {py_version})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
